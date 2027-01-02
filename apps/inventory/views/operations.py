"""
inventory/views/operations.py — Vistas de movimientos de stock y consulta de stock.
"""
from functools import wraps
from uuid import UUID, uuid4

from django.contrib import messages
from django.core import signing
from django.core.paginator import Paginator
from django.db.models import CharField, Q, Value
from django.db.models.functions import Coalesce
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.html import format_html
from django.utils import timezone
from apps.core.list_filters import read_list_filters, sort_queryset
from apps.partners.models import Customer, Supplier

from ..forms import MovementDetailEditFormSet, MovementDetailFormSet, MovementHeaderForm, MovementTransferForm
from ..models import Brand, Category, Movement, MovementType, Unit
from ..selectors import (
    get_movement_detail,
    get_movements_for_store,
    get_stock_by_warehouse,
    get_warehouses_for_store,
    search_movements,
    search_products,
)
from ..services import confirm_movement, register_adjustment, register_entry, register_exit, register_transfer
from ..services import delete_movement, register_manual_movement, update_movement


MOVEMENT_SORTS = {
    "created": "created_at",
    "date": ("date", "created_at"),
    "code": ("operation_year", "operation_number"),
    "type": "type",
    "warehouse": "_sort_warehouse",
    "operation": "reason",
    "partner": "_sort_partner",
    "document": ("_sort_document", "series", "number"),
    "status": "status",
}

MOVEMENT_DECIMAL_PLACES = 3


def _movement_decimal(value):
    """Render editable movement values with the precision accepted by forms."""
    return format(value, f".{MOVEMENT_DECIMAL_PLACES}f")

STOCK_SORTS = {
    "warehouse": "warehouse__name",
    "sku": "product__sku",
    "product": "product__name",
    "unit": ("product__unit__code", "product__unit__name"),
    "quantity": "quantity",
}


def _require_auth(request):
    if not request.user.is_authenticated:
        return redirect("login")
    return None


def _get_store_id(request):
    return getattr(request, "active_store_id", None) or request.session.get("active_store_id")


def _get_company_id(request):
    return getattr(request, "active_company_id", None) or request.session.get("active_company_id")


def _require_active_store(request):
    store_id = _get_store_id(request)
    if not store_id:
        messages.error(request, "Debes seleccionar una sucursal activa para registrar movimientos.")
        return None, redirect("select_company")
    return store_id, None


