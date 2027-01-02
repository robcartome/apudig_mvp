"""
inventory/services.py — Lógica transaccional de stock y movimientos.

CRÍTICO: Toda operación que modifique stock DEBE usar transaction.atomic()
para garantizar consistencia entre Movement, MovementDetail y StockByWarehouse.
"""
from decimal import Decimal

from apps.partners.document_policy import require_enabled_document_type
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.companies.models import Company, CompanyOperationalSettings, Store

from .models import (
    ManualMovementSubmission,
    Movement,
    MovementAuditLog,
    MovementDetail,
    MovementStatus,
    MovementType,
    PriceList,
    Product,
    ProductUnit,
    ProductPrice,
    StockByWarehouse,
    Warehouse,
    WarehouseLocation,
)


def set_product_active(product: Product, *, active: bool) -> Product:
    """Set an explicit state so retried requests cannot toggle it twice."""
    if product.active != active:
        product.active = active
        product.save(update_fields=["active", "updated_at"])
    return product


@transaction.atomic
def register_manual_movement(submission_id, register, *, store_id, created_by, **kwargs):
    if submission_id is None:
        return register(store_id=store_id, created_by=created_by, **kwargs)

    # The movement sequence already uses this store lock. Serialize replays in the same order.
    Store.objects.select_for_update().get(pk=store_id)
    submission = ManualMovementSubmission.objects.select_related("movement").filter(pk=submission_id).first()
    if submission is not None:
        movement = submission.movement
        if movement is None:
            raise ValueError("Este formulario ya se usó y el borrador fue eliminado. Abre un formulario nuevo.")
        if str(movement.store_id) != str(store_id) or movement.created_by_id != created_by.pk:
            raise ValueError("La solicitud no corresponde a esta sucursal o usuario.")
        return movement

    movement = register(store_id=store_id, created_by=created_by, **kwargs)
    ManualMovementSubmission.objects.create(pk=submission_id, movement=movement)
    return movement


def _validate_movement_scope(movement, lines):
    store = movement.store
    if store is None:
        raise ValueError("El movimiento requiere una sucursal.")

    if movement.type == MovementType.TRANSFER:
        warehouses = (movement.warehouse_origin, movement.warehouse_dest)
        if movement.warehouse_origin_id == movement.warehouse_dest_id:
            raise ValueError("Los almacenes de una transferencia deben ser distintos.")
    else:
        warehouses = (movement.warehouse,)
    if any(warehouse is None or str(warehouse.store_id) != str(store.pk) for warehouse in warehouses):
        raise ValueError("Los almacenes deben pertenecer a la sucursal del movimiento.")

    product_ids = {str(line["product_id"]) for line in lines}
    allowed_companies = Q(company_id=store.company_id)
    if not store.company.group_id:
        allowed_companies |= Q(company__isnull=True)
    product_count = Product.objects.filter(allowed_companies, pk__in=product_ids).count()
    if product_count != len(product_ids):
        raise ValueError("Todos los productos deben pertenecer a la empresa del movimiento.")

    location_ids = {
        str(getattr(location, "pk", location)) for line in lines if (location := line.get("location_id"))
    }
    if location_ids and WarehouseLocation.objects.filter(
        pk__in=location_ids, warehouse__in=warehouses,
    ).count() != len(location_ids):
        raise ValueError("Las ubicaciones deben pertenecer a un almacén del movimiento.")

    source_stores = (
        movement.purchase_document.store_id if movement.purchase_document_id else store.pk,
        movement.purchase_receipt.purchase_order.store_id if movement.purchase_receipt_id else store.pk,
        movement.sales_document.store_id if movement.sales_document_id else store.pk,
        movement.reversal_of.store_id if movement.reversal_of_id else store.pk,
    )
    if any(str(source_store) != str(store.pk) for source_store in source_stores):
        raise ValueError("El documento de origen debe pertenecer a la sucursal del movimiento.")


