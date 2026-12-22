import re

from django.db.models import Count, Exists, F, OuterRef, Prefetch, Q, Sum, Value
from django.db.models.functions import Replace
from django.db.models.lookups import Exact

from apps.companies.models import Store
from apps.companies.selectors import group_company_contexts, group_stores, selectable_company_groups
from apps.inventory.group_matching import normalize_sku
from apps.inventory.models import Movement, MovementType
from apps.users.models import UserRole, UserStore

from .models import (
    PurchaseDocument, PurchaseDocumentLine, PurchaseDocumentReceiptMatch, PurchaseDocumentStatus, PurchaseMode,
    SupplierPaymentAllocation, SupplierPaymentStatus,
)

READ_LOCAL_PURCHASES = "read.purchases.documents"
READ_GROUP_PURCHASES = "read.company_groups.purchases"
READ_AMOUNTS = "read.company_groups.purchase_amounts"
READ_PAYMENTS = "read.company_groups.purchase_payments"
READ_PDF = "read.company_groups.purchase_pdf"


def _permitted_stores(user, group_id, code):
    if user.is_authenticated and user.is_active and user.is_superuser:
        return Store.objects.filter(
            company__group_id=group_id, company__group__in=selectable_company_groups(user),
            company__is_active=True, active=True,
        ).order_by()
    branches = group_stores(user, group_id, code, explicit=True)
    companies = group_company_contexts(user, group_id, code, explicit=True)
    return Store.objects.filter(
        Q(pk__in=branches) | Q(company_id__in=companies), active=True, company__group_id=group_id,
    ).order_by()


def group_purchase_stores(user, group_id):
    local = _permitted_stores(user, group_id, READ_LOCAL_PURCHASES)
    return _permitted_stores(user, group_id, READ_GROUP_PURCHASES).filter(pk__in=local)


def administrative_purchase_stores(user, group_id):
    stores = group_purchase_stores(user, group_id)
    if user.is_superuser:
        return stores
    companies = UserRole.objects.filter(user=user).filter(
        Q(role__name__iexact="ADMIN") | Q(role__name__iexact="SUPERUSER"),
    ).values("company_id")
    branches = UserStore.objects.filter(user=user, is_active=True).filter(
        Q(role__iexact="ADMIN") | Q(role__iexact="SUPERUSER"),
    ).values("store_id")
    return stores.filter(Q(company_id__in=companies) | Q(pk__in=branches))


def group_purchase_documents(stores):
    return PurchaseDocument.objects.filter(
        store_id__in=stores, company_id=F("store__company_id"), supplier__company_id=F("company_id"),
    ).order_by("-issue_date", "-created_at", "-pk")


def purchase_visibility(user, group_id, documents):
    permissions = {
        "can_view_amounts": READ_AMOUNTS, "can_view_payments": READ_PAYMENTS, "can_view_pdf": READ_PDF,
    }
    off_scope_payments = SupplierPaymentAllocation.objects.filter(
        installment__purchase_document_id=OuterRef("pk"), payment__status=SupplierPaymentStatus.REGISTERED,
    ).exclude(
        payment__company_id=OuterRef("company_id"), payment__store_id=OuterRef("store_id"),
        payment__supplier_id=OuterRef("supplier_id"), payment__currency=OuterRef("currency"),
    )
    visible = documents.annotate(**{
        field: Exists(_permitted_stores(user, group_id, code).filter(pk=OuterRef("store_id")))
        for field, code in permissions.items()
    })
    return visible.annotate(
        can_view_payment_status=Q(can_view_payments=True, mode=PurchaseMode.OPERATIONAL) & ~Exists(off_scope_payments),
    )


def document_lines():
    return PurchaseDocumentLine.objects.filter(
        Q(product__company_id=F("purchase_document__company_id"))
        | Q(purchase_category__company_id=F("purchase_document__company_id")),
    ).select_related("product", "purchase_category")


