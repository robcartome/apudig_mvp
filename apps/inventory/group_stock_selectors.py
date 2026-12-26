from collections import defaultdict
from decimal import Decimal, localcontext

from django.db.models import DecimalField, Exists, ExpressionWrapper, F, OuterRef, Q, Sum, Value

from apps.companies.models import Store
from apps.companies.selectors import group_company_contexts, group_stores

from .group_catalog_selectors import search_masters
from .models import Product, ProductSupplier, StockByWarehouse, Warehouse
from .selectors import stock_commitments, draft_stock_demand


READ_GROUP_STOCK = "read.company_groups.stock"
ZERO = Decimal("0")


def _group_stock_contexts(user, group_id):
    return (
        group_stores(user, group_id, READ_GROUP_STOCK, explicit=True),
        group_company_contexts(user, group_id, READ_GROUP_STOCK, explicit=True),
    )


def group_stock_stores(user, group_id):
    stores, companies = _group_stock_contexts(user, group_id)
    return Store.objects.filter(Q(pk__in=stores) | Q(company_id__in=companies), active=True)


def group_stock_warehouses(user, group_id):
    stores, companies = _group_stock_contexts(user, group_id)
    return Warehouse.objects.filter(
        Q(store_id__in=stores) | Q(store__company_id__in=companies), store__active=True, active=True,
    )


def _stock_products(warehouses):
    from .reservation_services import active_reservations
    return Product.objects.filter(company_id__in=warehouses.order_by().values("store__company_id")).filter(
        Q(tracks_inventory=True) | Q(pk__in=active_reservations().values("sales_document_line__product_id")))


def group_stock_masters(group_id, warehouses, query):
    local = _stock_products(warehouses).filter(group_product_id=OuterRef("pk"))
    masters = search_masters(group_id).filter(active=True).filter(Exists(local))
    if not query:
        return masters
    supplier_codes = ProductSupplier.objects.filter(
        product_id=OuterRef("pk"), company_id=OuterRef("company_id"), supplier__company_id=F("company_id"),
        active=True, supplier__active=True, supplier_code__icontains=query,
    )
    matches = local.filter(
        Q(sku__icontains=query) | Q(name__icontains=query) | Q(barcode__icontains=query) | Q(Exists(supplier_codes)),
    )
    return masters.filter(Q(pk__in=search_masters(group_id, query).order_by().values("pk")) | Q(Exists(matches)))


def stock_rows(products, warehouses, *, exclude_document=None):
    """One physical balance and one draft commitment per product and warehouse."""
    physical = StockByWarehouse.objects.filter(
        warehouse__in=warehouses, product__in=products, product__company_id=F("warehouse__store__company_id"),
    ).order_by().annotate(
        observed=ExpressionWrapper(F("quantity"), output_field=DecimalField(max_digits=26, decimal_places=6)),
        is_commitment=Value(0),
    ).values_list("product_id", "warehouse_id", "observed", "is_commitment")
    committed = stock_commitments().filter(
        sales_document__warehouse__in=warehouses, product__in=products,
        sales_document__warehouse__store_id=F("sales_document__store_id"),
        product__company_id=F("sales_document__store__company_id"),
    )
    committed = committed.values("product_id", "sales_document__warehouse_id").order_by().annotate(
        observed=Sum("committed_quantity"), is_commitment=Value(1),
    ).values_list("product_id", "sales_document__warehouse_id", "observed", "is_commitment")

    # Read physical stock and draft commitments in the same statement. Issuing a sale can change both.
    demand = draft_stock_demand().filter(sales_document__warehouse__in=warehouses, product__in=products,
        sales_document__warehouse__store_id=F("sales_document__store_id"), product__company_id=F("sales_document__store__company_id"))
    if exclude_document:
        demand = demand.exclude(sales_document_id=exclude_document)
    demand = demand.values("product_id", "sales_document__warehouse_id").order_by().annotate(
        observed=Sum("stock_quantity"), is_commitment=Value(2)).values_list("product_id", "sales_document__warehouse_id", "observed", "is_commitment")
    quantities = defaultdict(lambda: [ZERO, ZERO, ZERO])
    for product_id, warehouse_id, quantity, is_commitment in physical.union(committed, demand, all=True).iterator():
        quantities[product_id, warehouse_id][int(is_commitment)] = quantity
    keys = quantities.keys()
    product_by_id = {product.pk: product for product in products.filter(pk__in={key[0] for key in keys}).select_related("unit")}
    warehouse_by_id = {warehouse.pk: warehouse for warehouse in warehouses.filter(pk__in={key[1] for key in keys})
                       .select_related("store__company")}
    rows = []
    for key, (quantity, commitment, draft_quantity) in quantities.items():
        product = product_by_id.get(key[0])
        warehouse = warehouse_by_id.get(key[1])
        if product is None or warehouse is None or product.company_id != warehouse.store.company_id:
            continue
        rows.append({
            "product": product, "warehouse": warehouse,
            "physical": quantity, "committed": commitment, "available": quantity - commitment,
            "draft_demand": draft_quantity,
        })

    return rows


def summarize_group_stock(rows):
    with localcontext() as context:
        context.prec = 42
        totals = {"physical": ZERO, "committed": ZERO, "available": ZERO}
        pending = 0
        for row in rows:
            product = row["product"]
            factor = product.group_factor if product.group_factor_evidence.strip() else None
            row["normalized"] = None
            if factor is None or factor <= ZERO:
                pending += 1
                continue
            row["normalized"] = {key: row[key] * factor for key in totals}
            for key in totals:
                totals[key] += row["normalized"][key]
        # Pending-only data has no canonical subtotal.
        return {"rows": rows, "pending": pending, "totals": totals if not rows or pending < len(rows) else None}


def stock_groups(masters, warehouses, *, exclude_document=None):
    """Summaries for one page or export batch."""
    master_ids = [master.pk for master in masters]
    if not master_ids:
        return []
    products = _stock_products(warehouses).filter(group_product_id__in=master_ids)
    rows_by_master = defaultdict(list)
    for row in stock_rows(products, warehouses, exclude_document=exclude_document):
        rows_by_master[row["product"].group_product_id].append(row)
    return [
        {"master": master, **summarize_group_stock(sorted(rows_by_master[master.pk], key=_row_order))}
        for master in masters
    ]


def _row_order(row):
    warehouse, product = row["warehouse"], row["product"]
    return warehouse.store.company.name, warehouse.store.name, warehouse.name, product.sku, warehouse.pk, product.pk
