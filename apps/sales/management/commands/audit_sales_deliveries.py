"""Read-only evidence report. Never applies or reconstructs stock movements."""
import json
from collections import defaultdict
from decimal import Decimal

from django.core.management.base import BaseCommand
from apps.inventory.models import StockByWarehouse
from apps.inventory.reservation_services import with_stock_availability
from apps.sales.delivery_selectors import delivery_summary
from apps.sales.models import SalesDocument
from apps.sales.payment_services import COLLECTIBLE_STATUSES
from apps.sales.tracking_services import TRANSITIONS


def inspect_document(document):
    issues = []
    summary = delivery_summary(document)
    if any(row["uncovered_base"] > 0 for row in summary["rows"]) and (
        document.delivery_mode == "DEFERRED" and document.status in COLLECTIBLE_STATUSES
    ):
        issues.append("UNCOVERED_PENDING")
    movements = {movement.pk: movement for movement in document.inventory_movements.all()}
    linked = set()
    for delivery in document.deliveries.all():
        linked.add(delivery.movement_id)
        movement = movements.get(delivery.movement_id)
        if not movement or movement.type != "EXIT" or movement.origin != "SALE" or (
            movement.warehouse_id != delivery.warehouse_id or delivery.warehouse_id != document.warehouse_id
            or movement.store_id != document.store_id
        ):
            issues.append("DISPATCH_SCOPE")
        amounts = defaultdict(Decimal)
        for item in delivery.lines.all():
            if item.sales_document_line.sales_document_id != document.pk or item.movement_detail.movement_id != delivery.movement_id:
                issues.append("LINE_SCOPE")
            amounts[item.movement_detail_id] += item.stock_quantity
        if not movement or not amounts or amounts != {detail.pk: detail.stock_quantity for detail in movement.details.all()}:
            issues.append("DISPATCH_QUANTITIES")
        events = list(delivery.events.all())
        if not events:
            issues.append("TRACKING_UNKNOWN")
            continue
        first = "DELIVERED" if delivery.method == "PICKUP" else "IN_TRANSIT"
        if events[0].state != first or events[0].occurred_at != delivery.delivered_at:
            issues.append("INITIAL_EVENT")
        for previous, current in zip(events, events[1:]):
            if current.state not in TRANSITIONS.get(previous.state, ()) or current.occurred_at < previous.occurred_at:
                issues.append("INVALID_TRANSITION")
        if len({event.request_id for event in events}) != len(events):
            issues.append("DUPLICATE_EVENT")
        if events[-1].state == "RETURNED":
            returned = movements.get(events[-1].return_movement_id)
            if not returned or returned.reversal_of_id != delivery.movement_id or returned.status != "CONFIRMED" or (
                returned.type != "ENTRY" or returned.warehouse_id != delivery.warehouse_id
                or not movement or movement.status != "REVERSED"
                or sorted((d.product_id, d.stock_quantity) for d in returned.details.all())
                != sorted((d.product_id, d.stock_quantity) for d in movement.details.all())
            ):
                issues.append("RETURN_EVIDENCE")
            if document.status in COLLECTIBLE_STATUSES:
                issues.append("RETURN_UNRESOLVED")
        elif not movement or movement.status != "CONFIRMED":
            issues.append("EXIT_STATUS")
        if document.status == "VOIDED" and events[-1].state in ("IN_TRANSIT", "FAILED", "RETURN_PENDING"):
            issues.append("VOID_IN_TRANSIT")
    for movement in movements.values():
        if movement.origin == "SALE" and movement.type == "EXIT" and movement.pk not in linked:
            issues.append("UNLINKED_EXIT")
    for line in document.lines.all():
        reservations = list(line.reservations.all())
        sent = sum(item.stock_quantity for item in line.delivery_lines.all())
        if sent > line.stock_quantity or sum(item.quantity for item in line.delivery_lines.all()) > line.quantity:
            issues.append("OVER_DISPATCH")
        if any(r.warehouse_id != document.warehouse_id or r.warehouse.store_id != document.store_id
               or line.product.company_id != document.store.company_id for r in reservations):
            issues.append("RESERVATION_SCOPE")
        if any(r.active_quantity for r in reservations) and (
            document.status not in COLLECTIBLE_STATUSES or not line.requires_delivery or document.delivery_mode != "DEFERRED"
        ):
            issues.append("INVALID_ACTIVE_RESERVATION")
        if document.delivery_mode == "DEFERRED" and line.requires_delivery:
            if sum(r.consumed_quantity for r in reservations) != sent:
                issues.append("CONSUMPTION_MISMATCH")
            if document.status in COLLECTIBLE_STATUSES and sum(r.active_quantity for r in reservations) > line.stock_quantity - sent:
                issues.append("EXCESS_RESERVATION")
    if summary["status"] == "REVIEW_REQUIRED":
        issues.append("REVIEW_REQUIRED")
    if any(payment.cash_session.store_id != document.store_id for payment in document.pos_payments.all()):
        issues.append("PAYMENT_SCOPE")
    return sorted(set(issues))


class Command(BaseCommand):
    help = "Clasifica evidencia logística histórica; solo lectura, salida JSON por documento."

    def add_arguments(self, parser):
        parser.add_argument("--company", required=True, help="UUID de empresa a auditar")

    def handle(self, *args, **options):
        company = options["company"]
        stocks = with_stock_availability(StockByWarehouse.objects.filter(warehouse__store__company_id=company))
        for stock in stocks.iterator():
            if stock.committed and stock.available < 0:
                self.stdout.write(json.dumps({"stock_id": str(stock.pk), "classification": "UNDERCOVERED_STOCK"}))
        documents = SalesDocument.objects.filter(store__company_id=company).select_related(
            "store", "document_type",
        ).prefetch_related("lines__product", "lines__reservations__warehouse", "lines__delivery_lines__delivery__events",
                           "inventory_movements__details", "deliveries__events", "deliveries__lines__sales_document_line",
                           "deliveries__lines__movement_detail", "source_document_links", "pos_payments__cash_session")
        for document in documents.iterator(chunk_size=200):
            if document.logistics_managed:
                issues = inspect_document(document)
                self.stdout.write(json.dumps({"document_id": str(document.pk), "classification": "REVIEW" if issues else "OK",
                                              "issues": issues}))
                continue
            movements = list(document.inventory_movements.all())
            original = [m for m in movements if m.origin == "SALE" and not m.reversal_of_id and m.status in ("CONFIRMED", "REVERSED")]
            sold = defaultdict(Decimal)
            line_counts = defaultdict(int)
            for line in document.lines.all():
                sold[str(line.product_id)] += line.stock_quantity
                line_counts[str(line.product_id)] += 1
            exited = defaultdict(Decimal)
            for movement in original:
                for detail in movement.details.all():
                    exited[str(detail.product_id)] += detail.stock_quantity
            classification = "REVIEW_REQUIRED"
            if document.status == "DRAFT" and not movements:
                classification = "DRAFT_NO_EXIT"
            elif not document.register_inventory_movement:
                classification = "INVENTORY_DISABLED_REVIEW_REQUIRED"
            elif len(original) == 1 and dict(exited) == dict(sold) and all(n == 1 for n in line_counts.values()):
                classification = "MATCHING_EXIT_EVIDENCE_REVIEW_RETURNS"
            self.stdout.write(json.dumps({"document_id": str(document.pk), "classification": classification,
                "movement_ids": [str(m.pk) for m in movements],
                "sale_quantities": {k: str(v) for k, v in sold.items()},
                "exit_quantities": {k: str(v) for k, v in exited.items()}}, ensure_ascii=False))
