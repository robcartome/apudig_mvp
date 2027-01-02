import json
from uuid import UUID

from django.core.management.base import BaseCommand
from django.db import connection
from django.db.models import CharField
from django.db.models.functions import Cast
from django.utils import timezone

from apps.pos.models import CashMovement
from apps.treasury.models import BankMovement


class Command(BaseCommand):
    help = "Inspecciona salidas POS no efectivas y posibles cargos bancarios. Solo lectura."

    def add_arguments(self, parser):
        parser.add_argument("--company", type=UUID, required=True)
        parser.add_argument("--voucher")
        parser.add_argument("--dry-run", action="store_true", default=True)

    def handle(self, *args, **options):
        company = options["company"]
        with connection.cursor() as cursor:
            columns = connection.introspection.get_table_description(cursor, CashMovement._meta.db_table)
        has_link = any(column.name == "bank_movement_id" for column in columns)
        vouchers = CashMovement.objects.filter(
            cash_session__company_id=company, movement_type="PAY_OUT",
            means_of_payment__isnull=False,
        ).exclude(means_of_payment__kind="CASH").select_related(
            "cash_session", "means_of_payment", "supplier_payment",
        ).order_by("created_at", "pk")
        if has_link:
            vouchers = vouchers.select_related("bank_movement")
        else:
            vouchers = vouchers.defer("bank_movement", "request_key", "supplier_payment__is_advance")
        if options["voucher"]:
            prefix = options["voucher"].upper().removeprefix("VAL-")
            vouchers = vouchers.annotate(code=Cast("pk", CharField())).filter(code__istartswith=prefix)
        count = 0
        for voucher in vouchers.iterator():
            count += 1
            bank = voucher.bank_movement if has_link else None
            payment = getattr(voucher, "supplier_payment", None)
            candidates = BankMovement.objects.filter(
                company_id=company, direction="OUT", amount=voucher.amount,
                account__currency=voucher.cash_session.currency,
            )
            if voucher.operation_reference:
                candidates = candidates.filter(reference=voucher.operation_reference)
            else:
                candidates = candidates.filter(operation_date=timezone.localdate(voucher.created_at))
            self.stdout.write(json.dumps({
                "company": str(company), "voucher": str(voucher.pk),
                "store": str(voucher.cash_session.store_id), "date": voucher.created_at.isoformat(),
                "supplier": str(voucher.supplier_id), "amount": str(voucher.amount),
                "currency": voucher.cash_session.currency, "means": voucher.means_of_payment.name,
                "reference": voucher.operation_reference,
                "configured_account": str(voucher.means_of_payment.bank_account_id),
                "bank": bank.movement_number if bank else None,
                "status": bank.status if bank else "MISSING",
                "payment": payment.payment_number if payment else None,
                "candidates": list(candidates.values_list("movement_number", flat=True)),
            }))
        self.stdout.write(json.dumps({"company": str(company), "dry_run": True, "count": count}))
