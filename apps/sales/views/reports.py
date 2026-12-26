from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.paginator import Paginator
from django.db.models import Count, Sum
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import render
from django.views.decorators.http import require_GET

from apps.companies.models import Store
from apps.users.permissions import user_can_access_context, user_has_company_permission
from ..report_forms import ProductsSoldReportForm, SalesReportForm
from ..product_report import (
    group_token, product_report_documents, product_report_lines,
    product_report_price_summary, product_report_summary, products_sold_xlsx, read_group_token,
)
from ..reports import HEADERS, report_columns, sales_report_rows, sales_report_xlsx
from ..selectors import get_sales_report_documents, get_sales_report_totals
from .documents import _get_ids


@login_required
@require_GET
def delivery_report(request):
    from .documents import _require_document_permission
    from ..delivery_reports import DeliveryReportForm, VIEWS, export_report, report_rows, report_table

    denied = _require_document_permission(request, "read")
    if denied:
        return denied
    company_id, store_id = _get_ids(request)
    store = Store.objects.select_related("company").get(pk=store_id, company_id=company_id)
    form = DeliveryReportForm(request.GET, store=store)
    rows, indicators = [], []
    view = "pending"
    if form.is_valid():
        view = form.cleaned_data["view"] or view
        rows, indicators = report_rows(store, form.cleaned_data)
    elif request.GET.get("export") == "xlsx":
        return HttpResponseForbidden("Revise los filtros antes de exportar.")
    table = report_table(view, rows)
    headers = next(table)
    if request.GET.get("export") == "xlsx":
        return export_report(["Empresa", "Sucursal", *headers],
                             ([store.company.name, store.name, *row] for row in table))
    page = Paginator(rows, 50).get_page(request.GET.get("page"))
    data = report_table(view, page.object_list)
    next(data)
    query = request.GET.copy()
    query.pop("page", None)
    query.pop("export", None)
    return render(request, "sales/delivery_report.html", {
        "form": form, "store": store, "view": view, "views": VIEWS.items(),
        "indicators": indicators, "headers": headers, "page": page,
        "rows": zip(page.object_list, data), "query": query.urlencode(),
    })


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


@login_required
@require_GET
def products_sold_report(request):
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
    form = ProductsSoldReportForm(request.GET, stores=stores, company_id=company_id)
    query = request.GET.copy()
    for name in ("page", "export", "group"):
        query.pop(name, None)
    context = {"form": form, "report_query": query.urlencode(), "active_store_id": str(active_store_id)}
    valid = form.is_valid()
    context["report_valid"] = valid
    if valid:
        lines = product_report_lines(company_id, stores, form.cleaned_data)
        summary = product_report_summary(lines)
        if request.GET.get("group"):
            try:
                group = read_group_token(request.GET["group"])
            except (signing.BadSignature, ValueError, TypeError):
                raise Http404
            row = summary.filter(**group).first()
            if row is None:
                raise Http404
            documents = product_report_documents(lines, group)
            context.update({
                "group_row": row, "group_token": request.GET["group"],
                "page_obj": Paginator(documents, 50).get_page(request.GET.get("page")),
            })
            return render(request, "sales/products_sold_documents.html", context)
        if request.GET.get("export") == "xlsx":
            if form.cleaned_data["include_prices"]:
                summary = product_report_price_summary(lines)
            return products_sold_xlsx(summary, {**form.cleaned_data, "company_id": company_id})
        page = Paginator(summary, 50).get_page(request.GET.get("page"))
        rows = list(page.object_list)
        for rank, row in enumerate(rows, page.start_index()):
            row.update(rank=rank, token=group_token(row))
        context.update({
            "page_obj": page, "rows": rows,
            "distinct_products": lines.exclude(report_product="").aggregate(count=Count("product_id", distinct=True))["count"],
            "document_count": lines.aggregate(count=Count("sales_document_id", distinct=True))["count"],
            "unit_totals": lines.values("report_unit").annotate(quantity=Sum("net_quantity")).order_by("report_unit"),
        })
    return render(request, "sales/products_sold_report.html", context, status=200 if valid else 400)
