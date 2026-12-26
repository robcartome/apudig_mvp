"""
sales/services.py — Lógica de negocio del ciclo comercial.

Flujo principal: SalesQuotation → SaleOrder → SalesDocument

Reglas:
- Toda creación de documento usa transaction.atomic().
- La numeración de series se hace con select_for_update() para evitar duplicados.
- Los snapshots del cliente (document_number, legal_name, etc.) se copian al
  momento de la creación; nunca se leen del cliente en tiempo de consulta.
"""
from datetime import date, datetime, time
from decimal import Decimal

from django.conf import settings
from apps.partners.document_policy import require_enabled_document_type
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core.models import AuditLog
from apps.companies.models import Store
from apps.inventory.models import MovementOrigin, Product, ProductUnit, Unit
from apps.inventory.pricing import money
from apps.inventory.services import (
    confirm_movement,
    register_entry,
)
from apps.partners.models import DocumentType

from .models import (
    DocumentSeries,
    QUOTATION_STATUS_CHOICES,
    SalesQuotation,
    SalesQuotationLine,
    SaleOrder,
    SaleOrderLine,
    TAX_TYPE_CHOICES,
    SalesDocument,
    SalesDocumentLine,
)


def _normalize_document_issue_date(value):
    """Accept legacy date callers while preserving new document timestamps."""
    if isinstance(value, date) and not isinstance(value, datetime):
        value = datetime.combine(value, time.min)
    if isinstance(value, datetime):
        if settings.USE_TZ and timezone.is_naive(value):
            return timezone.make_aware(value, timezone.get_current_timezone())
        if not settings.USE_TZ and timezone.is_aware(value):
            return timezone.make_naive(value, timezone.get_current_timezone())
    return value


def _next_series_number(series: DocumentSeries) -> int:
    """
    Obtiene y reserva el siguiente número de la serie con bloqueo pesimista.
    Siempre llamar dentro de transaction.atomic().
    """
    if series is None:
        raise ValueError("Debe seleccionar una serie documental activa.")
    locked = DocumentSeries.objects.select_for_update().get(pk=series.pk)
    locked.current_number += 1
    locked.save(update_fields=["current_number"])
    return locked.current_number


def _reserve_quotation_number(series, requested_number=None, exclude_pk=None):
    """Reserva o valida un correlativo de cotización bajo bloqueo de serie."""
    if series is None or not series.active:
        raise ValueError("Debe seleccionar una serie documental activa.")
    locked_series = DocumentSeries.objects.select_for_update().get(pk=series.pk)
    number = int(requested_number) if requested_number else locked_series.current_number + 1
    duplicate = SalesQuotation.objects.filter(series=locked_series, number=number)
    if exclude_pk:
        duplicate = duplicate.exclude(pk=exclude_pk)
    if duplicate.exists():
        raise ValueError(
            f"Ya existe la cotización {locked_series.series}-{number:08d}."
        )
    if number > locked_series.current_number:
        locked_series.current_number = number
        locked_series.save(update_fields=["current_number"])
    return locked_series, number


def _reserve_sales_document_number(series, requested_number=None, exclude_pk=None):
    """Reserve a sales document number when its draft is created or re-seriesed."""
    if series is None or not series.active:
        raise ValueError("Debe seleccionar una serie documental activa.")
    locked_series = DocumentSeries.objects.select_for_update().get(pk=series.pk)
    number = int(requested_number) if requested_number else locked_series.current_number + 1
    number_str = f"{number:08d}"
    duplicate = SalesDocument.objects.filter(series=locked_series, number=number_str)
    if exclude_pk:
        duplicate = duplicate.exclude(pk=exclude_pk)
    if duplicate.exists():
        raise ValueError(
            f"Ya existe el comprobante {locked_series.series}-{number_str}."
        )
    if number > locked_series.current_number:
        locked_series.current_number = number
        locked_series.save(update_fields=["current_number"])
    return locked_series, number_str

@transaction.atomic
def create_document_series(
    company_id: str,
    store_id: str | None,
    document_type: str,
    series_code: str,
) -> DocumentSeries:
    """
    Crea una nueva serie. Lanza ValueError si ya existe la combinación.
    """
    if not Store.objects.filter(pk=store_id, company_id=company_id, active=True).exists():
        raise ValueError("La sucursal debe pertenecer a la empresa activa.")
    if not document_type.active:
        raise ValueError("El tipo de documento no está activo.")
    series_code = series_code.upper().strip()
    if DocumentSeries.objects.filter(
        company_id=company_id,
        store_id=store_id,
        document_type=document_type,
        series=series_code,
    ).exists():
        raise ValueError(f"Ya existe la serie '{series_code}' para este tipo y sucursal.")
    return DocumentSeries.objects.create(
        company_id=company_id,
        store_id=store_id,
        document_type=document_type,
        series=series_code,
    )


def toggle_series(series: DocumentSeries) -> DocumentSeries:
    """Activa o desactiva una serie."""
    series.active = not series.active
    series.save(update_fields=["active"])
    return series


def get_or_create_series(company_id: str, store_id: str | None, document_type: str, series_code: str) -> DocumentSeries:
    document_type = DocumentType.objects.get(code=document_type)
    obj, _ = DocumentSeries.objects.get_or_create(
        company_id=company_id,
        store_id=store_id,
        document_type=document_type,
        series=series_code,
    )
    return obj


def _calculate_line(line: dict) -> dict:
    """
    Calcula subtotal, igv_amount y total de una línea de documento.
    Retorna dict con esas tres claves (Decimal).
    """
    quantity = Decimal(str(line["quantity"]))
    unit_price = Decimal(str(line["unit_price"]))
    discount = Decimal(str(line.get("discount_amount", 0)))
    igv_rate = Decimal(str(line.get("igv_rate") or 0))
    tax_type = line.get("tax_type", "10")

    subtotal = unit_price * quantity - discount
    if subtotal < 0:
        raise ValueError("El descuento no puede superar el importe de la linea.")
    igv_amount = subtotal * igv_rate / Decimal("100") if tax_type == "10" else Decimal("0")
    return {
        "subtotal": money(subtotal),
        "igv_amount": money(igv_amount),
        "total": money(subtotal + igv_amount),
        "global_discount_amount": Decimal("0.00"),
    }


def normalize_taxed_line_rates(lines: list[dict], default_igv_rate) -> list[dict]:
    """Fill a missing browser tax rate for taxable lines.

    The sales UI works with final prices including IGV. A reused blank row can
    submit the calculated net unit price while its hidden tax rate is still
    zero. Normalizing the posted payload keeps the persisted total aligned with
    the total shown to the user. An explicitly configured zero default remains
    zero.
    """
    default_rate = Decimal(str(default_igv_rate or 0))
    normalized = []
    for raw in lines:
        line = dict(raw)
        current_rate = Decimal(str(line.get("igv_rate") or 0))
        if line.get("tax_type", "10") == "10" and current_rate == 0 and default_rate > 0:
            line["igv_rate"] = default_rate
        normalized.append(line)
    return normalized


