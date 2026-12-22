from django.urls import path

from .views import group_catalog, group_stock
from .views.operational_group_stock import operational_group_stock, related_company_stock
from .views.group_movements import group_movement_list
from .views.group_traceability import group_traceability
from .views.masters import product_code_preview, product_master_picker, product_master_reactivate
from .views import (
    family_list, family_create, family_update, family_delete,
    admin_panel,
    bulk_import,
    bulk_import_errors,
    bulk_import_template,
    brand_create, brand_delete, brand_list, brand_update,
    category_create, category_delete, category_list, category_update,
    brand_search,
    category_search,
    customer_search,
    entry_create, exit_create,
    kardex_report,
    location_search,
    movement_copy, movement_delete, movement_detail, movement_edit, movement_list, movement_confirm,
    price_list_prices,
    pricelist_create, pricelist_del_price, pricelist_detail,
    pricelist_list, pricelist_set_default, pricelist_toggle, pricelist_update,
    pricelist_bulk_import, pricelist_bulk_template,
    pricelist_bulk_import_pl, pricelist_bulk_template_pl,
    price_report,
    product_create, product_delete, product_detail, product_list, product_set_active, product_update,
    product_quick_create, product_search, product_stock, product_stock_by_warehouse,
    stock_comparative_report,
    stock_report,
    stock_report_detail,
    movement_traceability_report,
    movement_operation_readonly,
    product_readonly,
    partner_readonly,
    supplier_search,
    transfer_create, adjustment_create,
    unit_create, unit_delete, unit_list, unit_update,
    warehouse_create, warehouse_delete, warehouse_list, warehouse_update,
    warehouse_location_create, warehouse_location_delete,
    warehouse_location_list, warehouse_location_update,
)

app_name = "inventory"