def _normalize_uom_lines(lines: list[dict]) -> list[dict]:
    normalized = []
    for raw in lines:
        line = dict(raw)
        product = Product.objects.select_related("unit").get(pk=line["product_id"])
        unit_id = line.get("unit_id") or product.unit_id
        conversion = ProductUnit.objects.select_related("unit").filter(
            product=product, unit_id=unit_id, active=True
        ).first()
        if conversion:
            unit = conversion.unit
            factor = Decimal(str(conversion.conversion_factor))
        elif str(unit_id) == str(product.unit_id):
            unit = product.unit
            factor = Decimal("1")
        else:
            raise ValueError(f"La unidad seleccionada no está habilitada para {product.name}.")
        line.update({
            "unit_id": unit.pk,
            "unit_code": unit.code,
            "conversion_factor": factor,
            "stock_quantity": Decimal(str(line["quantity"])) * factor,
        })
        normalized.append(line)
    return normalized


@transaction.atomic
def register_entry(
    store_id: str,
    warehouse_id: str,
    date,
    lines: list[dict],
    created_by=None,
    **kwargs,
) -> Movement:
    """Guarda una entrada en borrador sin modificar existencias."""
    movement = Movement.objects.create(
        type=MovementType.ENTRY,
        status=MovementStatus.DRAFT,
        store_id=store_id,
        warehouse_id=warehouse_id,
        date=date,
        created_by=created_by,
        **kwargs,
    )
    _create_movement_details(movement, lines)
    _log_movement_audit(movement, MovementAuditLog.ActionType.CREATE, created_by, after_data=_movement_snapshot(movement))
    return movement


@transaction.atomic
def register_exit(
    store_id: str,
    warehouse_id: str,
    date,
    lines: list[dict],
    created_by=None,
    **kwargs,
) -> Movement:
    """Guarda una salida en borrador sin modificar existencias."""
    movement = Movement.objects.create(
        type=MovementType.EXIT,
        status=MovementStatus.DRAFT,
        store_id=store_id,
        warehouse_id=warehouse_id,
        date=date,
        created_by=created_by,
        **kwargs,
    )
    _create_movement_details(movement, lines)
    _log_movement_audit(movement, MovementAuditLog.ActionType.CREATE, created_by, after_data=_movement_snapshot(movement))
    return movement


@transaction.atomic
def register_transfer(
    store_id: str,
    warehouse_origin_id: str,
    warehouse_dest_id: str,
    date,
    lines: list[dict],
    created_by=None,
    **kwargs,
) -> Movement:
    """Guarda una transferencia en borrador sin modificar existencias."""
    from .reservation_services import lock_stores
    warehouses = list(Warehouse.objects.filter(pk__in=[warehouse_origin_id, warehouse_dest_id]))
    if str(warehouse_origin_id) == str(warehouse_dest_id):
        raise ValueError("Los almacenes de una transferencia deben ser distintos.")
    if len(warehouses) != 2 or any(str(warehouse.store_id) != str(store_id) for warehouse in warehouses):
        raise ValueError("Los almacenes deben pertenecer a la sucursal del movimiento.")
    lock_stores([store_id])
    movement = Movement.objects.create(
        type=MovementType.TRANSFER,
        status=MovementStatus.DRAFT,
        store_id=store_id,
        warehouse_origin_id=warehouse_origin_id,
        warehouse_dest_id=warehouse_dest_id,
        date=date,
        created_by=created_by,
        **kwargs,
    )
    _create_movement_details(movement, lines)
    _log_movement_audit(movement, MovementAuditLog.ActionType.CREATE, created_by, after_data=_movement_snapshot(movement))
    return movement


@transaction.atomic
def register_adjustment(
    store_id: str,
    warehouse_id: str,
    date,
    lines: list[dict],
    created_by=None,
    **kwargs,
) -> Movement:
    """Guarda un conteo físico en borrador sin modificar existencias."""
    movement = Movement.objects.create(
        type=MovementType.ADJUSTMENT,
        status=MovementStatus.DRAFT,
        store_id=store_id,
        warehouse_id=warehouse_id,
        date=date,
        created_by=created_by,
        **kwargs,
    )
    _create_adjustment_details(movement, lines)
    _log_movement_audit(movement, MovementAuditLog.ActionType.CREATE, created_by, after_data=_movement_snapshot(movement))
    return movement