def _manual_submission(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        store_id = _get_store_id(request)
        if not request.user.is_authenticated or not store_id:
            return view(request, *args, **kwargs)

        identity = [str(request.user.pk), str(store_id), view.__name__, str(kwargs.get("pk", ""))]
        token = request.POST.get("movement_submission", "") if request.method == "POST" else ""
        salt = "inventory.manual-movement"
        request.manual_movement_id = None
        if token:
            try:
                payload = signing.loads(token, salt=salt, max_age=86400)
                if payload["context"] != identity:
                    raise ValueError
                request.manual_movement_id = UUID(payload["id"])
            except (signing.BadSignature, ValueError, KeyError, TypeError):
                return HttpResponseBadRequest("La solicitud venció o no corresponde a este formulario. Abre un formulario nuevo.")
        request.manual_movement_token = token or signing.dumps({"id": str(uuid4()), "context": identity}, salt=salt)
        try:
            return view(request, *args, **kwargs)
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect("inventory:movement_list")
    return wrapped


def _register_manual(request, register, **kwargs):
    return register_manual_movement(request.manual_movement_id, register, **kwargs)


def _paginate(request, qs, per_page: int = 25):
    return Paginator(qs, per_page).get_page(request.GET.get("page", 1))


def _movement_reference(movement, *, link=True):
    """Safe, human-readable movement identity for flash messages."""
    label = f"{movement.get_type_display()} {movement.operation_code}"
    if not link:
        return format_html("<strong>{}</strong>", label)
    return format_html(
        '<a href="{}"><strong>{}</strong></a>',
        reverse("inventory:movement_detail", args=[movement.pk]),
        label,
    )

def _parse_lines(formset, movement=None):
    """Extrae líneas válidas del formset de detalles."""
    lines = []
    existing = {detail.pk: detail for detail in movement.details.all()} if movement else {}
    for f in formset:
        if f.is_valid() and f.cleaned_data and not f.cleaned_data.get("DELETE", False):
            line = {
                "product_id": f.cleaned_data["product"].pk,
                "unit_id": f.cleaned_data.get("unit"),
                "quantity": f.cleaned_data["quantity"],
                "physical_quantity": f.cleaned_data.get("quantity"),
                "location_id": f.cleaned_data.get("location") or None,
            }
            detail = existing.pop(f.cleaned_data.get("detail_id"), None)
            if detail and detail.product_id == line["product_id"] and detail.unit_id == (line["unit_id"] or detail.product.unit_id):
                line.update(unit_price=detail.unit_price, cost_source=detail.cost_source)
            lines.append(line)
    return lines

def stock_report(request):
    r = _require_auth(request)
    if r:
        return r
    store_id = _get_store_id(request)
    warehouses = get_warehouses_for_store(store_id, active_only=True) if store_id else []
    company_id = _get_company_id(request)
    categories = list(
        Category.objects.filter(company_id=company_id).order_by("name")
    ) if company_id else []
    brands = list(
        Brand.objects.filter(company_id=company_id).order_by("name")
    ) if company_id else []
    selected_warehouse = request.GET.get("warehouse", "")
    selected_category = request.GET.get("category", "")
    selected_brand = request.GET.get("brand", "")
    if selected_category not in {str(category.pk) for category in categories}:
        selected_category = ""
    if selected_brand not in {str(brand.pk) for brand in brands}:
        selected_brand = ""
    search_query = request.GET.get("q", "").strip()
    stocks = get_stock_by_warehouse(store_id)
    if selected_warehouse:
        stocks = stocks.filter(warehouse_id=selected_warehouse)
    if selected_category:
        stocks = stocks.filter(product__category_id=selected_category)
    if selected_brand:
        stocks = stocks.filter(product__brand_id=selected_brand)
    if search_query:
        matching_product_ids = search_products(
            search_query,
            company_id=_get_company_id(request),
            active_only=False,
        ).values("pk")
        stocks = stocks.filter(product_id__in=matching_product_ids)
    stocks, table_sort = sort_queryset(
        request, stocks, STOCK_SORTS, default=("warehouse", "asc")
    )

    return render(request, "inventory/stock_report.html", {
        "stocks": stocks,
        "table_sort": table_sort,
        "warehouses": warehouses,
        "categories": categories,
        "brands": brands,
        "selected_warehouse": selected_warehouse,
        "selected_category": selected_category,
        "selected_brand": selected_brand,
        "q": search_query,
        "total": stocks.count(),
    })

def movement_list(request):
    r = _require_auth(request)
    if r:
        return r
    store_id = _get_store_id(request)
    filters = read_list_filters(request)
    query = filters["q"]
    movement_type = request.GET.get("type", "")
    warehouse = request.GET.get("warehouse", "")
    filters["advanced_filters_active"] = (
        filters["advanced_filters_active"] or bool(movement_type or warehouse)
    )
    qs = search_movements(
        store_id, query, movement_type or None,
        status=filters["status"] or None,
        date_from=filters["date_from_value"], date_to=filters["date_to_value"],
        created_from=filters["created_from_value"], created_to=filters["created_to_value"],
        series=filters["series"] or None, number=filters["number"] or None,
        party=filters["party"] or None,
        supplier_id=filters["supplier_id_value"],
        customer_id=filters["customer_id_value"],
        warehouse=warehouse or None,
    ) if store_id else Movement.objects.none()
    qs = qs.annotate(
        _sort_warehouse=Coalesce(
            "warehouse__name", "warehouse_origin__name", Value(""),
            output_field=CharField(),
        ),
        _sort_partner=Coalesce(
            "supplier__name", "customer__legal_name", Value("OTROS"),
            output_field=CharField(),
        ),
        _sort_document=Coalesce(
            "document_type__name", "document_type__code", Value("OTROS"),
            output_field=CharField(),
        ),
    )
    qs, table_sort = sort_queryset(
        request, qs, MOVEMENT_SORTS, default=("date", "desc")
    )
    page_obj = Paginator(qs, 80).get_page(request.GET.get("page"))
    selected_supplier = Supplier.objects.filter(
        pk=filters["supplier_id_value"], company_id=_get_company_id(request)
    ).first() if filters["supplier_id_value"] else None
    selected_customer = Customer.objects.filter(
        pk=filters["customer_id_value"], company_id=_get_company_id(request)
    ).first() if filters["customer_id_value"] else None

    return render(request, "inventory/movement_list.html", {
        "page_obj": page_obj,
        "table_sort": table_sort,
        "query": query,
        "movement_type": movement_type,
        "type_choices": Movement.MOVEMENT_TYPES,
        "status_choices": Movement.STATUS_CHOICES,
        "warehouse": warehouse,
        "warehouses": get_warehouses_for_store(store_id, active_only=True) if store_id else [],
        "selected_supplier": selected_supplier,
        "selected_customer": selected_customer,
        "list_filters": filters,
        "filter_search_placeholder": "Documento, operación, cliente o proveedor",
        "filter_date_label": "Fechas de movimiento",
        "filter_collapse_id": "movementAdvancedFilters",
        "filter_advanced_template": "inventory/partials/movement_list_filters.html",
        "filter_reset_url": reverse("inventory:movement_list"),
    })


def movement_detail(request, pk):
    r = _require_auth(request)
    if r:
        return r
    try:
        movement = get_movement_detail(pk)
    except Movement.DoesNotExist:
        from django.http import Http404
        raise Http404
    # A purchase may create this entry directly or reconcile it afterwards.
    from apps.purchases.models import PurchaseDocument

    related_purchase_documents = PurchaseDocument.objects.filter(
        Q(pk=movement.purchase_document_id)
        | Q(lines__receipt_matches__movement_detail__movement=movement)
    ).select_related("document_type", "supplier").distinct().order_by("-issue_date", "-created_at")
    return render(request, "inventory/movement_detail.html", {
        "movement": movement,
        "related_purchase_documents": related_purchase_documents,
    })


def _get_movement_for_store_or_404(pk, store_id):
    return get_object_or_404(
        Movement.objects.prefetch_related("details__product__unit"),
        pk=pk,
        store_id=store_id,
    )


def _movement_forms(request, store_id, movement, company_id=None):
    initial_lines = [
        {
            "product":      d.product_id,
            "detail_id": d.pk,
            "product_name": d.product.name,
            "product_sku":  d.product.sku,
            "unit":          d.unit_id or d.product.unit_id,
            "product_unit_id": d.unit_id or d.product.unit_id,
            "product_unit": d.unit_code,
            "base_unit_id": str(d.product.unit_id),
            "base_unit_code": d.product.unit.code,
            "product_units": d.product.unit_conversions.filter(active=True).select_related("unit"),
            "quantity": _movement_decimal(
                (d.physical_quantity / d.conversion_factor)
                if movement.type == MovementType.ADJUSTMENT and d.physical_quantity is not None
                else d.quantity
            ),
        }
        for d in movement.details.all()
    ]

    if movement.type == MovementType.TRANSFER:
        form = MovementTransferForm(request.POST or None, store_id=store_id, instance=movement)
    else:
        form = MovementHeaderForm(
            request.POST or None,
            store_id=store_id,
            company_id=company_id,
            movement_type=movement.type,
            instance=movement,
        )

    form_kwargs = {
        "company_id": company_id,
        "allow_zero": movement.type == MovementType.ADJUSTMENT,
    }
    formset = MovementDetailEditFormSet(
        request.POST or None, initial=initial_lines, prefix="lines", form_kwargs=form_kwargs
    )
    return form, formset


def movement_edit(request, pk):
    r = _require_auth(request)
    if r:
        return r

    store_id = _get_store_id(request)
    movement = _get_movement_for_store_or_404(pk, store_id)

    if movement.is_locked_for_changes:
        messages.error(request, movement.lock_reason or "Movimiento bloqueado para edición.")
        return redirect("inventory:movement_list")

    company_id = _get_company_id(request)
    form, formset = _movement_forms(request, store_id, movement, company_id=company_id)

    if request.method == "POST" and form.is_valid() and formset.is_valid():
        lines = _parse_lines(formset, movement=movement)
        if not lines:
            messages.error(request, "Debe agregar al menos un producto.")
        else:
            cd = form.cleaned_data
            update_data = {
                "date": cd["date"],
                "reason": cd.get("reason", ""),
                "reference_doc": cd.get("reference_doc", ""),
                "description": cd.get("description", ""),
                "series": cd.get("series", ""),
                "number": cd.get("number", ""),
            }

            if movement.type == MovementType.TRANSFER:
                update_data.update({
                    "warehouse": None,
                    "warehouse_origin": cd["warehouse_origin"],
                    "warehouse_dest": cd["warehouse_dest"],
                    "supplier": None,
                    "customer": None,
                    "document_type": None,
                    "carrier": None,
                })
            elif movement.type == MovementType.ENTRY:
                update_data.update({
                    "warehouse": cd["warehouse"],
                    "warehouse_origin": None,
                    "warehouse_dest": None,
                    "supplier": cd.get("supplier"),
                    "customer": None,
                    "document_type": cd.get("document_type"),
                    "carrier": cd.get("carrier"),
                })
            elif movement.type == MovementType.EXIT:
                update_data.update({
                    "warehouse": cd["warehouse"],
                    "warehouse_origin": None,
                    "warehouse_dest": None,
                    "supplier": None,
                    "customer": cd.get("customer"),
                    "document_type": cd.get("document_type"),
                    "carrier": cd.get("carrier"),
                })
            elif movement.type == MovementType.ADJUSTMENT:
                update_data.update({
                    "warehouse": cd["warehouse"],
                    "warehouse_origin": None,
                    "warehouse_dest": None,
                    "supplier": None,
                    "customer": None,
                    "document_type": None,
                    "carrier": None,
                    "series": "",
                    "number": "",
                })

            try:
                update_movement(movement, lines=lines, updated_by=request.user, **update_data)
            except ValueError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, format_html("Movimiento actualizado: {}.", _movement_reference(movement)))
                return redirect("inventory:movement_list")

    return render(request, "inventory/movement_form.html", {
        "form": form,
        "formset": formset,
        "title": f"Editar {movement.get_type_display().lower()}",
        "movement_type": movement.type,
        "cancel_url": "inventory:movement_list",
        "is_edit": True,
        "movement": movement,
        "units": Unit.objects.all().order_by("code"),
    })