def _normalize_line_uom(line: dict) -> dict:
    """Valida la presentación del producto y congela su conversión a stock."""
    normalized = dict(line)
    product = normalized["product"]
    requested_unit = normalized.get("unit") or normalized.get("unit_id")
    conversions = ProductUnit.objects.select_related("unit").filter(product=product, active=True)
    unit_id = getattr(requested_unit, "pk", requested_unit) or product.unit_id
    conversion = conversions.filter(unit_id=unit_id).first()
    if conversion:
        unit = conversion.unit
        factor = Decimal(str(conversion.conversion_factor))
    elif str(unit_id) == str(product.unit_id):
        unit = product.unit
        factor = Decimal("1")
    else:
        raise ValueError(f"La unidad seleccionada no está habilitada para {product.name}.")
    normalized.update({
        "unit": unit,
        "unit_code": unit.code,
        "conversion_factor": factor,
        "stock_quantity": Decimal(str(normalized["quantity"])) * factor,
    })
    return normalized


def _normalize_lines_uom(lines):
    return [_normalize_line_uom(line) for line in lines]


QUOTATION_MANUAL_PRODUCT_SKU = "VARIOS-COT"


def _manual_quotation_product(company_id, unit_id) -> Product:
    """Producto técnico no inventariable para conceptos libres de cotización."""
    unit = Unit.objects.filter(pk=unit_id).first()
    if unit is None:
        raise ValueError("Seleccione una unidad válida para la línea libre.")
    product, _ = Product.objects.get_or_create(
        company_id=company_id,
        sku=QUOTATION_MANUAL_PRODUCT_SKU,
        defaults={
            "name": "Concepto libre de cotización",
            "description": "Producto técnico para conceptos no registrados.",
            "unit": unit,
            "price_sale": Decimal("0.00"),
            "tax_affectation": "10",
            "tracks_inventory": False,
            "active": False,
        },
    )
    update_fields = []
    if product.tracks_inventory:
        product.tracks_inventory = False
        update_fields.append("tracks_inventory")
    if product.active:
        product.active = False
        update_fields.append("active")
    if update_fields:
        product.save(update_fields=update_fields)
    ProductUnit.objects.get_or_create(
        product=product,
        unit=unit,
        defaults={
            "conversion_factor": 1,
            "is_default_sale": product.unit_id == unit.pk,
            "is_default_purchase": product.unit_id == unit.pk,
            "active": True,
        },
    )
    return product


def _prepare_quotation_lines(lines, company_id):
    prepared = []
    for raw in lines:
        line = dict(raw)
        if line.get("is_manual"):
            description = (line.get("description") or "").strip()
            if not description:
                raise ValueError("Ingrese la descripción del producto o servicio.")
            line["product"] = _manual_quotation_product(company_id, line.get("unit"))
            line["description"] = description
            line["product_code"] = (line.get("product_code") or "").strip()
        else:
            description = (line.get("description") or "").strip()
            product_name = (getattr(line.get("product"), "name", "") or "").strip()
            if " ".join(description.split()).casefold() == " ".join(product_name.split()).casefold():
                line["description"] = ""
        prepared.append(line)
    return prepared



@transaction.atomic
def create_quotation(store_id: str, customer, series: DocumentSeries, lines: list[dict], created_by=None, **kwargs) -> SalesQuotation:
    """
    Crea una cotización, asigna número de serie y calcula totales.
    lines: lista de dict con claves: product, description, quantity,
           unit_price, discount_amount (opcional), tax_type (opcional),
           igv_rate (opcional), memo (opcional).
    """
    if series is None:
        raise ValueError("Debe seleccionar una serie documental activa.")
    require_enabled_document_type(store_id, series.document_type, "SALES", series.company_id)
    if str(series.store_id) != str(store_id):
        raise ValueError("La serie no corresponde a la sucursal.")
    requested_number = kwargs.pop("number", None)
    series, number = _reserve_quotation_number(series, requested_number)

    lines = _normalize_lines_uom(_prepare_quotation_lines(lines, series.company_id))
    calculated_lines = [_calculate_line(l) for l in lines]
    subtotal = sum(l["subtotal"] for l in calculated_lines)
    igv_total = sum(l["igv_amount"] for l in calculated_lines)
    total_discount = sum(l.get("discount_amount", Decimal("0")) for l in lines)
    total = subtotal + igv_total

    quotation = SalesQuotation.objects.create(
        store_id=store_id,
        customer=customer,
        customer_document_type=customer.document_type,
        customer_document_number=customer.document_number,
        customer_legal_name=customer.legal_name,
        customer_address=getattr(customer, "address", ""),
        customer_ubigeo=getattr(customer, "ubigeo", ""),
        series=series,
        series_code=series.series,
        number=number,
        subtotal=subtotal,
        igv_total=igv_total,
        total_discount=total_discount,
        total=total,
        created_by=created_by,
        **kwargs,
    )
    for raw, calc in zip(lines, calculated_lines):
        SalesQuotationLine.objects.create(
            quotation=quotation,
            product=raw["product"],
            description=raw.get("description", ""),
            quantity=raw["quantity"],
            unit_price=raw["unit_price"],
            unit=raw["unit"], unit_code=raw["unit_code"],
            conversion_factor=raw["conversion_factor"], stock_quantity=raw["stock_quantity"],
            discount_amount=raw.get("discount_amount", Decimal("0")),
            tax_type=raw.get("tax_type", "10"),
            igv_rate=raw.get("igv_rate", Decimal("0")),
            sunat_product_code=raw.get("sunat_product_code", ""),
            product_code=raw.get("product_code", ""),
            is_manual=bool(raw.get("is_manual")),
            memo=raw.get("memo", ""),
            subtotal=calc["subtotal"],
            igv_amount=calc["igv_amount"],
            total=calc["total"],
        )
    return quotation


@transaction.atomic
def update_quotation(quotation_id, lines: list[dict], created_by=None, **kwargs) -> SalesQuotation:
    """
    Actualiza cabecera y líneas de una cotización. Solo permite editar en estado DRAFT.
    Raises ValueError si la cotización no está en DRAFT.
    """
    quotation = (
        SalesQuotation.objects.select_for_update()
        .get(pk=quotation_id)
    )
    if quotation.status != "DRAFT":
        raise ValueError("Solo se pueden editar cotizaciones en estado Borrador.")

    series = kwargs.pop("series", quotation.series)
    if series is None or series.store_id != quotation.store_id:
        raise ValueError("La serie no corresponde a la sucursal.")
    require_enabled_document_type(quotation.store_id, series.document_type, "SALES", series.company_id)
    requested_number = kwargs.pop("number", quotation.number)
    series, number = _reserve_quotation_number(
        series, requested_number, exclude_pk=quotation.pk
    )
    quotation.series = series
    quotation.series_code = series.series
    quotation.number = number

    customer = kwargs.get("customer")
    if customer is not None:
        kwargs.update({
            "customer_document_type": customer.document_type,
            "customer_document_number": customer.document_number,
            "customer_legal_name": customer.legal_name,
            "customer_address": getattr(customer, "address", ""),
            "customer_ubigeo": getattr(customer, "ubigeo", ""),
        })

    for attr, value in kwargs.items():
        setattr(quotation, attr, value)

    company_id = quotation.store.company_id if quotation.store_id else series.company_id
    lines = _normalize_lines_uom(_prepare_quotation_lines(lines, company_id))
    calculated_lines = [_calculate_line(l) for l in lines]
    subtotal = sum(l["subtotal"] for l in calculated_lines)
    igv_total = sum(l["igv_amount"] for l in calculated_lines)
    total_discount = sum(l.get("discount_amount", Decimal("0")) for l in lines)
    total = subtotal + igv_total

    quotation.subtotal = subtotal
    quotation.igv_total = igv_total
    quotation.total_discount = total_discount
    quotation.total = total
    quotation.save(update_fields=list(kwargs.keys()) + [
        "series", "series_code", "number", "subtotal", "igv_total",
        "total_discount", "total",
    ])

    quotation.lines.all().delete()
    for raw, calc in zip(lines, calculated_lines):
        SalesQuotationLine.objects.create(
            quotation=quotation,
            product=raw["product"],
            description=raw.get("description", ""),
            quantity=raw["quantity"],
            unit_price=raw["unit_price"],
            unit=raw["unit"], unit_code=raw["unit_code"],
            conversion_factor=raw["conversion_factor"], stock_quantity=raw["stock_quantity"],
            discount_amount=raw.get("discount_amount", Decimal("0")),
            tax_type=raw.get("tax_type", "10"),
            igv_rate=raw.get("igv_rate", Decimal("0")),
            sunat_product_code=raw.get("sunat_product_code", ""),
            product_code=raw.get("product_code", ""),
            is_manual=bool(raw.get("is_manual")),
            memo=raw.get("memo", ""),
            subtotal=calc["subtotal"],
            igv_amount=calc["igv_amount"],
            total=calc["total"],
        )
    return quotation


