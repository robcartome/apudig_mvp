"""Navigation derived from the same selectors that authorize group views."""
from django.urls import reverse

from .models import Company
from .selectors import selectable_company_groups


GROUP_DESTINATIONS = {
    "overview": "company_group_workspace",
    "catalog": "inventory:group_catalog",
    "pending": "inventory:group_unlinked_products",
    "batch": "inventory:group_catalog_batch",
    "stock": "inventory:group_stock",
    "movements": "inventory:group_movement_list",
    "traceability": "inventory:group_traceability",
    "purchases": "purchases:group_purchase_list",
    "prices": "purchases:group_price_history",
    "sales": "sales:group_document_list",
}


def group_navigation_context(request):
    context = {"active_company_group": getattr(request, "active_company_group", None),
               "available_groups": [], "group_modules": {}, "navigation_group": None}
    if not request.user.is_authenticated:
        return context
    groups = list(selectable_company_groups(request.user).order_by("name", "pk"))
    context["available_groups"] = groups
    active = context["active_company_group"]
    company = getattr(request, "active_company_id", None)
    company_group = Company.objects.filter(pk=company).values_list("group_id", flat=True).first() if company and not active else None
    group = active or next((g for g in groups if g.pk == company_group), None)
    if group is None:
        return context
    context["navigation_group"] = group

    from apps.inventory.group_catalog_selectors import can_manage_catalog, can_read_catalog
    from apps.inventory.group_stock_selectors import group_stock_warehouses
    from apps.inventory.group_movement_selectors import group_movement_stores
    from apps.purchases.group_purchase_selectors import administrative_purchase_stores
    from apps.purchases.group_price_selectors import can_open_price_history
    from apps.sales.group_selectors import group_sales_stores

    def item(destination, title, permitted):
        if not permitted:
            return None
        route = GROUP_DESTINATIONS[destination]
        url = reverse(route)
        return {"destination": destination, "title": title, "url": url,
                "active": bool(active and request.path.startswith(url))}

    catalog = can_read_catalog(request.user, group.pk)
    purchases = administrative_purchase_stores(request.user, group.pk).exists()
    sales = group_sales_stores(request.user, group.pk).exists()
    movements = group_movement_stores(request.user, group.pk).exists()
    context["can_trace_group_products"] = purchases or sales or movements
    sections = (
        ("purchases", "Compras", "ti-shopping-cart", [
            item("purchases", "Compras grupales", purchases),
            item("prices", "Precios de compra del grupo", can_open_price_history(request.user, group.pk)),
        ]),
        ("sales", "Ventas", "ti-receipt", [
            item("sales", "Ventas grupales", sales),
        ]),
        ("inventory", "Inventario", "ti-package", [
            item("stock", "Stock del grupo", group_stock_warehouses(request.user, group.pk).exists()),
            item("movements", "Movimientos grupales", movements),
            item("traceability", "Trazabilidad de productos del grupo", context["can_trace_group_products"]),
        ]),
        ("products", "Artículos", "ti-box", [
            item("catalog", "Productos maestros", catalog),
            item("pending", "Productos locales pendientes", catalog),
            item("batch", "Publicar productos existentes", can_manage_catalog(request.user, group.pk)),
        ]),
    )
    for key, title, icon, items in sections:
        entries = [entry for entry in items if entry]
        if entries:
            matched = [entry for entry in entries if entry["active"]]
            current = max(matched, key=lambda entry: len(entry["url"])) if matched else None
            for entry in entries:
                entry["active"] = entry is current
            context["group_modules"][key] = {"title": title, "icon": icon, "items": entries,
                                                   "active": any(entry["active"] for entry in entries)}
    return context
