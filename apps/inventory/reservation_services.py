"""Reservas firmes y conciliación autorizada de saldos liberados."""
from decimal import Decimal, InvalidOperation
from uuid import UUID, uuid5

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F, Sum

from apps.companies.models import Store
from apps.core.models import AuditLog
from apps.sales.models import SalesDocument
from apps.users.permissions import user_can_access_context, user_has_company_permission
from .models import StockReservation, StockByWarehouse, Warehouse, Movement
from .reservation_access import _writing_reservations


def active_reservations():
    return StockReservation.objects.annotate(balance=F("allocated_quantity") - F("consumed_quantity") - F("released_quantity")).filter(balance__gt=0)


def reserved_quantity(product_id, warehouse_id):
    return active_reservations().filter(warehouse_id=warehouse_id, sales_document_line__product_id=product_id).aggregate(total=Sum("balance"))["total"] or Decimal("0")


def stock_availability(product_id, warehouse_id):
    row = with_stock_availability(StockByWarehouse.objects.filter(product_id=product_id, warehouse_id=warehouse_id)).first()
    return {"physical": row.quantity, "committed": row.committed, "available": row.available} if row else {
        "physical": Decimal("0"), "committed": Decimal("0"), "available": Decimal("0")}


def with_stock_availability(queryset):
    from django.db.models import OuterRef, Subquery, DecimalField, Value
    from django.db.models.functions import Coalesce
    committed = active_reservations().filter(warehouse_id=OuterRef("warehouse_id"),
        sales_document_line__product_id=OuterRef("product_id")).order_by().values("warehouse_id").annotate(total=Sum("balance")).values("total")
    return queryset.annotate(committed=Coalesce(Subquery(committed), Value(Decimal("0")),
        output_field=DecimalField(max_digits=24, decimal_places=6))).annotate(available=F("quantity") - F("committed"))


def lock_stores(store_ids):
    list(Store.objects.select_for_update().filter(pk__in=set(store_ids)).order_by("pk"))


def quantity(value):
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result <= 0 or result != result.quantize(Decimal("0.001")):
            raise ValueError("La cantidad debe ser positiva y representable con tres decimales físicos.")
        return result
    except InvalidOperation as exc:
        raise ValueError("Cantidad inválida.") from exc


class ReservationConflict(ValueError):
    def __init__(self, product_id, warehouse_id, physical):
        self.reservations = list(active_reservations().filter(warehouse_id=warehouse_id,
            sales_document_line__product_id=product_id).values_list("pk", flat=True))
        super().__init__(f"Incidencia de inventario: saldo físico proyectado {physical} no cubre las reservas activas: {', '.join(map(str, self.reservations))}. Requiere conciliación autorizada; no se liberaron reservas.")


def validate_stock_projection(stock, projected, warehouse):
    from .services import warehouse_allows_negative_stock, _display_quantity
    if not projected.is_finite() or projected != projected.quantize(Decimal("0.001")):
        raise ValueError("El saldo físico acumulado no admite tres decimales exactos.")
    committed = reserved_quantity(stock.product_id, warehouse.pk)
    if committed and projected < committed and projected < stock.quantity:
        raise ReservationConflict(stock.product_id, warehouse.pk, projected)
    if projected < 0 and projected < stock.quantity and not warehouse_allows_negative_stock(warehouse):
        raise ValueError(f"Stock insuficiente para {stock.product}. Disponible: {_display_quantity(stock.quantity)}; requerido: {_display_quantity(stock.quantity - projected)}.")


def _document(document_id, company_id, store_id, user):
    document = SalesDocument.objects.select_for_update(of=("self",)).get(pk=document_id,
        store_id=store_id, store__company_id=company_id)
    if not (user_can_access_context(user, company_id, store_id) and
            user_has_company_permission(user, company_id, "authorize.sales.documents", store_id)):
        raise PermissionDenied("No tiene autorización para modificar reservas en este contexto.")
    if not document.warehouse_id or document.warehouse.store_id != document.store_id:
        raise ValueError("El almacén no pertenece al contexto activo.")
    lock_stores([store_id])
    return document


