from functools import wraps
from uuid import UUID

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError
from django.db.models import Case, Exists, F, OuterRef, Q, Value, When
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.companies.selectors import get_user_selectable_accesses
from apps.companies.services import set_active_session
from apps.core.models import AuditLog

from ..group_catalog_batch import MAX_BATCH, confirm_batch, pending_batch_products, review_batch
from ..group_catalog_forms import CatalogBatchFilters, GroupProductForm, ProductLinkForm
from ..group_catalog_selectors import (
    INCORPORATE_PRODUCTS, MANAGE_EQUIVALENCE, MANAGE_LINKS, READ_PRODUCTS, can_incorporate, can_manage_catalog, can_read_catalog,
    scoped_companies, scoped_products, search_masters,
)
from ..group_catalog_services import change_link, create_master_with_products, master_fields_from_product, product_version, save_master
from ..group_stock_selectors import group_stock_masters, group_stock_warehouses
from ..group_matching import compare, evidence, matching_products
from ..models import GroupProduct, ProductSupplier


SELECTION_SALT = "inventory.group_catalog.selection"
BATCH_SALT = "inventory.group_catalog.batch"


def _catalog_view(view):
    @login_required
    @never_cache
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        group = request.active_company_group
        if group is None or not can_read_catalog(request.user, group.pk):
            raise Http404
        return view(request, group, *args, **kwargs)
    return wrapped


def _query(request):
    return request.GET.get("q", "").strip()[:120]


def _search_products(products, query):
    if not query:
        return products
    supplier_matches = ProductSupplier.objects.filter(
        product_id=OuterRef("pk"), company_id=OuterRef("company_id"), supplier__company_id=F("company_id"),
        active=True, supplier__active=True, supplier_code__icontains=query,
    )
    return products.filter(
        Q(name__icontains=query) | Q(sku__icontains=query) | Q(barcode__icontains=query)
        | Q(model__icontains=query) | Q(company__name__icontains=query) | Q(Exists(supplier_matches)),
    )


def _page(request, objects):
    return Paginator(objects, 25).get_page(request.GET.get("page"))


def _prioritize(queryset, product, features, *, masters=False):
    strong = Q(name__iexact=product.name)
    if product.barcode:
        strong |= Q(barcode__iexact=product.barcode)
    if product.model:
        strong |= Q(model__iexact=product.model)
    for code in sorted(features["manufacturers"]):
        strong |= Q(manufacturer_code__iexact=code) if masters else Q(description__icontains=code)
    if not masters and features["vendors"]:
        matches = Q(pk__in=[])
        for ruc, code in sorted(features["vendors"]):
            matches |= Q(supplier__document_number=ruc, supplier_code__iexact=code)
        vendor_products = ProductSupplier.objects.filter(
            matches, product_id=OuterRef("pk"), company_id=OuterRef("company_id"), supplier__company_id=F("company_id"),
            active=True, supplier__active=True,
        )
        strong |= Q(Exists(vendor_products))
    return queryset.annotate(match_priority=Case(
        When(strong, then=Value(0)), When(sku__iexact=product.sku, then=Value(1)),
        default=Value(2),
    )).order_by("match_priority", "name", "pk")


def _require_manage(request, group):
    if not can_manage_catalog(request.user, group.pk):
        raise PermissionDenied


def _add_error(form, error):
    text = " ".join(error.messages) if isinstance(error, ValidationError) else "La identidad o el SKU entra en conflicto con otro registro. Revisa el catálogo."
    form.add_error(None, text)


@_catalog_view
def catalog(request, group):
    query = _query(request)
    return render(request, "inventory/group_catalog/list.html", {
        "group": group, "query": query, "page_obj": _page(request, search_masters(group.pk, query)),
        "can_manage": can_manage_catalog(request.user, group.pk),
        "pending_count": scoped_products(request.user, group.pk).filter(group_product__isnull=True).count(),
    })


