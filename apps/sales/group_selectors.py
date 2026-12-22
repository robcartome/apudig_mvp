from django.db.models import Exists, OuterRef, Q

from apps.companies.selectors import permitted_group_stores

from .models import SalesDocument


READ_GROUP_SALES = "read.company_groups.sales"
READ_GROUP_SALES_AMOUNTS = "read.company_groups.sales_amounts"


def group_sales_stores(user, group_id):
    local = permitted_group_stores(user, group_id, "read.sales.documents")
    return permitted_group_stores(user, group_id, READ_GROUP_SALES).filter(pk__in=local)


def group_sales_documents(user, group_id, stores):
    amounts = permitted_group_stores(user, group_id, READ_GROUP_SALES_AMOUNTS)
    return SalesDocument.objects.filter(store_id__in=stores).annotate(
        can_view_amounts=Exists(amounts.filter(pk=OuterRef("store_id"))),
    ).select_related("store__company", "document_type").order_by("-issue_date", "-pk")


def filter_group_sales(documents, data):
    for key, field in {"company": "store__company", "store": "store", "status": "status",
                       "date_from": "issue_date__date__gte", "date_to": "issue_date__date__lte"}.items():
        if data.get(key):
            documents = documents.filter(**{field: data[key]})
    if data.get("q"):
        query = data["q"]
        documents = documents.filter(Q(series_code__icontains=query) | Q(number__icontains=query)
                                     | Q(customer_legal_name__icontains=query) | Q(customer_document_number__icontains=query))
    return documents
