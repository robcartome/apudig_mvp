from collections import defaultdict, deque
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext

from django.db.models import Exists, F, OuterRef, Q, Window
from django.db.models.functions import RowNumber
from django.utils import timezone

from apps.companies.selectors import group_company_contexts
from apps.core.models import AuditLog
from apps.inventory.models import GroupProduct, Product, ProductReferencePrice

from .group_purchase_selectors import (
    READ_AMOUNTS, _permitted_stores, administrative_purchase_stores, group_purchase_documents, group_purchase_stores,
)
from .models import PurchaseDocumentLine, PurchaseDocumentStatus, PurchaseTaxType

READ_PRICE_HISTORY = "read.company_groups.purchase_price_history"
PUBLISH_REFERENCE = "manage.company_groups.purchase_references"
CRITERION = "Valor comercial con IGV cuando aplica, antes de descuentos"


def administrative_price_history_stores(user, group_id):
    return price_history_stores(user, group_id).filter(pk__in=administrative_purchase_stores(user, group_id))


def latest_company_prices(lines, group_id, *, per_company=1):
    latest = list(lines.annotate(company_rank=Window(
        expression=RowNumber(), partition_by=[F("purchase_document__company_id")],
        order_by=[F("purchase_document__issue_date").desc(), F("purchase_document__created_at").desc(),
                  F("position").desc(), F("pk").desc()],
    )).filter(company_rank__lte=per_company).order_by("purchase_document__company__name", "company_rank"))
    events = link_events(group_id, {line.product_id for line in latest})
    return [comparable_line(line, events[str(line.product_id)]) for line in latest]


def price_history_stores(user, group_id):
    return group_purchase_stores(user, group_id).filter(
        pk__in=_permitted_stores(user, group_id, READ_AMOUNTS),
    ).filter(pk__in=_permitted_stores(user, group_id, READ_PRICE_HISTORY))


def price_history_lines(stores, group_id):
    # Resolve the permitted branches once before nesting the line and master queries.
    store_ids = list(stores.values_list("pk", flat=True))
    documents = group_purchase_documents(store_ids).filter(
        document_status=PurchaseDocumentStatus.REGISTERED,
    ).exclude(Q(document_type__code__in=("07", "08")) | Q(document_type__sunat_code__in=("07", "08")))
    return PurchaseDocumentLine.objects.filter(
        purchase_document__in=documents, product__group_product__group_id=group_id,
        product__company_id=F("purchase_document__company_id"),
    ).select_related(
        "purchase_document__company", "purchase_document__store", "purchase_document__document_type",
        "product__group_product__unit",
    )


def price_masters(group_id, lines, references):
    return GroupProduct.objects.filter(group_id=group_id).filter(
        Q(Exists(lines.filter(product__group_product_id=OuterRef("pk"))))
        | Q(Exists(references.filter(master_id=OuterRef("pk")))),
    ).order_by("name", "pk")


def publication_destinations(user, group_id, master_id, source_company_id):
    companies = group_company_contexts(user, group_id, PUBLISH_REFERENCE, explicit=True)
    return Product.objects.filter(company__in=companies, active=True, group_product_id=master_id).exclude(
        company_id=source_company_id,
    ).select_related("company").order_by("company__name", "sku", "pk")


def link_events(group_id, product_ids):
    events = defaultdict(list)
    for event in AuditLog.objects.filter(
        entity="GroupProductLink", entity_id__in=list(map(str, product_ids)), meta_data__group=str(group_id),
        action__in=("LINK_PRODUCT", "CHANGE_PRODUCT_LINK", "UNLINK_PRODUCT"),
    ).order_by("-created_at", "-pk").iterator(chunk_size=500):
        events[event.entity_id].append(event)
    return events