def _approve_status_change(quotation, new_status: str, allowed_from: list[str]) -> SalesQuotation:
    if quotation.status not in allowed_from:
        allowed = ", ".join(allowed_from)
        raise ValueError(f"No se puede realizar esta acción desde el estado '{quotation.status}'. Estados permitidos: {allowed}.")
    quotation.status = new_status
    quotation.save(update_fields=["status"])
    return quotation


@transaction.atomic
def approve_quotation(quotation_id) -> SalesQuotation:
    q = SalesQuotation.objects.select_for_update().get(pk=quotation_id)
    return _approve_status_change(q, "APPROVED", ["DRAFT", "SENT"])


@transaction.atomic
def reject_quotation(quotation_id) -> SalesQuotation:
    q = SalesQuotation.objects.select_for_update().get(pk=quotation_id)
    return _approve_status_change(q, "REJECTED", ["DRAFT", "SENT"])


@transaction.atomic
def cancel_quotation(quotation_id) -> SalesQuotation:
    q = SalesQuotation.objects.select_for_update().get(pk=quotation_id)
    return _approve_status_change(q, "CANCELLED", ["DRAFT", "SENT", "APPROVED"])


# ── Órdenes de venta ──────────────────────────────────────────────────────────

@transaction.atomic
def create_sale_order(
    store_id: str,
    customer,
    document_type,
    series: DocumentSeries,
    lines: list[dict],
    created_by=None,
    **kwargs,
) -> SaleOrder:
    """
    Crea una orden de venta, asigna número de serie y calcula totales.
    lines: misma estructura que create_quotation.
    """
    if series is None or not series.active:
        raise ValueError("Debe seleccionar una serie documental activa.")
    require_enabled_document_type(store_id, document_type, "SALES", series.company_id)
    if str(series.store_id) != str(store_id) or series.document_type_id != document_type.pk:
        raise ValueError("La serie no corresponde a la sucursal y tipo de documento.")
    number = _next_series_number(series)

    lines = _normalize_lines_uom(lines)
    calculated_lines = [_calculate_line(l) for l in lines]
    subtotal = sum(l["subtotal"] for l in calculated_lines)
    igv_total = sum(l["igv_amount"] for l in calculated_lines)
    total_discount = sum(
        Decimal(str(l.get("discount_amount", 0))) for l in lines
    )
    total = subtotal + igv_total

    order = SaleOrder.objects.create(
        store_id=store_id,
        customer=customer,
        customer_document_type=customer.document_type,
        customer_document_number=customer.document_number,
        customer_legal_name=customer.legal_name,
        customer_address=getattr(customer, "address", ""),
        customer_ubigeo=getattr(customer, "ubigeo", ""),
        document_type=document_type,
        series=series,
        series_code=series.series,
        number=f"{number:08d}",
        subtotal=subtotal,
        igv_total=igv_total,
        total_discount=total_discount,
        total=total,
        created_by=created_by,
        **kwargs,
    )
    for raw, calc in zip(lines, calculated_lines):
        SaleOrderLine.objects.create(
            sale_order=order,
            product=raw["product"],
            description=raw.get("description", ""),
            quantity=raw["quantity"],
            unit_price=raw["unit_price"],
            unit=raw["unit"], unit_code=raw["unit_code"],
            conversion_factor=raw["conversion_factor"], stock_quantity=raw["stock_quantity"],
            discount_amount=raw.get("discount_amount", Decimal("0")),
            tax_type=raw.get("tax_type", "10"),
            igv_rate=raw.get("igv_rate", Decimal("0")),
            sunat_product_code=raw.get("sunat_product_code", ""),
            product_code=raw.get("product_code", ""),
            subtotal=calc["subtotal"],
            igv_amount=calc["igv_amount"],
            total=calc["total"],
        )
    return order


@transaction.atomic
def create_order_from_quotation(
    quotation_id,
    document_type,
    series: DocumentSeries,
    created_by=None,
    **kwargs,
) -> SaleOrder:
    """
    Convierte una cotización APPROVED en orden de venta.
    Vincula la FK quotation y marca la cotización como INVOICED.
    """
    quotation = SalesQuotation.objects.select_for_update().get(pk=quotation_id)
    if quotation.status != "APPROVED":
        raise ValueError("Solo se pueden convertir cotizaciones en estado Aprobado.")

    lines = [
        {
            "product": line.product,
            "description": line.description,
            "quantity": line.quantity,
            "unit_price": line.unit_price,
            "unit": line.unit_id,
            "unit_code": line.unit_code,
            "discount_amount": line.discount_amount,
            "tax_type": line.tax_type,
            "igv_rate": line.igv_rate,
            "sunat_product_code": line.sunat_product_code,
            "product_code": line.product_code,
        }
        for line in quotation.lines.all()
    ]

    order = create_sale_order(
        store_id=str(quotation.store_id) if quotation.store_id else None,
        customer=quotation.customer,
        document_type=document_type,
        series=series,
        lines=lines,
        created_by=created_by,
        issue_date=kwargs.pop("issue_date", timezone.now().date()),
        currency=quotation.currency,
        price_list=quotation.price_list,
        notes=quotation.notes,
        internal_reference=quotation.internal_reference,
        **kwargs,
    )
    # Vincula cotización y la marca INVOICED
    order.quotation = quotation
    order.save(update_fields=["quotation"])
    quotation.status = "CANCELLED"  # cotización queda cancelada/usada
    quotation.save(update_fields=["status"])
    return order


