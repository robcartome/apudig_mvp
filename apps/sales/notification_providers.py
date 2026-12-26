"""Sincronización explícita de alertas logísticas por sucursal."""
from django.db import transaction
from django.db.models import F, OuterRef, Q, Subquery, Sum
from django.urls import reverse
from django.utils import timezone

from apps.companies.models import Store
from apps.notifications.models import NotificationPriority, NotificationType
from apps.notifications.services import eligible_notification_users, resolve_notifications, upsert_notification
from apps.users.permissions import user_can_access_context
from .models import DeliveryEvent, SalesDelivery, SalesDocumentLine
from .payment_services import COLLECTIBLE_STATUSES


def _alerts(store, today):
    lines = SalesDocumentLine.objects.filter(
        sales_document__store=store, sales_document__status__in=COLLECTIBLE_STATUSES,
        sales_document__logistics_managed=True, sales_document__expected_delivery_date__lt=today,
        requires_delivery=True, sales_document__source_document_links__isnull=True,
    ).annotate(sent=Sum("delivery_lines__quantity")).filter(Q(sent__isnull=True) | Q(sent__lt=F("quantity")))
    for document_id, due in lines.order_by().values_list(
        "sales_document_id", "sales_document__expected_delivery_date",
    ).distinct():
        yield document_id, None, "DISPATCH", "Despacho atrasado", due
    events = DeliveryEvent.objects.filter(delivery_id=OuterRef("pk")).order_by("-pk")
    shipments = SalesDelivery.objects.filter(sales_document__store=store).annotate(
        current=Subquery(events.values("state")[:1]),
    ).filter(current__in=["IN_TRANSIT", "FAILED", "RETURN_PENDING", "RETURNED"]).select_related("sales_document")
    for shipment in shipments:
        state = shipment.current
        if state == "RETURNED" and shipment.sales_document.status not in COLLECTIBLE_STATUSES:
            continue
        if state == "IN_TRANSIT" and shipment.sales_document.status == "VOIDED":
            yield shipment.sales_document_id, shipment.pk, "VOID_IN_TRANSIT", "Venta anulada en tránsito", None
            continue
        due = shipment.expected_receipt
        if state in ("IN_TRANSIT", "FAILED") and due and due < today:
            yield shipment.sales_document_id, shipment.pk, "RECEIPT", "Recepción atrasada", due
        if state != "IN_TRANSIT":
            title = {"FAILED": "Entrega fallida", "RETURN_PENDING": "Retorno pendiente",
                     "RETURNED": "Retorno por resolver"}[state]
            yield shipment.sales_document_id, shipment.pk, state, title, None


@transaction.atomic
def _sync_store(store, today):
    Store.objects.select_for_update().get(pk=store.pk)
    recipients = [user for user in eligible_notification_users(store.company_id, store.pk, "read.sales.documents")
                  if user_can_access_context(user, store.company_id, store.pk)]
    keys = []
    for document_id, shipment_id, state, title, due in _alerts(store, today):
        source = shipment_id or document_id
        key = f"sales_delivery:{source}:{state}"
        keys.append(key)
        target = reverse("sales:document_detail", args=[document_id])
        notification = upsert_notification(
            company_id=store.company_id, store_id=store.pk, recipients=recipients,
            deduplication_key=key, notification_type=NotificationType.SALES_DELIVERY,
            priority=NotificationPriority.HIGH, title=title, message=store.name,
            source_type="sales.SalesDelivery" if shipment_id else "sales.SalesDocument",
            source_id=str(source), target_url=target + (f"#shipment-{shipment_id}" if shipment_id else "#delivery"),
            due_date=due, metadata={"state": state, "document_id": str(document_id)},
            is_active=True, resolved_at=None,
        )
        notification.recipients.exclude(user__in=recipients).delete()
    resolve_notifications(company_id=store.company_id, store_id=store.pk,
                          notification_type=NotificationType.SALES_DELIVERY, active_keys=keys)
    return len(keys)


def sync_delivery_notifications(*, company_id=None, store_id=None, today=None):
    stores = Store.objects.filter(active=True, company__is_active=True)
    if company_id:
        stores = stores.filter(company_id=company_id)
    if store_id:
        stores = stores.filter(pk=store_id)
    return sum(_sync_store(store, today or timezone.localdate()) for store in stores)