def movement_delete(request, pk):
    r = _require_auth(request)
    if r:
        return r

    store_id = _get_store_id(request)
    movement = _get_movement_for_store_or_404(pk, store_id)

    if request.method == "POST":
        try:
            delete_movement(movement, deleted_by=request.user)
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect("inventory:movement_list")
        messages.success(request, format_html("Movimiento eliminado: {}.", _movement_reference(movement, link=False)))
        return redirect("inventory:movement_list")

    return render(request, "inventory/confirm_delete.html", {
        "object": movement,
        "cancel_url": "inventory:movement_list",
    })


def movement_confirm(request, pk):
    r = _require_auth(request)
    if r:
        return r
    if request.method != "POST":
        return redirect("inventory:movement_list")

    store_id = _get_store_id(request)
    movement = _get_movement_for_store_or_404(pk, store_id)

    try:
        confirm_movement(movement, confirmed_by=request.user)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, format_html("Movimiento aplicado al stock: {}.", _movement_reference(movement)))

    return redirect("inventory:movement_list")


# ══════════════════════════════════════════════════════════════════════════════
# ENTRY
# ══════════════════════════════════════════════════════════════════════════════

@_manual_submission
def entry_create(request):
    from apps.purchases.selectors import pending_receipts
    from apps.purchases.navigation import document_list_url

    list_url = document_list_url(request)
    from django import forms

    r = _require_auth(request)
    if r:
        return r
    store_id, err = _require_active_store(request)
    if err:
        return err
    company_id = _get_company_id(request)
    documents = pending_receipts(company_id, store_id)
    selected = request.POST.get("purchase") if request.method == "POST" else request.GET.get("purchase")
    document = next((doc for doc in documents if str(doc.pk) == selected), None)
    if selected and not document:
        messages.warning(request, "La compra ya no tiene productos pendientes o no pertenece a esta sucursal.")
        return redirect(list_url or "inventory:entry_create")
    initial_lines = []
    if document:
        for line in document.lines.all():
            product = line.product
            if not product or not product.tracks_inventory or not line.pending_quantity:
                continue
            initial_lines.append({
                "product": product.pk, "product_name": product.name, "product_sku": product.sku,
                "unit": line.unit_id, "product_unit_id": line.unit_id, "product_unit": line.unit_code,
                "base_unit_id": str(product.unit_id), "base_unit_code": product.unit.code,
                "product_units": product.unit_conversions.filter(active=True).select_related("unit"),
                "quantity": _movement_decimal(line.pending_quantity),
            })
    form = MovementHeaderForm(
        request.POST or None, store_id=store_id, company_id=company_id, movement_type=MovementType.ENTRY,
        initial={"date": timezone.localtime().strftime("%Y-%m-%dT%H:%M"), "series": "0000", "number": "0"},
    )
    if document:
        form.instance.supplier = document.supplier
        form.initial.update(supplier=document.supplier_id, warehouse=document.warehouse_id)
    form.fields["purchase"] = forms.ChoiceField(
        required=False, initial=selected, choices=[("", "Entrada sin factura vinculada")] + [
            (str(doc.pk), f"{doc} | {doc.issue_date:%d/%m/%Y}") for doc in documents
        ], widget=forms.Select(attrs={"class": "form-select"}),
    )
    formset = MovementDetailFormSet(
        request.POST or None, prefix="lines", initial=initial_lines,
        form_kwargs={"company_id": company_id} if company_id else {},
    )

    if request.method == "POST" and form.is_valid() and formset.is_valid():
        lines = _parse_lines(formset)
        if not lines:
            messages.error(request, "Debe agregar al menos un producto.")
        else:
            cd = form.cleaned_data
            warehouse = cd.get("warehouse")
            if document and cd.get("supplier") != document.supplier:
                form.add_error(None, "El proveedor debe coincidir con la compra.")
            elif not warehouse:
                form.add_error("warehouse", "Debe seleccionar un almacén.")
            else:
                movement = _register_manual(request, register_entry,
                    purchase_document=document,
                    store_id=store_id,
                    warehouse_id=str(warehouse.pk),
                    date=cd["date"],
                    lines=lines,
                    created_by=request.user,
                    reason=cd.get("reason", ""),
                    reference_doc=cd.get("reference_doc", ""),
                    description=cd.get("description", ""),
                    series=cd.get("series", ""),
                    number=cd.get("number", ""),
                    supplier_id=cd["supplier"].pk if cd.get("supplier") else None,
                    document_type_id=cd["document_type"].pk if cd.get("document_type") else None,
                )
                messages.success(request, format_html("Borrador de entrada guardado: {}.", _movement_reference(movement)))
                return redirect(list_url or "inventory:movement_list")

    return render(request, "inventory/movement_form.html", {
        "form": form,
        "formset": formset,
        "title": "Nueva entrada",
        "receipt_document": document,
        "list_url": list_url,
        "movement_type": MovementType.ENTRY,
        "cancel_url": "inventory:movement_list",
        "units": Unit.objects.all().order_by("code"),
    })


