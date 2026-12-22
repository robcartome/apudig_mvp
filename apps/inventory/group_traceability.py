from datetime import datetime, time

from django.db.models import F, Q, Value
from django.db.models.functions import Concat
from django.utils import timezone

from apps.purchases.group_purchase_selectors import administrative_purchase_stores, document_lines, group_purchase_documents
from apps.sales.group_selectors import group_sales_stores
from apps.sales.models import SalesDocumentLine

from .group_movement_selectors import group_movement_stores, group_movements
from .models import MovementDetail


def traceability_sources(user, group_id):
    return {
        "purchases": administrative_purchase_stores(user, group_id),
        "sales": group_sales_stores(user, group_id),
        "movements": group_movement_stores(user, group_id),
    }


def traceability_lines(group_id, stores, filters):
    purchases = document_lines().filter(
        purchase_document__in=group_purchase_documents(stores["purchases"]),
    ).select_related("purchase_document__store__company", "purchase_document__document_type")
    sales = SalesDocumentLine.objects.filter(
        sales_document__store_id__in=stores["sales"],
        product__company_id=F("sales_document__store__company_id"),
    ).select_related("sales_document__store__company")
    movements = MovementDetail.objects.filter(
        movement__in=group_movements(stores["movements"]),
        product__company_id=F("movement__store__company_id"),
    ).select_related("movement__store__company", "movement__warehouse", "movement__warehouse_origin", "movement__warehouse_dest")
    sources = (
        ("purchases", purchases, "purchase_document", "issue_date"),
        ("sales", sales, "sales_document", "issue_date"),
        ("movements", movements, "movement", "date"),
    )
    for kind, lines, parent, date_field in sources:
        if filters["kind"] and filters["kind"] != kind:
            continue
        lines = lines.filter(product__company__group_id=group_id).select_related("product")
        if filters["master"]:
            lines = lines.filter(product__group_product=filters["master"])
        if filters["company"]:
            lines = lines.filter(product__company=filters["company"])
        if filters["store"]:
            lines = lines.filter(**{f"{parent}__store": filters["store"]})
        if filters["q"]:
            query = filters["q"]
            matches = (
                Q(product__name__icontains=query) | Q(product__sku__icontains=query)
                | Q(product__barcode__icontains=query) | Q(**{f"{parent}__number__icontains": query})
                | (
                    Q(product__group_product__group_id=group_id)
                    & (Q(product__group_product__sku__icontains=query) | Q(product__group_product__name__icontains=query))
                )
            )
            if kind == "purchases" and "-" in query:
                lines = lines.alias(invoice_number=Concat(f"{parent}__series", Value("-"), f"{parent}__number"))
                matches |= Q(invoice_number__icontains=query)
            lines = lines.filter(matches)
        for key, lookup, boundary in (("date_from", "gte", time.min), ("date_to", "lte", time.max)):
            value = filters[key]
            if kind != "purchases":
                value = timezone.make_aware(datetime.combine(value, boundary))
            lines = lines.filter(**{f"{parent}__{date_field}__{lookup}": value})
        yield kind, lines.order_by(f"-{parent}__{date_field}", "-pk")
