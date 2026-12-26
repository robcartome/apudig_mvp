from itertools import islice
from tempfile import SpooledTemporaryFile

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from apps.companies.models import Company, Store

from ..group_stock_selectors import group_stock_masters, group_stock_warehouses, stock_groups
from ..models import Warehouse


PAGE_SIZE = 20


class GroupStockFilters(forms.Form):
    q = forms.CharField(label="Buscar producto", required=False, max_length=120, widget=forms.TextInput(attrs={
        "class": "form-control", "placeholder": "Nombre, SKU o código",
    }))
    company = forms.ModelChoiceField(label="Empresa", required=False, empty_label="Todas", queryset=Company.objects.none())
    store = forms.ModelChoiceField(label="Sucursal", required=False, empty_label="Todas", queryset=Store.objects.none())
    warehouse = forms.ModelChoiceField(label="Almacén", required=False, empty_label="Todos", queryset=Warehouse.objects.none())
    master = forms.UUIDField(required=False, widget=forms.HiddenInput)

    def __init__(self, data, warehouses):
        super().__init__(data)
        self.fields["company"].queryset = Company.objects.filter(pk__in=warehouses.order_by().values("store__company_id")).order_by("name", "pk")
        self.fields["store"].queryset = Store.objects.filter(pk__in=warehouses.order_by().values("store_id")).select_related("company").order_by("company__name", "name", "pk")
        self.fields["warehouse"].queryset = warehouses.select_related("store__company").order_by("store__company__name", "store__name", "name", "pk")
        for name in ("company", "store", "warehouse"):
            self.fields[name].widget.attrs["class"] = "form-select"


@login_required
@require_safe
@never_cache
def group_stock(request):
    group = request.active_company_group
    if group is None:
        raise Http404
    warehouses = group_stock_warehouses(request.user, group.pk)
    if not warehouses.exists():
        raise Http404
    form = GroupStockFilters(request.GET, warehouses)
    if form.is_valid():
        filters = form.cleaned_data
        selected_master = None
        if filters["master"]:
            selected_master = get_object_or_404(group_stock_masters(group.pk, warehouses, ""), pk=filters["master"])
        for field, lookup in (("company", "store__company"), ("store", "store"), ("warehouse", "pk")):
            if filters[field]:
                warehouses = warehouses.filter(**{lookup: filters[field].pk})
        masters = group_stock_masters(group.pk, warehouses, filters["q"])
        if selected_master:
            masters = masters.filter(pk=selected_master.pk)
        if request.GET.get("format") == "xlsx":
            return _group_stock_export(masters, warehouses)
        page = Paginator(masters, PAGE_SIZE).get_page(request.GET.get("page"))
        rows = stock_groups(list(page), warehouses)
    else:
        if request.GET.get("format") == "xlsx":
            raise Http404
        rows, page, selected_master = [], None, None
    query = request.GET.copy()
    query.pop("page", None)
    query.pop("format", None)
    return render(request, "inventory/group_stock.html", {
        "group": group, "form": form, "groups": rows, "page_obj": page, "selected_master": selected_master,
        "list_filters": {"pagination_query": query.urlencode()},
    }, status=200 if page is not None else 400)


def _group_stock_export(masters, warehouses):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell

    def append(sheet, values):
        cells = []
        for value in values:
            if isinstance(value, str):
                cell = WriteOnlyCell(sheet, value=value)
                cell.data_type = "s"
                cells.append(cell)
            else:
                cells.append(value)
        sheet.append(cells)

    workbook = Workbook(write_only=True)
    summary = workbook.create_sheet("Resumen")
    details = workbook.create_sheet("Por almacén")
    summary.freeze_panes = "C2"
    details.freeze_panes = "D2"
    append(summary, ["Producto maestro", "SKU maestro", "Unidad canónica", "Físico verificado",
                     "Comprometido verificado", "Disponible verificado", "Filas pendientes"])
    append(details, ["Producto maestro", "SKU maestro", "Unidad canónica", "Empresa", "Sucursal", "Almacén",
                     "Producto local", "SKU local", "Estado del producto", "Unidad local", "Físico local",
                     "Comprometido local", "Disponible local", "Equivalencia", "Físico canónico",
                     "Comprometido canónico", "Disponible canónico", "Demanda borradores local"])
    master_iter = masters.iterator(chunk_size=PAGE_SIZE)
    while batch := list(islice(master_iter, PAGE_SIZE)):
        for item in stock_groups(batch, warehouses):
            master = item["master"]
            identity = (master.name, master.sku, master.unit.code)
            totals = item["totals"] or {}
            append(summary, [*identity, totals.get("physical"), totals.get("committed"), totals.get("available"), item["pending"]])
            for row in item["rows"]:
                product, warehouse = row["product"], row["warehouse"]
                normalized = row["normalized"] or {}
                append(details, [
                    *identity, warehouse.store.company.name, warehouse.store.name, warehouse.name,
                    product.name, product.sku, "Activo" if product.active else "Inactivo", product.unit.code,
                    row["physical"], row["committed"], row["available"],
                    "Verificada" if row["normalized"] is not None else "Pendiente",
                    normalized.get("physical"), normalized.get("committed"), normalized.get("available"), row["draft_demand"],
                ])
    output = SpooledTemporaryFile(max_size=4 * 1024 * 1024)
    try:
        workbook.save(output)
        output.seek(0)
        return FileResponse(output, as_attachment=True, filename="stock-grupo.xlsx")
    except Exception:
        output.close()
        raise