def _request(document, key, action, reason, data):
    if not reason.strip():
        raise ValueError("Debe indicar un motivo.")
    try:
        operation_id = uuid5(document.pk, str(UUID(str(key))))
    except (TypeError, ValueError) as exc:
        raise ValueError("La operación requiere una clave UUID.") from exc
    payload = {"action": action, "reason": reason, "data": data}
    existing = AuditLog.objects.filter(pk=operation_id).first()
    if existing and existing.meta_data["request"] != payload:
        raise ValueError("Clave de idempotencia utilizada por otra operación.")
    return operation_id, payload, existing


def _audit(document, operation_id, payload, user, changes, movement=None):
    AuditLog.objects.create(id=operation_id, user=user, entity="StockReservationOperation",
        entity_id=str(document.pk), action=payload["action"], meta_data={"request": payload,
        "document_id": str(document.pk), "actor_id": str(user.pk), "movement_id": str(movement.pk) if movement else None, "changes": changes})


def _snapshot(reservation):
    return {"allocated": str(reservation.allocated_quantity), "consumed": str(reservation.consumed_quantity),
            "released": str(reservation.released_quantity), "active": str(reservation.active_quantity)}


@transaction.atomic
def allocate_document(*, document_id, company_id, store_id, user, idempotency_key, reason):
    document = _document(document_id, company_id, store_id, user)
    op, payload, replay = _request(document, idempotency_key, "ALLOCATE", reason, {})
    if replay:
        return list(StockReservation.objects.filter(sales_document_line__sales_document=document))
    if not document.logistics_managed or document.status != "DRAFT" or not document.register_inventory_movement or not document.warehouse.active or document.deliveries.exists() or document.document_type.code not in ("NV", "01", "03"):
        raise ValueError("Solo se admiten reservas para nuevas ventas con inventario sin entregar.")
    lines = list(document.lines.select_for_update(of=("self",)).select_related("product").order_by("product_id", "pk"))
    if document.delivery_mode == "DEFERRED":
        eligible = [line for line in lines if line.requires_delivery]
    else:
        eligible = [line for line in lines if line.product.tracks_inventory]
    if not eligible:
        raise ValueError("No hay líneas inventariables para reservar.")
    if StockReservation.objects.filter(sales_document_line__sales_document=document).exists():
        raise ValueError("El documento ya tiene una asignación; no se duplican reservas.")
    result, changes = [], []
    with _writing_reservations():
        for line in eligible:
            amount = quantity(line.stock_quantity)
            if str(line.product.company_id) != str(company_id) or amount != (line.quantity * line.conversion_factor).quantize(Decimal("0.000001")):
                raise ValueError("Contexto o conversión congelada incompatible.")
            stock, _ = StockByWarehouse.objects.select_for_update().get_or_create(product=line.product, warehouse=document.warehouse)
            if stock.quantity - reserved_quantity(line.product_id, document.warehouse_id) < amount:
                raise ValueError("Stock disponible insuficiente para una reserva completa.")
            reservation = StockReservation.objects.create(sales_document_line=line, warehouse=document.warehouse,
                allocated_quantity=amount, created_by=user)
            result.append(reservation)
            changes.append({"reservation": str(reservation.pk), "before": None, "after": _snapshot(reservation), "quantity": str(amount)})
    _audit(document, op, payload, user, changes)
    return result


@transaction.atomic
def release_reservations(*, document_id, company_id, store_id, user, idempotency_key, reason, quantities):
    document = _document(document_id, company_id, store_id, user)
    amounts = {str(UUID(str(pk))): quantity(value) for pk, value in quantities.items()}
    op, payload, replay = _request(document, idempotency_key, "RELEASE", reason, {pk: str(value.normalize()) for pk, value in sorted(amounts.items())})
    if replay:
        return
    if not amounts:
        raise ValueError("Seleccione reservas.")
    changes = []
    with _writing_reservations():
        for pk, amount in sorted(amounts.items()):
            reservation = StockReservation.objects.select_for_update().get(pk=pk, sales_document_line__sales_document=document, warehouse=document.warehouse)
            if amount > reservation.active_quantity:
                raise ValueError("La liberación excede la reserva activa.")
            before = _snapshot(reservation)
            reservation.released_quantity += amount
            reservation.save(update_fields=["released_quantity", "updated_at"])
            changes.append({"reservation": pk, "before": before, "after": _snapshot(reservation), "quantity": str(amount)})
    _audit(document, op, payload, user, changes)


