"""Shared rows for the sales register and its Excel download."""
from decimal import Decimal
from io import BytesIO

from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from apps.partners.models import Customer
from .payment_services import document_payment_summary


HEADERS = [
    "FECHA EMISIÓN", "HORA EMISIÓN", "FECHA VENCIMIENTO", "TIPO", "USUARIO",
    "SERIE", "NUMERO", "DOC ENTIDAD", "NRO. DOCUMENTO", "DENOMINACIÓN", "DIRECCIÓN",
    "UBIGEO", "MONEDA ORIGINAL", "T/C", "TIENDA", "ALMACÉN", "VENDEDOR", "CANAL",
    "COD PRODUCTO", "NOMB PRODUCTO", "CATEGORÍA", "UNIDAD MEDIDA", "CANTIDAD", "MEMO",
    "VALOR UNIT", "PRECIO UNIT", "TOTAL GRAVADA", "TOTAL EXONERADA", "TOTAL INAFECTA",
    "TOTAL EXPORTACIÓN", "TOTAL GRATUITA", "IGV", "OTROS CARGOS", "DESCUENTO GLOBAL",
    "TOTAL", "ESTADO DE PAGO", "ESTADO", "OBSERVACIONES", "CONDICIÓN DE PAGO",
    "NÚMERO DE OPERACIÓN", "FECHA EMISIÓN MODIFICADO", "TIPO DOC MODIFICADO",
    "SERIE DOC MODIFICADO", "NUMERO DOC MODIFICADO", "TPV Número", "TPV Sesión", "TPV Responsable",
]
MONEY_FIELDS = {"10": "taxable_amount", "20": "exempt_amount", "30": "unaffected_amount",
                "40": "export_amount", "11": "free_amount"}
ZERO = Decimal("0.00")


def report_columns(include_lines):
    return list(range(len(HEADERS))) if include_lines else [i for i in range(len(HEADERS)) if not 18 <= i <= 25]


def sales_report_rows(documents, include_lines=False):
    for doc in documents:
        pos = getattr(doc, "pos_transaction", None)
        reference = doc.reference_document
        if pos is None and reference:
            pos = getattr(reference, "pos_transaction", None)
        paid = document_payment_summary(doc)
        sign = Decimal(-1 if doc.document_type.code == "07" else 1)
        issued = timezone.localtime(doc.issue_date)
        lines = list(doc.lines.all()) if include_lines else []
        # A document without lines remains visible in both report modes.
        entries = lines or [None]
        adjustment = doc.total - sum((item.total for item in lines), ZERO)
        for index, line in enumerate(entries):
            amounts = {field: ZERO for field in MONEY_FIELDS.values()}
            if line:
                field = MONEY_FIELDS.get(line.tax_type)
                if field:
                    amounts[field] = line.subtotal
                total, igv = line.total, line.igv_amount
                discount = line.global_discount_amount
                charges = doc.other_charges if index == len(entries) - 1 else ZERO
                # Preserve any document-level adjustment without repeating totals.
                if index == len(entries) - 1:
                    total += adjustment
            else:
                amounts = {field: getattr(doc, field) for field in MONEY_FIELDS.values()}
                total, igv, discount, charges = doc.total, doc.igv_total, doc.global_discount_amount, doc.other_charges
            signed = lambda value: value * sign
            yield [
                issued.date(), issued.strftime("%H:%M:%S"), doc.due_date,
                doc.document_type.name, doc.created_by.display_name if doc.created_by else "", doc.series_code, doc.number,
                dict(Customer.IdentityDocumentType.choices).get(doc.customer_document_type, doc.customer_document_type),
                doc.customer_document_number, doc.customer_legal_name, doc.customer_address, doc.customer_ubigeo,
                doc.currency, doc.exchange_rate, doc.store.name, doc.warehouse.name if doc.warehouse else "",
                str(doc.seller or ""), "POS" if pos else "Otras ventas",
                line.printable_code if line else "", line.printable_description if line else "",
                line.product.category.name if line and line.product.category else "",
                str(line.unit) if line else "", signed(line.quantity) if line else ZERO,
                line.memo if line else "", line.unit_price if line else ZERO, line.price_unit if line else ZERO,
                *[signed(amounts[field]) for field in MONEY_FIELDS.values()], signed(igv), signed(charges),
                signed(discount), signed(total), paid["status_label"], doc.get_status_display(), doc.notes,
                doc.payment_method.name if doc.payment_method else (pos.get_payment_condition_display() if pos else ""),
                ", ".join(p.operation_reference for p in paid["payments"] if p.status == "REGISTERED" and p.operation_reference),
                timezone.localtime(reference.issue_date).date() if reference else None,
                reference.document_type.name if reference else "",
                doc.reference_series or (reference.series_code if reference else ""),
                doc.reference_number or (reference.number if reference else ""),
                pos.ticket_code if pos else "", pos.cash_session.session_number if pos else "",
                pos.cashier.display_name if pos and pos.cashier else "",
            ]


