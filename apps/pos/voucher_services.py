"""Supplier invoice payments initiated from the POS cash voucher dialog."""
from base64 import b32encode
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.purchases.models import PurchaseDocument, SupplierPayment
from apps.purchases.payment_services import installment_reserved_amount, register_supplier_payment
from .models import CashSession
from .services import PosDomainError, register_cash_movement


@transaction.atomic
def pay_purchase_from_voucher(*, session_id, document_id, supplier_id, amount,
                              means_of_payment, idempotency_key, description, reference, user, bank_account_id=None):
    session = CashSession.objects.select_for_update().select_related("store").get(pk=session_id)
    document = PurchaseDocument.objects.select_for_update().select_related("supplier").get(
        pk=document_id, company_id=session.company_id, store_id=session.store_id,
        supplier_id=supplier_id, currency=session.currency, document_status="REGISTERED",
    )
    number = "POS-" + b32encode(idempotency_key.bytes).decode().rstrip("=")
    existing = SupplierPayment.objects.filter(company_id=session.company_id, payment_number=number).first()
    if existing:
        if (existing.amount != amount or existing.means_of_payment_id != means_of_payment.pk
                or existing.reference != reference or existing.notes != description
                or (bank_account_id and (not existing.drawer_movement_id
                    or not existing.drawer_movement.bank_movement_id
                    or existing.drawer_movement.bank_movement.account_id != bank_account_id))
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
        voucher = None
        if bank_account_id and means_of_payment.kind == "CASH":
            raise ValueError("El efectivo requiere una gaveta.")
        if means_of_payment.kind != "CASH":
            voucher = register_cash_movement(
                cash_session_id=session.pk, movement_type="PAY_OUT", amount=amount,
                description=description, supplier_id=supplier_id, created_by=user,
                means_of_payment_id=means_of_payment.pk, operation_reference=reference,
                bank_account_id=bank_account_id,
            )
        payment = register_supplier_payment(
            company_id=session.company_id, store=session.store, supplier=document.supplier,
            payment_number=number, payment_date=timezone.now(), currency=document.currency,
            exchange_rate=document.exchange_rate, means_of_payment=means_of_payment,
            allocations=allocations, cash_session=None if voucher else session, drawer_movement=voucher, reference=reference[:100],
            notes=description, created_by=user,
        )
    except ValueError as exc:
        raise PosDomainError("INVALID_VOUCHER_PAYMENT", str(exc)) from exc
    movement = payment.drawer_movement
    movement.description = f"Compra {document.series}-{document.number}: {description}"[:500]
    movement.save(update_fields=("description", "updated_at"))
    return payment


@transaction.atomic
def register_pos_voucher(**data):
    if data.get("supplier_id") and not data.get("means_of_payment_id"):
        raise PosDomainError("INVALID_MEANS_OF_PAYMENT", "Seleccione el medio de pago del adelanto.")
    movement = register_cash_movement(**data)
    if not movement.supplier_id or not movement.means_of_payment_id:
        return movement
    if SupplierPayment.objects.filter(drawer_movement=movement).exists():
        return movement
    session = movement.cash_session
    try:
        register_supplier_payment(
            company_id=session.company_id, store=session.store, supplier=movement.supplier,
            payment_number=f"VAL-{str(movement.pk)[:8].upper()}",
            payment_date=movement.created_at, currency=session.currency, exchange_rate=1,
            means_of_payment=movement.means_of_payment, allocations=[], advance_amount=movement.amount,
            drawer_movement=movement, reference=movement.operation_reference[:100],
            notes=movement.description, created_by=movement.created_by,
        )
    except ValueError as exc:
        raise PosDomainError("INVALID_ADVANCE", str(exc)) from exc
    return movement
