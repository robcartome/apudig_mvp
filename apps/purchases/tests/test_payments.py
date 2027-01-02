from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from apps.companies.models import Company, Store
from apps.inventory.models import Product, Unit
from apps.partners.models import DocumentType, Supplier, StoreDocumentType
from apps.purchases.models import PurchasePaymentStatus, SupplierPayment
from apps.purchases.payment_services import (
    cancel_supplier_payment, document_payment_summary, register_supplier_payment,
    replace_installment_schedule, update_supplier_payment_details,
)
from apps.purchases.services import (
    cancel_purchase_document, create_purchase_document_draft, register_purchase_document,
)
from apps.sales.models import MeansOfPayment
from apps.users.models import Role, UserRole


payment_test_storage = override_settings(STORAGES={
    **settings.STORAGES,
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})


@payment_test_storage
class SupplierPaymentTest(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name="Empresa pagos compra", ruc="20911111111")
        self.store = Store.objects.create(company=self.company, name="Principal")
        self.supplier = Supplier.objects.create(company=self.company, name="Proveedor pago", document_number="20922222222")
        self.document_type = DocumentType.objects.create(code="FPG", name="Factura pago", category="BILLING")
        StoreDocumentType.objects.create(store=self.store, document_type=self.document_type, operation="PURCHASES")
        self.unit = Unit.objects.create(code="UPG", name="Unidad pago")
        self.product = Product.objects.create(company=self.company, name="Servicio pago", sku="PAG-1", unit=self.unit, tracks_inventory=False)
        self.means = MeansOfPayment.objects.create(company=self.company, name="Transferencia")
        self.document = create_purchase_document_draft(
            company_id=self.company.pk, store=self.store, supplier=self.supplier,
            document_type=self.document_type,
            lines=[{"product": self.product, "quantity": 1, "unit_price": 100, "tax_type": "10", "igv_rate": 18}],
            series="F001", number="900", issue_date=date(2026, 9, 1),
            due_date=date(2026, 9, 30), register_inventory_movement=False,
        )
        register_purchase_document(self.document.pk, company_id=self.company.pk)
        self.document.refresh_from_db()

    def pay(self, number, amount):
        return register_supplier_payment(
            allow_unlinked=True,
            company_id=self.company.pk, store=self.store, supplier=self.supplier,
            payment_number=number, payment_date=timezone.now(), currency="PEN", exchange_rate=1,
            means_of_payment=self.means,
            allocations=[{"installment": self.document.installments.get(), "amount": amount}],
        )

    def test_registering_document_creates_payable_installment(self):
        installment = self.document.installments.get()
        self.assertEqual(installment.amount, Decimal("118.00"))
        self.assertEqual(installment.due_date, date(2026, 9, 30))
        self.assertEqual(self.document.payment_status, PurchasePaymentStatus.UNPAID)

    def test_partial_and_full_payments_update_document_status(self):
        self.pay("PAG-001", Decimal("40"))
        self.document.refresh_from_db()
        self.assertEqual(self.document.payment_status, PurchasePaymentStatus.PARTIALLY_PAID)
        self.assertEqual(document_payment_summary(self.document)["balance"], Decimal("78.00"))
        self.pay("PAG-002", Decimal("78"))
        self.document.refresh_from_db()
        self.assertEqual(self.document.payment_status, PurchasePaymentStatus.PAID)
        self.assertEqual(document_payment_summary(self.document)["balance"], Decimal("0.00"))

    def test_payment_cannot_exceed_installment_balance(self):
        with self.assertRaisesRegex(ValueError, "supera el saldo"):
            self.pay("PAG-003", Decimal("119"))
        self.assertFalse(SupplierPayment.objects.exists())

    def test_cancelling_payment_restores_balance(self):
        payment = self.pay("PAG-004", Decimal("118"))
        cancel_supplier_payment(payment.pk, company_id=self.company.pk)
        self.document.refresh_from_db()
        self.assertEqual(self.document.payment_status, PurchasePaymentStatus.UNPAID)
        self.assertEqual(document_payment_summary(self.document)["balance"], Decimal("118.00"))

    def test_payment_operational_details_can_be_corrected_without_changing_amount(self):
        payment = self.pay("PAG-EDIT-1", Decimal("40"))
        other_means = MeansOfPayment.objects.create(
            company=self.company, name="Transferencia bancaria"
        )
        new_date = timezone.now() - timedelta(days=1)

        update_supplier_payment_details(
            payment.pk,
            company_id=self.company.pk,
            store=self.store,
            payment_date=new_date,
            means_of_payment=other_means,
            reference="OP-CORREGIDA",
            notes="Referencia validada",
        )

        payment.refresh_from_db()
        self.assertEqual(payment.amount, Decimal("40.00"))
        self.assertEqual(payment.allocations.get().amount, Decimal("40.00"))
        self.assertEqual(payment.means_of_payment, other_means)
        self.assertEqual(payment.reference, "OP-CORREGIDA")
        self.assertEqual(payment.notes, "Referencia validada")
        self.assertEqual(document_payment_summary(self.document)["balance"], Decimal("78.00"))

    def test_document_with_payment_cannot_be_cancelled(self):
        self.pay("PAG-005", Decimal("10"))
        with self.assertRaisesRegex(ValueError, "pagos registrados"):
            cancel_purchase_document(self.document.pk, company_id=self.company.pk)

    def test_document_can_be_split_into_multiple_installments_before_payment(self):
        replace_installment_schedule(self.document.pk, company_id=self.company.pk, schedule=[
            {"due_date": date(2026, 9, 15), "amount": Decimal("50")},
            {"due_date": date(2026, 9, 30), "amount": Decimal("68")},
        ])
        installments = list(self.document.installments.order_by("sequence"))
        self.assertEqual([item.amount for item in installments], [Decimal("50.00"), Decimal("68.00")])
        self.assertEqual([item.sequence for item in installments], [1, 2])

    def test_installment_schedule_must_equal_document_total(self):
        with self.assertRaisesRegex(ValueError, "suma de cuotas"):
            replace_installment_schedule(self.document.pk, company_id=self.company.pk, schedule=[
                {"due_date": date(2026, 9, 30), "amount": Decimal("100")},
            ])