urlpatterns = [
    path("grupo/trazabilidad/", group_traceability, name="group_traceability"),
    path("grupo/movimientos/", group_movement_list, name="group_movement_list"),
    path("grupo/stock/", group_stock.group_stock, name="group_stock"),
    path("grupo/catalogo/", group_catalog.catalog, name="group_catalog"),
    path("grupo/catalogo/nuevo/", group_catalog.master_form, name="group_master_create"),
    path("grupo/catalogo/carga-masiva/", group_catalog.batch_publish, name="group_catalog_batch"),
    path("grupo/catalogo/<uuid:pk>/", group_catalog.master_detail, name="group_master_detail"),
    path("grupo/catalogo/<uuid:pk>/editar/", group_catalog.master_form, name="group_master_edit"),
    path("grupo/catalogo/<uuid:pk>/incorporar/", group_catalog.incorporation_destination, name="group_incorporation_destination"),
    path("grupo/productos/pendientes/", group_catalog.unlinked_products, name="group_unlinked_products"),
    path("grupo/productos/<uuid:pk>/candidatos/", group_catalog.candidates, name="group_product_candidates"),
    path("grupo/productos/<uuid:pk>/vinculo/", group_catalog.product_link, name="group_product_link"),
    path("api/products/code-preview/", product_code_preview, name="api_product_code_preview"),
    path("import/<str:entity>/", bulk_import, name="bulk_import"),
    path("import/<str:entity>/template/", bulk_import_template, name="bulk_import_template"),
    path("import/errors/<str:token>/", bulk_import_errors, name="bulk_import_errors"),

    # API (AJAX)
    path("api/products/",        product_search,       name="api_product_search"),
    path("api/products/stock/",  product_stock,        name="api_product_stock"),
    path("api/products/stock-by-warehouse/", product_stock_by_warehouse, name="api_product_stock_by_warehouse"),
    path("api/products/<uuid:pk>/related-stock/", related_company_stock, name="api_related_company_stock"),
    path("api/products/create/", product_quick_create, name="api_product_create"),
    path("api/price-list/<uuid:pk>/prices/", price_list_prices, name="api_price_list_prices"),
    path("api/suppliers/",       supplier_search,      name="api_supplier_search"),
    path("api/customers/",       customer_search,      name="api_customer_search"),
    path("api/locations/",       location_search,      name="api_location_search"),
    path("api/categories/",      category_search,      name="api_category_search"),
    path("api/brands/",          brand_search,         name="api_brand_search"),

    # Stock
    path("stock/", stock_report, name="stock_report"),

    # Reportes
    path("reportes/stock-almacen/", stock_report_detail, name="stock_report_detail"),
    path("reportes/stock-comparativo/", stock_comparative_report, name="stock_comparative_report"),
    path("reportes/kardex/", kardex_report, name="kardex_report"),
    path("reportes/movimientos-almacen/", movement_traceability_report, name="movement_traceability_report"),
    path("reportes/operacion/<uuid:pk>/", movement_operation_readonly, name="movement_operation_readonly"),
    path("reportes/producto/<uuid:pk>/", product_readonly, name="product_readonly"),
    path("reportes/socio/<str:kind>/<uuid:pk>/", partner_readonly, name="partner_readonly"),

    # Movements
    path("movements/", movement_list, name="movement_list"),
    path("movements/<uuid:pk>/", movement_detail, name="movement_detail"),
    path("movements/<uuid:pk>/edit/", movement_edit, name="movement_edit"),
    path("movements/<uuid:pk>/copy/", movement_copy, name="movement_copy"),
    path("movements/<uuid:pk>/confirm/", movement_confirm, name="movement_confirm"),
    path("movements/<uuid:pk>/delete/", movement_delete, name="movement_delete"),
    path("movements/entry/", entry_create, name="entry_create"),
    path("movements/exit/", exit_create, name="exit_create"),
    path("movements/transfer/", transfer_create, name="transfer_create"),
    path("movements/adjustment/", adjustment_create, name="adjustment_create"),

    path("families/", family_list, name="family_list"),
    path("families/new/", family_create, name="family_create"),
    path("families/<uuid:pk>/edit/", family_update, name="family_update"),
    path("families/<uuid:pk>/delete/", family_delete, name="family_delete"),

    # Categories
    path("categories/", category_list, name="category_list"),
    path("categories/new/", category_create, name="category_create"),
    path("categories/<uuid:pk>/edit/", category_update, name="category_update"),
    path("categories/<uuid:pk>/delete/", category_delete, name="category_delete"),

    # Brands
    path("brands/", brand_list, name="brand_list"),
    path("brands/new/", brand_create, name="brand_create"),
    path("brands/<uuid:pk>/edit/", brand_update, name="brand_update"),
    path("brands/<uuid:pk>/delete/", brand_delete, name="brand_delete"),

    # Units
    path("units/", unit_list, name="unit_list"),
    path("units/new/", unit_create, name="unit_create"),
    path("units/<uuid:pk>/edit/", unit_update, name="unit_update"),
    path("units/<uuid:pk>/delete/", unit_delete, name="unit_delete"),

    # Warehouses
    path("warehouses/", warehouse_list, name="warehouse_list"),
    path("warehouses/new/", warehouse_create, name="warehouse_create"),
    path("warehouses/<uuid:pk>/edit/", warehouse_update, name="warehouse_update"),
    path("warehouses/<uuid:pk>/delete/", warehouse_delete, name="warehouse_delete"),

    # Warehouse Locations
    path("locations/", warehouse_location_list, name="warehouse_location_list"),
    path("locations/new/", warehouse_location_create, name="warehouse_location_create"),
    path("locations/<uuid:pk>/edit/", warehouse_location_update, name="warehouse_location_update"),
    path("locations/<uuid:pk>/delete/", warehouse_location_delete, name="warehouse_location_delete"),

    # Admin panel
    path("admin/", admin_panel, name="admin_panel"),

    # Products
    path("products/", product_list, name="product_list"),
    path("products/new/", product_create, name="product_create"),
    path("products/new/catalog/", product_master_picker, name="product_master_picker"),
    path("products/new/catalog/<uuid:master_pk>/", product_create, name="product_from_master"),
    path("products/new/catalog/<uuid:master_pk>/reactivate/<uuid:pk>/", product_master_reactivate, name="product_master_reactivate"),
    path("products/<uuid:pk>/", product_detail, name="product_detail"),
    path("products/<uuid:pk>/group-stock/", operational_group_stock, name="operational_group_stock"),
    path("products/<uuid:pk>/status/", product_set_active, name="product_set_active"),
    path("products/<uuid:pk>/edit/", product_update, name="product_update"),
    path("products/<uuid:pk>/delete/", product_delete, name="product_delete"),

    # Price lists
    path("price-lists/", pricelist_list, name="pricelist_list"),
    path("price-lists/new/", pricelist_create, name="pricelist_create"),
    path("price-lists/report/", price_report, name="price_report"),
    path("price-lists/import/", pricelist_bulk_import, name="pricelist_bulk_import"),
    path("price-lists/import/template/", pricelist_bulk_template, name="pricelist_bulk_template"),
    path("price-lists/<uuid:pk>/", pricelist_detail, name="pricelist_detail"),
    path("price-lists/<uuid:pk>/edit/", pricelist_update, name="pricelist_update"),
    path("price-lists/<uuid:pk>/toggle/", pricelist_toggle, name="pricelist_toggle"),
    path("price-lists/<uuid:pk>/set-default/", pricelist_set_default, name="pricelist_set_default"),
    path("price-lists/<uuid:pk>/price/delete/", pricelist_del_price, name="pricelist_del_price"),
    path("price-lists/<uuid:pk>/import/", pricelist_bulk_import_pl, name="pricelist_bulk_import_pl"),
    path("price-lists/<uuid:pk>/import/template/", pricelist_bulk_template_pl, name="pricelist_bulk_template_pl"),
]