# ══════════════════════════════════════════════════════════════════════════════
# EXIT
# ══════════════════════════════════════════════════════════════════════════════

@_manual_submission
def exit_create(request):
    r = _require_auth(request)
    if r:
        return r
    store_id, err = _require_active_store(request)
    if err:
        return err
    company_id = _get_company_id(request)
    form = MovementHeaderForm(
        request.POST or None, store_id=store_id, company_id=company_id, movement_type=MovementType.EXIT,
        initial={"date": timezone.localtime().strftime("%Y-%m-%dT%H:%M"), "series": "0000", "number": "0"},
    )
    formset = MovementDetailFormSet(
        request.POST or None, prefix="lines",
        form_kwargs={"company_id": company_id} if company_id else {},
    )

    if request.method == "POST" and form.is_valid() and formset.is_valid():
        lines = _parse_lines(formset)
        if not lines:
            messages.error(request, "Debe agregar al menos un producto.")
        else:
            cd = form.cleaned_data
            warehouse = cd.get("warehouse")
            if not warehouse:
                form.add_error("warehouse", "Debe seleccionar un almacén.")
            else:
                movement = _register_manual(request, register_exit,
                    store_id=store_id,
                    warehouse_id=str(warehouse.pk),
                    date=cd["date"],
                    lines=lines,
                    created_by=request.user,
                    reason=cd.get("reason", ""),
                    reference_doc=cd.get("reference_doc", ""),
                    description=cd.get("description", ""),
                    series=cd.get("series", ""),
                    number=cd.get("number", ""),
                    customer_id=cd["customer"].pk if cd.get("customer") else None,
                    document_type_id=cd["document_type"].pk if cd.get("document_type") else None,
                )
                messages.success(request, format_html("Borrador de salida guardado: {}.", _movement_reference(movement)))
                return redirect("inventory:movement_list")

    return render(request, "inventory/movement_form.html", {
        "form": form,
        "formset": formset,
        "title": "Nueva salida",
        "movement_type": MovementType.EXIT,
        "cancel_url": "inventory:movement_list",
        "units": Unit.objects.all().order_by("code"),
    })


