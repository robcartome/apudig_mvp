"""Control de entregas. Un registro por línea comercial o por línea de despacho."""
from collections import defaultdict
from decimal import Decimal
from io import BytesIO

from django import forms
from django.http import FileResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell

from apps.inventory.models import StockByWarehouse, Warehouse
from apps.inventory.reservation_services import with_stock_availability
from .delivery_selectors import LABELS, delivery_summary
from .models import DeliveryEvent, FulfillmentMethod, SalesDocument
from .payment_services import COLLECTIBLE_STATUSES, document_payment_summary
from .selectors import with_document_payments


VIEWS = {
    "pending": "Pendientes", "reserved": "Reservados", "transit": "En tránsito",
    "received": "Recepciones", "issues": "Incidencias y retornos",
}
INDICATORS = {
    "pending": "Documentos pendientes", "transit": "Despachos en tránsito",
    "received": "Recepciones confirmadas", "overdue": "Atrasos (documentos o envíos)",
    "failed": "Despachos fallidos", "unresolved": "Retornos por resolver",
}


class DeliveryReportForm(forms.Form):
    view = forms.ChoiceField(choices=VIEWS.items(), required=False, label="Reporte")
    warehouse = forms.ModelChoiceField(queryset=Warehouse.objects.none(), required=False, label="Almacén")
    customer = forms.CharField(required=False, label="Cliente")
    number = forms.CharField(required=False, label="Comprobante")
    product = forms.CharField(required=False, label="Producto o SKU")
    method = forms.ChoiceField(required=False, choices=[("", "Todos"), *FulfillmentMethod.choices], label="Método")
    carrier = forms.CharField(required=False, label="Transportista")
    dispatch = forms.ChoiceField(required=False, choices=[("", "Todos"), *LABELS.items()], label="Despacho")
    state = forms.ChoiceField(required=False, choices=[("", "Todos"), *DeliveryEvent.State.choices], label="Seguimiento")
    payment = forms.ChoiceField(required=False, label="Pago", choices=[
        ("", "Todos"), ("PAID", "Pagado"), ("PARTIAL", "Parcial"), ("PENDING", "Pendiente"),
        ("NOT_APPLICABLE", "No aplica"),
    ])
    issued = forms.DateField(required=False, label="Emisión")
    expected = forms.DateField(required=False, label="Prevista (despacho o recepción)")
    sent = forms.DateField(required=False, label="Salida efectiva")
    received = forms.DateField(required=False, label="Recepción efectiva")
    overdue = forms.BooleanField(required=False, label="Solo atrasadas")

    def __init__(self, data, *, store):
        super().__init__(data)
        self.fields["warehouse"].queryset = Warehouse.objects.filter(store=store)
        for field in self.fields.values():
            if isinstance(field, forms.DateField):
                field.widget = forms.DateInput(attrs={"type": "date"})
            field.widget.attrs["class"] = "form-control form-control-sm"
        self.fields["overdue"].widget.attrs["class"] = "form-check-input"


def report_documents(store, filters):
    qs = SalesDocument.objects.filter(store=store).exclude(status="DRAFT").filter(
        document_type__code__in=["NV", "01", "03"], source_document_links__isnull=True,
    )
    if filters.get("warehouse"):
        qs = qs.filter(warehouse=filters["warehouse"])
    if filters.get("issued"):
        qs = qs.filter(issue_date__date=filters["issued"])
    if filters.get("customer"):
        qs = qs.filter(customer_legal_name__icontains=filters["customer"])
    if filters.get("number"):
        from django.db.models.functions import Concat
        from django.db.models import Value
        qs = qs.annotate(reference=Concat("series_code", Value("-"), "number")).filter(
            reference__icontains=filters["number"])
    return with_document_payments(qs).select_related("store__company", "warehouse").prefetch_related(
        "source_document_links", "lines__product__unit", "lines__reservations",
        "lines__delivery_lines__delivery__events__actor", "lines__delivery_lines__delivery__created_by",
        "lines__delivery_lines__delivery__movement", "lines__pos_return_lines__pos_return",
    )


def _match(filters, method, expected, overdue, dispatch=None, receipt=None):
    if filters.get("method") and filters["method"] != method:
        return False
    if filters.get("expected") and filters["expected"] != expected:
        return False
    if filters.get("overdue") and not overdue:
        return False
    if not dispatch:
        return not any(filters.get(key) for key in ("state", "carrier", "sent", "received"))
    return (
        (not filters.get("state") or filters["state"] == dispatch.tracking_state)
        and filters.get("carrier", "").casefold() in dispatch.carrier.casefold()
        and (not filters.get("sent") or filters["sent"] == timezone.localdate(dispatch.delivered_at))
        and (not filters.get("received") or receipt and filters["received"] == timezone.localdate(receipt.occurred_at))
    )


