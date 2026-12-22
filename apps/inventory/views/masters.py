"""
inventory/views/masters.py — CRUDs de maestros de inventario.

Patrón por entidad:
  List  → GET  /inventory/<entidad>/
  Create → GET+POST /inventory/<entidad>/nueva/
  Update → GET+POST /inventory/<entidad>/<pk>/editar/
  Delete → POST     /inventory/<entidad>/<pk>/eliminar/
"""
from functools import wraps
from django.core.exceptions import ValidationError
from django.db.models.deletion import ProtectedError
from apps.users.permissions import user_can_access_context
import csv
import io
from uuid import uuid4

from django.contrib import messages
from django.db import IntegrityError, models, transaction
from django.http import HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.html import format_html
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from django.views.generic import ListView

from apps.core.mixins import ActiveCompanyRequiredMixin, CompanyScopedMixin
from apps.companies.models import Company, Store
from apps.users.permissions import user_has_company_permission

from ..forms import ProductFamilyForm, BulkImportForm, BrandForm, CategoryForm, ProductForm, ProductSupplierFormSet, ProductUnitFormSet, UnitForm, WarehouseForm, WarehouseLocationForm
from ..group_catalog_selectors import can_incorporate, can_manage_catalog, local_master_products, search_masters
from ..group_catalog_services import ExistingLocalProduct, incorporate_local_product, product_version, reactivate_local_product
from ..models import ProductFamily, Brand, Category, Product, ProductSupplier, ProductUnit, Unit, Warehouse, WarehouseLocation, PriceList, ProductPrice
from ..importers import (
    ENTITY_LABELS,
    build_import_template_workbook,
    import_inventory_excel,
)
from ..product_image_storage import (
    ProductImageStorageError,
    delete_product_image,
    upload_product_image,
)
from ..selectors import (
    get_product_families,
    get_brands,
    get_categories,
    get_products,
    get_product_detail_queryset,
    get_units,
    get_warehouses_for_store,
    search_brands,
    search_categories,
    search_products,
    search_units,
    search_warehouses,
)
from ..product_codes import with_product_usage, product_code_suggestion, delete_product
from ..services import set_product_active


PRODUCT_IMAGE_SLOTS = (
    ("image_file", "remove_image", "image_key", "image_thumbnail_key", "main"),
    ("secondary_image_file", "remove_secondary_image", "secondary_image_key", "secondary_image_thumbnail_key", "secondary"),
    ("tertiary_image_file", "remove_tertiary_image", "tertiary_image_key", "tertiary_image_thumbnail_key", "tertiary"),
)


def _apply_product_image_changes(product, cleaned_data):
    """Upload, replace or remove the three fixed product-image slots."""
    cleanup_keys = []
    try:
        for file_field, remove_field, key_attribute, thumbnail_attribute, slot in PRODUCT_IMAGE_SLOTS:
            image_file = cleaned_data.get(file_field)
            current_key = getattr(product, key_attribute)
            current_thumbnail_key = getattr(product, thumbnail_attribute)
            if image_file:
                uploaded = upload_product_image(product, image_file, slot=slot)
                setattr(product, key_attribute, uploaded.image_key)
                setattr(product, thumbnail_attribute, uploaded.thumbnail_key)
                if not current_key:
                    cleanup_keys.extend((uploaded.image_key, uploaded.thumbnail_key))
            elif cleaned_data.get(remove_field) and current_key:
                delete_product_image(current_key)
                if current_thumbnail_key:
                    delete_product_image(current_thumbnail_key)
                setattr(product, key_attribute, "")
                setattr(product, thumbnail_attribute, "")
    except ProductImageStorageError:
        for key in cleanup_keys:
            try:
                delete_product_image(key)
            except ProductImageStorageError:
                pass
        raise


# ── Helpers ───────────────────────────────────────────────────────────────────

def _paginate(request, qs, per_page: int = 25):
    from django.core.paginator import Paginator
    paginator = Paginator(qs, per_page)
    page = request.GET.get("page", 1)
    return paginator.get_page(page)


def _handle_product_supplier_integrity_error(request, formset, exc):
    """Translate known database constraints into actionable UI errors."""
    cause = getattr(exc, "__cause__", None)
    constraint = getattr(getattr(cause, "diag", None), "constraint_name", "")
    field_name = None
    message = "No se pudieron guardar los proveedores. Revisa los datos e inténtalo nuevamente."

    if constraint == "uniq_supplier_product_code_nonempty":
        field_name = "supplier_code"
        message = "Este proveedor ya utiliza este código en otro producto."
    elif constraint == "uniq_product_supplier":
        field_name = "supplier"
        message = "Este proveedor ya está relacionado con el producto."
    elif constraint == "uniq_preferred_supplier_per_product":
        field_name = "is_preferred"
        message = "Solo un proveedor puede marcarse como preferido."
    elif constraint == "product_supplier_preferred_requires_active":
        field_name = "is_preferred"
        message = "Un proveedor preferido debe estar activo."

    target_form = next(
        (
            item for item in formset.forms
            if getattr(item, "cleaned_data", None)
            and not item.cleaned_data.get("DELETE")
            and (field_name is None or item.cleaned_data.get(field_name))
        ),
        None,
    )
    if target_form is not None and field_name:
        target_form.add_error(field_name, message)
    messages.error(request, message)


