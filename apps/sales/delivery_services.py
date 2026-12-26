"""Physical fulfillment of immediate and deferred sales."""
from decimal import Decimal, InvalidOperation
from uuid import UUID, uuid5

from django.core.exceptions import ValidationError
from django.core.validators import DecimalValidator
from django.db import transaction
from django.utils import timezone

from apps.companies.models import Store
from apps.core.models import AuditLog
from apps.inventory.models import MovementOrigin, StockByWarehouse
from apps.inventory.services import register_exit, confirm_movement, warehouse_allows_negative_stock
from .models import SalesDocument, SalesDelivery, SalesDeliveryLine
from .tracking_services import Transport, record_dispatch, require_shipping
from .tracking_access import writing_tracking


def require_immediate_mode(mode):
    if mode != "IMMEDIATE":
        raise ValueError("Este servicio solo admite entrega inmediata.")


def inventory_lines_for_document(document, amounts=None):
    grouped = {}
    for line in document.lines.select_related("product").order_by("product_id", "pk"):
        eligible = line.requires_delivery if document.logistics_managed else line.product.tracks_inventory
        if not eligible:
            continue
        if line.product.company_id != document.store.company_id:
            raise ValueError("El producto no pertenece a la empresa del comprobante.")
        if line.quantity <= 0 or line.stock_quantity <= 0 or line.conversion_factor <= 0:
            raise ValueError("Las cantidades físicas y el factor deben ser positivos.")
        expected = (line.quantity * line.conversion_factor).quantize(Decimal("0.000001"))
        if expected != line.stock_quantity:
            raise ValueError("La cantidad base no coincide con la conversión congelada.")
        row = grouped.setdefault(line.product_id, {
            "product_id": line.product_id, "quantity": Decimal("0"),
            "unit_price": line.product.inventory_unit_cost, "cost_source": "AVERAGE",
        })
        row["quantity"] += line.stock_quantity if amounts is None else amounts.get(line.pk, Decimal("0"))
    for row in grouped.values():
        if row["quantity"] != row["quantity"].quantize(Decimal("0.001")):
            raise ValueError("La salida física acumulada por producto debe admitir tres decimales; no se redondea silenciosamente.")
    return [row for row in grouped.values() if row["quantity"]]


def validate_stock_for_sale(document, lines):
    if not document.warehouse_id:
        raise ValueError("Debe seleccionar un almacén antes de emitir el documento.")
    if document.warehouse.store_id != document.store_id:
        raise ValueError("El almacén no pertenece a la sucursal del documento.")
    # Movement.save already locks Store to allocate its operation number. Take
    # that existing anchor BEFORE balances, including when a balance is absent.
    Store.objects.select_for_update().get(pk=document.store_id)
    if warehouse_allows_negative_stock(document.warehouse):
        return
    for line in lines:
        stock, _ = StockByWarehouse.objects.select_for_update().get_or_create(
            product_id=line["product_id"], warehouse_id=document.warehouse_id,
            defaults={"quantity": Decimal("0")},
        )
        if stock.quantity < line["quantity"]:
            raise ValueError(f"Stock insuficiente para {stock.product}. Disponible: {stock.quantity}; requerido: {line['quantity']}.")