# ══════════════════════════════════════════════════════════════════════════════
# TRANSFER
# ══════════════════════════════════════════════════════════════════════════════

@_manual_submission
def transfer_create(request):
    r = _require_auth(request)
    if r:
        return r
    store_id, err = _require_active_store(request)
    if err:
        return err
    company_id = _get_company_id(request)
    form = MovementTransferForm(
        request.POST or None, store_id=store_id,
        initial={"date": timezone.localtime().strftime("%Y-%m-%dT%H:%M")},
    )
    formset = MovementDetailFormSet(
        request.POST or None, prefix="lines",
        form_kwargs={"company_id": company_id} if company_id else {},
    )

    if request.method == "POST" and form.is_valid() and formset.is_valid():
        lines = _parse_lines(formset)
        if not lines:
            messages.error(request, "Debe agregar al menos un producto.")
        else:
            cd = form.cleaned_data
            warehouse_origin = cd.get("warehouse_origin")
            warehouse_dest = cd.get("warehouse_dest")
            if not warehouse_origin:
                form.add_error("warehouse_origin", "Debe seleccionar almacén de origen.")
            if not warehouse_dest:
                form.add_error("warehouse_dest", "Debe seleccionar almacén de destino.")
            if warehouse_origin and warehouse_dest:
                movement = _register_manual(request, register_transfer,
                    store_id=store_id,
                    warehouse_origin_id=str(warehouse_origin.pk),
                    warehouse_dest_id=str(warehouse_dest.pk),
                    date=cd["date"],
                    lines=lines,
                    created_by=request.user,
                    reason=cd.get("reason", ""),
                    reference_doc=cd.get("reference_doc", ""),
                    description=cd.get("description", ""),
                )
                messages.success(request, format_html("Borrador de transferencia guardado: {}.", _movement_reference(movement)))
                return redirect("inventory:movement_list")

    return render(request, "inventory/movement_form.html", {
        "form": form,
        "formset": formset,
        "title": "Nueva transferencia",
        "movement_type": MovementType.TRANSFER,
        "cancel_url": "inventory:movement_list",
        "units": Unit.objects.all().order_by("code"),
    })


