from decimal import localcontext

from django import forms
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from apps.companies.models import Company, Store
from apps.pos.models import PosTransaction
from apps.sales.models import SalesDocument
from apps.users.models import UserRole
from apps.users.permissions import user_can_access_context, user_has_company_permission

from ..group_stock_selectors import (
    ZERO, group_stock_stores, group_stock_warehouses, stock_groups, stock_rows, summarize_group_stock,
)
from ..models import Product, ProductUnit, Warehouse

DRAFT_SALT = "inventory.operational-group-stock"


@never_cache
@login_required
@require_safe
def related_company_stock(request, pk):
    """Informational availability for the current company's group."""
    company_id = request.active_company_id
    store_id = request.active_store_id
    if not company_id or not user_can_access_context(request.user, company_id, store_id):
        return HttpResponseForbidden()
    if not store_id and not request.user.is_superuser and not UserRole.objects.filter(
        user=request.user, company_id=company_id,
    ).exists():
        return HttpResponseForbidden()
    if request.GET.get("company") != company_id:
        return HttpResponse(status=409)

    company = get_object_or_404(Company.objects.select_related("group"), pk=company_id, group__is_active=True)
    product = get_object_or_404(
        Product.objects.select_related("group_product__unit"), pk=pk, company=company, active=True,
    )
    master = product.group_product
    report = None
    if product.tracks_inventory and master and master.active and master.group_id == company.group_id:
        warehouses = Warehouse.objects.filter(
            active=True, store__active=True, store__company__is_active=True, store__company__group=company.group,
        ).exclude(store__company=company)
        report, = stock_groups([master], warehouses)
    return render(None, "inventory/partials/related_company_stock.html", {"group": company.group, "report": report})


class StockQuery(forms.Form):
    company = forms.UUIDField()
    store = forms.UUIDField()
    warehouse = forms.UUIDField(required=False)
    unit = forms.UUIDField(required=False)
    quantity = forms.DecimalField(required=False, min_value=0, max_digits=15, decimal_places=4)
    draft = forms.CharField(required=False, max_length=300)
    pos_draft = forms.UUIDField(required=False)
    pos_session = forms.UUIDField(required=False)
    cart = forms.BooleanField(required=False)


def _draft_to_exclude(request, store, filters):
    if token := filters["draft"]:
        if filters["pos_draft"] or not user_has_company_permission(request.user, store.company_id, "manage.sales.documents", store.pk):
            return None
        try:
            user_id, store_id, document_id = signing.loads(token, salt=DRAFT_SALT, max_age=86400)
        except (signing.BadSignature, ValueError, TypeError):
            return None
        if user_id == str(request.user.pk) and store_id == str(store.pk):
            return SalesDocument.objects.filter(
                pk=document_id, store=store, status="DRAFT", pos_transaction__isnull=True,
            ).values_list("pk", flat=True).first()
    elif draft_id := filters["pos_draft"]:
        if filters["pos_session"] and user_has_company_permission(request.user, store.company_id, "read.pos", store.pk):
            return PosTransaction.objects.filter(
                pk=draft_id, store=store, company_id=store.company_id, status=PosTransaction.Status.DRAFT,
                sales_document__store=store, sales_document__status="DRAFT", cash_session__store=store,
                cash_session_id=filters["pos_session"], cash_session__status="OPEN",
            ).values_list("sales_document_id", flat=True).first()
    return None


def _selected_warehouse(store, pk):
    warehouses = Warehouse.objects.filter(store=store, active=True)
    if pk:
        return get_object_or_404(warehouses, pk=pk)
    candidates = list(warehouses.order_by("-is_default", "name", "pk")[:2])
    if candidates and (candidates[0].is_default or len(candidates) == 1):
        return candidates[0]
    return None


@never_cache
@login_required
@require_safe
def operational_group_stock(request, pk):
    if not request.active_company_id or not request.active_store_id or request.active_company_group:
        return HttpResponseForbidden()
    form = StockQuery(request.GET)
    if not form.is_valid():
        return HttpResponseBadRequest()
    filters = form.cleaned_data
    if (str(filters["company"]), str(filters["store"])) != (request.active_company_id, request.active_store_id):
        return HttpResponse(status=409)
    store = get_object_or_404(Store.objects.select_related("company"), pk=request.active_store_id,
                              company_id=request.active_company_id, active=True, company__is_active=True)
    group_id = store.company.group_id
    if not group_id or not group_stock_stores(request.user, group_id).filter(pk=store.pk).exists():
        return HttpResponseForbidden()
    products = Product.objects.filter(pk=pk, company_id=store.company_id)
    product = get_object_or_404(products.select_related("unit", "group_product__unit"))
    active = _selected_warehouse(store, filters["warehouse"]) if filters["warehouse"] or "warehouse" not in request.GET else None
    master = product.group_product
    if not master or not master.active or master.group_id != group_id or not product.tracks_inventory:
        master = None
    draft = _draft_to_exclude(request, store, filters)
    if (filters["draft"] or filters["pos_draft"]) and draft is None:
        return HttpResponseForbidden()
    if master:
        report, = stock_groups([master], group_stock_warehouses(request.user, group_id), exclude_document=draft)
        rows = report["rows"]
    else:
        rows = stock_rows(products.filter(tracks_inventory=True), Warehouse.objects.filter(
            active=True, store=store,
        ), exclude_document=draft)
        report = None
    active_row = next((row for row in rows if active and row["warehouse"].pk == active.pk and row["product"].pk == product.pk), None)
    if active and active_row is None and product.tracks_inventory:
        active_row = {"warehouse": active, "product": product, "physical": ZERO, "committed": ZERO, "available": ZERO}
    local = [row for row in rows if row["warehouse"].store.company_id == store.company_id]
    others = [row for row in rows if row["warehouse"].store.company_id != store.company_id]
    unit, factor = product.unit, 1
    if filters["unit"]:
        conversion = ProductUnit.objects.filter(product=product, unit_id=filters["unit"], active=True).select_related("unit").first()
        if conversion:
            unit, factor = conversion.unit, conversion.conversion_factor
        elif filters["unit"] != product.unit_id:
            return HttpResponseBadRequest()
    with localcontext() as context:
        context.prec = 42
        requested = (filters["quantity"] or ZERO) * factor
        equivalent = active_row["available"] / factor if active_row else None
    # The fragment has its own context. It does not need the site navigation or session menus.
    return HttpResponse(render_to_string("inventory/partials/operational_group_stock.html", {
        "product": product, "master": master, "active": active, "active_row": active_row,
        "local_rows": [row for row in local if row is not active_row], "other_rows": others, "report": report,
        "local_totals": summarize_group_stock(local) if master else None,
        "other_totals": summarize_group_stock(others) if master else None,
        "unit": unit, "factor": factor, "quantity": filters["quantity"], "requested": requested, "equivalent": equivalent,
        "short_local": bool(active_row and requested > active_row["available"] and any(row["available"] > ZERO for row in others)),
        "draft_excluded": bool(draft), "cart": filters["cart"], "checked_at": timezone.localtime(),
    }))