@_catalog_view
def master_detail(request, group, pk):
    master = get_object_or_404(search_masters(group.pk), pk=pk)
    products = scoped_products(request.user, group.pk).filter(group_product=master).select_related("company", "unit")
    return render(request, "inventory/group_catalog/detail.html", {
        "group": group, "master": master, "page_obj": _page(request, products.order_by("company__name", "sku", "pk")),
        "can_manage": can_manage_catalog(request.user, group.pk),
        "can_incorporate": master.active and scoped_companies(request.user, group.pk, INCORPORATE_PRODUCTS).exists(),
        "can_read_master_stock": group_stock_masters(group.pk, group_stock_warehouses(request.user, group.pk), "").filter(pk=master.pk).exists(),
    })


@_catalog_view
@require_http_methods(["GET", "POST"])
def incorporation_destination(request, group, pk):
    master = get_object_or_404(search_masters(group.pk), pk=pk, active=True)
    accesses = [access for access in get_user_selectable_accesses(request.user).filter(company__group=group)
                if can_incorporate(request.user, access.company, access.store_id)]
    if request.method == "POST":
        selected = next((access for access in accesses if str(access.pk) == request.POST.get("access_id")), None)
        if selected is None:
            raise PermissionDenied
        set_active_session(request, selected)
        return redirect("inventory:product_from_master", master_pk=master.pk)
    return render(request, "inventory/group_catalog/incorporation_destination.html", {
        "group": group, "master": master, "accesses": accesses,
    })


def _selection(request, group):
    tokens = request.POST.getlist("selection")
    if not tokens:
        return {}, []
    if not 1 <= len(tokens) <= 20:
        raise ValidationError("Selecciona entre 1 y 20 productos.")
    try:
        entries = [signing.loads(token, salt=SELECTION_SALT, max_age=3600) for token in tokens]
        if any(data["group"] != str(group.pk) or data["user"] != str(request.user.pk) for data in entries):
            raise PermissionDenied
        versions = {UUID(data["product"]): data["version"] for data in entries}
    except (signing.BadSignature, KeyError, ValueError, TypeError) as error:
        raise ValidationError("La selección expiró o cambió. Abre los candidatos de nuevo.") from error
    if len(versions) != len(tokens):
        raise ValidationError("Revisa la selección de productos repetidos.")
    products = list(scoped_products(request.user, group.pk, for_write=True).filter(pk__in=versions).select_related("company", "unit"))
    if len(products) != len(versions):
        raise Http404
    return versions, products


@_catalog_view
@require_http_methods(["GET", "POST"])
def master_form(request, group, pk=None):
    _require_manage(request, group)
    editing = pk is not None
    master = get_object_or_404(search_masters(group.pk), pk=pk) if editing else GroupProduct(group=group)
    reviewing = request.method == "POST" and request.POST.get("action") == "review"
    confirming = request.method == "POST" and not reviewing
    form = GroupProductForm(request.POST if confirming else None, instance=master, initial={"version": product_version(master)} if editing else {})
    products = []
    suggestion_source = None
    tokens = request.POST.getlist("selection")
    if not editing and (reviewing or tokens):
        try:
            versions, products = _selection(request, group)
            if reviewing and not products:
                raise ValidationError("Selecciona al menos un producto existente.")
        except ValidationError as error:
            messages.error(request, error.messages[0])
            return redirect("inventory:group_unlinked_products")
    else:
        versions = {}
    if reviewing and products:
        suggestion_source = scoped_products(request.user, group.pk).select_related("brand", "unit").get(pk=next(iter(versions)))
        form = GroupProductForm(instance=master, initial=master_fields_from_product(suggestion_source))
    if confirming and form.is_valid():
        try:
            if versions:
                master = create_master_with_products(request.user, group.pk, form.cleaned_data, versions)
            else:
                master = save_master(request.user, group.pk, form.cleaned_data, master_id=pk, version=form.cleaned_data.get("version"))
        except (ValidationError, IntegrityError) as error:
            _add_error(form, error)
        else:
            messages.success(request, "Producto maestro guardado.")
            return redirect("inventory:group_master_detail", pk=master.pk)
    return render(request, "inventory/group_catalog/master_form.html", {
        "group": group, "form": form, "editing": editing, "products": products, "tokens": tokens,
        "suggestion_source": suggestion_source,
    })


