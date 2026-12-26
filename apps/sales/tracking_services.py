"""Manual tracking of a physical dispatch. Events are the source of transport state."""
from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID, uuid5

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.inventory.reservation_services import _document
from apps.core.models import AuditLog
from apps.companies.models import CompanyOperationalSettings
from .models import DeliveryEvent, FulfillmentMethod, SalesDelivery
from .tracking_access import writing_tracking


State = DeliveryEvent.State


def shipping_enabled(company_id):
    return CompanyOperationalSettings.objects.filter(company_id=company_id, sales_delivery_enabled=True).exists()


def require_shipping(company_id, method):
    if method != FulfillmentMethod.PICKUP and not shipping_enabled(company_id):
        raise ValueError("El reparto y el transporte externo están desactivados para esta empresa.")


CHANNELS = {
    "DRIVER": "Repartidor", "CUSTOMER": "Cliente", "APP": "Aplicativo externo",
    "IN_PERSON": "Presencial",
}
TRANSITIONS = {
    State.IN_TRANSIT: (State.FAILED, State.DELIVERED),
    State.FAILED: (State.IN_TRANSIT, State.RETURN_PENDING),
    State.RETURN_PENDING: (State.RETURNED,),
    State.DELIVERED: (State.RETURNED,),
}


@dataclass(frozen=True)
class Transport:
    method: str = FulfillmentMethod.PICKUP
    destination: str = ""
    carrier: str = ""
    provider: str = ""
    phone: str = ""
    tracking_code: str = ""
    expected_receipt: date | None = None

    def snapshot(self, *, dispatch_date=None):
        if self.method not in FulfillmentMethod.values:
            raise ValueError("Método de entrega inválido.")
        if self.method == FulfillmentMethod.PICKUP:
            return {"method": self.method}
        if not self.destination.strip() or not self.carrier.strip():
            raise ValueError("Indique el destino y el responsable del transporte.")
        if dispatch_date and self.expected_receipt and self.expected_receipt < dispatch_date:
            raise ValueError("La recepción prevista no puede ser anterior al despacho.")
        return {
            "method": self.method, "destination": self.destination.strip(),
            "carrier": self.carrier.strip(), "provider": self.provider.strip(),
            "phone": self.phone.strip(), "tracking_code": self.tracking_code.strip(),
            "expected_receipt": self.expected_receipt,
        }


def _record_event(delivery, **fields):
    event = DeliveryEvent(delivery=delivery, **fields)
    try:
        event.full_clean()
    except ValidationError as exc:
        raise ValueError(" ".join(exc.messages)) from exc
    with writing_tracking():
        event.save()
    return event


def record_dispatch(delivery, actor):
    pickup = delivery.method == FulfillmentMethod.PICKUP
    return _record_event(
        delivery, actor=actor, request_id=delivery.idempotency_key,
        state=State.DELIVERED if pickup else State.IN_TRANSIT,
        occurred_at=delivery.delivered_at, reason="Recojo en tienda" if pickup else "Salida de almacén",
        channel="IN_PERSON" if pickup else "",
    )


def record_counter_return(document, movement, actor, reason):
    """Record the physical component of an explicit counter reversal."""
    delivery = document.deliveries.get(movement_id=movement.reversal_of_id, method=FulfillmentMethod.PICKUP)
    if delivery.tracking_state == State.RETURNED:
        return
    if delivery.tracking_state != State.DELIVERED:
        raise ValueError("El recojo requiere conciliación.")
    _record_event(delivery, request_id=movement.pk, actor=actor, state=State.RETURNED,
                  occurred_at=movement.date, return_movement=movement,
                  reason=reason or "Retorno físico confirmado en mostrador")


def _return_to_warehouse(document, delivery, actor, reason):
    from .services import _reverse_sale_exit

    original = delivery.movement
    if original.status != "CONFIRMED" or hasattr(original, "reversal"):
        raise ValueError("La salida ya fue revertida o requiere conciliación.")
    if (not delivery.warehouse.active or original.warehouse_id != delivery.warehouse_id
            or original.sales_document_id != document.pk or original.store_id != document.store_id
            or original.type != "EXIT" or original.origin != "SALE"):
        raise ValueError("Verifique el almacén original del despacho.")
    dispatched = {}
    for line in delivery.lines.select_related("sales_document_line"):
        product = line.sales_document_line.product_id
        dispatched[product] = dispatched.get(product, 0) + line.stock_quantity
    if not dispatched or dispatched != dict(original.details.values_list("product_id", "stock_quantity")):
        raise ValueError("Las cantidades del despacho requieren conciliación.")
    with writing_tracking():
        return _reverse_sale_exit(document, original, actor, reason=reason)