@transaction.atomic
def confirm_movement(movement: Movement, confirmed_by=None) -> Movement:
    _lock_movement_stores(movement)
    movement = Movement.objects.select_for_update().get(pk=movement.pk)

    if movement.status == MovementStatus.CONFIRMED:
        return movement
    if movement.status == MovementStatus.REVERSED:
        raise ValueError("El movimiento ya fue revertido.")
    if movement.reversal_of_id and hasattr(movement.reversal_of, "sales_delivery"):
        from apps.sales.tracking_access import require_tracking_write
        require_tracking_write()
    if movement.sales_document_id and movement.type == "EXIT" and movement.sales_document.delivery_mode == "DEFERRED":
        from .reservation_access import require_reservation_write
        require_reservation_write()
    if _lock_mode_enabled(movement) and _has_posterior_related_movements(movement):
        raise ValueError(
            "No se puede aplicar el movimiento con esta fecha porque existen operaciones "
            "aplicadas posteriores para el mismo producto y almacén."
        )

    before = _movement_snapshot(movement)

    _apply_existing_movement_stock(movement)

    movement.status = MovementStatus.CONFIRMED
    movement.confirmed_at = timezone.now()
    movement.confirmed_by = confirmed_by
    movement.save(update_fields=["status", "confirmed_at", "confirmed_by", "updated_at"])

    _log_movement_audit(
        movement,
        MovementAuditLog.ActionType.CONFIRM,
        confirmed_by,
        before_data=before,
        after_data=_movement_snapshot(movement),
        message="Movimiento aplicado al stock",
    )

    if movement.type == MovementType.ENTRY and movement.purchase_document_id and not movement.reversal_of_id:
        from apps.purchases.services import confirm_invoice_entry
        if movement.purchase_document.document_status != "DRAFT":
            confirm_invoice_entry(movement, confirmed_by)
    if movement.reversal_of_id:
        _mark_original_reversed(movement, changed_by=confirmed_by)
    return movement


@transaction.atomic
def update_movement(movement: Movement, *, lines: list[dict], updated_by=None, **kwargs) -> Movement:
    """Actualiza un borrador, que todavía no tiene impacto en stock."""
    _lock_movement_stores(movement, kwargs)
    movement = Movement.objects.select_for_update().get(pk=movement.pk)
    _ensure_movement_mutable(movement)
    before = _movement_snapshot(movement)

    movement.details.all().delete()

    for field, value in kwargs.items():
        setattr(movement, field, value)
    movement.save()

    if movement.type == MovementType.ADJUSTMENT:
        _create_adjustment_details(movement, lines)
    else:
        _create_movement_details(movement, lines)
    _log_movement_audit(
        movement,
        MovementAuditLog.ActionType.UPDATE,
        updated_by,
        before_data=before,
        after_data=_movement_snapshot(movement),
        message="Actualización en borrador",
    )
    return movement


@transaction.atomic
def delete_movement(movement: Movement, *, deleted_by=None) -> None:
    """Elimina un borrador; nunca revierte stock porque aún no fue aplicado."""
    _lock_movement_stores(movement)
    movement = Movement.objects.select_for_update().get(pk=movement.pk)
    _ensure_movement_mutable(movement)
    before = _movement_snapshot(movement)
    _log_movement_audit(
        movement,
        MovementAuditLog.ActionType.DELETE,
        deleted_by,
        before_data=before,
        after_data=None,
        message="Eliminación de movimiento en borrador",
    )
    movement.delete()


# ── Helpers internos ───────────────────────────────────────────────────────────

def _create_movement_details(movement: Movement, lines: list[dict]) -> list[dict]:
    _validate_movement_document_type(movement)
    _validate_movement_scope(movement, lines)
    lines = _normalize_uom_lines(lines)
    for line in lines:
        MovementDetail.objects.create(
            movement=movement,
            product_id=line["product_id"],
            quantity=line["quantity"],
            unit_id=line["unit_id"], unit_code=line["unit_code"],
            conversion_factor=line["conversion_factor"], stock_quantity=line["stock_quantity"],
            unit_price=line.get("unit_price", Decimal("0")),
            cost_source=line.get("cost_source", MovementDetail.CostSource.MANUAL),
            location_id=getattr(line.get("location_id"), "pk", line.get("location_id")) or None,
        )
    return lines