def _require_company(request):
    """Returns (Company instance, None) or (None, redirect_response) if no active company."""
    company_id = (
        getattr(request, "active_company_id", None)
        or request.session.get("active_company_id")
    )
    if not company_id:
        messages.error(request, "Selecciona una empresa antes de continuar.")
        return None, redirect("select_company")
    try:
        return Company.objects.get(pk=company_id), None
    except Company.DoesNotExist:
        messages.error(request, "Empresa no encontrada.")
        return None, redirect("select_company")


def bulk_import(request, entity: str):
    if not request.user.is_authenticated:
        return redirect("login")

    if entity not in ENTITY_LABELS:
        messages.error(request, "Tipo de importacion no valido.")
        return redirect("inventory:product_list")

    company = None
    if entity in {"categories", "brands", "products"}:
        company, err = _require_company(request)
        if err:
            return err

    if entity in {"products", "categories"} and (not user_can_access_context(request.user, company.pk, getattr(request, "active_store_id", None)) or not user_has_company_permission(request.user, company.pk, "manage.inventory.products", getattr(request, "active_store_id", None))):
        return HttpResponseForbidden("No tienes permiso para importar productos o categorías.")

    label = ENTITY_LABELS[entity]
    form = BulkImportForm(request.POST or None, request.FILES or None)
    error_token = ""

    if request.method == "POST" and form.is_valid():
        upload = form.cleaned_data["file"]
        dry_run = bool(form.cleaned_data.get("dry_run"))
        try:
            result = import_inventory_excel(
                entity=entity,
                file_obj=upload,
                filename=upload.name,
                company=company,
                dry_run=dry_run,
            )
        except ValueError as exc:
            messages.error(request, str(exc))
        except Exception as exc:
            messages.error(request, f"Error al procesar archivo: {exc}")
        else:
            prefix = "Validacion" if dry_run else "Importacion"
            if result.errors:
                buffer = io.StringIO()
                writer = csv.writer(buffer)
                writer.writerow(["error"])
                for err_line in result.errors:
                    writer.writerow([err_line])
                error_token = uuid4().hex
                request.session[f"inventory_bulk_errors_{error_token}"] = buffer.getvalue()

                messages.error(
                    request,
                    f"{prefix} con errores para {label}. Filas: {result.total_rows}. "
                    f"Creados: {result.created}. Actualizados: {result.updated}. "
                    f"Errores: {len(result.errors)}.",
                )
                for err_line in result.errors[:20]:
                    messages.warning(request, err_line)
                if len(result.errors) > 20:
                    messages.warning(request, f"Se omitieron {len(result.errors) - 20} errores adicionales.")
            else:
                messages.success(
                    request,
                    f"{prefix} OK para {label}. Filas: {result.total_rows}. "
                    f"Creados: {result.created}. Actualizados: {result.updated}.",
                )

    return render(request, "inventory/bulk_import.html", {
        "form": form,
        "entity": entity,
        "entity_label": label,
        "error_token": error_token,
    })


