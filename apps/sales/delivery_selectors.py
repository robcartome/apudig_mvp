"""Central logistical state; no stock or financial side effects."""
from decimal import Decimal

from django.db.models import Exists, F, OuterRef, Q, Subquery, Sum
from django.utils import timezone

from .payment_services import COLLECTIBLE_STATUSES
from .models import DeliveryEvent, SalesDelivery, SalesDocumentLine
from .tracking_services import TRANSITIONS


LABELS = {
    "PENDING": "Pendiente", "PARTIAL": "Parcial", "DELIVERED": "Completo",
    "NOT_REQUIRED": "No requerida", "CANCELLED": "Cancelada", "REVIEW_REQUIRED": "Por revisar",
}


def pending_deliveries(queryset, *, state="", method="", overdue=False, expected=None):
    outstanding = SalesDocumentLine.objects.filter(
        sales_document_id=OuterRef("pk"), requires_delivery=True,
    ).annotate(sent=Sum("delivery_lines__quantity")).filter(Q(sent__isnull=True) | Q(sent__lt=F("quantity")))
    pending = Q(Exists(outstanding), logistics_managed=True, delivery_mode="DEFERRED",
                status__in=COLLECTIBLE_STATUSES, source_document_links__isnull=True)
    last_event = DeliveryEvent.objects.filter(delivery_id=OuterRef("pk")).order_by("-pk")
    shipments = SalesDelivery.objects.filter(sales_document_id=OuterRef("pk")).annotate(
        current=Subquery(last_event.values("state")[:1])
    )
    has_dispatch = Exists(shipments)
    if method:
        pending &= Q(fulfillment_method=method)
        shipments = shipments.filter(method=method)
    if overdue:
        pending &= Q(expected_delivery_date__lt=timezone.localdate())
        shipments = shipments.filter(expected_receipt__lt=timezone.localdate())
    if expected:
        pending &= Q(expected_delivery_date=expected)
        shipments = shipments.filter(expected_receipt=expected)
    if state == "PENDING":
        return queryset.filter(pending, ~has_dispatch)
    if state == "PARTIAL":
        return queryset.filter(pending, has_dispatch)
    if state:
        return queryset.filter(Exists(shipments.filter(current=state)))
    open_shipments = shipments.filter(current__in=["IN_TRANSIT", "FAILED", "RETURN_PENDING"])
    unresolved = shipments.filter(current="RETURNED", sales_document__status__in=COLLECTIBLE_STATUSES)
    return queryset.filter(pending | Exists(open_shipments) | Exists(unresolved))


def _dispatch_eligible(document, summary):
    return (
        document.delivery_mode == "DEFERRED" and document.status in COLLECTIBLE_STATUSES
        and all(movement.reversal_of_id or hasattr(movement, "sales_delivery")
                for movement in document.inventory_movements.all())
        and document.warehouse_id and document.warehouse.active
        and summary["status"] in ("PENDING", "PARTIAL")
    )


def can_dispatch(document, summary):
    return _dispatch_eligible(document, summary) and all(
        row["pending_base"] == row["reserved_base"] for row in summary["rows"]
    )


def can_restore_reservations(document, summary):
    if not _dispatch_eligible(document, summary):
        return False
    rows = summary["rows"]
    return any(row["uncovered_base"] > 0 for row in rows) and all(
        row["uncovered_base"] == row["released_base"] and row["consumption_matches"]
        for row in rows
    )


def delivery_history(document):
    return document.deliveries.select_related("created_by", "movement", "warehouse").prefetch_related(
        "lines__sales_document_line__product", "lines__movement_detail",
        "events__actor", "events__return_movement",
    )


def tracking_actions(document, delivery, *, shipping_enabled):
    if hasattr(document, "pos_transaction") or delivery.movement.status != "CONFIRMED":
        return []
    allowed = TRANSITIONS.get(delivery.tracking_state, ())
    if not shipping_enabled:
        allowed = [state for state in allowed if state != "IN_TRANSIT"]
    if document.status not in COLLECTIBLE_STATUSES:
        allowed = [state for state in allowed if state in ("FAILED", "RETURN_PENDING", "RETURNED")]
    return [(state, state.label) for state in allowed]


def delivery_summary(document):
    if not document.logistics_managed:
        return {"status": "REVIEW_REQUIRED", "rows": []}
    if document.source_document_links.exists():
        return {"status": "NOT_REQUIRED", "reason": "CONSOLIDATED_DOCUMENT", "rows": []}
    if document.document_type.code in ("07", "08") and document.reference_document_id:
        return {"status": "NOT_REQUIRED", "reason": "FINANCIAL_NOTE", "rows": []}
    cancelled = document.status in ("CANCELLED", "VOIDED")
    if document.status == "DRAFT":
        return {"status": "PENDING", "rows": []}
    rows = []
    for line in document.lines.all():
        if line.requires_delivery:
            dispatched = list(line.delivery_lines.all())
            delivered = sum((row.quantity for row in dispatched), Decimal("0"))
            base = sum((row.stock_quantity for row in dispatched), Decimal("0"))
            reservations = list(line.reservations.all())
            reserved = sum((row.active_quantity for row in reservations), Decimal("0"))
            pending_base = Decimal("0") if cancelled else line.stock_quantity - base
            received = transit = returned = Decimal("0")
            for item in dispatched:
                events = list(item.delivery.events.all())
                if any(event.state == "DELIVERED" for event in events):
                    received += item.quantity
                if item.delivery.tracking_state == "RETURNED":
                    returned += item.quantity
                elif item.delivery.tracking_state in ("IN_TRANSIT", "FAILED", "RETURN_PENDING"):
                    transit += item.quantity
            rows.append({"line": line, "sold": line.quantity, "delivered": delivered,
                         "received": received, "in_transit": transit, "returned": returned,
                         "cancelled": line.quantity - delivered if cancelled else Decimal("0"),
                         "pending": Decimal("0") if cancelled else line.quantity - delivered,
                         "pending_base": pending_base,
                         "uncovered_base": pending_base - reserved,
                         "released_base": sum((row.released_quantity for row in reservations), Decimal("0")),
                         "consumption_matches": sum(row.consumed_quantity for row in reservations) == base,
                         "reserved_base": reserved})
    if cancelled:
        status = "CANCELLED"
    elif not rows:
        status = "NOT_REQUIRED"
    elif not document.register_inventory_movement:
        status = "REVIEW_REQUIRED"
    elif all(row["pending"] == 0 for row in rows):
        status = "DELIVERED"
    elif any(row["delivered"] for row in rows):
        status = "PARTIAL"
    else:
        status = "PENDING"
    return {"status": status, "rows": rows}