def _create_adjustment_details(movement: Movement, lines: list[dict]) -> None:
    _validate_movement_document_type(movement)
    _validate_movement_scope(movement, lines)
    lines = _normalize_uom_lines(lines)
    for line in lines:
        system_qty = (
            StockByWarehouse.objects
            .filter(product_id=line["product_id"], warehouse_id=movement.warehouse_id)
            .values_list("quantity", flat=True)
            .first()
            or Decimal("0")
        )
        physical_qty = line["stock_quantity"]
        difference = physical_qty - Decimal(str(system_qty))

        MovementDetail.objects.create(
            movement=movement,
            product_id=line["product_id"],
            quantity=difference,
            unit_id=line["unit_id"], unit_code=line["unit_code"],
            conversion_factor=line["conversion_factor"], stock_quantity=difference,
            unit_price=line.get("unit_price", Decimal("0")),
            cost_source=line.get("cost_source", MovementDetail.CostSource.MANUAL),
            physical_quantity=physical_qty,
            location_id=getattr(line.get("location_id"), "pk", line.get("location_id")) or None,
        )


def _movement_lines(movement: Movement) -> list[dict]:
    return [
        {
            "product_id": d.product_id,
            "quantity": d.quantity,
            "unit_id": d.unit_id,
            "stock_quantity": d.stock_quantity,
            "location_id": d.location_id,
            "unit_price": d.unit_price,
            "cost_source": d.cost_source,
            "product_name": d.product.name,
        }
        for d in movement.details.select_related("product")
    ]


def _lock_movement_stores(movement, proposed=None):
    from .reservation_services import lock_stores
    # Reload scope before locking. A stale caller must retry after an edit,
    # rather than take an additional store lock in an incompatible order.
    current = Movement.objects.get(pk=movement.pk)
    warehouses = [w for w in (current.warehouse, current.warehouse_origin, current.warehouse_dest) if w]
    if any(warehouse.store_id != current.store_id for warehouse in warehouses):
        raise ValueError("Los almacenes deben pertenecer a la sucursal del movimiento.")
    store_ids = [w.store_id for w in warehouses] + ([current.store_id] if current.store_id else [])
    proposed = proposed or {}
    candidate_ids = [getattr(value, "pk", value) for key, value in proposed.items() if key in (
        "warehouse", "warehouse_id", "warehouse_origin", "warehouse_origin_id", "warehouse_dest", "warehouse_dest_id") and value]
    store_ids.extend(Warehouse.objects.filter(pk__in=candidate_ids).values_list("store_id", flat=True))
    for key in ("store", "store_id"):
        if proposed.get(key):
            if str(getattr(proposed[key], "pk", proposed[key])) != str(current.store_id):
                raise ValueError("No se puede cambiar la sucursal de un movimiento.")
            store_ids.append(getattr(proposed[key], "pk", proposed[key]))
    lock_stores(store_ids)
    locked = Movement.objects.select_for_update().get(pk=current.pk)
    scope = ("store_id", "warehouse_id", "warehouse_origin_id", "warehouse_dest_id")
    if any(getattr(locked, key) != getattr(current, key) for key in scope):
        raise ValueError("El contexto del movimiento cambió; vuelva a intentarlo.")


