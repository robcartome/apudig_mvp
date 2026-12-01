from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import HttpResponseForbidden
from django.shortcuts import render
from django.views.decorators.http import require_GET

from apps.companies.models import Store
from apps.users.permissions import user_can_access_context, user_has_company_permission
from ..report_forms import SalesReportForm
from ..reports import HEADERS, report_columns, sales_report_rows, sales_report_xlsx
from ..selectors import get_sales_report_documents, get_sales_report_totals
from .documents import _get_ids


@login_required
@require_GET
def sales_report(request):
    company_id, active_store_id = _get_ids(request)
    if not user_can_access_context(request.user, company_id, active_store_id):
        return HttpResponseForbidden("No tienes acceso a esta empresa o tienda.")
    candidates = Store.objects.filter(company_id=company_id, active=True).order_by("name")
    allowed_ids = [store.pk for store in candidates if (
        user_can_access_context(request.user, company_id, store.pk)
        and user_has_company_permission(request.user, company_id, "read.sales.documents", store.pk)
    )]
    if not allowed_ids:
        return HttpResponseForbidden("No tienes permiso para consultar ventas.")
    stores = candidates.filter(pk__in=allowed_ids)
    form = SalesReportForm(request.GET, company_id=company_id, stores=stores)
    totals, rows, page = [], [], None
    valid = form.is_valid()
    columns = report_columns(valid and form.cleaned_data["include_lines"])
    if valid:
        documents = get_sales_report_documents(company_id, stores, form.cleaned_data)
        totals = get_sales_report_totals(documents)
        if request.GET.get("export") == "xlsx":
            return sales_report_xlsx(documents, totals, form.cleaned_data)
        page = Paginator(documents, 50).get_page(request.GET.get("page"))
        rows = [[row[i] for i in columns] for row in sales_report_rows(page.object_list, form.cleaned_data["include_lines"])]
    query = request.GET.copy()
    query.pop("page", None)
    query.pop("export", None)
    return render(request, "sales/report.html", {
        "form": form, "totals": totals, "rows": rows, "headers": [HEADERS[i] for i in columns],
        "page_obj": page, "report_query": query.urlencode(), "report_valid": valid,
    }, status=200 if valid else 400)
