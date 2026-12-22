from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .group_purchase_exports import group_purchase_pdf, group_purchases_xlsx
from .group_purchase_forms import GroupPurchaseFilters
from .group_purchase_selectors import (
    document_lines, document_payment_rows, document_receipts, filter_group_purchases, group_purchase_documents,
    administrative_purchase_stores, group_purchase_stores, purchase_totals, purchase_visibility,
)
from .group_registration import group_registration_stores, original_allowed
from .group_price_selectors import can_open_price_history
from .models import PurchaseMode

PAGE_SIZE = 25


def _group_purchase_scope(request, *, administrative=False):
    group = request.active_company_group
    if group is None:
        raise Http404
    scope = administrative_purchase_stores if administrative else group_purchase_stores
    stores = scope(request.user, group.pk)
    if not stores.exists():
        raise Http404
    documents = group_purchase_documents(stores)
    return group, stores, purchase_visibility(request.user, group.pk, documents)


@login_required
@require_safe
@never_cache
def group_purchase_list(request):
    group, stores, documents = _group_purchase_scope(request, administrative=True)
    can_register = group_registration_stores(request.user, group.pk).exists()
    can_compare_prices = can_open_price_history(request.user, group.pk)
    can_filter_payments = documents.filter(can_view_payments=True).exists()
    form = GroupPurchaseFilters(request.GET, stores, documents, can_filter_payments)
    if not form.is_valid():
        if request.GET.get("format") == "xlsx":
            raise Http404
        return render(request, "purchases/group_list.html", {
            "group": group, "form": form, "can_register": can_register, "can_compare_prices": can_compare_prices,
        }, status=400)
    filtered = filter_group_purchases(documents, group.pk, form.cleaned_data).select_related(
        "company", "store", "document_type",
    )
    totals = list(purchase_totals(filtered))
    archived_totals = list(purchase_totals(filtered, PurchaseMode.DOCUMENTARY))
    show_amounts = bool(totals or archived_totals) or filtered.filter(can_view_amounts=True).exists()
    show_payments = can_filter_payments and filtered.filter(can_view_payments=True, mode=PurchaseMode.OPERATIONAL).exists()
    if request.GET.get("format") == "xlsx":
        return group_purchases_xlsx(filtered, totals, show_amounts=show_amounts, show_payments=show_payments,
                                    archived_totals=archived_totals)
    page = Paginator(filtered, PAGE_SIZE).get_page(request.GET.get("page"))
    query = form.data.copy()
    query.pop("page", None)
    query.pop("format", None)
    return render(request, "purchases/group_list.html", {
        "group": group, "form": form, "page_obj": page, "totals": totals, "archived_totals": archived_totals,
        "can_register": can_register, "can_compare_prices": can_compare_prices,
        "show_amounts": show_amounts, "show_payments": show_payments,
        "list_filters": {"pagination_query": query.urlencode()},
    })


def _group_purchase_detail(request, pk, *, pdf=False):
    group, _, documents = _group_purchase_scope(request)
    if pdf:
        documents = documents.filter(can_view_pdf=True)
    document = get_object_or_404(documents.select_related("company", "store", "document_type"), pk=pk)
    return group, document, document_lines().filter(purchase_document=document)


@login_required
@require_safe
@never_cache
def group_purchase_detail(request, pk):
    group, document, lines = _group_purchase_detail(request, pk)
    return render(request, "purchases/group_detail.html", {
        "group": group, "document": document, "lines": lines, "receipts": document_receipts(document),
        "payments": document_payment_rows(document) if document.can_view_payments and not document.is_documentary else (),
        "can_access_originals": any(original_allowed(request.user, document.store, action, group_id=group.pk)
                                    for action in ("read", "create", "manage")),
    })


@login_required
@require_safe
@never_cache
def group_purchase_document_pdf(request, pk):
    _, document, lines = _group_purchase_detail(request, pk, pdf=True)
    return group_purchase_pdf(document, lines)