@_catalog_view
def unlinked_products(request, group):
    query = _query(request)
    rows = _search_products(scoped_products(request.user, group.pk).filter(group_product__isnull=True), query)
    rows = rows.select_related("company", "unit").order_by("company__name", "sku", "pk")
    page = _page(request, rows)
    can_manage = can_manage_catalog(request.user, group.pk)
    writable = set(scoped_products(request.user, group.pk, for_write=True).filter(
        pk__in=[product.pk for product in page], active=True,
    ).values_list("pk", flat=True)) if can_manage else set()
    for product in page:
        product.catalog_selection_token = _selection_token(request, group, product) if product.pk in writable else ""
    return render(request, "inventory/group_catalog/products.html", {
        "group": group, "query": query, "page_obj": page, "can_manage": can_manage,
    })


@_catalog_view
@require_http_methods(["GET", "POST"])
def batch_publish(request, group):
    _require_manage(request, group)
    data = request.POST if request.method == "POST" else request.GET
    bound_data = data if request.method == "POST" or "company" in data else None
    form = CatalogBatchFilters(bound_data, companies=scoped_companies(
        request.user, group.pk, MANAGE_LINKS,
    ).filter(pk__in=scoped_companies(request.user, group.pk, READ_PRODUCTS)))
    if bound_data is None:
        form.initial["shared_only"] = bool(data.get("shared_only"))
    context = {"group": group, "form": form, "can_manage": True, "batch_limit": MAX_BATCH}
    if not form.is_valid():
        return render(request, "inventory/group_catalog/batch.html", context, status=400 if data else 200)
    if request.method == "POST":
        try:
            if request.POST.get("action") == "confirm":
                tokens = request.POST.getlist("proposal")
                if not 1 <= len(tokens) <= MAX_BATCH:
                    raise ValidationError("Marca al menos una propuesta revisada para confirmar.")
                snapshots = []
                for token in tokens:
                    payload = signing.loads(token, salt=BATCH_SALT, max_age=3600)
                    if payload["group"] != str(group.pk) or payload["user"] != str(request.user.pk):
                        raise PermissionDenied
                    if payload["company"] != str(form.cleaned_data["company"].pk):
                        raise ValidationError("La empresa cambió. Prepara una nueva revisión.")
                    snapshots.append(payload["snapshot"])
                created, linked = confirm_batch(request.user, group.pk, snapshots)
                messages.success(request, f"Carga confirmada. {created} maestros creados y {linked} productos existentes vinculados.")
                return redirect("inventory:group_catalog")
            ids = request.POST.getlist("products")
            if not 1 <= len(ids) <= MAX_BATCH:
                raise ValidationError(f"Selecciona entre 1 y {MAX_BATCH} productos para revisar.")
            ids = [UUID(value) for value in ids]
            eligible = pending_batch_products(request.user, group.pk, **{
                "company": form.cleaned_data["company"], "query": form.cleaned_data["q"],
                "shared_only": form.cleaned_data["shared_only"],
            })
            if eligible.filter(pk__in=ids).count() != len(ids):
                raise ValidationError("La selección cambió o contiene productos fuera de la empresa y filtros elegidos.")
            proposals = review_batch(request.user, group.pk, ids)
            for proposal in proposals:
                proposal["token"] = signing.dumps({
                    "group": str(group.pk), "user": str(request.user.pk),
                    "company": str(form.cleaned_data["company"].pk), "snapshot": proposal["snapshot"],
                }, salt=BATCH_SALT) if not proposal["error"] else ""
            return render(request, "inventory/group_catalog/batch_review.html", {
                **context, "proposals": proposals,
            })
        except (signing.BadSignature, KeyError, TypeError, ValueError):
            form.add_error(None, "La revisión expiró o no es válida. Selecciona nuevamente los productos.")
        except (ValidationError, IntegrityError) as error:
            _add_error(form, error)
    products = pending_batch_products(
        request.user, group.pk, company=form.cleaned_data["company"], query=form.cleaned_data["q"],
        shared_only=form.cleaned_data["shared_only"],
    )
    return render(request, "inventory/group_catalog/batch.html", {
        **context, "page_obj": _page(request, products),
    })