def bulk_import_template(request, entity: str):
    if not request.user.is_authenticated:
        return redirect("login")

    if entity not in ENTITY_LABELS:
        messages.error(request, "Tipo de importacion no valido.")
        return redirect("inventory:product_list")

    if entity in {"categories", "brands", "products"}:
        _, err = _require_company(request)
        if err:
            return err

    content = build_import_template_workbook(entity)
    response = HttpResponse(
        content,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="plantilla_{entity}.xlsx"'
    return response


def bulk_import_errors(request, token: str):
    if not request.user.is_authenticated:
        return redirect("login")

    key = f"inventory_bulk_errors_{token}"
    csv_content = request.session.get(key)
    if not csv_content:
        messages.error(request, "El reporte de errores ya no esta disponible.")
        return redirect("inventory:product_list")

    del request.session[key]
    response = HttpResponse(csv_content, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="import_errors.csv"'
    return response


# ══════════════════════════════════════════════════════════════════════════════
# CATEGORIES
# ══════════════════════════════════════════════════════════════════════════════

def classification_permission(manage=False):
    def decorate(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect("login")
            company, err = _require_company(request)
            if err:
                return err
            store_id = getattr(request, "active_store_id", None)
            permission = "manage.inventory.products" if manage else "read.inventory.products"
            if not user_can_access_context(request.user, company.pk, store_id) or not user_has_company_permission(request.user, company.pk, permission, store_id):
                return HttpResponseForbidden("No tienes permiso para mantener esta clasificación.")
            return view(request, *args, **kwargs)
        return wrapped
    return decorate


def _save_classification_form(form):
    try:
        with transaction.atomic():
            form.save()
    except ValidationError as exc:
        form.add_error(None, " ".join(exc.messages))
    except IntegrityError:
        form.add_error(None, "El código o correlativo ya existe en esta empresa. Revisa los datos.")
    else:
        return True
    return False


@classification_permission()
def family_list(request):
    company, _ = _require_company(request)
    query = request.GET.get("q", "").strip()
    qs = get_product_families(company_id=company.pk, query=query)
    return render(request, "inventory/family_list.html", {"page_obj": _paginate(request, qs), "query": query})


@classification_permission(manage=True)
def family_create(request):
    return _family_form(request)


@classification_permission(manage=True)
def family_update(request, pk):
    return _family_form(request, pk)


def _family_form(request, pk=None):
    company, _ = _require_company(request)
    obj = get_object_or_404(ProductFamily, pk=pk, company=company) if pk else None
    form = ProductFamilyForm(request.POST or None, instance=obj, company=company)
    if request.method == "POST" and form.is_valid() and _save_classification_form(form):
        messages.success(request, "Familia guardada.")
        return redirect("inventory:family_list")
    return render(request, "inventory/family_form.html", {"form": form, "title": "Editar familia" if pk else "Nueva familia", "cancel_url": "inventory:family_list"})


@classification_permission(manage=True)
def family_delete(request, pk):
    company, _ = _require_company(request)
    obj = get_object_or_404(ProductFamily, pk=pk, company=company)
    if request.method == "POST":
        try:
            with transaction.atomic():
                obj.delete()
        except ProtectedError:
            messages.error(request, "La familia tiene relaciones o numeración. Desactívala desde Editar.")
        else:
            messages.success(request, "Familia eliminada.")
        return redirect("inventory:family_list")
    return render(request, "inventory/confirm_delete.html", {"object": obj, "cancel_url": "inventory:family_list"})


@classification_permission()
def category_list(request):
    if not request.user.is_authenticated:
        from django.shortcuts import redirect as _r
        return _r("login")
    company, err = _require_company(request)
    if err:
        return err
    query = request.GET.get("q", "")
    qs = (search_categories(query, company_id=company.pk) if query else get_categories(company_id=company.pk)).select_related("family")
    page_obj = _paginate(request, qs)
    return render(request, "inventory/category_list.html", {
        "page_obj": page_obj, "query": query,
    })


@classification_permission(manage=True)
def category_create(request):
    if not request.user.is_authenticated:
        return redirect("login")
    company, err = _require_company(request)
    if err:
        return err
    form = CategoryForm(request.POST or None, company=company)
    if request.method == "POST" and form.is_valid() and _save_classification_form(form):
        messages.success(request, "Categoría creada correctamente.")
        return redirect("inventory:category_list")
    return render(request, "inventory/category_form.html", {
        "form": form, "title": "Nueva categoría", "cancel_url": "inventory:category_list",
    })


@classification_permission(manage=True)
def category_update(request, pk):
    if not request.user.is_authenticated:
        return redirect("login")
    company, err = _require_company(request)
    if err:
        return err
    obj = get_object_or_404(Category, pk=pk, company=company)
    form = CategoryForm(request.POST or None, instance=obj, company=company)
    if request.method == "POST" and form.is_valid() and _save_classification_form(form):
        messages.success(request, "Categoría actualizada.")
        return redirect("inventory:category_list")
    return render(request, "inventory/category_form.html", {
        "form": form, "title": "Editar categoría", "object": obj, "cancel_url": "inventory:category_list",
    })


@classification_permission(manage=True)
def category_delete(request, pk):
    if not request.user.is_authenticated:
        return redirect("login")
    company, err = _require_company(request)
    if err:
        return err
    obj = get_object_or_404(Category, pk=pk, company=company)
    if request.method == "POST":
        try:
            with transaction.atomic():
                obj.delete()
        except ProtectedError:
            messages.error(request, "La categoría conserva productos o numeración. Desactívala desde Editar.")
        else:
            messages.success(request, "Categoría eliminada.")
        return redirect("inventory:category_list")
    return render(request, "inventory/confirm_delete.html", {
        "object": obj, "cancel_url": "inventory:category_list",
    })


# ══════════════════════════════════════════════════════════════════════════════
# BRANDS
# ══════════════════════════════════════════════════════════════════════════════

def brand_list(request):
    if not request.user.is_authenticated:
        return redirect("login")
    company, err = _require_company(request)
    if err:
        return err
    query = request.GET.get("q", "")
    qs = search_brands(query, company_id=company.pk) if query else get_brands(company_id=company.pk)
    page_obj = _paginate(request, qs)
    return render(request, "inventory/brand_list.html", {
        "page_obj": page_obj, "query": query,
    })


def brand_create(request):
    if not request.user.is_authenticated:
        return redirect("login")
    company, err = _require_company(request)
    if err:
        return err
    form = BrandForm(request.POST or None, company=company)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Marca creada correctamente.")
        return redirect("inventory:brand_list")
    return render(request, "inventory/brand_form.html", {
        "form": form, "title": "Nueva marca", "cancel_url": "inventory:brand_list",
    })


def brand_update(request, pk):
    if not request.user.is_authenticated:
        return redirect("login")
    company, err = _require_company(request)
    if err:
        return err
    obj = get_object_or_404(Brand, pk=pk, company=company)
    form = BrandForm(request.POST or None, instance=obj, company=company)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Marca actualizada.")
        return redirect("inventory:brand_list")
    return render(request, "inventory/brand_form.html", {
        "form": form, "title": "Editar marca", "object": obj, "cancel_url": "inventory:brand_list",
    })


def brand_delete(request, pk):
    if not request.user.is_authenticated:
        return redirect("login")
    company, err = _require_company(request)
    if err:
        return err
    obj = get_object_or_404(Brand, pk=pk, company=company)
    if request.method == "POST":
        obj.delete()
        messages.success(request, "Marca eliminada.")
        return redirect("inventory:brand_list")
    return render(request, "inventory/confirm_delete.html", {
        "object": obj, "cancel_url": "inventory:brand_list",
    })


# ══════════════════════════════════════════════════════════════════════════════
# UNITS
# ══════════════════════════════════════════════════════════════════════════════

def unit_list(request):
    if not request.user.is_authenticated:
        return redirect("login")
    query = request.GET.get("q", "")
    qs = search_units(query) if query else get_units()
    page_obj = _paginate(request, qs)
    return render(request, "inventory/unit_list.html", {
        "page_obj": page_obj, "query": query,
    })


def unit_create(request):
    if not request.user.is_authenticated:
        return redirect("login")
    form = UnitForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Unidad creada correctamente.")
        return redirect("inventory:unit_list")
    return render(request, "inventory/unit_form.html", {
        "form": form, "title": "Nueva unidad", "cancel_url": "inventory:unit_list",
    })


def unit_update(request, pk):
    if not request.user.is_authenticated:
        return redirect("login")
    obj = get_object_or_404(Unit, pk=pk)
    form = UnitForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Unidad actualizada.")
        return redirect("inventory:unit_list")
    return render(request, "inventory/unit_form.html", {
        "form": form, "title": "Editar unidad", "object": obj, "cancel_url": "inventory:unit_list",
    })


def unit_delete(request, pk):
    if not request.user.is_authenticated:
        return redirect("login")
    obj = get_object_or_404(Unit, pk=pk)
    if request.method == "POST":
        try:
            obj.delete()
            messages.success(request, "Unidad eliminada.")
        except Exception:
            messages.error(request, "No se puede eliminar: tiene productos asociados.")
        return redirect("inventory:unit_list")
    return render(request, "inventory/confirm_delete.html", {
        "object": obj, "cancel_url": "inventory:unit_list",
    })


# ══════════════════════════════════════════════════════════════════════════════
# WAREHOUSES  (scoped por store activa)
# ══════════════════════════════════════════════════════════════════════════════

def _require_store(request):
    """Devuelve store_id o None si no hay sucursal activa."""
    return getattr(request, "active_store_id", None)


def warehouse_list(request):
    if not request.user.is_authenticated:
        return redirect("login")
    store_id = _require_store(request)
    query = request.GET.get("q", "")
    if store_id:
        qs = search_warehouses(store_id, query) if query else get_warehouses_for_store(store_id)
    else:
        qs = Warehouse.objects.none()
    page_obj = _paginate(request, qs)
    return render(request, "inventory/warehouse_list.html", {
        "page_obj": page_obj, "query": query, "no_store": store_id is None,
    })


def warehouse_create(request):
    if not request.user.is_authenticated:
        return redirect("login")
    store_id = _require_store(request)
    form = WarehouseForm(request.POST or None, store=store_id)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Almacén creado correctamente.")
        return redirect("inventory:warehouse_list")
    return render(request, "inventory/warehouse_form.html", {
        "form": form, "title": "Nuevo almacén", "cancel_url": "inventory:warehouse_list",
    })


def warehouse_update(request, pk):
    if not request.user.is_authenticated:
        return redirect("login")
    store_id = _require_store(request)
    obj = get_object_or_404(Warehouse, pk=pk, store_id=store_id)
    form = WarehouseForm(request.POST or None, instance=obj, store=store_id)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Almacén actualizado.")
        return redirect("inventory:warehouse_list")
    return render(request, "inventory/warehouse_form.html", {
        "form": form, "title": "Editar almacén", "object": obj, "cancel_url": "inventory:warehouse_list",
    })


def warehouse_delete(request, pk):
    if not request.user.is_authenticated:
        return redirect("login")
    store_id = _require_store(request)
    obj = get_object_or_404(Warehouse, pk=pk, store_id=store_id)
    if request.method == "POST":
        try:
            obj.delete()
            messages.success(request, "Almacén eliminado.")
        except Exception:
            messages.error(request, "No se puede eliminar: tiene stock registrado.")
        return redirect("inventory:warehouse_list")
    return render(request, "inventory/confirm_delete.html", {
        "object": obj, "cancel_url": "inventory:warehouse_list",
    })


def product_list(request):
    if not request.user.is_authenticated:
        return redirect("login")
    company, err = _require_company(request)
    if err:
        return err
    query = request.GET.get("q", "")
    qs = search_products(query, company_id=company.pk) if query else get_products(company_id=company.pk)
    page_obj = _paginate(request, with_product_usage(qs))
    return render(request, "inventory/product_list.html", {
        "page_obj": page_obj, "query": query,
        "can_manage_products": user_has_company_permission(
            request.user, company.pk, "manage.inventory.products", request.active_store_id,
        ),
        "can_view_product_details": user_has_company_permission(
            request.user, company.pk, "read.inventory.products", request.active_store_id,
        ),
    })


@never_cache
def product_detail(request, pk):
    if not request.user.is_authenticated:
        return redirect("login")
    company, err = _require_company(request)
    if err:
        return err
    if not user_has_company_permission(
        request.user, company.pk, "read.inventory.products", request.active_store_id,
    ):
        return HttpResponseForbidden("No tienes permiso para ver productos.")
    product = get_object_or_404(get_product_detail_queryset(company.pk), pk=pk)
    context = {"product": product}
    master = product.group_product
    if master and master.group_id == company.group_id and master.active and master.group.is_active:
        from apps.purchases.group_price_selectors import (
            administrative_price_history_stores, latest_company_prices, price_history_lines,
        )
        from ..group_catalog_selectors import READ_PRODUCTS, scoped_companies

        readable = scoped_companies(request.user, master.group_id, READ_PRODUCTS).filter(
            pk__in=scoped_companies(request.user, master.group_id, "read.inventory.products"),
        )
        context["remote_sale_prices"] = Product.objects.filter(
            group_product=master, active=True, company__in=readable,
        ).exclude(company=company).select_related("company", "unit").order_by("company__name", "sku")
        stores = administrative_price_history_stores(request.user, master.group_id)
        lines = price_history_lines(stores, master.group_id).filter(product__group_product=master)
        context["recent_group_purchases"] = latest_company_prices(lines, master.group_id, per_company=3)
    template = (
        "inventory/partials/product_detail.html"
        if request.headers.get("X-Requested-With") == "XMLHttpRequest"
        else "inventory/product_detail.html"
    )
    return render(request, template, context)


@require_POST
def product_set_active(request, pk):
    if not request.user.is_authenticated:
        return redirect("login")
    company, err = _require_company(request)
    if err:
        return err
    if not user_has_company_permission(
        request.user, company.pk, "manage.inventory.products", request.active_store_id,
    ):
        return JsonResponse({"error": "No tienes permiso para cambiar el estado del producto."}, status=403)
    product = get_object_or_404(get_products(company.pk), pk=pk)
    value = request.POST.get("active")
    if value not in {"true", "false"}:
        return JsonResponse({"error": "Selecciona un estado válido."}, status=400)
    try:
        set_product_active(product, active=value == "true")
    except (ValidationError, IntegrityError) as exc:
        error = exc.messages[0] if isinstance(exc, ValidationError) else "Conflicto con otro producto activo."
        return JsonResponse({"error": error}, status=409)
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"active": product.active})
    messages.success(request, "Estado del producto actualizado.")
    next_url = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ):
        next_url = reverse("inventory:product_list")
    return redirect(next_url)


