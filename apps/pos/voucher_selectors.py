"""Pending invoices offered by cash vouchers, scoped to the active drawer."""
from decimal import Decimal

from django.db.models import Q, Sum, DecimalField, F, Value
from django.db.models.functions import Coalesce


def _customer_key(customer_id, document_type, number, name):
    if customer_id:
        return str(customer_id)
    return f"document:{document_type}:{number}" if number else f"name:{name}"


def get_voucher_documents(*, session, kind, party=None, search="", include_sales=True):
    company_id, store_id = session.company_id, session.store_id
    if kind == "PAY_OUT":
        from apps.purchases.models import PurchaseDocument
        documents = PurchaseDocument.objects.filter(
            company_id=company_id, store_id=store_id, currency=session.currency,
            document_status="REGISTERED",
        ).select_related("supplier", "document_type").annotate(reserved=Coalesce(Sum(
            "installments__payment_allocations__amount",
            filter=Q(installments__payment_allocations__payment__status__in=("REGISTERED", "PENDING")),
        ), Value(Decimal("0")), output_field=DecimalField(max_digits=14, decimal_places=2)))
        documents = documents.filter(total__gt=F("reserved"))
        parties = list(documents.order_by("supplier__name").values(
            "supplier_id", "supplier__name", "supplier__document_number").distinct())
        if party:
            documents = documents.filter(supplier_id=party)
        if search:
            documents = documents.filter(Q(series__icontains=search) | Q(number__icontains=search))
        rows = [{"id": str(doc.pk), "party_id": str(doc.supplier_id),
                 "document": f"{doc.series}-{doc.number}", "party": doc.supplier.name,
                 "total": str(doc.total), "balance": str(doc.total - doc.reserved),
                 "document_type": doc.document_type.name, "issue_date": doc.issue_date,
                 "due_date": doc.due_date, "currency": doc.currency}
                for doc in documents.order_by("due_date", "pk")[:100]]
        parties = [{"id": str(p["supplier_id"]), "name": p["supplier__name"],
                    "document": p["supplier__document_number"]} for p in parties]
    elif kind == "PAY_IN":
        from apps.sales.models import SalesDocument
        from apps.sales.payment_services import COLLECTIBLE_STATUSES, COLLECTIBLE_TYPES
        documents = SalesDocument.objects.filter(
            store_id=store_id, store__company_id=company_id, currency=session.currency,
            status__in=COLLECTIBLE_STATUSES, document_type__code__in=COLLECTIBLE_TYPES,
        ).filter(Q(pos_transaction__isnull=True) | Q(pos_transaction__status="COMPLETED")).select_related(
            "document_type"
        ).annotate(paid=Coalesce(Sum(
            "pos_payments__amount_in_sale_currency", filter=Q(pos_payments__status="REGISTERED"),
        ), Value(Decimal("0")), output_field=DecimalField(max_digits=14, decimal_places=2))).filter(total__gt=F("paid"))
        if not include_sales:
            documents = documents.filter(pos_transaction__status="COMPLETED", pos_transaction__payment_condition="CREDIT")
        customers = documents.order_by("customer_legal_name").values(
            "customer_id", "customer_legal_name", "customer_document_type", "customer_document_number"
        ).distinct()
        parties = list({
            _customer_key(p["customer_id"], p["customer_document_type"], p["customer_document_number"], p["customer_legal_name"]): {
                "id": _customer_key(p["customer_id"], p["customer_document_type"], p["customer_document_number"], p["customer_legal_name"]),
                "name": p["customer_legal_name"], "document": p["customer_document_number"],
            } for p in customers
        }.values())
        if party:
            if party.startswith("document:"):
                _, document_type, number = party.split(":", 2)
                documents = documents.filter(customer__isnull=True, customer_document_type=document_type, customer_document_number=number)
            elif party.startswith("name:"):
                documents = documents.filter(customer__isnull=True, customer_document_number="", customer_legal_name=party[5:])
            else:
                documents = documents.filter(customer_id=party)
        if search:
            documents = documents.filter(Q(series_code__icontains=search) | Q(number__icontains=search))
        rows = [{"id": str(doc.pk),
                 "party_id": _customer_key(doc.customer_id, doc.customer_document_type, doc.customer_document_number, doc.customer_legal_name),
                 "document": f"{doc.series_code}-{doc.number}", "document_type": doc.document_type.name,
                 "issue_date": doc.issue_date, "party": doc.customer_legal_name, "total": str(doc.total),
                 "balance": str(doc.total - doc.paid), "due_date": doc.due_date,
                 "currency": doc.currency} for doc in documents.order_by("due_date", "pk")[:100]]
    else:
        raise ValueError("Los documentos solo se asocian a vales de ingreso o salida.")
    return {"parties": parties, "documents": rows}