def _selection_token(request, group, product):
    return signing.dumps({
        "group": str(group.pk), "user": str(request.user.pk), "product": str(product.pk), "version": product_version(product),
    }, salt=SELECTION_SALT)


@_catalog_view
def candidates(request, group, pk):
    products = scoped_products(request.user, group.pk)
    source = get_object_or_404(matching_products(products), pk=pk)
    query = _query(request)
    source_evidence = evidence(source)
    local = _prioritize(_search_products(products.exclude(company=source.company).filter(active=True), query), source, source_evidence)
    local_page = _page(request, matching_products(local))
    writable = scoped_products(request.user, group.pk, for_write=True)
    writable_ids = set(writable.filter(pk__in=[source.pk, *(product.pk for product in local_page)]).values_list("pk", flat=True))
    can_select = can_manage_catalog(request.user, group.pk) and source.pk in writable_ids and source.active and not source.group_product_id
    rows = []
    for product in local_page:
        classification, signals = compare(source_evidence, evidence(product))
        selectable = can_select and product.pk in writable_ids and not product.group_product_id and classification not in {"Conflicto de SKU", "Medidas diferentes"}
        rows.append({"product": product, "classification": classification, "evidence": signals, "token": _selection_token(request, group, product) if selectable else ""})
    masters = search_masters(group.pk, request.GET.get("master_q", "").strip()[:120]).filter(active=True)
    master_rows = []
    for master in _prioritize(masters, source, source_evidence, masters=True)[:25]:
        classification, signals = compare(source_evidence, evidence(master))
        master_rows.append({"master": master, "classification": classification, "evidence": signals})
    return render(request, "inventory/group_catalog/candidates.html", {
        "group": group, "product": source, "query": query, "page_obj": local_page, "rows": rows,
        "source_token": _selection_token(request, group, source) if can_select else "",
        "master_rows": master_rows, "master_query": request.GET.get("master_q", "").strip()[:120],
    })


@_catalog_view
@require_http_methods(["GET", "POST"])
def product_link(request, group, pk):
    product = get_object_or_404(scoped_products(request.user, group.pk).select_related("company", "unit", "group_product"), pk=pk)
    can_edit = can_manage_catalog(request.user, group.pk) and scoped_products(request.user, group.pk, for_write=True).filter(pk=pk).exists()
    can_verify = scoped_companies(request.user, group.pk, MANAGE_EQUIVALENCE).filter(pk=product.company_id).exists()
    master_query = request.GET.get("q", "").strip()[:120]
    masters = search_masters(group.pk, master_query).filter(active=True)
    listed_ids = list(masters.values_list("pk", flat=True)[:40])
    try:
        requested_master = UUID(request.GET.get("master", ""))
    except ValueError:
        requested_master = None
    choices = search_masters(group.pk).filter(active=True, pk__in=[*listed_ids, product.group_product_id, requested_master])
    form = ProductLinkForm(request.POST or None, master_choices=choices, can_verify=can_verify, initial={
        "version": product_version(product), "master": requested_master or product.group_product_id,
        "factor": product.group_factor, "justification": product.group_factor_evidence,
    })
    if request.method == "POST":
        if not can_edit:
            raise PermissionDenied
        unlink = request.POST.get("action") == "unlink"
        if unlink:
            for key in ("master", "factor", "justification"):
                form.fields.pop(key, None)
        if form.is_valid():
            try:
                change_link(
                    request.user, group.pk, product.pk, form.cleaned_data["version"],
                    master_id=None if unlink else form.cleaned_data["master"].pk, factor=form.cleaned_data.get("factor"),
                    justification=form.cleaned_data.get("justification", ""), reason=form.cleaned_data["reason"],
                )
            except (ValidationError, IntegrityError) as error:
                _add_error(form, error)
            else:
                messages.success(request, "Vínculo actualizado.")
                return redirect("inventory:group_product_link", pk=product.pk)
    history = AuditLog.objects.filter(
        entity="GroupProductLink", entity_id=str(product.pk), meta_data__group=str(group.pk), meta_data__company=str(product.company_id),
    )
    return render(request, "inventory/group_catalog/link.html", {
        "group": group, "product": product, "form": form, "can_edit": can_edit, "query": master_query,
        "page_obj": _page(request, history),
    })
