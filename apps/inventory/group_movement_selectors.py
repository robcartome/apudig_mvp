from django.db.models import Q

from apps.companies.selectors import permitted_group_stores

from .models import Movement


READ_GROUP_MOVEMENTS = "read.company_groups.movements"


def group_movement_stores(user, group_id):
    return permitted_group_stores(user, group_id, READ_GROUP_MOVEMENTS)


def group_movements(stores):
    rows = Movement.objects.filter(store_id__in=stores)
    # A transfer must not expose the name of a warehouse outside the allowed scope.
    for field in ("warehouse", "warehouse_origin", "warehouse_dest"):
        rows = rows.filter(Q(**{f"{field}__isnull": True}) | Q(**{f"{field}__store_id__in": stores}))
    return rows.select_related("store__company", "warehouse", "warehouse_origin", "warehouse_dest").order_by("-date", "-pk")


def filter_group_movements(rows, data):
    for key, field in {"company": "store__company", "store": "store", "status": "status",
                       "date_from": "date__date__gte", "date_to": "date__date__lte"}.items():
        if data.get(key):
            rows = rows.filter(**{field: data[key]})
    if data.get("q"):
        query = data["q"]
        rows = rows.filter(Q(number__icontains=query) | Q(series__icontains=query) | Q(reason__icontains=query)
                           | Q(reference_doc__icontains=query))
    return rows