@transaction.atomic
@classification_permission(manage=True)
def product_create(request, master_pk=None):
    if not request.user.is_authenticated:
        return redirect("login")
    company, err = _require_company(request)
    if err:
        return err
    store_id = request.active_store_id
    can_use_catalog = can_incorporate(request.user, company, store_id)
    can_create_master = can_use_catalog and can_manage_catalog(request.user, company.group_id)
    create_master = request.method == "POST" and request.POST.get("create_group_master") == "on" and not master_pk
    if (master_pk and not can_use_catalog) or (create_master and not can_create_master):
        return HttpResponseForbidden("No tienes permiso para incorporar productos en este contexto.")

    master, initial = None, {}
    if master_pk:
        master = get_object_or_404(search_masters(company.group_id), pk=master_pk, active=True)
        existing = list(local_master_products(company, master))
        if existing:
            return render(request, "inventory/product_incorporation_existing.html", {
                "master": master, "rows": [{"product": item, "version": product_version(item)} for item in existing],
                "has_active": existing[0].active,
            })
        initial = {field: getattr(master, field) for field in ("name", "description", "model", "barcode", "unit")}
    price_lists = PriceList.objects.filter(company=company, active=True).order_by("-is_default", "-name")
    form = ProductForm(request.POST or None, request.FILES or None, initial=initial, company=company, protect_creation=True)
    unit_formset = ProductUnitFormSet(
        request.POST or None, prefix="units", queryset=ProductUnit.objects.none()
    )
    supplier_formset = ProductSupplierFormSet(
        request.POST if "suppliers-TOTAL_FORMS" in request.POST else None, prefix="suppliers",
        queryset=ProductSupplier.objects.none(), company=company,
    )
    supplier_formset_valid = not supplier_formset.is_bound or supplier_formset.is_valid()
    valid_product = request.method == "POST" and form.is_valid()
    if request.method == "POST" and master and not valid_product and local_master_products(company, master).exists():
        return redirect("inventory:product_from_master", master_pk=master.pk)
    if create_master and not valid_product and form.has_error("creation_token", "already_created"):
        existing = Product.objects.filter(pk=form.instance.pk, company=company, group_product__group_id=company.group_id).first()
        if existing:
            return redirect("inventory:product_from_master", master_pk=existing.group_product_id)
    if valid_product and unit_formset.is_valid() and supplier_formset_valid:
        product = form.save(commit=False)
        uploaded_keys = []
        try:
            with transaction.atomic():
                if master or create_master:
                    incorporate_local_product(request.user, company.pk, store_id, product, master_id=master_pk)
                _apply_product_image_changes(product, form.cleaned_data)
                image_fields = [field for _, _, key, thumbnail, _ in PRODUCT_IMAGE_SLOTS
                                for field in (key, thumbnail) if getattr(product, field)]
                uploaded_keys = [getattr(product, field) for field in image_fields]
                if not (master or create_master):
                    product.save()
                elif image_fields:
                    product.save(update_fields=[*image_fields, "updated_at"])
                unit_formset.instance = product
                unit_formset.save()
                if supplier_formset.is_bound:
                    supplier_formset.instance = product
                    supplier_formset.save()
                ProductUnit.objects.filter(product=product).exclude(unit=product.unit).update(
                    is_default_sale=False,
                    is_default_purchase=False,
                )
                ProductUnit.objects.update_or_create(
                    product=product, unit=product.unit,
                    defaults={
                        "conversion_factor": 1,
                        "is_default_sale": True,
                        "is_default_purchase": True,
                        "active": True,
                    },
                )
                for price_list in price_lists:
                    raw = request.POST.get(f"price_list_{price_list.pk}", "").strip()
                    if raw == "":
                        continue
                    try:
                        from decimal import Decimal, InvalidOperation
                        amount = Decimal(raw)
                    except InvalidOperation:
                        continue
                    ProductPrice.objects.create(product=product, price_list=price_list, amount=amount, currency="PEN")
        except ExistingLocalProduct as exc:
            return redirect("inventory:product_from_master", master_pk=exc.master_id)
        except ProductImageStorageError as exc:
            form.add_error("image_file", str(exc))
        except ValidationError as exc:
            _cleanup_new_product_images(uploaded_keys)
            if hasattr(exc, "error_dict"):
                for field, errors in exc.error_dict.items():
                    form.add_error(field if field in form.fields else None, errors)
            else:
                form.add_error(None, exc)
        except IntegrityError as exc:
            _cleanup_new_product_images(uploaded_keys)
            _handle_product_supplier_integrity_error(request, supplier_formset, exc)
        except Exception:
            _cleanup_new_product_images(uploaded_keys)
            raise
        else:
            messages.success(
                request,
                format_html(
                    'Producto creado: {} — <a href="{}"><strong>{}</strong></a>.',
                    product.sku,
                    reverse("inventory:product_update", args=[product.pk]),
                    product.name,
                ),
            )
            return redirect("inventory:product_list")

    price_list_data = [{"price_list": price_list, "amount": None} for price_list in price_lists]
    return render(request, "inventory/product_form.html", {
        "form": form, "title": "Nuevo producto", "cancel_url": "inventory:product_list",
        "price_list_data": price_list_data, "unit_formset": unit_formset,
        "supplier_formset": supplier_formset,
        "incorporation_master": master, "can_use_catalog": can_use_catalog,
        "can_create_group_master": can_create_master, "create_group_master": create_master,
    })


