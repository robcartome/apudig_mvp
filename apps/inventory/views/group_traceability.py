from calendar import monthrange

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from apps.companies.group_list_forms import GroupListFilters
from apps.companies.models import Store
from apps.companies.selectors import get_user_selectable_accesses

from ..group_catalog_selectors import search_masters
from ..group_traceability import traceability_lines, traceability_sources


KINDS = {"purchases": "Compras", "sales": "Ventas", "movements": "Movimientos"}


class TraceabilityFilters(GroupListFilters):
    kind = forms.ChoiceField(label="Origen", choices=[("", "Todos"), *KINDS.items()], required=False)

    def __init__(self, data, *, stores, group):
        data = data.copy()
        if not data.get("date_from") and not data.get("date_to"):
            today = timezone.localdate()
            data["date_from"] = today.replace(day=1).isoformat()
            data["date_to"] = today.replace(day=monthrange(today.year, today.month)[1]).isoformat()
        super().__init__(data, stores=stores, statuses=[])
        self.fields.pop("status")
        for key in ("date_from", "date_to"):
            self.fields[key].required = True
            self.fields[key].widget.format = "%Y-%m-%d"
        self.fields["q"].widget.attrs["placeholder"] = "SKU local o maestro, artículo o comprobante"
        self.fields["master"] = forms.ModelChoiceField(
            label="Producto maestro", queryset=search_masters(group.pk).filter(
                local_products__company_id__in=stores.values("company_id"),
            ).distinct(), required=False,
            widget=forms.HiddenInput(),
        )


def _report_row(kind, line, access_ids):
    if kind == "purchases":
        doc = line.purchase_document
        return {"doc": doc, "date": doc.issue_date, "reference": f"{doc.series}-{doc.number}",
                "url": reverse("purchases:group_purchase_detail", args=[doc.pk]),
                "document_type": doc.document_type.name, "supplier": doc.supplier_name,
                "status": doc.get_document_status_display(), "line": line}
    if kind == "sales":
        doc = line.sales_document
        return {"doc": doc, "date": doc.issue_date, "reference": f"{doc.series_code}-{doc.number}",
                "url": reverse("sales:document_detail", args=[doc.pk]), "access": access_ids.get(doc.store_id),
                "status": doc.get_status_display(), "line": line}
    movement = line.movement
    return {"doc": movement, "date": movement.date, "reference": movement.operation_code,
            "url": reverse("inventory:movement_detail", args=[movement.pk]), "access": access_ids.get(movement.store_id),
            "warehouse": movement.warehouse or movement.warehouse_origin, "destination": movement.warehouse_dest,
            "status": f"{movement.get_type_display()} · {movement.get_status_display()}", "line": line}


@login_required
@require_safe
@never_cache
def group_traceability(request):
    group = request.active_company_group
    if not group:
        raise Http404
    stores = traceability_sources(request.user, group.pk)
    scope = Store.objects.filter(
        Q(pk__in=stores["purchases"]) | Q(pk__in=stores["sales"]) | Q(pk__in=stores["movements"]),
    ).order_by()
    if not scope.exists():
        raise Http404
    form = TraceabilityFilters(request.GET, stores=scope, group=group)
    context = {"group": group, "form": form}
    if not form.is_valid():
        return render(request, "inventory/group_traceability.html", context, status=400)
    context["master"] = form.cleaned_data["master"]
    context["purchase_view"] = form.cleaned_data["kind"] == "purchases"
    sections = []

    def page_url(param, number):
        query = form.data.copy()
        query[param] = number
        return f"?{query.urlencode()}"

    for kind, lines in traceability_lines(group.pk, stores, form.cleaned_data):
        if not stores[kind].exists():
            continue
        param = f"page_{kind}"
        page = Paginator(lines, 25).get_page(request.GET.get(param))
        access_ids = {}
        if kind != "purchases":
            store_ids = {
                (line.sales_document if kind == "sales" else line.movement).store_id for line in page
            }
            access_ids = dict(get_user_selectable_accesses(request.user).filter(
                store_id__in=store_ids,
            ).values_list("store_id", "pk"))
        sections.append({"kind": kind, "title": KINDS[kind], "page": page,
                         "previous": page_url(param, page.previous_page_number()) if page.has_previous() else "",
                         "next": page_url(param, page.next_page_number()) if page.has_next() else "",
                         "rows": [_report_row(kind, line, access_ids) for line in page]})
    return render(request, "inventory/group_traceability.html", {**context, "sections": sections})