@transaction.atomic
def deliver_immediate_sale(document_id, delivered_by=None, *, company_id=None, store_id=None, transport=None):
    """Fulfill an issued M1 sale, within the issuer's enclosing transaction.

    Authorization remains at the existing Sales/POS entry points; their roles
    differ. Explicit context parameters let trusted callers enforce their scope.
    """
    queryset = SalesDocument.objects.select_for_update(of=("self",)).filter(pk=document_id)
    if company_id is not None:
        queryset = queryset.filter(store__company_id=company_id)
    if store_id is not None:
        queryset = queryset.filter(store_id=store_id)
    document = queryset.get()
    require_immediate_mode(document.delivery_mode)
    if not document.logistics_managed:
        raise ValueError("El documento histórico requiere conciliación; no se generan nuevas salidas.")
    existing = document.deliveries.filter(idempotency_key=uuid5(document.pk, "immediate-delivery")).first()
    if existing:
        return existing
    if document.status != "ISSUED":
        raise ValueError("La entrega inmediata requiere la emisión del comprobante.")
    if not document.register_inventory_movement:
        return None
    lines = inventory_lines_for_document(document)
    if not lines:
        return None
    if document.inventory_movements.filter(origin=MovementOrigin.SALE, reversal_of__isnull=True).exists():
        raise ValueError("Existe una salida sin entrega conciliada; se requiere revisión.")
    validate_stock_for_sale(document, lines)
    actor = delivered_by or document.created_by
    transport = transport or Transport(method=document.fulfillment_method, destination=document.delivery_address)
    if transport.method != document.fulfillment_method:
        raise ValueError("El método del despacho inmediato debe coincidir con la venta.")
    require_shipping(document.store.company_id, transport.method)
    snapshot = transport.snapshot(dispatch_date=timezone.localdate())
    movement = register_exit(
        store_id=str(document.store_id), warehouse_id=str(document.warehouse_id),
        date=document.issue_date if transport.method == "PICKUP" else timezone.now(),
        lines=lines, created_by=actor,
        origin=MovementOrigin.SALE, sales_document=document, customer=document.customer,
        document_type=document.document_type, series=document.series_code, number=document.number,
        reference_doc=str(document.pk), reason="Venta",
        description=f"Salida por documento {document.series_code}-{document.number}",
    )
    # Existing normalizers receive base-unit quantities. Never accept a changed
    # base-unit configuration that would reinterpret the frozen sale quantity.
    expected = {row["product_id"]: row["quantity"] for row in lines}
    details = {detail.product_id: detail for detail in movement.details.all()}
    if any(detail.stock_quantity != expected[product_id] for product_id, detail in details.items()):
        raise ValueError("El normalizador alteró la cantidad base congelada.")
    movement = confirm_movement(movement, confirmed_by=actor)
    delivery = SalesDelivery.objects.create(
        sales_document=document, warehouse=document.warehouse, movement=movement,
        delivered_at=movement.date, created_by=actor,
        idempotency_key=uuid5(document.pk, "immediate-delivery"),
        **snapshot,
    )
    record_dispatch(delivery, actor)
    for line in document.lines.filter(requires_delivery=True).order_by("pk"):
        SalesDeliveryLine.objects.create(delivery=delivery, sales_document_line=line,
            movement_detail=details[line.product_id], quantity=line.quantity, stock_quantity=line.stock_quantity)
    AuditLog.objects.create(user=actor, entity="SalesDelivery", entity_id=str(delivery.pk), action="CONFIRM",
        meta_data={"sales_document_id": str(document.pk), "movement_id": str(movement.pk),
                   "warehouse_id": str(document.warehouse_id), "mode": "IMMEDIATE"})
    return delivery


def _requested_quantities(quantities):
    requested = {}
    if quantities is not None:
        if not quantities:
            raise ValueError("Seleccione líneas para entregar.")
        for raw_id, value in quantities.items():
            try:
                line_id = UUID(str(raw_id))
                amount = Decimal(str(value))
                DecimalValidator(18, 6)(amount)
            except (InvalidOperation, ValidationError, ValueError) as exc:
                raise ValueError("Línea o cantidad inválida.") from exc
            if amount <= 0 or line_id in requested:
                raise ValueError("Indique una cantidad positiva por línea, sin duplicados.")
            requested[line_id] = amount
    return requested