def report_rows(store, filters):
    today = timezone.localdate()
    view = filters.get("view") or "pending"
    rows, counts = [], defaultdict(set)
    balances = {}
    if view == "reserved":
        balances = {(stock.product_id, stock.warehouse_id): stock for stock in
                    with_stock_availability(StockByWarehouse.objects.filter(warehouse__store=store))}
    for document in report_documents(store, filters).iterator(chunk_size=150):
        summary = delivery_summary(document)
        payment = document_payment_summary(document)
        if filters.get("payment") and filters["payment"] != payment["status"]:
            continue
        if filters.get("dispatch") and filters["dispatch"] != summary["status"]:
            continue
        common = dict(document=document, payment=payment["status_label"], status=LABELS[summary["status"]])
        if summary["status"] == "REVIEW_REQUIRED" and view == "issues" and not any(
            filters.get(key) for key in ("product", "method", "carrier", "state", "expected", "sent", "received", "overdue")
        ):
            rows.append(dict(common, issue="Revisión histórica o de inventario"))
        for row in summary["rows"]:
            line = row["line"]
            product = filters.get("product", "").casefold()
            if product and product not in f"{line.product.sku} {line.product.name}".casefold():
                continue
            pending = row["pending"] > 0 and document.status in COLLECTIBLE_STATUSES
            if summary["status"] == "REVIEW_REQUIRED":
                continue
            due = document.expected_delivery_date
            late = pending and due and due < today
            if _match(filters, document.fulfillment_method, due, late):
                if pending:
                    counts["pending"].add(document.pk)
                if late:
                    counts["overdue"].add(document.pk)
                if view == "issues" and pending and document.delivery_mode == "DEFERRED" and row["uncovered_base"] > 0:
                    rows.append(dict(common, **row, due=due, method=document.get_fulfillment_method_display(),
                                     issue=f"Reserva insuficiente. Faltan {row['uncovered_base']:f} {line.product.unit.code}"))
                if (view == "pending" and pending) or (view == "reserved" and row["reserved_base"] > 0):
                    rows.append(dict(common, **row, due=due, late=late,
                                     method=document.get_fulfillment_method_display(),
                                     stock=balances.get((line.product_id, document.warehouse_id))))
            pos_returns = sum((item.quantity for item in line.pos_return_lines.all()
                               if item.pos_return.status == "COMPLETED"), Decimal(0))
            for item in line.delivery_lines.all():
                shipment = item.delivery
                state = shipment.tracking_state
                events = list(shipment.events.all())
                receipt = next((event for event in events if event.state == "DELIVERED"), None)
                open_shipment = state in ("IN_TRANSIT", "FAILED", "RETURN_PENDING")
                due = shipment.expected_receipt
                late = state in ("IN_TRANSIT", "FAILED") and due and due < today
                if not _match(filters, shipment.method, due, late, shipment, receipt):
                    continue
                unresolved = state == "RETURNED" and document.status in COLLECTIBLE_STATUSES
                if late:
                    counts["overdue"].add(shipment.pk)
                for key, match in (("transit", state == "IN_TRANSIT"), ("failed", state == "FAILED"),
                                   ("received", receipt), ("unresolved", unresolved)):
                    if match:
                        counts[key].add(shipment.pk)
                void_in_transit = document.status == "VOIDED" and state == "IN_TRANSIT"
                issue = void_in_transit or state in ("FAILED", "RETURN_PENDING", "RETURNED", "REVIEW_REQUIRED")
                if (view == "transit" and open_shipment) or (view == "received" and receipt) or (view == "issues" and issue):
                    rows.append(dict(common, line=line, shipment=shipment, receipt=receipt, due=due, late=late,
                                     method=shipment.get_method_display(), quantity=item.quantity,
                                     current=max(item.quantity - pos_returns, Decimal(0))
                                     if receipt and state != "RETURNED" else Decimal(0),
                                     issue="Anulada en tránsito" if void_in_transit else
                                     ("Por resolver" if unresolved else shipment.tracking_label),
                                     note=events[-1].reason if events else "Sin evidencia de recepción"))
    return rows, [(label, len(counts[key])) for key, label in INDICATORS.items()]


def report_table(view, rows):
    headers = ["Comprobante", "Cliente", "Emisión", "Almacén", "SKU", "Producto", "Unidad",
               "Pago", "Despacho", "Método", "Fecha prevista"]
    if view in ("pending", "reserved"):
        headers += ["Vendido", "Despachado", "Pendiente", "Reservado (base)", "Cancelado"]
        if view == "reserved":
            headers += ["Unidad base", "Físico", "Comprometido", "Disponible"]
    else:
        headers += ["Salida", "Fecha de salida", "Transportista", "Seguimiento", "Código externo",
                    "Recibido histórico" if view == "received" else "Despachado",
                    "Recepción", "Responsable", "En poder del cliente", "Observaciones"]
    yield headers
    for row in rows:
        doc, line = row["document"], row.get("line")
        values = [str(doc), doc.customer_legal_name, timezone.localdate(doc.issue_date),
                  doc.warehouse.name if doc.warehouse_id else "", line.product.sku if line else "",
                  line.product.name if line else "", line.unit_code if line else "", row["payment"],
                  row["status"], row.get("method", ""), row.get("due")]
        if view in ("pending", "reserved"):
            values.extend(row[key] for key in ("sold", "delivered", "pending", "reserved_base", "cancelled"))
            if view == "reserved":
                stock = row["stock"]
                values += [line.product.unit.code, stock.quantity if stock else None,
                           stock.committed if stock else None, stock.available if stock else None]
        elif row.get("shipment"):
            delivery, receipt = row["shipment"], row["receipt"]
            values += [delivery.movement.operation_code, timezone.localtime(delivery.delivered_at).replace(tzinfo=None),
                       delivery.carrier, row["issue"], delivery.tracking_code, row["quantity"],
                       timezone.localtime(receipt.occurred_at).replace(tzinfo=None) if receipt else None,
                       str((receipt.actor if receipt else delivery.created_by) or ""), row["current"], row["note"]]
        else:
            values += [""] * 9 + [row["issue"]]
        yield values


def export_report(headers, rows):
    book = Workbook(write_only=True)
    sheet = book.create_sheet("Entregas")
    sheet.append(headers)
    for row in rows:
        cells = []
        for value in row:
            cell = WriteOnlyCell(sheet, value=value)
            if isinstance(value, str):
                cell.data_type = "s"
            cells.append(cell)
        sheet.append(cells)
    output = BytesIO()
    book.save(output)
    output.seek(0)
    return FileResponse(output, as_attachment=True, filename="control-entregas.xlsx")