@transaction.atomic
def update_sale_order(order_id, lines: list[dict], **kwargs) -> SaleOrder:
    """Actualiza cabecera y líneas. Solo permite DRAFT."""
    order = SaleOrder.objects.select_for_update().get(pk=order_id)
    if order.status != "DRAFT":
        raise ValueError("Solo se pueden editar órdenes en estado Borrador.")

    for attr, value in kwargs.items():
        setattr(order, attr, value)

    require_enabled_document_type(order.store_id, order.document_type, "SALES")
    lines = _normalize_lines_uom(lines)
    calculated_lines = [_calculate_line(l) for l in lines]
    subtotal = sum(l["subtotal"] for l in calculated_lines)
    igv_total = sum(l["igv_amount"] for l in calculated_lines)
    total_discount = sum(
        Decimal(str(l.get("discount_amount", 0))) for l in lines
    )
    total = subtotal + igv_total

    order.subtotal = subtotal
    order.igv_total = igv_total
    order.total_discount = total_discount
    order.total = total
    order.save(
        update_fields=list(kwargs.keys()) + ["subtotal", "igv_total", "total_discount", "total"]
    )

    order.lines.all().delete()
    for raw, calc in zip(lines, calculated_lines):
        SaleOrderLine.objects.create(
            sale_order=order,
            product=raw["product"],
            description=raw.get("description", ""),
            quantity=raw["quantity"],
            unit_price=raw["unit_price"],
            unit=raw["unit"], unit_code=raw["unit_code"],
            conversion_factor=raw["conversion_factor"], stock_quantity=raw["stock_quantity"],
            discount_amount=raw.get("discount_amount", Decimal("0")),
            tax_type=raw.get("tax_type", "10"),
            igv_rate=raw.get("igv_rate", Decimal("0")),
            sunat_product_code=raw.get("sunat_product_code", ""),
            product_code=raw.get("product_code", ""),
            subtotal=calc["subtotal"],
            igv_amount=calc["igv_amount"],
            total=calc["total"],
        )
    return order


@transaction.atomic
def confirm_order(order_id) -> SaleOrder:
    order = SaleOrder.objects.select_for_update().get(pk=order_id)
    if order.status != "DRAFT":
        raise ValueError("Solo se pueden confirmar órdenes en estado Borrador.")
    order.status = "CONFIRMED"
    order.save(update_fields=["status"])
    return order


@transaction.atomic
def cancel_order(order_id) -> SaleOrder:
    order = SaleOrder.objects.select_for_update().get(pk=order_id)
    if order.status not in ("DRAFT", "CONFIRMED"):
        raise ValueError(
            f"No se puede cancelar una orden en estado '{order.status}'."
        )
    order.status = "CANCELLED"
    order.save(update_fields=["status"])
    return order


# ── Comprobantes ──────────────────────────────────────────────────────────────

def _calc_sales_document_totals(
    lines: list[dict], calculated: list[dict], global_discount_amount=0,
    global_discount_before_tax=False, global_discount_from_total=False,
    line_discount_from_total=False,
) -> dict:
    """Calcula los totales tributarios sin confiar en importes del navegador."""
    if line_discount_from_total:
        for index, raw in enumerate(lines):
            gross_discount = money(raw.get("discount_amount", 0) or 0)
            quantity = Decimal(str(raw["quantity"]))
            unit_price = Decimal(str(raw["unit_price"]))
            rate = Decimal(str(raw.get("igv_rate") or 0))
            tax_type = raw.get("tax_type", "10")
            net_before_discount = unit_price * quantity
            tax_before_discount = (
                net_before_discount * rate / Decimal("100")
                if tax_type == "10"
                else Decimal("0")
            )
            gross_before_discount = money(net_before_discount + tax_before_discount)
            if gross_discount > gross_before_discount:
                raise ValueError("El descuento no puede superar el importe de la linea.")
            discounted_total = money(gross_before_discount - gross_discount)
            if tax_type == "10" and rate:
                subtotal = money(
                    discounted_total / (Decimal("1") + rate / Decimal("100"))
                )
                igv_amount = money(discounted_total - subtotal)
            else:
                subtotal = discounted_total
                igv_amount = Decimal("0.00")
            calculated[index] = {
                "subtotal": subtotal,
                "igv_amount": igv_amount,
                "total": discounted_total,
            }
    taxable = Decimal("0")
    exempt = Decimal("0")
    unaffected = Decimal("0")
    export = Decimal("0")
    free = Decimal("0")
    igv_total = Decimal("0")
    total_discount = Decimal("0")

    for raw, calc in zip(lines, calculated):
        tax_type = raw.get("tax_type", "10")
        if tax_type == "10":
            taxable += calc["subtotal"]
        elif tax_type == "20":
            exempt += calc["subtotal"]
        elif tax_type == "30":
            unaffected += calc["subtotal"]
        elif tax_type == "40":
            export += calc["subtotal"]
        elif tax_type == "11":
            free += calc["subtotal"]
        else:
            raise ValueError(f"Tipo de IGV no soportado: '{tax_type}'.")
        igv_total += calc["igv_amount"]
        total_discount += Decimal(str(raw.get("discount_amount", 0)))

    global_discount = money(global_discount_amount or 0)
    if global_discount < 0:
        raise ValueError("El descuento general no puede ser negativo.")
    if global_discount_from_total and global_discount:
        document_total = money(taxable + exempt + unaffected + export + igv_total)
        if global_discount > document_total:
            raise ValueError("El descuento general no puede superar el total del documento.")
        eligible = [
            (raw, calc) for raw, calc in zip(lines, calculated)
            if raw.get("tax_type", "10") != "11" and calc["total"] > 0
        ]
        remaining_discount = global_discount
        for index, (raw, calc) in enumerate(eligible):
            discount_part = (
                remaining_discount
                if index == len(eligible) - 1
                else min(money(global_discount * calc["total"] / document_total), remaining_discount)
            )
            discounted_line_total = money(calc["total"] - discount_part)
            tax_type = raw.get("tax_type", "10")
            if tax_type == "10":
                rate = Decimal(str(raw.get("igv_rate") or 0))
                adjusted_subtotal = money(
                    discounted_line_total / (Decimal("1") + rate / Decimal("100"))
                )
                adjusted_igv = money(discounted_line_total - adjusted_subtotal)
                taxable += adjusted_subtotal - calc["subtotal"]
                igv_total += adjusted_igv - calc["igv_amount"]
            else:
                adjusted_subtotal = discounted_line_total
                adjusted_igv = Decimal("0")
                if tax_type == "20":
                    exempt += adjusted_subtotal - calc["subtotal"]
                elif tax_type == "30":
                    unaffected += adjusted_subtotal - calc["subtotal"]
                elif tax_type == "40":
                    export += adjusted_subtotal - calc["subtotal"]
            calc["global_discount_amount"] = discount_part
            calc["subtotal"] = adjusted_subtotal
            calc["igv_amount"] = adjusted_igv
            calc["total"] = discounted_line_total
            remaining_discount -= discount_part
    elif global_discount_before_tax and global_discount:
        eligible = [
            (raw, calc) for raw, calc in zip(lines, calculated)
            if raw.get("tax_type", "10") != "11" and calc["subtotal"] > 0
        ]
        eligible_base = sum((calc["subtotal"] for _, calc in eligible), Decimal("0"))
        if global_discount > eligible_base:
            raise ValueError("El descuento general no puede superar la base neta del documento.")
        remaining_discount = global_discount
        remaining_base = eligible_base
        for index, (raw, calc) in enumerate(eligible):
            discount_part = (
                remaining_discount
                if index == len(eligible) - 1
                else min(
                    money(remaining_discount * calc["subtotal"] / remaining_base),
                    remaining_discount,
                )
            )
            remaining_discount -= discount_part
            remaining_base -= calc["subtotal"]
            tax_type = raw.get("tax_type", "10")
            if tax_type == "10":
                taxable -= discount_part
                rate = Decimal(str(raw.get("igv_rate") or 0))
                adjusted_subtotal = calc["subtotal"] - discount_part
                adjusted_igv = money(adjusted_subtotal * rate / Decimal("100"))
                igv_total += adjusted_igv - calc["igv_amount"]
            elif tax_type == "20":
                exempt -= discount_part
            elif tax_type == "30":
                unaffected -= discount_part
            elif tax_type == "40":
                export -= discount_part

            calc["global_discount_amount"] = discount_part
            calc["subtotal"] -= discount_part
            calc["igv_amount"] = adjusted_igv if tax_type == "10" else calc["igv_amount"]
            calc["total"] = money(calc["subtotal"] + calc["igv_amount"])

    subtotal = taxable + exempt + unaffected + export
    total = money(subtotal + igv_total)
    if not global_discount_before_tax and not global_discount_from_total:
        if global_discount > total:
            raise ValueError("El descuento general no puede superar el total del documento.")
        total -= global_discount
        eligible = [calc for calc in calculated if calc["total"] > 0]
        remaining_discount = global_discount
        remaining_total = sum((calc["total"] for calc in eligible), Decimal("0"))
        for index, calc in enumerate(eligible):
            discount_part = (
                remaining_discount
                if index == len(eligible) - 1
                else min(money(remaining_discount * calc["total"] / remaining_total), remaining_discount)
            )
            calc["global_discount_amount"] = discount_part
            calc["total"] -= discount_part
            remaining_discount -= discount_part
            remaining_total -= calc["total"] + discount_part
    total_discount += global_discount
    return {
        "subtotal": subtotal,
        "taxable_amount": taxable,
        "exempt_amount": exempt,
        "unaffected_amount": unaffected,
        "export_amount": export,
        "free_amount": free,
        "igv_total": igv_total,
        "total_discount": total_discount,
        "total": total,
    }