def _cleanup_new_product_images(keys):
    for key in keys:
        try:
            delete_product_image(key)
        except ProductImageStorageError:
            pass


@classification_permission(manage=True)
def product_master_picker(request):
    company, err = _require_company(request)
    if err:
        return err
    if not can_incorporate(request.user, company, request.active_store_id):
        return HttpResponseForbidden("No tienes permiso para incorporar productos en este contexto.")
    query = request.GET.get("q", "").strip()[:120]
    return render(request, "inventory/product_master_picker.html", {
        "company": company, "query": query,
        "page_obj": _paginate(request, search_masters(company.group_id, query).filter(active=True)),
    })


@require_POST
@classification_permission(manage=True)
def product_master_reactivate(request, master_pk, pk):
    company, err = _require_company(request)
    if err:
        return err
    try:
        product = reactivate_local_product(
            request.user, company.pk, request.active_store_id, master_pk, pk, request.POST.get("version", ""),
        )
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
        return redirect("inventory:product_from_master", master_pk=master_pk)
    return redirect("inventory:product_update", pk=product.pk)


@transaction.atomic
@classification_permission(manage=True)
def product_update(request, pk):
    if not request.user.is_authenticated:
        return redirect("login")
    company, err = _require_company(request)
    if err:
        return err
    obj = get_object_or_404(Product, pk=pk, company=company)
    price_lists = PriceList.objects.filter(company=company, active=True).order_by("-is_default", "-name")
    existing_prices = {str(pp.price_list_id): pp for pp in obj.prices.all()}

    form = ProductForm(request.POST or None, request.FILES or None, instance=obj, company=company)
    unit_formset = ProductUnitFormSet(
        request.POST or None,
        instance=obj,
        prefix="units",
        queryset=obj.unit_conversions.exclude(unit=obj.unit),
    )
    supplier_formset = ProductSupplierFormSet(
        request.POST if "suppliers-TOTAL_FORMS" in request.POST else None,
        instance=obj, prefix="suppliers",
        queryset=obj.supplier_relations.select_related("supplier"), company=company,
    )
    supplier_formset_valid = not supplier_formset.is_bound or supplier_formset.is_valid()
    if request.method == "POST" and form.is_valid() and unit_formset.is_valid() and supplier_formset_valid:
        product = form.save(commit=False)
        try:
            _apply_product_image_changes(product, form.cleaned_data)

            with transaction.atomic():
                product.save()
                unit_formset.instance = product
                unit_formset.save()
                if supplier_formset.is_bound:
                    supplier_formset.instance = product
                    supplier_formset.save()
                ProductUnit.objects.filter(product=product).exclude(unit=product.unit).update(
                    is_default_sale=False,
                    is_default_purchase=False,
                )
                ProductUnit.objects.update_or_create(
                    product=product, unit=product.unit,
                    defaults={
                        "conversion_factor": 1,
                        "is_default_sale": True,
                        "is_default_purchase": True,
                        "active": True,
                    },
                )
                for price_list in price_lists:
                    field_name = f"price_list_{price_list.pk}"
                    raw = request.POST.get(field_name, "").strip()
                    if raw == "":
                        continue
                    try:
                        from decimal import Decimal, InvalidOperation
                        amount = Decimal(raw)
                    except InvalidOperation:
                        continue
                    pp = existing_prices.get(str(price_list.pk))
                    if pp:
                        pp.amount = amount
                        pp.save(update_fields=["amount"])
                    else:
                        ProductPrice.objects.create(product=product, price_list=price_list, amount=amount, currency="PEN")
        except ProductImageStorageError as exc:
            form.add_error("image_file", str(exc))
        except ValidationError as exc:
            if hasattr(exc, "error_dict"):
                for field, errors in exc.error_dict.items():
                    form.add_error(field if field in form.fields else None, errors)
            else:
                form.add_error(None, exc)
        except IntegrityError as exc:
            _handle_product_supplier_integrity_error(request, supplier_formset, exc)
        else:
            messages.success(
                request,
                format_html(
                    'Producto actualizado: {} — <a href="{}"><strong>{}</strong></a>.',
                    product.sku,
                    reverse("inventory:product_update", args=[product.pk]),
                    product.name,
                ),
            )
            return redirect("inventory:product_list")

    price_list_data = []

    for price_list in price_lists:
        product_price = existing_prices.get(str(price_list.pk))

        price_list_data.append({
            "price_list": price_list,
            "amount": product_price.amount if product_price else None,
        })

    return render(request, "inventory/product_form.html", {
        "form": form, "title": "Editar producto", "object": obj,
        "cancel_url": "inventory:product_list", "price_list_data": price_list_data,
        "unit_formset": unit_formset, "supplier_formset": supplier_formset,
    })


