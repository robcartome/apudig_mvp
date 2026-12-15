"""Supplier invoice payments initiated from the POS cash voucher dialog."""
from base64 import b32encode
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.purchases.models import PurchaseDocument, SupplierPayment
from apps.purchases.payment_services import installment_reserved_amount, register_supplier_payment
from .models import CashSession
from .services import PosDomainError


@transaction.atomic
def pay_purchase_from_voucher(*, session_id, document_id, supplier_id, amount,
                              means_of_payment, idempotency_key, description, reference, user):
    session = CashSession.objects.select_related("store").get(pk=session_id)
    document = PurchaseDocument.objects.select_for_update().select_related("supplier").get(
        pk=document_id, company_id=session.company_id, store_id=session.store_id,
        supplier_id=supplier_id, currency=session.currency, document_status="REGISTERED",
    )
    number = "POS-" + b32encode(idempotency_key.bytes).decode().rstrip("=")
    existing = SupplierPayment.objects.filter(company_id=session.company_id, payment_number=number).first()
    if existing:
        if (existing.amount != amount or existing.means_of_payment_id != means_of_payment.pk
                or not existing.drawer_movement_id
                or existing.drawer_movement.cash_session_id != session.pk
                or not existing.allocations.filter(installment__purchase_document=document).exists()
                or existing.status != "REGISTERED"):
            raise PosDomainError("VOUCHER_CONFLICT", "La solicitud ya fue utilizada por otro pago.")
        return existing
    remaining = amount
    allocations = []
    for installment in document.installments.select_for_update().order_by("due_date", "sequence"):
        pending = installment.amount - installment_reserved_amount(installment)
        applied = min(remaining, max(pending, Decimal("0")))
        if applied > 0:
            allocations.append({"installment": installment, "amount": applied})
            remaining -= applied
    if remaining > 0 or not allocations:
        raise PosDomainError("PAYMENT_EXCEEDS_BALANCE", "El importe supera el saldo disponible de la factura.")
    try:
        payment = register_supplier_payment(
            company_id=session.company_id, store=session.store, supplier=document.supplier,
            payment_number=number, payment_date=timezone.now(), currency=document.currency,
            exchange_rate=document.exchange_rate, means_of_payment=means_of_payment,
            allocations=allocations, cash_session=session, reference=reference[:100],
            notes=description, created_by=user,
        )
    except ValueError as exc:
        raise PosDomainError("INVALID_VOUCHER_PAYMENT", str(exc)) from exc
    movement = payment.drawer_movement
    movement.description = f"Compra {document.series}-{document.number}: {description}"[:500]
    movement.save(update_fields=("description", "updated_at"))
    return payment