def _validate_sales_document_input(store_id, customer, document_type, series, lines) -> None:
    if not store_id:
        raise ValueError("La sucursal es obligatoria.")
    if customer is None:
        raise ValueError("El cliente es obligatorio.")
    if not document_type:
        raise ValueError("El tipo de documento es obligatorio.")
    if not isinstance(document_type, DocumentType):
        document_type = DocumentType.objects.get(code=document_type)
    require_enabled_document_type(store_id, document_type, "SALES")
    if series is None:
        raise ValueError("La serie es obligatoria.")
    if str(series.store_id) != str(store_id) or series.document_type_id != document_type.id:
        raise ValueError("La serie no corresponde a la sucursal y tipo de documento.")
    if str(customer.company_id) != str(series.company_id):
        raise ValueError("El cliente no pertenece a la empresa activa.")
    if not lines:
        raise ValueError("El documento debe tener al menos una línea.")
    return document_type


def _replace_sales_document_lines(document: SalesDocument, lines, calculated_lines) -> None:
    document.lines.all().delete()
    for raw, calc in zip(lines, calculated_lines):
        SalesDocumentLine.objects.create(
            sales_document=document,
            product=raw["product"],
            description=raw.get("description", ""),
            quantity=raw["quantity"],
            unit_price=raw["unit_price"],
            unit=raw["unit"], unit_code=raw["unit_code"],
            conversion_factor=raw["conversion_factor"], stock_quantity=raw["stock_quantity"],
            discount_amount=raw.get("discount_amount", Decimal("0")),
            global_discount_amount=calc.get("global_discount_amount", Decimal("0")),
            tax_type=raw.get("tax_type", "10"),
            igv_rate=raw.get("igv_rate", Decimal("0")),
            sunat_product_code=raw.get("sunat_product_code", ""),
            product_code=raw.get("product_code", ""),
            memo=raw.get("memo", ""),
            subtotal=calc["subtotal"],
            igv_amount=calc["igv_amount"],
            total=calc["total"],
        )


def _inventory_lines_for_document(document: SalesDocument) -> list[dict]:
    from .delivery_services import inventory_lines_for_document
    return inventory_lines_for_document(document)


def _audit_sales_document(document, action: str, user=None, **metadata) -> None:
    AuditLog.objects.create(
        user=user,
        action=action,
        entity="SalesDocument",
        entity_id=str(document.pk),
        meta_data={
            "store_id": str(document.store_id) if document.store_id else None,
            "document_type": document.document_type.code,
            "status": document.status,
            "series": document.series_code,
            "number": document.number,
            **metadata,
        },
    )


@transaction.atomic
def reschedule_delivery(*, document_id, company_id, store_id, user, expected_date):
    from apps.inventory.reservation_services import _document
    from .delivery_selectors import can_dispatch, delivery_summary

    document = _document(document_id, company_id, store_id, user)
    if not can_dispatch(document, delivery_summary(document)):
        raise ValueError("Solo se pueden reprogramar entregas pendientes.")
    if expected_date < max(timezone.localdate(), timezone.localtime(document.issue_date).date()):
        raise ValueError("La fecha prevista debe ser igual o posterior a hoy y a la emisión.")
    previous = document.expected_delivery_date
    if previous == expected_date:
        return
    document.expected_delivery_date = expected_date
    document.save(update_fields=["expected_delivery_date"])
    _audit_sales_document(document, "RESCHEDULE_DELIVERY", user,
                          previous_date=previous.isoformat() if previous else None,
                          expected_date=expected_date.isoformat())


def _validate_stock_for_sale(document: SalesDocument, lines: list[dict]) -> None:
    from .delivery_services import validate_stock_for_sale
    validate_stock_for_sale(document, lines)


def _register_sale_inventory_exit(document: SalesDocument, created_by=None, transport=None):
    from .delivery_services import deliver_immediate_sale
    delivery = deliver_immediate_sale(document.pk, delivered_by=created_by, transport=transport)
    return delivery.movement if delivery else None


def _register_sale_inventory_reversal(document: SalesDocument, created_by=None):
    original = document.inventory_movements.filter(
        origin=MovementOrigin.SALE, reversal_of__isnull=True
    ).first()
    if original is None:
        return None
    return _reverse_sale_exit(document, original, created_by)


def _reverse_sale_exit(document, original, created_by, *, reason="Anulación de venta"):
    if hasattr(original, "reversal"):
        return original.reversal

    lines = [
        {
            "product_id": detail.product_id,
            "quantity": detail.stock_quantity,
            "unit_price": detail.unit_price,
        }
        for detail in original.details.all()
    ]
    movement = register_entry(
        store_id=str(document.store_id),
        warehouse_id=str(original.warehouse_id),
        date=timezone.now(),
        lines=lines,
        created_by=created_by or document.created_by,
        origin=MovementOrigin.SALE_REVERSAL,
        sales_document=document,
        reversal_of=original,
        customer=document.customer,
        document_type=document.document_type,
        series=document.series_code,
        number=document.number,
        reference_doc=str(document.pk),
        reason=reason,
        description=f"Reversión de {document.series_code}-{document.number}",
    )
    original_amounts = {row.product_id: row.stock_quantity for row in original.details.all()}
    returned_amounts = {row.product_id: row.stock_quantity for row in movement.details.all()}
    if original_amounts != returned_amounts or len(original_amounts) != original.details.count():
        raise ValueError("La entrada no coincide con las cantidades físicas originales.")
    return confirm_movement(movement, confirmed_by=created_by or document.created_by)