@classification_permission(manage=True)
def product_delete(request, pk):
    if not request.user.is_authenticated:
        return redirect("login")
    company, err = _require_company(request)
    if err:
        return err
    obj = get_object_or_404(Product, pk=pk, company=company)
    if request.method == "POST":
        product_sku = obj.sku
        product_name = obj.name
        try:
            delete_product(company, obj)
            messages.success(
                request,
                format_html(
                    "Producto eliminado: {} — <strong>{}</strong>.",
                    product_sku,
                    product_name,
                ),
            )
        except (ProtectedError, ValidationError, IntegrityError):
            messages.error(request, "No se puede eliminar: tiene operaciones o existencias. Puede desactivarlo.")
        return redirect("inventory:product_list")
    return render(request, "inventory/confirm_delete.html", {
        "object": obj, "cancel_url": "inventory:product_list",
    })


def warehouse_location_list(request):
    if not request.user.is_authenticated:
        return redirect("login")
    store_id = _require_store(request)
    warehouse_id = request.GET.get("warehouse", "")
    query = request.GET.get("q", "")

    warehouses = Warehouse.objects.filter(store_id=store_id, active=True).order_by("name") if store_id else Warehouse.objects.none()

    qs = WarehouseLocation.objects.select_related("warehouse")
    if store_id:
        qs = qs.filter(warehouse__store_id=store_id)
    if warehouse_id:
        qs = qs.filter(warehouse_id=warehouse_id)
    if query:
        qs = qs.filter(models.Q(code__icontains=query) | models.Q(name__icontains=query))
    qs = qs.order_by("warehouse__name", "code")

    page_obj = _paginate(request, qs)
    return render(request, "inventory/warehouse_location_list.html", {
        "page_obj": page_obj,
        "warehouses": warehouses,
        "selected_warehouse": warehouse_id,
        "query": query,
    })