def comparable_line(line, events):
    doc, product = line.purchase_document, line.product
    row = {"line": line, "amount": None, "reason": "", "snapshot": None, "linked_at": None}
    events = [event for event in events if (event.meta_data or {}).get("company") == str(product.company_id)]
    master_id = str(product.group_product_id)
    row["linked_at"] = next((
        event.created_at for event in events
        if (event.meta_data.get("after") or {}).get("master") == master_id
        and (event.meta_data.get("before") or {}).get("master") != master_id
    ), None)
    event = next((event for event in events if event.created_at <= doc.created_at
                  and timezone.localdate(event.created_at) <= doc.issue_date), None)
    if event is None:
        row["reason"] = "Sin equivalencia acreditada a la fecha de la compra"
        return row
    state = event.meta_data.get("after") or {}
    try:
        factor = Decimal(state.get("factor") or 0)
    except (InvalidOperation, TypeError, ValueError):
        factor = Decimal(0)
    if (
        state.get("master") != master_id or state.get("canonical_unit") != str(product.group_product.unit_id)
        or state.get("base_unit") != str(product.unit_id) or not state.get("evidence")
        or not factor.is_finite() or factor <= 0 or line.conversion_factor <= 0
    ):
        row["reason"] = "Sin equivalencia histórica compatible con la unidad canónica"
        return row
    if line.tax_type not in (PurchaseTaxType.TAXED, PurchaseTaxType.EXEMPT, PurchaseTaxType.UNAFFECTED):
        row["reason"] = "Tratamiento tributario fuera del criterio de comparación"
        return row
    if doc.currency not in ("PEN", "USD") or (doc.currency == "USD" and doc.exchange_rate <= 0):
        row["reason"] = "Moneda o tipo de cambio histórico fuera del criterio de comparación"
        return row
    rate = doc.exchange_rate if doc.currency == "USD" else Decimal(1)
    with localcontext() as context:
        context.prec = 60
        amount = (line.price_unit * rate / (line.conversion_factor * factor)).quantize(
            Decimal("0.00000001"), rounding=ROUND_HALF_UP,
        )
    row["amount"] = amount
    row["snapshot"] = {
        "criterion": CRITERION, "currency": doc.currency, "exchange_rate": str(rate),
        "net_unit_price": str(line.unit_price), "commercial_unit_price": str(line.price_unit),
        "quantity": str(line.quantity), "unit": line.unit_code, "tax_type": line.tax_type,
        "igv_rate": str(line.igv_rate), "discount": str(line.discount_amount),
        "global_discount": str(line.global_discount_amount), "line_factor": str(line.conversion_factor),
        "group_factor": str(factor), "factor_evidence": state["evidence"], "equivalence_event": str(event.pk),
        "canonical_unit": product.group_product.unit.code, "source_company": str(doc.company_id),
        "source_store": str(doc.store_id), "issue_date": doc.issue_date.isoformat(),
        "document": str(doc.pk), "series": doc.series, "number": doc.number,
    }
    return row


def last_price_changes(lines, events):
    previous, changes = {}, defaultdict(lambda: deque(maxlen=5))
    for line in lines.order_by("purchase_document__issue_date", "purchase_document__created_at", "position", "pk").iterator(chunk_size=500):
        row = comparable_line(line, events[str(line.product_id)])
        doc = line.purchase_document
        key = (doc.company_id, doc.store_id, line.product_id, doc.supplier_id)
        amount = row["amount"]
        if amount is None:
            continue
        if previous.get(key) != amount:
            row["previous"] = previous.get(key)
            changes[key].append(row)
            previous[key] = amount
    return [list(reversed(series)) for series in changes.values()]


def destination_references(user, group_id):
    companies = group_company_contexts(user, group_id, PUBLISH_REFERENCE, explicit=True)
    readable = _permitted_stores(user, group_id, READ_PRICE_HISTORY)
    return ProductReferencePrice.objects.filter(group_id=group_id).filter(
        Q(destination__company__in=companies) | Q(destination__company_id__in=readable.values("company_id")),
        destination__company__group_id=group_id, destination__company__is_active=True,
    ).select_related("destination__company")


def can_open_price_history(user, group_id):
    return administrative_purchase_stores(user, group_id).exists() and (
        administrative_price_history_stores(user, group_id).exists()
        or group_company_contexts(user, group_id, PUBLISH_REFERENCE, explicit=True).exists()
    )