def _apply_existing_movement_stock(movement: Movement) -> None:
    lines = _movement_lines(movement)
    if not lines:
        raise ValueError("El movimiento debe tener al menos un producto.")
    _validate_movement_scope(movement, lines)

    if movement.type == MovementType.ENTRY:
        if movement.warehouse_id:
            _update_stock_bulk(lines, warehouse_id=movement.warehouse_id, delta=+1)
        return

    if movement.type == MovementType.EXIT:
        if movement.warehouse_id:
            _update_stock_bulk(lines, warehouse_id=movement.warehouse_id, delta=-1)
        return

    if movement.type == MovementType.TRANSFER:
        if movement.warehouse_origin_id:
            _update_stock_bulk(lines, warehouse_id=movement.warehouse_origin_id, delta=-1)
        if movement.warehouse_dest_id:
            _update_stock_bulk(lines, warehouse_id=movement.warehouse_dest_id, delta=+1)
        return

    if movement.type == MovementType.ADJUSTMENT:
        if not movement.warehouse_id:
            return
        details = list(movement.details.order_by("product_id", "pk"))
        if len({d.product_id for d in details}) != len(details):
            raise ValueError("Un ajuste no puede repetir un producto.")
        for detail in details:
            stock, _ = StockByWarehouse.objects.select_for_update().get_or_create(
                product_id=detail.product_id,
                warehouse_id=movement.warehouse_id,
                defaults={"quantity": Decimal("0")},
            )
            physical_qty = Decimal(str(detail.physical_quantity or 0))
            from .reservation_services import validate_stock_projection
            validate_stock_projection(stock, physical_qty, movement.warehouse)
            difference = physical_qty - Decimal(str(stock.quantity))
            detail.quantity = difference
            detail.stock_quantity = difference
            detail.save(update_fields=["quantity", "stock_quantity"])
            stock.quantity = physical_qty
            stock.save(update_fields=["quantity"])
        return


def _validate_available_stock(lines: list[dict], warehouse_id) -> None:
    warehouse = Warehouse.objects.select_related("store").get(pk=warehouse_id)
    from .reservation_services import validate_stock_projection
    grouped = _group_stock_lines(lines)
    for line in grouped:
        stock, _ = StockByWarehouse.objects.select_for_update().get_or_create(
            product_id=line["product_id"],
            warehouse_id=warehouse_id,
            defaults={"quantity": Decimal("0")},
        )
        required = Decimal(str(line["stock_quantity"]))
        validate_stock_projection(stock, stock.quantity - required, warehouse)


def warehouse_allows_negative_stock(warehouse: Warehouse) -> bool:
    """Resolve the warehouse override and the company-wide inventory policy."""
    if warehouse.allow_negative_stock:
        return True
    return CompanyOperationalSettings.objects.filter(
        company_id=warehouse.store.company_id,
        inventory_allow_negative_stock=True,
    ).exists()


def _display_quantity(value) -> str:
    """Show meaningful quantity precision without insignificant trailing zeroes."""
    return f"{Decimal(str(value)).normalize():f}"


def _ensure_movement_mutable(movement: Movement) -> None:
    """Only drafts are mutable; applied movements require a correction."""
    if movement.status != MovementStatus.DRAFT:
        raise ValueError(
            "El movimiento no está en borrador. Registre un nuevo movimiento correctivo para ajustar trazabilidad."
        )


def _mark_original_reversed(reversal: Movement, changed_by=None) -> None:
    original = Movement.objects.select_for_update().get(pk=reversal.reversal_of_id)
    if original.status == MovementStatus.REVERSED:
        return
    if original.status != MovementStatus.CONFIRMED:
        raise ValueError("Solo se puede revertir un movimiento aplicado.")

    before = _movement_snapshot(original)
    if original.type == MovementType.ENTRY:
        from apps.purchases.models import PurchaseDocumentReceiptMatch
        PurchaseDocumentReceiptMatch.objects.filter(movement_detail__movement=original).delete()
    original.status = MovementStatus.REVERSED
    original.save(update_fields=["status", "updated_at"])
    _log_movement_audit(
        original,
        MovementAuditLog.ActionType.REVERSE,
        changed_by,
        before_data=before,
        after_data=_movement_snapshot(original),
        message=f"Revertido por {reversal.operation_code}",
    )


def _lock_mode_enabled(movement: Movement) -> bool:
    if not movement.store_id:
        return True
    if hasattr(movement, "store") and movement.store is not None:
        return bool(getattr(movement.store, "lock_movement_edits", True))
    lock_value = (
        Store.objects.filter(pk=movement.store_id)
        .values_list("lock_movement_edits", flat=True)
        .first()
    )
    return True if lock_value is None else bool(lock_value)