def warehouse_location_create(request):
    if not request.user.is_authenticated:
        return redirect("login")
    store_id = _require_store(request)
    form = WarehouseLocationForm(request.POST or None, store_id=store_id)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Ubicación creada correctamente.")
        return redirect("inventory:warehouse_location_list")
    return render(request, "inventory/warehouse_location_form.html", {
        "form": form, "title": "Nueva ubicación en bodega", "cancel_url": "inventory:warehouse_location_list",
    })


def warehouse_location_update(request, pk):
    if not request.user.is_authenticated:
        return redirect("login")
    store_id = _require_store(request)
    obj = get_object_or_404(WarehouseLocation, pk=pk)
    form = WarehouseLocationForm(request.POST or None, instance=obj, store_id=store_id)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Ubicación actualizada.")
        return redirect("inventory:warehouse_location_list")
    return render(request, "inventory/warehouse_location_form.html", {
        "form": form, "title": "Editar ubicación", "object": obj, "cancel_url": "inventory:warehouse_location_list",
    })


def warehouse_location_delete(request, pk):
    if not request.user.is_authenticated:
        return redirect("login")
    obj = get_object_or_404(WarehouseLocation, pk=pk)
    if request.method == "POST":
        obj.delete()
        messages.success(request, "Ubicación eliminada.")
        return redirect("inventory:warehouse_location_list")
    return render(request, "inventory/confirm_delete.html", {
        "object": obj, "cancel_url": "inventory:warehouse_location_list",
    })

