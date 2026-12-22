from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from apps.companies.group_list_forms import GroupListFilters

from ..group_selectors import filter_group_sales, group_sales_documents, group_sales_stores
from ..models import SALES_DOCUMENT_STATUS_CHOICES


@login_required
@require_safe
@never_cache
def group_document_list(request):
    group = request.active_company_group
    if group is None:
        raise Http404
    stores = group_sales_stores(request.user, group.pk)
    if not stores.exists():
        raise Http404
    form = GroupListFilters(request.GET, stores=stores, statuses=SALES_DOCUMENT_STATUS_CHOICES)
    context = {"group": group, "form": form, "title": "Ventas grupales", "list_url": "sales:group_document_list",
               "table_template": "sales/partials/group_documents_table.html"}
    if not form.is_valid():
        return render(request, "components/group_list.html", context, status=400)
    documents = filter_group_sales(group_sales_documents(request.user, group.pk, stores), form.cleaned_data)
    return render(request, "components/group_list.html", {
        **context, "page_obj": Paginator(documents, 25).get_page(request.GET.get("page")),
        "show_amounts": documents.filter(can_view_amounts=True).exists(),
    })