def _has_posterior_related_movements(movement: Movement) -> bool:
    product_ids = list(movement.details.values_list("product_id", flat=True))
    if not product_ids:
        return False

    warehouse_ids = {
        movement.warehouse_id,
        movement.warehouse_origin_id,
        movement.warehouse_dest_id,
    }
    warehouse_ids.discard(None)
    if not warehouse_ids:
        return False

    date_q = Q(date__gt=movement.date)
    if movement.created_at:
        date_q |= Q(date=movement.date, created_at__gt=movement.created_at)

    return (
        Movement.objects
        .exclude(pk=movement.pk)
        .filter(store_id=movement.store_id)
        .filter(status__in=(MovementStatus.CONFIRMED, MovementStatus.REVERSED))
        .filter(details__product_id__in=product_ids)
        .filter(date_q)
        .filter(
            Q(warehouse_id__in=warehouse_ids)
            | Q(warehouse_origin_id__in=warehouse_ids)
            | Q(warehouse_dest_id__in=warehouse_ids)
        )
        .distinct()
        .exists()
    )


def _movement_snapshot(movement: Movement) -> dict:
    return {
        "id": str(movement.id),
        "operation_code": movement.operation_code,
        "type": movement.type,
        "origin": movement.origin,
        "status": movement.status,
        "date": movement.date.isoformat() if movement.date else None,
        "store_id": str(movement.store_id) if movement.store_id else None,
        "warehouse_id": str(movement.warehouse_id) if movement.warehouse_id else None,
        "warehouse_origin_id": str(movement.warehouse_origin_id) if movement.warehouse_origin_id else None,
        "warehouse_dest_id": str(movement.warehouse_dest_id) if movement.warehouse_dest_id else None,
        "reason": movement.reason,
        "reference_doc": movement.reference_doc,
        "document_type_id": str(movement.document_type_id) if movement.document_type_id else None,
        "sales_document_id": str(movement.sales_document_id) if movement.sales_document_id else None,
        "purchase_document_id": str(movement.purchase_document_id) if movement.purchase_document_id else None,
        "series": movement.series,
        "number": movement.number,
        "details": [
            {
                "product_id": str(d.product_id),
                "quantity": str(d.quantity),
                "physical_quantity": str(d.physical_quantity) if d.physical_quantity is not None else None,
                "unit_price": str(d.unit_price),
                "location_id": str(d.location_id) if d.location_id else None,
            }
            for d in movement.details.all()
        ],
    }


def _log_movement_audit(movement, action, changed_by, before_data=None, after_data=None, message=""):
    MovementAuditLog.objects.create(
        movement=movement,
        action=action,
        changed_by=changed_by,
        before_data=before_data,
        after_data=after_data,
        message=message,
    )


def _group_stock_lines(lines):
    grouped = {}
    for line in lines:
        row = grouped.setdefault(line["product_id"], {**line, "stock_quantity": Decimal("0")})
        row["stock_quantity"] += Decimal(str(line.get("stock_quantity", line["quantity"])))
    return sorted(grouped.values(), key=lambda row: str(row["product_id"]))


@transaction.atomic
def _update_stock_bulk(lines: list[dict], warehouse_id: str, delta: int) -> None:
    from .reservation_services import lock_stores, validate_stock_projection
    warehouse = Warehouse.objects.select_related("store").get(pk=warehouse_id)
    lock_stores([warehouse.store_id])
    for line in _group_stock_lines(lines):
        stock, _ = StockByWarehouse.objects.select_for_update().get_or_create(
            product_id=line["product_id"],
            warehouse_id=warehouse_id,
            defaults={"quantity": Decimal("0")},
        )
        projected = stock.quantity + line["stock_quantity"] * delta
        validate_stock_projection(stock, projected, warehouse)
        stock.quantity = projected
        stock.save(update_fields=["quantity"])


# ── Listas de precio ──────────────────────────────────────────────────────────