@transaction.atomic
def track_delivery(*, document_id, delivery_id, company_id, store_id, user, request_id,
                   state, reason, receiver="", channel="", reference="", occurred_at=None):
    """Apply a transition under the same document/store locks as dispatch and void."""
    document = _document(document_id, company_id, store_id, user)
    delivery = SalesDelivery.objects.select_for_update().get(
        pk=delivery_id, sales_document=document, warehouse_id=document.warehouse_id,
    )
    if not document.logistics_managed or not delivery.method or hasattr(document, "pos_transaction"):
        raise ValueError("El despacho requiere conciliación o gestión desde POS.")
    try:
        key = UUID(str(request_id))
    except (ValueError, TypeError) as exc:
        raise ValueError("Se requiere una clave de operación válida.") from exc
    fields = dict(state=state, reason=reason.strip(), receiver=receiver.strip(),
                  channel=channel, reference=reference.strip())
    previous = delivery.events.filter(request_id=key).first()
    if previous:
        if any(getattr(previous, name) != value for name, value in fields.items()) or (
            occurred_at is not None and previous.occurred_at != occurred_at
        ):
            raise ValueError("La clave ya corresponde a otra operación.")
        return previous
    last = delivery.events.last()
    if delivery.movement.status != "CONFIRMED" or delivery.movement.sales_document_id != document.pk:
        raise ValueError("El despacho requiere una salida confirmada del comprobante.")
    if not last or state not in TRANSITIONS.get(last.state, ()):
        raise ValueError("La transición solicitada no corresponde al estado del envío.")
    if state == State.IN_TRANSIT:
        require_shipping(company_id, delivery.method)
    if document.status in ("VOIDED", "CANCELLED", "SUNAT_REJECTED") and state not in (
        State.RETURN_PENDING, State.RETURNED, State.FAILED,
    ):
        raise ValueError("El comprobante requiere conciliación antes de continuar la entrega.")
    if not fields["reason"]:
        raise ValueError("Indique el motivo o la constancia de la operación.")
    if state == State.DELIVERED:
        if not fields["receiver"] or channel not in CHANNELS:
            raise ValueError("Indique quién recibió la mercadería y el medio de confirmación.")
    elif receiver or channel or occurred_at:
        raise ValueError("Los datos de recepción corresponden a una confirmación del cliente.")
    timestamp = occurred_at or timezone.now()
    if not isinstance(timestamp, datetime) or timezone.is_naive(timestamp) or not last.occurred_at <= timestamp <= timezone.now():
        raise ValueError("La fecha debe estar entre el último evento y la hora actual.")
    if state == State.RETURNED:
        fields["return_movement"] = _return_to_warehouse(document, delivery, user, fields["reason"])
    return _record_event(delivery, actor=user, request_id=key, occurred_at=timestamp, **fields)


def confirm_customer_delivery(**kwargs):
    return track_delivery(state=State.DELIVERED, **kwargs)


@transaction.atomic
def schedule_retry(*, document_id, delivery_id, company_id, store_id, user, request_id, expected_date, reason):
    """Keep the incident open until the carrier actually retries the delivery."""
    from .payment_services import COLLECTIBLE_STATUSES

    document = _document(document_id, company_id, store_id, user)
    delivery = SalesDelivery.objects.select_for_update().get(
        pk=delivery_id, sales_document=document, warehouse_id=document.warehouse_id,
    )
    key = uuid5(delivery.pk, str(request_id))
    previous = AuditLog.objects.filter(pk=key).first()
    if previous:
        if previous.meta_data.get("expected_date") != expected_date.isoformat() or previous.meta_data.get("reason") != reason:
            raise ValueError("La clave ya corresponde a otra programación.")
        return
    if document.status not in COLLECTIBLE_STATUSES or delivery.tracking_state != State.FAILED:
        raise ValueError("Solo se puede programar un nuevo intento para una entrega fallida vigente.")
    require_shipping(company_id, delivery.method)
    if expected_date < timezone.localdate() or not reason.strip():
        raise ValueError("Indique una fecha vigente y el motivo del nuevo intento.")
    old_date = delivery.expected_receipt
    delivery.expected_receipt = expected_date
    delivery.save(update_fields=["expected_receipt", "updated_at"])
    AuditLog.objects.create(
        id=key, entity="SalesDelivery", entity_id=str(delivery.pk), action="SCHEDULE_RETRY", user=user,
        meta_data={"previous_date": old_date.isoformat() if old_date else None,
                   "expected_date": expected_date.isoformat(), "reason": reason},
    )