# ══════════════════════════════════════════════════════════════════════════════
# ADJUSTMENT
# ══════════════════════════════════════════════════════════════════════════════

@_manual_submission
def adjustment_create(request):
    r = _require_auth(request)
    if r:
        return r
    store_id, err = _require_active_store(request)
    if err:
        return err
    company_id = _get_company_id(request)
    form = MovementHeaderForm(
        request.POST or None,
        store_id=store_id,
        company_id=company_id,
        movement_type=MovementType.ADJUSTMENT,
        initial={"date": timezone.localtime().strftime("%Y-%m-%dT%H:%M"), "reason": "Saldo inicial"},
    )
    formset = MovementDetailFormSet(
        request.POST or None, prefix="lines",
        form_kwargs={
            "company_id": company_id,
            "allow_zero": True,
        },
    )

    if request.method == "POST" and form.is_valid() and formset.is_valid():
        lines = _parse_lines(formset)
        if not lines:
            messages.error(request, "Debe agregar al menos un producto.")
        else:
            cd = form.cleaned_data
            warehouse = cd.get("warehouse")
            if not warehouse:
                form.add_error("warehouse", "Debe seleccionar un almacén.")
            else:
                movement = _register_manual(request, register_adjustment,
                    store_id=store_id,
                    warehouse_id=str(warehouse.pk),
                    date=cd["date"],
                    lines=lines,
                    created_by=request.user,
                    reason=cd.get("reason", ""),
                    reference_doc=cd.get("reference_doc", ""),
                    description=cd.get("description", ""),
                    series="",
                    number="",
                    supplier_id=None,
                    customer_id=None,
                    document_type_id=None,
                    carrier_id=None,
                )
                messages.success(request, format_html("Borrador de ajuste guardado: {}.", _movement_reference(movement)))
                return redirect("inventory:movement_list")

    return render(request, "inventory/movement_form.html", {
        "form": form,
        "formset": formset,
        "title": "Nuevo ajuste",
        "movement_type": MovementType.ADJUSTMENT,
        "cancel_url": "inventory:movement_list",
        "units": Unit.objects.all().order_by("code"),
    })