@transaction.atomic
def create_sales_document_draft(
    store_id: str,
    customer,
    document_type: str,
    series: DocumentSeries,
    lines: list[dict],
    sale_order=None,
    created_by=None,
    **kwargs,
) -> SalesDocument:
    """
    Crea un comprobante en estado DRAFT y reserva inmediatamente su correlativo.
    lines: misma estructura que create_quotation.
    """
    if kwargs.get("delivery_mode", "IMMEDIATE") not in ("IMMEDIATE", "DEFERRED"):
        raise ValueError("Modalidad de entrega inválida.")
    kwargs["logistics_managed"] = True
    document_type = _validate_sales_document_input(store_id, customer, document_type, series, lines)
    if kwargs.get("fulfillment_method", "PICKUP") != "PICKUP":
        from .tracking_services import require_shipping
        require_shipping(Store.objects.get(pk=store_id).company_id, kwargs["fulfillment_method"])
    kwargs["issue_date"] = _normalize_document_issue_date(kwargs.get("issue_date"))
    if not kwargs.get("register_inventory_movement", False):
        kwargs["warehouse"] = None
    lines = _normalize_lines_uom(lines)
    calculated_lines = [_calculate_line(line) for line in lines]
    global_discount_from_total = kwargs.pop("global_discount_from_total", False)
    line_discount_from_total = kwargs.pop("line_discount_from_total", False)
    totals = _calc_sales_document_totals(
        lines,
        calculated_lines,
        kwargs.get("global_discount_amount", 0),
        kwargs.get("global_discount_before_tax", False),
        global_discount_from_total,
        line_discount_from_total,
    )
    requested_number = kwargs.pop("number", None)
    series, number = _reserve_sales_document_number(series, requested_number)

    sales_document = SalesDocument.objects.create(
        store_id=store_id,
        document_type=document_type,
        status="DRAFT",
        customer=customer,
        customer_document_type=customer.document_type,
        customer_document_number=customer.document_number,
        customer_legal_name=customer.legal_name,
        customer_address=getattr(customer, "address", ""),
        customer_ubigeo=getattr(customer, "ubigeo", ""),
        series=series,
        series_code=series.series,
        number=number,
        sale_order=sale_order,
        created_by=created_by,
        **{k: v for k, v in {**totals, **kwargs}.items()},
    )
    _replace_sales_document_lines(sales_document, lines, calculated_lines)
    _audit_sales_document(sales_document, "CREATE", created_by)
    return sales_document


@transaction.atomic
def copy_sales_document(sales_document_id, copied_by=None) -> SalesDocument:
    """Copia un documento como borrador con un correlativo nuevo."""
    source = (
        SalesDocument.objects.select_for_update(of=("self",))
        .select_related("customer", "document_type", "series")
        .prefetch_related("lines__product")
        .get(pk=sales_document_id)
    )
    if source.customer is None:
        raise ValueError("No se puede copiar un documento cuyo cliente fue eliminado.")
    if source.series is None or not source.series.active:
        raise ValueError("No se puede copiar el documento porque su serie no está activa.")

    lines = [
        {
            "product": line.product,
            "description": line.description,
            "quantity": line.quantity,
            "unit_price": line.unit_price,
            "unit": line.unit_id,
            "unit_code": line.unit_code,
            "discount_amount": line.discount_amount,
            "tax_type": line.tax_type,
            "igv_rate": line.igv_rate,
            "sunat_product_code": line.sunat_product_code,
            "product_code": line.product_code,
            "memo": line.memo,
        }
        for line in source.lines.all()
    ]
    copied = create_sales_document_draft(
        store_id=str(source.store_id),
        customer=source.customer,
        document_type=source.document_type,
        series=source.series,
        lines=lines,
        created_by=copied_by,
        issue_date=timezone.now(),
        due_date=source.due_date,
        currency=source.currency,
        exchange_rate=source.exchange_rate,
        global_discount_amount=source.global_discount_amount,
        global_discount_before_tax=source.global_discount_before_tax,
        payment_method=source.payment_method,
        means_of_payment=source.means_of_payment,
        seller=source.seller,
        price_list=source.price_list,
        register_inventory_movement=source.register_inventory_movement,
        warehouse=source.warehouse,
        notes=source.notes,
        internal_reference=source.internal_reference,
    )
    _audit_sales_document(
        copied, "COPY", copied_by, source_document_id=str(source.pk)
    )
    return copied


@transaction.atomic
def delete_sales_document_draft(sales_document_id, deleted_by=None) -> None:
    """Elimina únicamente documentos que todavía se encuentran en borrador."""
    document = SalesDocument.objects.select_for_update().get(pk=sales_document_id)
    if document.lines.filter(reservations__isnull=False).exists():
        raise ValueError("El historial de reservas impide eliminar el documento.")
    if document.status != "DRAFT":
        raise ValueError("Solo se pueden eliminar documentos en Borrador.")
    _audit_sales_document(document, "DELETE", deleted_by)
    document.delete()


@transaction.atomic
def create_document_from_quotation(
    quotation_id,
    *,
    document_type: str,
    series: DocumentSeries,
    created_by=None,
    register_inventory_movement=True,
    warehouse=None,
) -> SalesDocument:
    """Convierte una cotización aprobada en un único borrador de venta."""
    if not isinstance(document_type, DocumentType):
        document_type = DocumentType.objects.get(code=document_type)
    quotation = SalesQuotation.objects.select_for_update().get(pk=quotation_id)
    if quotation.status != "APPROVED":
        raise ValueError("Solo se pueden convertir cotizaciones aprobadas.")
    if SalesDocument.objects.filter(source_quotation=quotation).exists():
        raise ValueError("La cotización ya fue convertida en un documento de venta.")
    if quotation.store_id is None:
        raise ValueError("La cotización no tiene una sucursal válida.")
    if (
        not series.active
        or series.document_type_id != document_type.id
        or series.company_id != quotation.store.company_id
        or series.store_id != quotation.store_id
    ):
        raise ValueError("La serie no corresponde a la cotización y tipo seleccionados.")
    if register_inventory_movement and warehouse is None:
        raise ValueError("Debe seleccionar un almacén para registrar el movimiento.")
    if warehouse is not None and warehouse.store_id != quotation.store_id:
        raise ValueError("El almacén no pertenece a la sucursal de la cotización.")

    lines = [
        {
            "product": line.product,
            "description": line.description,
            "quantity": line.quantity,
            "unit_price": line.unit_price,
            "unit": line.unit_id,
            "unit_code": line.unit_code,
            "discount_amount": line.discount_amount,
            "tax_type": line.tax_type,
            "igv_rate": line.igv_rate,
            "sunat_product_code": line.sunat_product_code,
            "product_code": line.product_code,
            "memo": line.memo,
        }
        for line in quotation.lines.select_related("product")
    ]
    document = create_sales_document_draft(
        store_id=str(quotation.store_id),
        customer=quotation.customer,
        document_type=document_type,
        series=series,
        lines=lines,
        created_by=created_by,
        issue_date=timezone.now(),
        currency=quotation.currency,
        price_list=quotation.price_list,
        exchange_rate=quotation.exchange_rate,
        payment_method=quotation.payment_method,
        means_of_payment=quotation.means_of_payment,
        notes=quotation.notes,
        internal_reference=quotation.internal_reference,
        source_quotation=quotation,
        register_inventory_movement=register_inventory_movement,
        warehouse=warehouse,
    )
    _audit_sales_document(
        document,
        "CREATE_FROM_QUOTATION",
        created_by,
        source_quotation_id=str(quotation.pk),
    )
    return document