def filter_group_purchases(documents, group_id, filters):
    for field, lookup in {
        "date_from": "issue_date__gte", "date_to": "issue_date__lte", "company": "company",
        "store": "store", "supplier": "supplier", "document_type": "document_type",
        "series": "series__icontains", "number": "number__icontains", "status": "document_status",
        "currency": "currency", "mode": "mode",
    }.items():
        if filters.get(field):
            documents = documents.filter(**{lookup: filters[field]})
    if filters.get("payment_status"):
        documents = documents.filter(can_view_payment_status=True, payment_status=filters["payment_status"])
    if supplier := filters.get("supplier_query"):
        documents = documents.filter(_supplier_match(supplier))
    if any(filters.get(field) for field in ("product", "local_sku", "master_name", "master_sku")):
        lines = document_lines()
        if product := filters.get("product"):
            lines = lines.filter(
                Q(description__icontains=product) | Q(memo__icontains=product)
                | Q(product_code__icontains=product) | Q(product__name__icontains=product)
                | Q(purchase_category__name__icontains=product),
            )
        if sku := filters.get("local_sku"):
            lines = lines.filter(product__isnull=False).filter(
                Q(product_code__iexact=sku) | Q(product__sku__iexact=sku),
            )
        if filters.get("master_name") or filters.get("master_sku"):
            lines = lines.filter(product__group_product__group_id=group_id)
            if master_name := filters.get("master_name"):
                lines = lines.filter(product__group_product__name__icontains=master_name)
            if master_sku := filters.get("master_sku"):
                lines = lines.filter(product__group_product__sku=normalize_sku(master_sku))
        documents = documents.filter(Exists(lines.filter(purchase_document_id=OuterRef("pk")))).prefetch_related(
            Prefetch("lines", queryset=lines, to_attr="matching_lines"),
        )
    return documents


def _supplier_match(query):
    match = Q(supplier_name__icontains=query) | Q(supplier_document_number__icontains=query)
    digits = re.sub(r"[\s.-]", "", query)
    if re.fullmatch(r"[0-9]{11}", digits):
        normalized = F("supplier_document_number")
        for separator in (" ", ".", "-"):
            normalized = Replace(normalized, Value(separator), Value(""))
        match |= Q(Exact(normalized, Value(digits)))
    return match


def purchase_totals(documents, mode=PurchaseMode.OPERATIONAL):
    return documents.filter(
        can_view_amounts=True, document_status=PurchaseDocumentStatus.REGISTERED, mode=mode,
    ).exclude(
        Q(document_type__code__in=("07", "08")) | Q(document_type__sunat_code__in=("07", "08")),
    ).order_by("currency").values("currency").annotate(total=Sum("total"), count=Count("pk"))


def document_receipts(document):
    matches = PurchaseDocumentReceiptMatch.objects.filter(
        purchase_document_line__purchase_document=document,
        purchase_document_line__product__company_id=document.company_id,
        movement_detail__product_id=F("purchase_document_line__product_id"),
        movement_detail__movement_id=OuterRef("pk"),
    )
    return Movement.objects.filter(
        Q(purchase_document=document) | Q(Exists(matches)), type=MovementType.ENTRY,
        store_id=document.store_id, warehouse__store_id=document.store_id,
    ).filter(
        Q(supplier__isnull=True) | Q(supplier__company_id=document.company_id),
    ).select_related("warehouse", "document_type").order_by("-date", "-pk")


def document_payment_rows(document):
    return SupplierPaymentAllocation.objects.filter(
        installment__purchase_document=document, payment__company_id=document.company_id,
        payment__store_id=document.store_id, payment__supplier_id=document.supplier_id,
        payment__currency=document.currency, payment__status=SupplierPaymentStatus.REGISTERED,
    ).order_by("payment__payment_date", "payment_id").values(
        "payment_id", "payment__payment_date", "payment__payment_number",
    ).annotate(applied=Sum("amount"))