@payment_test_storage
class SupplierPaymentViewTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.company = Company.objects.create(name="Empresa vista pagos", ruc="20933333333")
        self.store = Store.objects.create(company=self.company, name="Principal")
        self.supplier = Supplier.objects.create(company=self.company, name="Proveedor vista pago", document_number="20944444444")
        self.document_type = DocumentType.objects.create(code="FPV", name="Factura vista pago", category="BILLING")
        StoreDocumentType.objects.create(store=self.store, document_type=self.document_type, operation="PURCHASES")
        unit = Unit.objects.create(code="UPV", name="Unidad vista pago")
        product = Product.objects.create(company=self.company, name="Servicio vista", sku="PV-1", unit=unit, tracks_inventory=False)
        self.means = MeansOfPayment.objects.create(company=self.company, name="Efectivo")
        from apps.treasury.models import Bank, BankAccount
        bank = Bank.objects.create(company=self.company, name="BCP test")
        self.account = BankAccount.objects.create(
            company=self.company, bank=bank, name="Cuenta test", account_number="TEST-1",
            currency="PEN", opening_balance=Decimal("100"), opening_balance_date=date(2026, 1, 1),
        )
        self.document = create_purchase_document_draft(
            company_id=self.company.pk, store=self.store, supplier=self.supplier,
            document_type=self.document_type,
            lines=[{"product": product, "quantity": 1, "unit_price": 50, "tax_type": "20", "igv_rate": 0}],
            series="F001", number="901", issue_date=date(2026, 9, 1), register_inventory_movement=False,
        )
        register_purchase_document(self.document.pk, company_id=self.company.pk)
        self.user = get_user_model().objects.create_user(email="pagos@example.com", password="testpass")
        admin_role, _ = Role.objects.get_or_create(name="ADMIN")
        UserRole.objects.create(user=self.user, role=admin_role, company=self.company)
        self.user.is_superuser = True
        self.user.save()
        self.client.login(username="pagos@example.com", password="testpass")
        session = self.client.session
        session["active_company_id"] = str(self.company.pk)
        session["active_store_id"] = str(self.store.pk)
        session.save()

    def test_treasury_advance_is_selectable_and_reversible_in_purchase(self):
        from uuid import uuid4
        url = reverse("purchases:advance_create") + "?origin=treasury"
        response = self.client.post(url, {
            "payment_number": "TES-01", "payment_date": "2026-09-02T10:00",
            "amount": "35", "means_of_payment": str(self.means.pk), "reference": "OP-123",
            "source_type": "BANK", "bank_account": str(self.account.pk),
            "currency": "PEN", "exchange_rate": "1", "supplier": str(self.supplier.pk),
        })
        self.assertRedirects(response, reverse("treasury:bank_expense_list"), fetch_redirect_response=False)
        payment = SupplierPayment.objects.get()
        self.assertEqual(payment.bank_movement.source_type, "TREASURY_ADVANCE")
        url = reverse("purchases:payment_create", args=[self.document.pk])
        self.assertContains(self.client.get(url), "TES-01")
        response = self.client.post(url, {
            "amount": "20", "source_type": "DRAWER_EXISTING", "advance": str(payment.pk),
            "next": "list", "return_query": "pending_receipt=1",
            "request_key": str(uuid4()),
        })
        self.assertRedirects(response, reverse("purchases:document_list") + "?pending_receipt=1",
                             fetch_redirect_response=False)
        self.assertEqual(payment.allocations.get().amount, Decimal("20"))
        self.assertContains(self.client.get(reverse("treasury:bank_expense_list")), "F001-901")
        self.client.post(reverse("purchases:advance_reverse", args=[self.document.pk, payment.pk]))
        self.assertFalse(payment.allocations.exists())
        self.assertEqual(self.account.movements.count(), 1)

    def test_register_payment_from_document_and_show_accounts_payable(self):
        response = self.client.get(reverse("purchases:accounts_payable_list"))
        self.assertContains(response, "F001-901")
        response = self.client.post(reverse("purchases:payment_create", args=[self.document.pk]), {
            "payment_number": "PAG-WEB-1", "payment_date": "2026-09-02T10:00",
            "amount": "20", "means_of_payment": str(self.means.pk), "reference": "OP-123",
            "source_type": "BANK", "bank_account": str(self.account.pk),
        })
        self.assertRedirects(response, reverse("purchases:document_detail", args=[self.document.pk]), fetch_redirect_response=False)
        self.document.refresh_from_db()
        self.assertEqual(self.document.payment_status, PurchasePaymentStatus.PARTIALLY_PAID)
        self.assertEqual(SupplierPayment.objects.get().amount, Decimal("20.00"))

    def test_list_exposes_quick_payment_modal_balance_and_last_payment_date(self):
        response = self.client.get(
            reverse("purchases:document_list"), {"show_all_dates": "1"}
        )
        self.assertContains(response, "Fecha de pago")
        self.assertContains(response, "Saldo por pagar")
        self.assertContains(response, 'id="quickPaymentModal"', html=False)
        self.assertContains(response, 'data-balance="50.00"', html=False)

        response = self.client.post(reverse("purchases:payment_create", args=[self.document.pk]), {
            "payment_number": "PAG-RAPIDO-1", "payment_date": "2026-09-03T11:00",
            "amount": "15", "means_of_payment": str(self.means.pk),
            "source_type": "BANK", "bank_account": str(self.account.pk),
            "reference": "ADELANTO", "next": "list", "return_query": "show_all_dates=1&page=2",
        })
        self.assertRedirects(
            response,
            f"{reverse('purchases:document_list')}?show_all_dates=1&page=2",
            fetch_redirect_response=False,
        )
        self.document.refresh_from_db()
        self.assertEqual(self.document.payment_status, PurchasePaymentStatus.PARTIALLY_PAID)

        response = self.client.get(
            reverse("purchases:document_list"), {"show_all_dates": "1"}
        )
        self.assertContains(response, "S/. 35,00")
        self.assertContains(response, "03/09/2026 11:00")

    def test_preview_displays_payment_summary_and_registered_payments(self):
        payment = register_supplier_payment(
            allow_unlinked=True,
            company_id=self.company.pk,
            store=self.store,
            supplier=self.supplier,
            payment_number="PAG-PREVIEW-1",
            payment_date=timezone.now(),
            currency="PEN",
            exchange_rate=1,
            means_of_payment=self.means,
            allocations=[{
                "installment": self.document.installments.get(),
                "amount": Decimal("20.00"),
            }],
            reference="OP-PREVIEW",
            created_by=self.user,
        )

        response = self.client.get(
            reverse("purchases:document_preview", args=[self.document.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Cuenta por pagar")
        self.assertContains(response, payment.payment_number)
        self.assertContains(response, "OP-PREVIEW")
        self.assertContains(response, "SON: CINCUENTA CON 00/100 SOLES")
        self.assertContains(response, reverse("purchases:payment_edit", args=[payment.pk]))

    def test_payment_edit_updates_reference_without_changing_amount(self):
        payment = register_supplier_payment(
            allow_unlinked=True,
            company_id=self.company.pk,
            store=self.store,
            supplier=self.supplier,
            payment_number="PAG-WEB-EDIT",
            payment_date=timezone.now(),
            currency="PEN",
            exchange_rate=1,
            means_of_payment=self.means,
            allocations=[{
                "installment": self.document.installments.get(),
                "amount": Decimal("20.00"),
            }],
            reference="OP-ANTERIOR",
            created_by=self.user,
        )

        response = self.client.post(
            reverse("purchases:payment_edit", args=[payment.pk]),
            {
                "payment_date": "2026-09-04T09:30",
                "means_of_payment": str(self.means.pk),
                "reference": "OP-CORREGIDA",
                "notes": "Dato corregido",
            },
        )

        self.assertRedirects(
            response,
            reverse("purchases:document_detail", args=[self.document.pk]),
            fetch_redirect_response=False,
        )
        payment.refresh_from_db()
        self.assertEqual(payment.reference, "OP-CORREGIDA")
        self.assertEqual(payment.amount, Decimal("20.00"))


class SupplierPaymentTreasuryTest(SupplierPaymentTest):
    def setUp(self):
        super().setUp()
        from apps.treasury.models import Bank, BankAccount, CashSafeMovement, TreasuryFund
        from apps.users.models import UserStore
        self.user = get_user_model().objects.create_user(email="integracion@example.com", password="test", is_superuser=True)
        UserStore.objects.create(user=self.user, store=self.store, role="ADMIN")
        bank = Bank.objects.create(company=self.company, name="BCP")
        self.account = BankAccount.objects.create(company=self.company, bank=bank, name="Cuenta", account_number="123", currency="PEN", opening_balance=Decimal("200"), opening_balance_date=date(2026, 1, 1))
        self.fund = TreasuryFund.objects.create(company=self.company, store=self.store, code="CAJA", name="Caja fuerte")
        CashSafeMovement.objects.create(company=self.company, store=self.store, fund=self.fund, movement_number="CF-OPEN", direction="IN", movement_type="MANUAL_INCOME", amount=200, currency="PEN", status="POSTED", created_by=self.user)
        self.means.kind = "TRANSFER"
        self.means.save()

    def register_integrated(self, **overrides):
        data = dict(company_id=self.company.pk, store=self.store, supplier=self.supplier,
                    payment_number="INT-1", payment_date=timezone.now(), currency="PEN", exchange_rate=1,
                    means_of_payment=self.means, allocations=[{"installment": self.document.installments.get(), "amount": Decimal("40")}],
                    created_by=self.user, bank_account=self.account)
        data.update(overrides)
        return register_supplier_payment(**data)

    def test_pos_bank_advance_applies_once_and_reverses_separately(self):
        from uuid import uuid4
        from apps.pos.models import CashSession, PosRegister
        from apps.pos.services import close_cash_session, calculate_cash_session_totals
        from apps.pos.voucher_services import register_pos_voucher
        from apps.purchases.payment_services import apply_supplier_advance, reverse_advance_application
        from apps.treasury.services import bank_account_balance

        register = PosRegister.objects.create(company=self.company, store=self.store, code="POS", name="Caja")
        session = CashSession.objects.create(
            register=register, company=self.company, store=self.store, opened_by=self.user,
            session_number=1, opening_total=Decimal("100"),
        )
        self.means.bank_account = self.account
        self.means.save()
        data = dict(
            cash_session_id=session.pk, movement_type="PAY_OUT", amount=Decimal("60"),
            description="Adelanto", supplier_id=self.supplier.pk, means_of_payment_id=self.means.pk,
            created_by=self.user, request_key=uuid4(),
        )
        voucher = register_pos_voucher(**data)
        self.assertEqual(register_pos_voucher(**data).pk, voucher.pk)
        self.assertEqual(self.account.movements.count(), 1)
        from apps.treasury.services import reverse_bank_movement, TreasuryDomainError
        with self.assertRaises(TreasuryDomainError):
            reverse_bank_movement(movement_id=voucher.bank_movement_id, company_id=self.company.pk,
                                  reason="test", user=self.user)
        self.assertEqual(bank_account_balance(self.account), Decimal("140"))
        from django.core.management import call_command
        from io import StringIO
        import json
        report = StringIO()
        call_command("audit_supplier_advances", company=self.company.pk, dry_run=True,
                     voucher=voucher.supplier_payment.payment_number, stdout=report)
        self.assertEqual(json.loads(report.getvalue().splitlines()[0])["status"], "POSTED")
        self.assertEqual(calculate_cash_session_totals(session)["expected_cash_total"], Decimal("100"))
        close_cash_session(cash_session_id=session.pk, closed_by=self.user, counted_cash_total=100)
        payment = voucher.supplier_payment
        scope = dict(payment_id=payment.pk, document_id=self.document.pk, company_id=self.company.pk,
                     store=self.store, user=self.user)
        key = uuid4()
        apply_supplier_advance(**scope, amount=20, request_key=key)
        apply_supplier_advance(**scope, amount=20, request_key=key)
        self.assertEqual(document_payment_summary(self.document)["balance"], Decimal("98"))
        with self.assertRaises(ValueError):
            cancel_supplier_payment(payment.pk, company_id=self.company.pk, cancelled_by=self.user)
        from apps.pos.voucher_services import reverse_voucher
        with self.assertRaises(ValueError):
            reverse_voucher(session=session, voucher_id=voucher.pk, user=self.user, reason="Duplicado")
        reverse_advance_application(**scope)
        self.assertEqual(document_payment_summary(self.document)["balance"], Decimal("118"))
        self.assertEqual(bank_account_balance(self.account), Decimal("140"))
        reverse_voucher(session=session, voucher_id=voucher.pk, user=self.user, reason="Duplicado")
        self.assertEqual(session.cash_movements.count(), 1)
        self.assertEqual(bank_account_balance(self.account), Decimal("200"))

    def test_advance_scope_and_pending_fund(self):
        from apps.purchases.payment_services import apply_supplier_advance
        from apps.purchases.selectors import available_supplier_advances
        from apps.treasury.services import approve_cash_safe_movement

        self.means.kind = "CASH"
        self.means.save()
        payment = self.register_integrated(
            allocations=[], advance_amount=Decimal("40"), bank_account=None, cash_fund=self.fund,
        )
        scope = dict(company_id=self.company.pk, store_id=self.store.pk)
        self.assertFalse(available_supplier_advances(**scope).exists())
        approve_cash_safe_movement(movement_id=payment.cash_movement_id, user=self.user, **scope)
        self.assertIn(payment, available_supplier_advances(**scope))
        for field, value in (("currency", "USD"), ("supplier_id", None)):
            if field == "supplier_id":
                value = Supplier.objects.create(company=self.company, name="Otro", document_number="20999999999").pk
            SupplierPayment.objects.filter(pk=payment.pk).update(**{field: value})
            with self.assertRaises(ValueError):
                apply_supplier_advance(payment_id=payment.pk, document_id=self.document.pk,
                                       company_id=self.company.pk, store=self.store, amount=10)
            SupplierPayment.objects.filter(pk=payment.pk).update(**{field: getattr(payment, field)})
        self.assertFalse(available_supplier_advances(company_id=Company.objects.create(
            name="Otra", ruc="20988888881").pk, store_id=self.store.pk).exists())

    def test_wallet_uses_only_its_linked_account(self):
        from apps.treasury.services import bank_account_balance
        self.means.kind = "DIGITAL_WALLET"
        self.means.bank_account = self.account
        self.means.save()
        self.register_integrated(allocations=[], advance_amount=Decimal("30"))
        self.assertEqual(bank_account_balance(self.account), Decimal("170"))

    def test_advance_can_cover_multiple_invoices(self):
        from apps.purchases.payment_services import apply_supplier_advance
        other = create_purchase_document_draft(
            company_id=self.company.pk, store=self.store, supplier=self.supplier,
            document_type=self.document_type, series="F001", number="901",
            issue_date=date(2026, 9, 1), register_inventory_movement=False,
            lines=[{"product": self.product, "quantity": 1, "unit_price": 100, "tax_type": "10", "igv_rate": 18}],
        )
        register_purchase_document(other.pk, company_id=self.company.pk)
        payment = self.register_integrated(allocations=[], advance_amount=Decimal("60"))
        for document in (self.document, other):
            apply_supplier_advance(payment_id=payment.pk, document_id=document.pk,
                                   company_id=self.company.pk, store=self.store, amount=30)
        self.assertEqual(payment.allocations.count(), 2)
        self.assertEqual(self.account.movements.count(), 1)

    def test_bank_payment_and_cancellation_update_both_balances(self):
        from apps.treasury.services import bank_account_balance, reverse_bank_movement, TreasuryDomainError
        payment = self.register_integrated()
        self.assertEqual(bank_account_balance(self.account), Decimal("160"))
        self.assertEqual(document_payment_summary(self.document)["balance"], Decimal("78"))
        with self.assertRaises(TreasuryDomainError):
            reverse_bank_movement(movement_id=payment.bank_movement_id, company_id=self.company.pk, reason="test", user=self.user)
        cancel_supplier_payment(payment.pk, company_id=self.company.pk, cancelled_by=self.user)
        self.assertEqual(bank_account_balance(self.account), Decimal("200"))
        self.assertEqual(document_payment_summary(self.document)["balance"], Decimal("118"))

    def test_new_payment_requires_a_treasury_source(self):
        with self.assertRaisesRegex(ValueError, "origen"):
            self.register_integrated(bank_account=None)
        self.assertFalse(SupplierPayment.objects.exists())

    def test_bank_payment_rolls_back_when_funds_are_insufficient(self):
        from apps.treasury.models import BankMovement
        from apps.treasury.services import TreasuryDomainError
        self.account.opening_balance = Decimal("10")
        self.account.save(update_fields=("opening_balance",))
        with self.assertRaises(TreasuryDomainError):
            self.register_integrated()
        self.assertFalse(SupplierPayment.objects.exists())
        self.assertFalse(BankMovement.objects.exists())
        self.assertEqual(document_payment_summary(self.document)["balance"], Decimal("118"))

    def test_bank_payment_rejects_a_foreign_currency(self):
        self.account.currency = "USD"
        self.account.save(update_fields=("currency",))
        with self.assertRaisesRegex(ValueError, "moneda"):
            self.register_integrated()
        self.assertFalse(SupplierPayment.objects.exists())

    def test_reconciled_bank_payment_cannot_be_cancelled(self):
        from apps.treasury.models import BankReconciliationMatch, BankStatement, BankStatementLine
        from apps.treasury.services import TreasuryDomainError, bank_account_balance
        payment = self.register_integrated()
        today = timezone.localdate()
        statement = BankStatement.objects.create(company=self.company, account=self.account,
            date_from=today, date_to=today, opening_balance=200, closing_balance=160)
        line = BankStatementLine.objects.create(statement=statement, transaction_date=today,
            direction="OUT", amount=40, description="Pago", fingerprint="payment-1")
        BankReconciliationMatch.objects.create(statement_line=line, bank_movement=payment.bank_movement)
        with self.assertRaisesRegex(TreasuryDomainError, "conciliado"):
            cancel_supplier_payment(payment.pk, company_id=self.company.pk, cancelled_by=self.user)
        payment.refresh_from_db()
        self.assertEqual(payment.status, "REGISTERED")
        self.assertEqual(document_payment_summary(self.document)["balance"], Decimal("78"))
        self.assertEqual(bank_account_balance(self.account), Decimal("160"))

    def test_cash_payment_waits_for_approval_and_reserves_installment(self):
        from apps.treasury.services import approve_cash_safe_movement, cash_safe_balance
        self.means.kind = "CASH"
        self.means.save()
        payment = self.register_integrated(bank_account=None, cash_fund=self.fund)
        self.assertEqual(payment.status, "PENDING")
        self.assertEqual(document_payment_summary(self.document)["balance"], Decimal("118"))
        self.assertEqual(document_payment_summary(self.document)["pending_approval"], Decimal("40"))
        self.assertEqual(document_payment_summary(self.document)["available"], Decimal("78"))
        with self.assertRaisesRegex(ValueError, "supera el saldo"):
            self.register_integrated(payment_number="INT-2", bank_account=None, cash_fund=self.fund,
                allocations=[{"installment": self.document.installments.get(), "amount": Decimal("100")}])
        approve_cash_safe_movement(movement_id=payment.cash_movement_id, company_id=self.company.pk, store_id=self.store.pk, user=self.user)
        payment.refresh_from_db()
        self.assertEqual(payment.status, "REGISTERED")
        self.assertEqual(document_payment_summary(self.document)["balance"], Decimal("78"))
        self.assertEqual(document_payment_summary(self.document)["pending_approval"], Decimal("0"))
        self.assertEqual(cash_safe_balance(company_id=self.company.pk, store_id=self.store.pk, fund_id=self.fund.pk, currency="PEN"), Decimal("160"))
        cancel_supplier_payment(payment.pk, company_id=self.company.pk, cancelled_by=self.user)
        self.assertEqual(cash_safe_balance(company_id=self.company.pk, store_id=self.store.pk, fund_id=self.fund.pk, currency="PEN"), Decimal("200"))

    def test_advance_applies_without_second_bank_movement(self):
        from apps.purchases.payment_services import apply_supplier_advance
        from apps.treasury.models import BankMovement
        from apps.treasury.services import bank_account_balance
        payment = self.register_integrated(allocations=[], advance_amount=Decimal("60"))
        apply_supplier_advance(payment_id=payment.pk, document_id=self.document.pk, company_id=self.company.pk, store=self.store, amount=Decimal("40"), user=self.user)
        self.assertEqual(document_payment_summary(self.document)["balance"], Decimal("78"))
        self.assertEqual(bank_account_balance(self.account), Decimal("140"))
        self.assertEqual(BankMovement.objects.count(), 1)
        with self.assertRaisesRegex(ValueError, "saldo disponible"):
            apply_supplier_advance(payment_id=payment.pk, document_id=self.document.pk, company_id=self.company.pk, store=self.store, amount=Decimal("21"), user=self.user)

    def test_rejected_cash_request_releases_reserved_amount(self):
        from apps.treasury.services import reject_cash_safe_movement
        self.means.kind = "CASH"
        self.means.save()
        payment = self.register_integrated(bank_account=None, cash_fund=self.fund)
        reject_cash_safe_movement(movement_id=payment.cash_movement_id, company_id=self.company.pk,
                                  store_id=self.store.pk, reason="No procede", user=self.user)
        payment.refresh_from_db()
        self.assertEqual(payment.status, "CANCELLED")
        self.assertEqual(document_payment_summary(self.document)["balance"], Decimal("118"))
        another = self.register_integrated(payment_number="INT-2", bank_account=None, cash_fund=self.fund,
            allocations=[{"installment": self.document.installments.get(), "amount": Decimal("118")}])
        self.assertEqual(another.status, "PENDING")

    def test_advance_can_be_created_and_applied_through_views(self):
        self.client.force_login(self.user)
        session = self.client.session
        session["active_company_id"] = str(self.company.pk)
        session["active_store_id"] = str(self.store.pk)
        session.save()
        response = self.client.get(reverse("purchases:advance_create"))
        self.assertEqual(response.status_code, 200)
        response = self.client.post(reverse("purchases:advance_create"), {
            "supplier": str(self.supplier.pk), "payment_number": "ADV-WEB", "payment_date": "2026-09-02T10:00",
            "currency": "PEN", "exchange_rate": "1", "amount": "60", "means_of_payment": str(self.means.pk),
            "source_type": "BANK", "bank_account": str(self.account.pk), "reference": "OP-42",
        })
        self.assertRedirects(response, reverse("purchases:advance_list"), fetch_redirect_response=False)
        payment = SupplierPayment.objects.get(payment_number="ADV-WEB")
        response = self.client.get(reverse("purchases:advance_apply", args=[self.document.pk]))
        self.assertContains(response, "ADV-WEB")
        response = self.client.post(reverse("purchases:advance_apply", args=[self.document.pk]),
                                    {"payment": str(payment.pk), "amount": "40"})
        self.assertRedirects(response, reverse("purchases:document_detail", args=[self.document.pk]), fetch_redirect_response=False)
        self.assertEqual(document_payment_summary(self.document)["balance"], Decimal("78"))


class SupplierDrawerPaymentTest(SupplierPaymentTest):
    def test_available_vouchers_are_scoped_to_supplier_and_reject_other_supplier(self):
        from apps.pos.services import register_cash_movement
        from apps.purchases.forms import SupplierPaymentForm
        other = Supplier.objects.create(company=self.company, name="Otro proveedor", document_number="20999999111")
        movement = register_cash_movement(cash_session_id=self.session.pk, movement_type="PAY_OUT", amount=40,
                                         description="Vale de proveedor", created_by=self.user, supplier_id=self.supplier.pk)
        foreign = register_cash_movement(cash_session_id=self.session.pk, movement_type="PAY_OUT", amount=40,
                                        description="Vale de otro proveedor", created_by=self.user, supplier_id=other.pk)
        form = SupplierPaymentForm(company_id=self.company.pk, store_id=self.store.pk, currency="PEN",
                                   allow_drawer=True, supplier_id=self.supplier.pk)
        self.assertIn(movement, form.fields["drawer_movement"].queryset)
        self.assertNotIn(foreign, form.fields["drawer_movement"].queryset)
        self.assertIn(f'data-supplier="{self.supplier.pk}"', str(form["drawer_movement"]))
        with self.assertRaises(ValueError):
            self.drawer_payment(cash_session=None, drawer_movement=foreign)
        self.assertFalse(SupplierPayment.objects.exists())

    def setUp(self):
        super().setUp()
        from apps.pos.models import PosRegister, CashSession
        self.user = get_user_model().objects.create_user(email="drawer@example.com", password="test")
        register = PosRegister.objects.create(company=self.company, store=self.store, code="G1", name="Gaveta principal")
        self.session = CashSession.objects.create(company=self.company, store=self.store, register=register, session_number=1, opened_by=self.user, opening_total=Decimal("200"))
        self.means.kind = "CASH"
        self.means.save()

    def drawer_payment(self, **overrides):
        data = dict(company_id=self.company.pk, store=self.store, supplier=self.supplier,
                    payment_number="GAV-1", payment_date=timezone.now(), currency="PEN", exchange_rate=1,
                    means_of_payment=self.means, created_by=self.user, cash_session=self.session,
                    allocations=[{"installment": self.document.installments.get(), "amount": Decimal("40")}])
        data.update(overrides)
        return register_supplier_payment(**data)

    def test_pos_cash_advance_only_affects_drawer(self):
        from apps.pos.voucher_services import register_pos_voucher
        from apps.pos.services import calculate_cash_session_totals
        from apps.treasury.models import BankMovement

        voucher = register_pos_voucher(
            cash_session_id=self.session.pk, movement_type="PAY_OUT", amount=40,
            description="Adelanto", created_by=self.user, supplier_id=self.supplier.pk,
            means_of_payment_id=self.means.pk,
        )
        self.assertTrue(voucher.supplier_payment.is_advance)
        self.assertEqual(calculate_cash_session_totals(self.session)["expected_cash_total"], Decimal("160"))
        self.assertFalse(BankMovement.objects.exists())

    def test_legacy_cash_voucher_can_be_partially_applied(self):
        from apps.pos.services import register_cash_movement
        from apps.purchases.payment_services import apply_legacy_voucher
        voucher = register_cash_movement(
            cash_session_id=self.session.pk, movement_type="PAY_OUT", amount=40,
            description="Vale", created_by=self.user, supplier_id=self.supplier.pk,
        )
        payment = apply_legacy_voucher(voucher=voucher, document=self.document, store=self.store,
                                       amount=15, user=self.user)
        self.assertEqual(payment.amount, Decimal("40"))
        self.assertEqual(payment.allocations.get().amount, Decimal("15"))
        self.assertEqual(self.session.cash_movements.count(), 1)

    def test_drawer_payment_creates_one_outflow_and_cancel_restores_cash(self):
        from apps.pos.services import calculate_cash_session_totals
        payment = self.drawer_payment()
        self.assertEqual(self.session.cash_movements.count(), 1)
        self.assertEqual(payment.drawer_movement.amount, Decimal("40"))
        self.assertEqual(calculate_cash_session_totals(self.session)["expected_cash_total"], Decimal("160"))
        self.assertEqual(document_payment_summary(self.document)["balance"], Decimal("78"))
        cancel_supplier_payment(payment.pk, company_id=self.company.pk, cancelled_by=self.user)
        self.assertEqual(calculate_cash_session_totals(self.session)["expected_cash_total"], Decimal("200"))
        self.assertEqual(document_payment_summary(self.document)["balance"], Decimal("118"))

    def test_existing_outflow_is_linked_without_another_withdrawal(self):
        from apps.pos.services import register_cash_movement
        movement = register_cash_movement(cash_session_id=self.session.pk, movement_type="PAY_OUT", amount=40, description="Pago proveedor", created_by=self.user, means_of_payment_id=self.means.pk)
        payment = self.drawer_payment(cash_session=None, drawer_movement=movement)
        self.assertEqual(payment.drawer_movement_id, movement.pk)
        self.assertEqual(self.session.cash_movements.count(), 1)
        with self.assertRaises(ValueError):
            self.drawer_payment(payment_number="GAV-2", cash_session=None, drawer_movement=movement)
        self.assertEqual(SupplierPayment.objects.count(), 1)

    def test_drawer_currency_scope_and_closed_session_are_rejected(self):
        self.session.currency = "USD"
        self.session.save()
        with self.assertRaises(ValueError):
            self.drawer_payment()
        self.session.currency = "PEN"
        self.session.status = "CLOSED"
        self.session.save()
        with self.assertRaises(ValueError):
            self.drawer_payment()
        self.assertFalse(self.session.cash_movements.exists())

    def test_mismatched_existing_outflow_is_rejected(self):
        from apps.pos.services import register_cash_movement
        movement = register_cash_movement(cash_session_id=self.session.pk, movement_type="PAY_OUT", amount=30, description="Otro egreso", created_by=self.user)
        with self.assertRaises(ValueError):
            self.drawer_payment(cash_session=None, drawer_movement=movement)
        self.assertFalse(SupplierPayment.objects.exists())

    def test_payment_form_registers_drawer_outflow(self):
        from apps.users.models import UserStore
        self.user.is_superuser = True
        self.user.save()
        UserStore.objects.create(user=self.user, store=self.store, role="ADMIN")
        self.client.force_login(self.user)
        session = self.client.session
        session["active_company_id"] = str(self.company.pk)
        session["active_store_id"] = str(self.store.pk)
        session.save()
        response = self.client.post(reverse("purchases:payment_create", args=[self.document.pk]), {
            "payment_number": "DRAWER-WEB", "payment_date": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
            "amount": "40", "means_of_payment": str(self.means.pk),
            "source_type": "DRAWER", "cash_session": str(self.session.pk),
        })
        self.assertRedirects(response, reverse("purchases:document_detail", args=[self.document.pk]), fetch_redirect_response=False)
        self.assertIsNotNone(SupplierPayment.objects.get().drawer_movement_id)


class ConcurrentAdvanceTest(TransactionTestCase):
    def test_competing_applications_cannot_overdraw_advance(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from django.db import connections, connection
        from apps.purchases.payment_services import apply_supplier_advance

        if not connection.features.has_select_for_update:
            self.skipTest("Requiere bloqueo de filas")
        SupplierPaymentTest.setUp(self)
        self.means.kind = "TRANSFER"
        self.means.save()
        from apps.treasury.models import Bank, BankAccount
        bank = Bank.objects.create(company=self.company, name="BCP")
        account = BankAccount.objects.create(
            company=self.company, bank=bank, name="Cuenta", account_number="123",
            opening_balance=100, opening_balance_date=date(2026, 1, 1),
        )
        payment = register_supplier_payment(
            company_id=self.company.pk, store=self.store, supplier=self.supplier,
            created_by=get_user_model().objects.create_user(email="concurrent@example.com"),
            payment_number="CON-1", payment_date=timezone.now(), currency="PEN", exchange_rate=1,
            means_of_payment=self.means, allocations=[], advance_amount=60, bank_account=account,
        )
        barrier = Barrier(2)

        def apply():
            try:
                barrier.wait(timeout=10)
                apply_supplier_advance(payment_id=payment.pk, document_id=self.document.pk,
                                       company_id=self.company.pk, store=self.store, amount=40)
                return True
            except ValueError as exc:
                self.assertIn("saldo disponible", str(exc))
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(lambda _: apply(), range(2)))
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(payment.allocations.get().amount, Decimal("40"))