def sales_report_xlsx(documents, totals, filters):
    columns = report_columns(filters.get("include_lines"))
    headers = [HEADERS[i] for i in columns]
    workbook = Workbook(write_only=True)
    summary = workbook.create_sheet("Resumen")
    summary.freeze_panes = "B5"
    summary.column_dimensions["A"].width = 25
    for column in range(2, 11):
        summary.column_dimensions[get_column_letter(column)].width = 21

    def summary_row(values, *, heading=False, numeric=False):
        cells = []
        for value in values:
            cell = WriteOnlyCell(summary, value=value)
            if isinstance(value, str):
                cell.data_type = "s"
            if heading:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="206B7A")
            if numeric and isinstance(value, Decimal):
                cell.number_format = '#,##0.00;[Red]-#,##0.00'
            if hasattr(value, "year"):
                cell.number_format = "DD/MM/YYYY"
            cells.append(cell)
        summary.append(cells)

    summary_row(["REPORTE DE VENTAS"], heading=True)
    summary_row(["Periodo", filters["date_from"], "Hasta", filters["date_to"]])
    summary_row(["Importes en moneda original. Las notas de crédito restan."])
    summary_row(["FILTROS APLICADOS"], heading=True)
    summary.append(["Modo", "Con líneas" if filters.get("include_lines") else "Sin líneas"])
    labels = {"store": "Tienda", "customer": "Cliente", "warehouse": "Almacén",
              "payment_method": "Condición de pago", "seller": "Vendedor",
              "document_type": "Tipo de documento", "channel": "Canal"}
    for key, label in labels.items():
        summary_row([label, str(filters.get(key) or "Todos")])
    summary_row([])
    summary_row(["VENTAS POR CANAL"], heading=True)
    summary_row(["Moneda", "Comprobantes", "Total neto", "POS", "Otras ventas"], heading=True)
    for item in totals:
        summary_row([item["currency"], item["count"], item["total"], item["pos_total"], item["other_total"]], numeric=True)
    summary_row([])
    summary_row(["DETALLE DE IMPORTES"], heading=True)
    summary_row(["Moneda", "Gravada", "Exonerada", "Inafecta", "Exportación", "Gratuita", "IGV", "Otros cargos", "Descuento global", "Total"], heading=True)
    for item in totals:
        summary_row([item["currency"], item["sum_taxable_amount"], item["sum_exempt_amount"],
                        item["sum_unaffected_amount"], item["sum_export_amount"], item["sum_free_amount"],
                        item["sum_igv_total"], item["sum_other_charges"], item["sum_global_discount_amount"], item["total"]], numeric=True)
    summary_row([])
    summary_row(["Se excluyen borradores, anulados, cancelados y rechazados."])
    summary_row(["Los tickets POS consolidados se cuentan una vez. No se convierten monedas."])
    sheet = workbook.create_sheet("Registro de ventas")
    sheet.freeze_panes = "A2"
    sheet.row_dimensions[1].height = 36
    for column in range(1, len(headers) + 1):
        sheet.column_dimensions[get_column_letter(column)].width = 22
    cells = []
    for title in headers:
        cell = WriteOnlyCell(sheet, value=title)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="206B7A")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        cells.append(cell)
    sheet.append(cells)
    count = 1
    total_headers = ("TOTAL GRAVADA", "TOTAL EXONERADA", "TOTAL INAFECTA", "TOTAL EXPORTACIÓN",
                     "TOTAL GRATUITA", "IGV", "OTROS CARGOS", "DESCUENTO GLOBAL", "TOTAL")
    amounts_by_currency = {}
    for row in sales_report_rows(documents.iterator(chunk_size=500), filters.get("include_lines")):
        currency = row[HEADERS.index("MONEDA ORIGINAL")]
        amounts = amounts_by_currency.setdefault(currency, {name: ZERO for name in total_headers})
        for name in total_headers:
            amounts[name] += row[HEADERS.index(name)]
        cells = []
        for value in (row[i] for i in columns):
            cell = WriteOnlyCell(sheet, value=value)
            if isinstance(value, str):
                cell.data_type = "s"  # Customer-controlled text must never become an Excel formula.
            elif isinstance(value, Decimal):
                cell.number_format = "#,##0.00####"
            elif hasattr(value, "year"):
                cell.number_format = "DD/MM/YYYY"
            cells.append(cell)
        sheet.append(cells)
        count += 1
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{count}"
    label_index = headers.index("TOTAL GRAVADA") - 1
    for currency, amounts in sorted(amounts_by_currency.items()):
        cells = []
        for index, header in enumerate(headers):
            value = f"TOTAL {currency}" if index == label_index else amounts.get(header)
            cell = WriteOnlyCell(sheet, value=value)
            cell.font = Font(bold=True, color="143C4A")
            cell.fill = PatternFill("solid", fgColor="DCEFF2")
            if isinstance(value, Decimal):
                cell.number_format = '#,##0.00;[Red]-#,##0.00'
            cells.append(cell)
        sheet.append(cells)
    output = BytesIO()
    workbook.save(output)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="registro_ventas_{filters["date_from"]}_{filters["date_to"]}.xlsx"'
    return response
