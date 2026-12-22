from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from apps.companies.group_list_forms import GroupListFilters

from ..group_movement_selectors import filter_group_movements, group_movement_stores, group_movements
from ..models import MovementStatus


@login_required
@require_safe
@never_cache
def group_movement_list(request):
    group = request.active_company_group
    if group is None:
        raise Http404
    stores = group_movement_stores(request.user, group.pk)
    if not stores.exists():
        raise Http404
    form = GroupListFilters(request.GET, stores=stores, statuses=MovementStatus.choices)
    context = {"group": group, "form": form, "title": "Movimientos grupales", "list_url": "inventory:group_movement_list",
               "table_template": "inventory/partials/group_movements_table.html"}
    if not form.is_valid():
        return render(request, "components/group_list.html", context, status=400)
    rows = filter_group_movements(group_movements(stores), form.cleaned_data)
    return render(request, "components/group_list.html", {
        **context, "page_obj": Paginator(rows, 25).get_page(request.GET.get("page")),
    })