@transaction.atomic
def update_sales_document_draft(
    sales_document_id, *, customer, series, lines, updated_by=None, **kwargs
) -> SalesDocument:
    """Actualiza cabecera y líneas, exclusivamente mientras el documento sea borrador."""
    document = SalesDocument.objects.select_for_update().get(pk=sales_document_id)
    if document.lines.filter(reservations__isnull=False).exists():
        raise ValueError("El documento tiene historial de reservas; no se reemplazan sus lineas.")
    if document.status != "DRAFT":
        raise ValueError("Solo se pueden editar documentos en Borrador.")

    if kwargs.get("delivery_mode", document.delivery_mode) not in ("IMMEDIATE", "DEFERRED"):
        raise ValueError("Modalidad de entrega inválida.")
    if hasattr(document, "pos_transaction") and (
        kwargs.get("delivery_mode", document.delivery_mode) == "DEFERRED"
        or kwargs.get("fulfillment_method", document.fulfillment_method) != "PICKUP"
    ):
        raise ValueError("El POS solo admite entrega inmediata.")
    kwargs.pop("logistics_managed", None)
    store_id = kwargs.get("store_id", document.store_id)
    method = kwargs.get("fulfillment_method", document.fulfillment_method)
    if method != "PICKUP":
        from .tracking_services import require_shipping
        require_shipping(Store.objects.get(pk=store_id).company_id, method)
    if "issue_date" in kwargs:
        kwargs["issue_date"] = _normalize_document_issue_date(kwargs["issue_date"])
    if not kwargs.get("register_inventory_movement", document.register_inventory_movement):
        kwargs["warehouse"] = None
    document_type = kwargs.get("document_type", document.document_type)
    document_type = _validate_sales_document_input(store_id, customer, document_type, series, lines)
    lines = _normalize_lines_uom(lines)
    calculated_lines = [_calculate_line(line) for line in lines]
    global_discount_from_total = kwargs.pop("global_discount_from_total", False)
    line_discount_from_total = kwargs.pop("line_discount_from_total", False)
    totals = _calc_sales_document_totals(
        lines,
        calculated_lines,
        kwargs.get("global_discount_amount", 0),
        kwargs.get("global_discount_before_tax", False),
        global_discount_from_total,
        line_discount_from_total,
    )
    requested_number = kwargs.pop("number", None)

    if series.pk != document.series_id:
        series, reserved_number = _reserve_sales_document_number(series)
        document.number = reserved_number
    elif requested_number:
        series, reserved_number = _reserve_sales_document_number(
            series, requested_number, exclude_pk=document.pk
        )
        document.number = reserved_number

    document.customer = customer
    document.customer_document_type = customer.document_type
    document.customer_document_number = customer.document_number
    document.customer_legal_name = customer.legal_name
    document.customer_address = getattr(customer, "address", "")
    document.customer_ubigeo = getattr(customer, "ubigeo", "")
    document.series = series
    document.series_code = series.series
    for field, value in {**kwargs, **totals}.items():
        setattr(document, field, value)
    document.save()
    _replace_sales_document_lines(document, lines, calculated_lines)
    _audit_sales_document(document, "UPDATE", updated_by)
    return document


@transaction.atomic
def issue_sales_document(sales_document_id, issued_by=None, *, transport=None) -> SalesDocument:
    """
    Emite el comprobante usando el correlativo reservado en el borrador.
    Valida unicidad (series + number). Cambia status a ISSUED.
    Si tiene sale_order → la marca INVOICED.
    """
    sales_document = SalesDocument.objects.select_for_update().get(pk=sales_document_id)
    from apps.inventory.reservation_services import active_reservations, allocate_document
    if active_reservations().filter(sales_document_line__sales_document=sales_document).exists():
        raise ValueError("El documento ya tiene reservas activas; no se vuelve a emitir ni reservar.")
    if sales_document.delivery_mode not in ("IMMEDIATE", "DEFERRED"):
        raise ValueError("Modalidad de entrega inválida.")
    if sales_document.status != "DRAFT":
        raise ValueError(
            f"Solo se pueden emitir comprobantes en Borrador. Estado actual: '{sales_document.status}'."
        )
    require_enabled_document_type(sales_document.store_id, sales_document.document_type, "SALES")
    if sales_document.series is None or not sales_document.series.active:
        raise ValueError("La serie documental no está activa.")
    if (
        sales_document.series.store_id != sales_document.store_id
        or sales_document.series.document_type_id != sales_document.document_type_id
    ):
        raise ValueError("La serie no corresponde a la sucursal y tipo del documento.")
    if not sales_document.lines.exists():
        raise ValueError("El documento debe tener al menos una línea para ser emitido.")

    locked_series = DocumentSeries.objects.select_for_update().get(pk=sales_document.series_id)
    if sales_document.number:
        number = int(sales_document.number)
        number_str = f"{number:08d}"
        if number > locked_series.current_number:
            locked_series.current_number = number
            locked_series.save(update_fields=["current_number"])
    else:
        locked_series.current_number += 1
        locked_series.save(update_fields=["current_number"])
        number_str = f"{locked_series.current_number:08d}"

    # Verificar unicidad
    if SalesDocument.objects.filter(
        series=sales_document.series, number=number_str
    ).exclude(pk=sales_document.pk).exists():
        raise ValueError(
            f"Ya existe un comprobante con el número {sales_document.series_code}-{number_str}."
        )

    if sales_document.inventory_movements.exists() or sales_document.deliveries.exists():
        raise ValueError("El borrador contiene evidencia de inventario; requiere revisión antes de emitir.")
    for line in sales_document.lines.select_related("product"):
        line.requires_delivery = line.product.tracks_inventory
        line.save(update_fields=["requires_delivery"])
    if sales_document.fulfillment_method != "PICKUP":
        from .tracking_services import require_shipping
        require_shipping(sales_document.store.company_id, sales_document.fulfillment_method)
        if hasattr(sales_document, "pos_transaction") or not sales_document.register_inventory_movement:
            raise ValueError("El envío requiere una venta con inventario fuera del POS.")
        if not sales_document.delivery_address.strip() or not sales_document.warehouse_id:
            raise ValueError("Indique el destino y almacén del envío.")
        if sales_document.fulfillment_method not in ("OWN_DELIVERY", "THIRD_PARTY"):
            raise ValueError("Método de entrega inválido.")
    if sales_document.delivery_mode == "DEFERRED":
        from uuid import uuid5
        if hasattr(sales_document, "pos_transaction"):
            raise ValueError("El POS solo admite entrega inmediata.")
        needs_delivery = sales_document.lines.filter(requires_delivery=True).exists()
        if sales_document.document_type.code not in ("NV", "01", "03") or (needs_delivery and not sales_document.register_inventory_movement):
            raise ValueError("La entrega pendiente de productos físicos requiere una venta con control de inventario.")
        actor = issued_by or sales_document.created_by
        if actor is None:
            raise ValueError("La entrega pendiente requiere un usuario autorizado.")
        if needs_delivery:
            allocate_document(document_id=sales_document.pk, company_id=sales_document.store.company_id,
                store_id=sales_document.store_id, user=actor, idempotency_key=uuid5(sales_document.pk, "deferred-allocation"),
                reason="Reserva al emitir venta pendiente de entrega")
    sales_document.number = number_str
    sales_document.status = "ISSUED"
    sales_document.logistics_managed = True
    sales_document.save(update_fields=["number", "status", "logistics_managed"])
    inventory_movement = (_register_sale_inventory_exit(sales_document, issued_by, transport)
        if sales_document.delivery_mode == "IMMEDIATE" else None)
    _audit_sales_document(
        sales_document,
        "ISSUE",
        issued_by or sales_document.created_by,
        inventory_movement_id=(
            str(inventory_movement.pk) if inventory_movement is not None else None
        ),
    )

    if sales_document.sale_order_id:
        SaleOrder.objects.filter(pk=sales_document.sale_order_id).update(status="INVOICED")

    return sales_document