def set_product_price(pricelist_id, product_id, amount, currency: str = "PEN") -> ProductPrice:
    """Crea o actualiza el precio de un producto en una lista de precios."""
    price_list = PriceList.objects.get(pk=pricelist_id)
    product = Product.objects.get(pk=product_id)
    if price_list.company_id != product.company_id:
        raise ValueError("La lista y el producto deben pertenecer a la misma empresa.")
    obj, _ = ProductPrice.objects.update_or_create(
        price_list_id=pricelist_id,
        product_id=product_id,
        defaults={"amount": amount, "currency": currency, "active": True},
    )
    return obj


def delete_product_price(pricelist_id, product_id) -> None:
    """Elimina el precio de un producto en una lista de precios (si existe)."""
    ProductPrice.objects.filter(
        price_list_id=pricelist_id, product_id=product_id
    ).delete()


@transaction.atomic
def create_price_list(name: str, description: str = "", active: bool = True, company_id=None) -> PriceList:
    return PriceList.objects.create(name=name, description=description, active=active, company_id=company_id)


def toggle_price_list(pricelist: PriceList) -> PriceList:
    pricelist.active = not pricelist.active
    pricelist.save(update_fields=["active"])
    return pricelist


@transaction.atomic
def set_default_price_list(pricelist: PriceList) -> PriceList:
    """Marca esta lista como predeterminada y desmarca las demás de la misma empresa."""
    PriceList.objects.select_for_update().filter(company_id=pricelist.company_id).exists()
    PriceList.objects.filter(company_id=pricelist.company_id, is_default=True).update(is_default=False)
    pricelist.is_default = True
    pricelist.save(update_fields=["is_default"])
    return pricelist


@transaction.atomic
def save_category(category, *, company, automatic=False, sequence_number=None, enable_product_codes=None):
    """Reserve 01..99 under the family's row lock; never reuse consumed ranges.

    A legacy code is retained when explicitly configuring its numbering.
    Callers must provide the trusted company, never a tenant from a request body.
    """
    from django.core.exceptions import ValidationError
    from .models import Category, ProductFamily

    if company is None or not company.pk:
        raise ValidationError("Selecciona una empresa.")
    # Share the product writer's lock before registering/enabling a prefix.
    Company.objects.select_for_update().get(pk=company.pk)
    category.company = company
    family = None
    if category.family_id:
        family = ProductFamily.objects.select_for_update().filter(pk=category.family_id, company=company).first()
        if family is None:
            raise ValidationError("La familia no pertenece a esta empresa.")
        category.family = family
    old = Category.objects.select_for_update().filter(pk=category.pk).first()
    if old and old.company_id != company.pk:
        raise ValidationError("La categoría no pertenece a esta empresa.")
    if old and old.sequence_number is not None:
        category.clean()
    elif automatic or sequence_number is not None:
        if not family or not family.active:
            raise ValidationError("Selecciona una familia activa para numerar.")
        number = family.last_category_number + 1 if automatic else sequence_number
        if not isinstance(number, int) or not 1 <= number <= 99:
            raise ValidationError("El correlativo debe estar entre 01 y 99; comprueba si la familia está agotada.")
        if number <= family.last_category_number:
            raise ValidationError("El correlativo ya fue consumido.")
        category.sequence_number = number
        if old is None:
            category.code = f"{family.code}{number:02d}"
        ProductFamily.objects.filter(pk=family.pk).update(last_category_number=number, updated_at=timezone.now())
    if enable_product_codes is None:
        enable_product_codes = category.product_codes_enabled
    if enable_product_codes and not category.sequence_number:
        raise ValidationError("Para generar SKU automáticamente, asigna una familia y numeración a la categoría.")
    category.product_codes_enabled = enable_product_codes
    category.full_clean()
    category._number_reserved = True
    try:
        category.save()
    finally:
        category._number_reserved = False
    return category


from .product_codes import can_delete_product, delete_product, product_code_suggestion, save_product


def _validate_movement_document_type(movement):
    if movement.document_type_id and not (movement.sales_document_id or movement.purchase_document_id or movement.purchase_receipt_id or movement.reversal_of_id):
        require_enabled_document_type(movement.store_id, movement.document_type, "INVENTORY")