@transaction.atomic
def restore_released_reservations(*, document_id, company_id, store_id, user, idempotency_key, reason):
    """Restore only the outstanding balance of the original allocation."""
    from apps.sales.delivery_selectors import can_restore_reservations, delivery_summary

    document = _document(document_id, company_id, store_id, user)
    op, payload, replay = _request(document, idempotency_key, "RESTORE", reason, {})
    if replay:
        return
    summary = delivery_summary(document)
    if not document.register_inventory_movement or not can_restore_reservations(document, summary):
        raise ValueError("La venta requiere revisión. No hay un saldo liberado que se pueda recuperar.")
    rows = sorted(summary["rows"], key=lambda row: (row["line"].product_id, row["line"].pk))
    changes = []
    with _writing_reservations():
        for row in rows:
            line = row["line"]
            amount = row["uncovered_base"]
            if not amount:
                continue
            reservation = StockReservation.objects.select_for_update().get(
                sales_document_line=line, warehouse=document.warehouse,
            )
            if (line.product.company_id != document.store.company_id or not line.product.tracks_inventory
                    or reservation.allocated_quantity != line.stock_quantity
                    or reservation.released_quantity != amount or reservation.active_quantity != row["reserved_base"]):
                raise ValueError("La reserva original requiere conciliación manual.")
            stock = StockByWarehouse.objects.select_for_update().filter(
                product_id=line.product_id, warehouse=document.warehouse,
            ).first()
            if not stock or stock.quantity - reserved_quantity(line.product_id, document.warehouse_id) < amount:
                raise ValueError("Stock disponible insuficiente para recuperar la reserva.")
            before = _snapshot(reservation)
            reservation.released_quantity -= quantity(amount)
            reservation.save(update_fields=["released_quantity", "updated_at"])
            changes.append({"reservation": str(reservation.pk), "before": before,
                            "after": _snapshot(reservation), "quantity": str(amount)})
    _audit(document, op, payload, user, changes)


@transaction.atomic
def confirm_reserved_exit(*, document_id, company_id, store_id, user, idempotency_key, reason, movement_id, quantities):
    document = _document(document_id, company_id, store_id, user)
    if document.delivery_mode == "DEFERRED":
        from apps.sales.tracking_access import require_tracking_write
        require_tracking_write()
    amounts = {str(UUID(str(pk))): quantity(value) for pk, value in quantities.items()}
    op, payload, replay = _request(document, idempotency_key, "CONSUME", reason,
        {"movement": str(movement_id), "quantities": {pk: str(value.normalize()) for pk, value in sorted(amounts.items())}})
    movement = Movement.objects.select_for_update().get(pk=movement_id, store_id=store_id, sales_document=document,
        warehouse=document.warehouse, type="EXIT", origin="SALE", reversal_of__isnull=True)
    if replay:
        return movement
    if movement.status != "DRAFT" or not amounts or not document.logistics_managed or document.status in ("CANCELLED", "VOIDED", "SUNAT_REJECTED"):
        raise ValueError("El consumo requiere una salida nueva y explícita.")
    expected = {}
    for detail in movement.details.all():
        expected[detail.product_id] = expected.get(detail.product_id, Decimal("0")) + detail.stock_quantity
    for product_id in sorted(expected, key=str):
        StockByWarehouse.objects.select_for_update().get_or_create(product_id=product_id, warehouse=document.warehouse)
    consumed, changes = {}, []
    with _writing_reservations():
        for pk, amount in sorted(amounts.items()):
            reservation = StockReservation.objects.select_for_update().select_related("sales_document_line").get(
                pk=pk, sales_document_line__sales_document=document, warehouse=document.warehouse)
            if amount > reservation.active_quantity:
                raise ValueError("El consumo excede la reserva propia.")
            product_id = reservation.sales_document_line.product_id
            consumed[product_id] = consumed.get(product_id, Decimal("0")) + amount
            before = _snapshot(reservation)
            reservation.consumed_quantity += amount
            reservation.save(update_fields=["consumed_quantity", "updated_at"])
            changes.append({"reservation": pk, "before": before, "after": _snapshot(reservation), "quantity": str(amount)})
        if consumed != expected:
            raise ValueError("La salida debe corresponder exactamente al consumo autorizado por producto.")
        from .services import confirm_movement
        movement = confirm_movement(movement, confirmed_by=user)
    _audit(document, op, payload, user, changes, movement)
    return movement