@transaction.atomic
def deliver_deferred_sale(*, document_id, company_id, store_id, delivered_by, idempotency_key,
                          quantities=None, transport=None):
    """Quantities use sales units. Omitting them dispatches the entire remainder."""
    from .delivery_selectors import delivery_summary
    from .payment_services import COLLECTIBLE_STATUSES
    from apps.inventory.reservation_services import _document, active_reservations, confirm_reserved_exit, quantity
    try:
        key = UUID(str(idempotency_key))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("La entrega requiere una clave UUID.") from exc
    document = _document(document_id, company_id, store_id, delivered_by)
    requested = _requested_quantities(quantities)
    transport = transport or Transport(method=document.fulfillment_method, destination=document.delivery_address)
    existing = document.deliveries.filter(idempotency_key=key).first()
    if existing:
        if any(getattr(existing, name) != value for name, value in transport.snapshot().items()):
            raise ValueError("La clave ya corresponde a otro envío.")
        if requested and requested != dict(existing.lines.values_list("sales_document_line_id", "quantity")):
            raise ValueError("La clave ya corresponde a otras cantidades.")
        return existing
    require_shipping(company_id, transport.method)
    if (
        document.delivery_mode != "DEFERRED"
        or document.status not in COLLECTIBLE_STATUSES
        or not document.logistics_managed
    ):
        raise ValueError("La entrega requiere una venta pendiente emitida.")
    if not document.warehouse.active or not document.register_inventory_movement:
        raise ValueError("La entrega requiere un almacén activo y control de inventario.")
    if document.inventory_movements.filter(sales_delivery__isnull=True, reversal_of__isnull=True).exists():
        raise ValueError("Existen movimientos sin entrega conciliada.")
    rows = delivery_summary(document)["rows"]
    pending = {row["line"].pk: row for row in rows if row["pending"] > 0}
    if quantities is None:
        requested = {pk: row["pending"] for pk, row in pending.items()}
    if not requested or not requested.keys() <= pending.keys():
        raise ValueError("Seleccione líneas pendientes de esta venta.")
    reservations = active_reservations().filter(sales_document_line__sales_document=document)
    by_line = {row.sales_document_line_id: row for row in reservations}
    if by_line.keys() != pending.keys():
        raise ValueError("Las reservas no coinciden con las líneas pendientes.")
    amounts = {}
    for pk, amount in requested.items():
        row = pending[pk]
        if amount > row["pending"]:
            raise ValueError("La cantidad excede el saldo pendiente.")
        if pk not in by_line or by_line[pk].balance != row["pending_base"]:
            raise ValueError("La reserva no cubre el saldo pendiente.")
        base = row["pending_base"] if amount == row["pending"] else amount * row["line"].conversion_factor
        amounts[pk] = quantity(base)
        if amount < row["pending"] and base >= row["pending_base"]:
            raise ValueError("La entrega parcial debe dejar saldo físico.")
    movement_lines = inventory_lines_for_document(document, amounts)
    movement = register_exit(store_id=str(document.store_id), warehouse_id=str(document.warehouse_id),
        date=timezone.now(), lines=movement_lines, created_by=delivered_by,
        origin=MovementOrigin.SALE, sales_document=document, customer=document.customer,
        document_type=document.document_type, series=document.series_code, number=document.number,
        reference_doc=str(document.pk), reason="Entrega de venta pendiente",
        description=f"Entrega de {document.series_code}-{document.number}")
    details = {row.product_id: row for row in movement.details.all()}
    expected = {row["product_id"]: row["quantity"] for row in movement_lines}
    if set(details) != set(expected) or any(details[pk].stock_quantity != amount for pk, amount in expected.items()):
        raise ValueError("El normalizador alteró la cantidad base congelada.")
    with writing_tracking():
        movement = confirm_reserved_exit(
            document_id=document.pk, company_id=company_id, store_id=store_id,
            user=delivered_by, idempotency_key=uuid5(key, "consume"), reason="Entrega de venta pendiente",
            movement_id=movement.pk, quantities={str(by_line[pk].pk): amount for pk, amount in amounts.items()},
        )
    delivery = SalesDelivery.objects.create(sales_document=document, warehouse=document.warehouse,
        movement=movement, delivered_at=movement.date, created_by=delivered_by,
        idempotency_key=key, **transport.snapshot(dispatch_date=timezone.localdate()))
    record_dispatch(delivery, delivered_by)
    for pk, amount in requested.items():
        line = pending[pk]["line"]
        SalesDeliveryLine.objects.create(delivery=delivery, sales_document_line=line,
            movement_detail=details[line.product_id], quantity=amount, stock_quantity=amounts[pk])
    AuditLog.objects.create(user=delivered_by, entity="SalesDelivery", entity_id=str(delivery.pk), action="CONFIRM",
        meta_data={"sales_document_id": str(document.pk), "movement_id": str(movement.pk),
                   "warehouse_id": str(document.warehouse_id), "mode": "DEFERRED"})
    return delivery