def admin_panel(request):
    if not request.user.is_authenticated:
        return redirect("login")
    store_id = _require_store(request)
    store = Store.objects.filter(pk=store_id).first() if store_id else None

    if request.method == "POST" and store:
        lock_enabled = request.POST.get("lock_movement_edits") == "on"
        store.lock_movement_edits = lock_enabled
        store.save(update_fields=["lock_movement_edits", "updated_at"])
        messages.success(request, "Configuración de movimientos retroactivos actualizada.")
        return redirect("inventory:admin_panel")

    warehouse_count = Warehouse.objects.filter(store_id=store_id, active=True).count() if store_id else 0
    location_count = WarehouseLocation.objects.filter(warehouse__store_id=store_id, active=True).count() if store_id else 0
    return render(request, "inventory/admin_panel.html", {
        "warehouse_count": warehouse_count,
        "location_count": location_count,
        "movement_lock_enabled": bool(store.lock_movement_edits) if store else True,
        "active_store": store,
    })


@classification_permission(manage=True)
def product_code_preview(request):
    if request.method != "GET":
        return JsonResponse({"error": "Método no permitido."}, status=405)
    company, _ = _require_company(request)
    try:
        category = get_object_or_404(Category.objects.select_related("family"), pk=request.GET.get("category"), company=company)
        return JsonResponse(product_code_suggestion(category))
    except ValidationError as exc:
        return JsonResponse({"error": " ".join(exc.messages)}, status=400)