@transaction.atomic
def void_sales_document(sales_document_id, reason: str = "", voided_by=None, *,
                        physical_return_confirmed=False) -> SalesDocument:
    """Anula un comprobante ISSUED."""
    sales_document = SalesDocument.objects.select_for_update().get(pk=sales_document_id)
    if sales_document.status != "ISSUED":
        raise ValueError("Solo se pueden anular comprobantes emitidos.")
    if sales_document.delivery_mode == "DEFERRED":
        from uuid import uuid5
        from apps.inventory.reservation_services import active_reservations, release_reservations
        if sales_document.inventory_movements.filter(sales_delivery__isnull=True, reversal_of__isnull=True).exists():
            raise ValueError("La venta tiene movimientos sin entrega conciliada; requiere revisión antes de anular.")
        reservations = list(active_reservations().filter(sales_document_line__sales_document=sales_document))
        if reservations:
            actor = voided_by or sales_document.created_by
            if actor is None:
                raise ValueError("La anulación requiere un usuario autorizado.")
            release_reservations(document_id=sales_document.pk, company_id=sales_document.store.company_id,
                store_id=sales_document.store_id, user=actor, idempotency_key=uuid5(sales_document.pk, "deferred-void"),
                reason=reason or "Anulación de venta pendiente de entrega",
                quantities={str(row.pk): row.balance for row in reservations})
    reversals = []
    if physical_return_confirmed:
        if (sales_document.delivery_mode != "IMMEDIATE" or sales_document.fulfillment_method != "PICKUP"
                or sales_document.deliveries.exclude(method="PICKUP").exists()):
            raise ValueError("Registre el retorno físico por despacho.")
        from .tracking_access import writing_tracking
        with writing_tracking():
            reversal = _register_sale_inventory_reversal(sales_document, voided_by)
        if reversal:
            reversals.append(reversal)
            from .tracking_services import record_counter_return
            record_counter_return(sales_document, reversal, voided_by, reason)
    sales_document.status = "VOIDED"
    if reason:
        sales_document.notes = (sales_document.notes + "\n" + reason).strip()
    sales_document.save(update_fields=["status", "notes"])
    _audit_sales_document(
        sales_document,
        "VOID",
        voided_by or sales_document.created_by,
        reason=reason,
        inventory_reversal_id=str(reversals[0].pk) if reversals else None,
        inventory_reversal_ids=[str(row.pk) for row in reversals],
    )
    return sales_document


@transaction.atomic
def cancel_sales_document(sales_document_id, cancelled_by=None) -> SalesDocument:
    """Cancela un comprobante DRAFT."""
    sales_document = SalesDocument.objects.select_for_update().get(pk=sales_document_id)
    from apps.inventory.reservation_services import active_reservations
    if active_reservations().filter(sales_document_line__sales_document=sales_document).exists():
        raise ValueError("Debe liberar explicitamente las reservas antes de cancelar el borrador.")
    if sales_document.inventory_movements.exists():
        raise ValueError("Un borrador con movimientos físicos requiere conciliación; no se cancela implícitamente.")
    if sales_document.status != "DRAFT":
        raise ValueError("Solo se pueden cancelar comprobantes en Borrador.")
    sales_document.status = "CANCELLED"
    sales_document.save(update_fields=["status"])
    _audit_sales_document(
        sales_document, "CANCEL", cancelled_by or sales_document.created_by
    )
    return sales_document


@transaction.atomic
def create_credit_note(
    sales_document_id,
    reason_code: str,
    reason_description: str,
    series: DocumentSeries,
    lines: list[dict] | None = None,
    global_discount_amount=None,
    created_by=None,
) -> SalesDocument:
    """
    Crea una nota de crédito (tipo 07) referenciando el comprobante original.
    Si no se pasan líneas, copia todas las del comprobante original.
    """
    original = SalesDocument.objects.select_related("customer", "store").get(pk=sales_document_id)
    if original.status != "ISSUED":
        raise ValueError("Solo se puede generar nota de crédito de comprobantes emitidos.")
    if (
        not series.active
        or series.document_type.code != "07"
        or series.company_id != original.store.company_id
        or series.store_id != original.store_id
    ):
        raise ValueError("La serie de nota de crédito no corresponde al documento original.")

    copies_full_document = lines is None
    if copies_full_document:
        lines = [
            {
                "product": line.product,
                "description": line.description,
                "quantity": line.quantity,
                "unit_price": line.unit_price,
                "unit": line.unit_id,
                "unit_code": line.unit_code,
                "discount_amount": line.discount_amount,
                "tax_type": line.tax_type,
                "igv_rate": line.igv_rate,
                "sunat_product_code": line.sunat_product_code,
                "product_code": line.product_code,
                "memo": line.memo,
            }
            for line in original.lines.all()
        ]
    note_global_discount = (
        original.global_discount_amount
        if copies_full_document and global_discount_amount is None
        else Decimal(str(global_discount_amount or 0)).quantize(Decimal("0.01"))
    )

    note = create_sales_document_draft(
        store_id=str(original.store_id) if original.store_id else None,
        customer=original.customer,
        document_type=DocumentType.objects.get(code="07"),
        series=series,
        lines=lines,
        created_by=created_by,
        issue_date=timezone.now(),
        currency=original.currency,
        global_discount_amount=note_global_discount,
        global_discount_before_tax=original.global_discount_before_tax,
        reference_document=original,
        reference_series=original.series_code,
        reference_number=original.number,
        note_reason_code=reason_code,
        note_reason_description=reason_description,
        register_inventory_movement=False,
    )
    _audit_sales_document(
        note,
        "CREATE_CREDIT_NOTE",
        created_by,
        reference_document_id=str(original.pk),
        reason_code=reason_code,
    )
    return note


@transaction.atomic
def create_debit_note(
    sales_document_id,
    reason_code: str,
    reason_description: str,
    series: DocumentSeries,
    lines: list[dict],
    internal_reference: str = "",
    created_by=None,
) -> SalesDocument:
    """Crea una nota de débito por cargos adicionales, sin movimiento de stock."""
    original = SalesDocument.objects.select_related("customer", "store").get(
        pk=sales_document_id
    )
    if original.status != "ISSUED" or original.document_type.code not in {"01", "03"}:
        raise ValueError("La nota de débito requiere una factura o boleta emitida.")
    if (
        not series.active
        or series.document_type.code != "08"
        or series.company_id != original.store.company_id
        or series.store_id != original.store_id
    ):
        raise ValueError("La serie de nota de débito no corresponde al documento original.")
    if not lines:
        raise ValueError("La nota de débito requiere al menos un cargo adicional.")

    note = create_sales_document_draft(
        store_id=str(original.store_id),
        customer=original.customer,
        document_type=DocumentType.objects.get(code="08"),
        series=series,
        lines=lines,
        created_by=created_by,
        issue_date=timezone.now(),
        currency=original.currency,
        reference_document=original,
        reference_series=original.series_code,
        reference_number=original.number,
        note_reason_code=reason_code,
        note_reason_description=reason_description,
        internal_reference=internal_reference,
        register_inventory_movement=False,
    )
    _audit_sales_document(
        note,
        "CREATE_DEBIT_NOTE",
        created_by,
        reference_document_id=str(original.pk),
        reason_code=reason_code,
    )
    return note