# ══════════════════════════════════════════════════════════════════════════════
# COPY
# ══════════════════════════════════════════════════════════════════════════════

@_manual_submission
def movement_copy(request, pk):
    r = _require_auth(request)
    if r:
        return r

    store_id, err = _require_active_store(request)
    if err:
        return err
    company_id = _get_company_id(request)

    source = get_object_or_404(
        Movement.objects.prefetch_related("details__product__unit"),
        pk=pk,
        store_id=store_id,
    )

    initial_header = {
        "date": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
        "reason": source.reason,
        "description": source.description,
        "reference_doc": "",
        "series": source.series or "0000",
        "number": source.number or "0",
    }

    if source.type == MovementType.TRANSFER:
        initial_header.update({
            "warehouse_origin": source.warehouse_origin_id,
            "warehouse_dest": source.warehouse_dest_id,
        })
    elif source.type == MovementType.ADJUSTMENT:
        initial_header.update({
            "warehouse": source.warehouse_id,
            "series": "",
            "number": "",
        })
    else:
        initial_header.update({
            "warehouse": source.warehouse_id,
            "supplier": source.supplier_id,
            "customer": source.customer_id,
            "document_type": source.document_type_id,
            "carrier": source.carrier_id,
        })

    initial_lines = [
        {
            "product": d.product_id,
            "product_name": d.product.name,
            "product_sku": d.product.sku,
            "unit": d.unit_id or d.product.unit_id,
            "product_unit_id": d.unit_id or d.product.unit_id,
            "product_unit": d.unit_code,
            "base_unit_id": str(d.product.unit_id),
            "base_unit_code": d.product.unit.code,
            "product_units": d.product.unit_conversions.filter(active=True).select_related("unit"),
            "quantity": _movement_decimal(
                d.physical_quantity / d.conversion_factor
                if source.type == MovementType.ADJUSTMENT and d.physical_quantity is not None
                else d.quantity
            ),
        }
        for d in source.details.all()
    ]

    if source.type == MovementType.TRANSFER:
        form = MovementTransferForm(request.POST or None, store_id=store_id, initial=initial_header)
    else:
        form = MovementHeaderForm(
            request.POST or None,
            store_id=store_id,
            company_id=company_id,
            movement_type=source.type,
            initial=initial_header,
        )

    form_kwargs = {
        "company_id": company_id,
        "allow_zero": source.type == MovementType.ADJUSTMENT,
    }
    formset = MovementDetailFormSet(
        request.POST or None,
        initial=initial_lines,
        prefix="lines",
        form_kwargs=form_kwargs,
    )

    if request.method == "POST" and form.is_valid() and formset.is_valid():
        lines = _parse_lines(formset)
        if not lines:
            messages.error(request, "Debe agregar al menos un producto.")
        else:
            cd = form.cleaned_data
            try:
                if source.type == MovementType.ENTRY:
                    warehouse = cd.get("warehouse")
                    if not warehouse:
                        form.add_error("warehouse", "Debe seleccionar un almacén.")
                    else:
                        movement = _register_manual(request, register_entry,
                            store_id=store_id,
                            warehouse_id=str(warehouse.pk),
                            date=cd["date"],
                            lines=lines,
                            created_by=request.user,
                            reason=cd.get("reason", ""),
                            reference_doc=cd.get("reference_doc", ""),
                            description=cd.get("description", ""),
                            series=cd.get("series", ""),
                            number=cd.get("number", ""),
                            supplier_id=cd["supplier"].pk if cd.get("supplier") else None,
                            document_type_id=cd["document_type"].pk if cd.get("document_type") else None,
                        )
                        messages.success(request, format_html("Borrador de entrada copiado: {}.", _movement_reference(movement)))
                        return redirect("inventory:movement_list")
                elif source.type == MovementType.EXIT:
                    warehouse = cd.get("warehouse")
                    if not warehouse:
                        form.add_error("warehouse", "Debe seleccionar un almacén.")
                    else:
                        movement = _register_manual(request, register_exit,
                            store_id=store_id,
                            warehouse_id=str(warehouse.pk),
                            date=cd["date"],
                            lines=lines,
                            created_by=request.user,
                            reason=cd.get("reason", ""),
                            reference_doc=cd.get("reference_doc", ""),
                            description=cd.get("description", ""),
                            series=cd.get("series", ""),
                            number=cd.get("number", ""),
                            customer_id=cd["customer"].pk if cd.get("customer") else None,
                            document_type_id=cd["document_type"].pk if cd.get("document_type") else None,
                        )
                        messages.success(request, format_html("Borrador de salida copiado: {}.", _movement_reference(movement)))
                        return redirect("inventory:movement_list")
                elif source.type == MovementType.TRANSFER:
                    warehouse_origin = cd.get("warehouse_origin")
                    warehouse_dest = cd.get("warehouse_dest")
                    if not warehouse_origin:
                        form.add_error("warehouse_origin", "Debe seleccionar almacén de origen.")
                    if not warehouse_dest:
                        form.add_error("warehouse_dest", "Debe seleccionar almacén de destino.")
                    if warehouse_origin and warehouse_dest:
                        movement = _register_manual(request, register_transfer,
                            store_id=store_id,
                            warehouse_origin_id=str(warehouse_origin.pk),
                            warehouse_dest_id=str(warehouse_dest.pk),
                            date=cd["date"],
                            lines=lines,
                            created_by=request.user,
                            reason=cd.get("reason", ""),
                            reference_doc=cd.get("reference_doc", ""),
                            description=cd.get("description", ""),
                        )
                        messages.success(request, format_html("Borrador de transferencia copiado: {}.", _movement_reference(movement)))
                        return redirect("inventory:movement_list")
                elif source.type == MovementType.ADJUSTMENT:
                    warehouse = cd.get("warehouse")
                    if not warehouse:
                        form.add_error("warehouse", "Debe seleccionar un almacén.")
                    else:
                        movement = _register_manual(request, register_adjustment,
                            store_id=store_id,
                            warehouse_id=str(warehouse.pk),
                            date=cd["date"],
                            lines=lines,
                            created_by=request.user,
                            reason=cd.get("reason", ""),
                            reference_doc=cd.get("reference_doc", ""),
                            description=cd.get("description", ""),
                            series="",
                            number="",
                            supplier_id=None,
                            customer_id=None,
                            document_type_id=None,
                            carrier_id=None,
                        )
                        messages.success(request, format_html("Borrador de ajuste copiado: {}.", _movement_reference(movement)))
                        return redirect("inventory:movement_list")
            except ValueError as exc:
                messages.error(request, str(exc))

    type_labels = {
        MovementType.ENTRY: "entrada",
        MovementType.EXIT: "salida",
        MovementType.TRANSFER: "transferencia",
        MovementType.ADJUSTMENT: "ajuste",
    }
    return render(request, "inventory/movement_form.html", {
        "form": form,
        "formset": formset,
        "title": f"Copiar {type_labels.get(source.type, 'movimiento')}",
        "movement_type": source.type,
        "cancel_url": "inventory:movement_list",
        "units": Unit.objects.all().order_by("code"),
    })
