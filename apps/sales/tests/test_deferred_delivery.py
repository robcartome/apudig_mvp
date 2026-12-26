from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import PermissionDenied
from django.db import connection, connections, close_old_connections
from django.test import TestCase, TransactionTestCase

from apps.inventory.reservation_services import stock_availability
from apps.sales.delivery_selectors import delivery_summary
from apps.sales.delivery_services import deliver_deferred_sale
from apps.sales.services import issue_sales_document, update_sales_document_draft, void_sales_document
from apps.sales.models import SalesDocument
from apps.sales.tests.test_deliveries import ImmediateFixtures
from apps.sales.tests.test_documents import _make_line


class DeferredDeliveryTests(ImmediateFixtures, TestCase):
    def test_preview_summarizes_partial_dispatch(self):
        from django.urls import reverse
        self.client.force_login(self.user)
        session = self.client.session
        session['active_company_id'] = str(self.company.pk)
        session['active_store_id'] = str(self.store.pk)
        session.save()
        document = self.issue()
        self.deliver(document, quantities={document.lines.get().pk: 30})
        response = self.client.get(reverse('sales:document_preview', args=[document.pk]))
        self.assertContains(response, 'Resumen de entregas')
        self.assertContains(response, f'SKU: {self.product.sku}')
        self.assertContains(response, 'Despachado')
        self.assertContains(response, 'Pendiente')
        self.assertEqual(response.context['delivery_summary']['rows'][0]['delivered'], 30)
        self.assertEqual(response.context['delivery_summary']['rows'][0]['pending'], 70)
        self.assertContains(response, 'Salida al despachar')
        detail = self.client.get(reverse('sales:document_detail', args=[document.pk]))
        self.assertContains(detail, f'SKU: {self.product.sku}')

    def test_delivery_http_cycle(self):
        from django.urls import reverse
        from datetime import timedelta
        from django.utils import timezone
        self.client.force_login(self.user)
        session = self.client.session
        session["active_company_id"] = str(self.company.pk)
        session["active_store_id"] = str(self.store.pk)
        session.save()
        document = self.issue()
        queue = reverse("sales:delivery_list")
        detail = reverse("sales:document_detail", args=[document.pk])
        action = reverse("sales:document_delivery", args=[document.pk])
        self.assertContains(self.client.get(queue), document.number)
        response = self.client.get(detail)
        self.assertContains(response, "Confirmar despacho")
        data = {"delivery_key": response.context["delivery_key"], f"line_{document.lines.get().pk}": "30"}
        self.assertEqual(self.client.get(action).status_code, 405)
        for _ in range(2):
            self.assertRedirects(self.client.post(action, data), detail, fetch_redirect_response=False)
        self.assertEqual(document.deliveries.count(), 1)
        self.assertContains(self.client.get(detail), "Parcial")
        expected = timezone.localdate() + timedelta(days=7)
        schedule = reverse("sales:document_reschedule", args=[document.pk])
        self.client.post(schedule, {"expected_date": expected.isoformat()})
        document.refresh_from_db()
        self.assertEqual(document.expected_delivery_date, expected)
        self.assertContains(self.client.get(queue, {"expected": expected.isoformat()}), document.number)
        self.assertNotContains(self.client.get(queue, {"overdue": "1"}), document.number)
        receipt = reverse("sales:delivery_print", args=[document.deliveries.get().pk])
        self.assertContains(self.client.get(receipt), document.customer_legal_name)
        self.deliver(document)
        self.client.post(schedule, {"expected_date": (expected + timedelta(days=1)).isoformat()})
        document.refresh_from_db()
        self.assertEqual(document.expected_delivery_date, expected)
        self.assertNotContains(self.client.get(queue), document.number)
        self.assertNotContains(self.client.get(detail), "Confirmar despacho")

    def test_deferred_header_enables_inventory_and_requires_warehouse(self):
        from apps.sales.forms import SalesDocumentHeaderForm
        from django.utils import timezone
        data = dict(store=self.store.pk, customer=self.customer.pk, series=self.fac_series.pk,
                    document_type=self.fac_series.document_type_id, issue_date=timezone.localdate(),
                    currency="PEN", delivery_mode="DEFERRED", expected_delivery_date=timezone.localdate())
        context = dict(company_id=self.company.pk, store_id=self.store.pk, document_type=self.fac_series.document_type_id)
        self.assertIn("warehouse", SalesDocumentHeaderForm(data, **context).errors)
        form = SalesDocumentHeaderForm({**data, "warehouse": self.warehouse.pk}, **context)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertTrue(form.cleaned_data["register_inventory_movement"])

    def issue(self, quantity="100"):
        draft = self.draft(delivery_mode="DEFERRED", lines=[_make_line(self.product, qty=quantity)])
        return issue_sales_document(draft.pk, issued_by=self.user)

    def deliver(self, document, key=None, user=None, quantities=None):
        return deliver_deferred_sale(document_id=document.pk, company_id=self.company.pk,
            store_id=self.store.pk, delivered_by=user or self.user, idempotency_key=key or uuid4(),
            quantities=quantities)

    def test_partial_sequence_and_replay(self):
        document = self.issue()
        line = document.lines.get()
        key = uuid4()
        first = self.deliver(document, key, quantities={line.pk: 30})
        self.assertEqual(stock_availability(self.product.pk, self.warehouse.pk),
            {"physical": 470, "committed": 70, "available": 400})
        self.assertEqual(self.deliver(document, key, quantities={line.pk: 30}), first)
        for invalid in (0, -1, 71, "0.0001"):
            with self.assertRaises(ValueError):
                self.deliver(document, quantities={line.pk: invalid})
        with self.assertRaises(ValueError):
            self.deliver(document, key, quantities={line.pk: 40})
        self.assertEqual(delivery_summary(document)["status"], "PARTIAL")
        self.deliver(document, quantities={line.pk: 40})
        self.assertEqual(stock_availability(self.product.pk, self.warehouse.pk),
            {"physical": 430, "committed": 30, "available": 400})
        self.deliver(document)
        self.assertEqual(document.deliveries.count(), 3)
        self.assertEqual(stock_availability(self.product.pk, self.warehouse.pk),
            {"physical": 400, "committed": 0, "available": 400})
        self.assertEqual(delivery_summary(document)["status"], "DELIVERED")
        void_sales_document(document.pk, voided_by=self.user)
        self.assertEqual(document.inventory_movements.count(), 3)
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, 400)

    def test_partial_void_preserves_delivered_stock(self):
        document = self.issue()
        self.deliver(document, quantities={document.lines.get().pk: 30})
        void_sales_document(document.pk, voided_by=self.user)
        self.assertEqual(document.inventory_movements.count(), 1)
        self.assertEqual(stock_availability(self.product.pk, self.warehouse.pk),
            {"physical": 470, "committed": 0, "available": 470})

    def test_issue_reserves_without_physical_or_financial_movement(self):
        document = self.issue()
        self.assertEqual(document.status, "ISSUED")
        self.assertEqual(delivery_summary(document)["status"], "PENDING")
        self.assertEqual(stock_availability(self.product.pk, self.warehouse.pk),
            {"physical": 500, "committed": 100, "available": 400})
        self.assertFalse(document.inventory_movements.exists())
        self.assertFalse(document.pos_payments.exists())

    def test_full_delivery_consumes_once_and_preserves_payment(self):
        document = self.issue()
        key = uuid4()
        delivery = self.deliver(document, key)
        self.assertEqual(self.deliver(document, key).pk, delivery.pk)
        with self.assertRaises(ValueError):
            self.deliver(document)
        self.assertEqual(delivery_summary(document)["status"], "DELIVERED")
        self.assertEqual(stock_availability(self.product.pk, self.warehouse.pk),
            {"physical": 400, "committed": 0, "available": 400})
        self.assertEqual(document.inventory_movements.count(), 1)
        self.assertFalse(document.pos_payments.exists())

    def test_insufficient_stock_rolls_back_issue_and_reservation(self):
        document = self.draft(delivery_mode="DEFERRED", lines=[_make_line(self.product, qty="501")])
        with self.assertRaises(ValueError):
            issue_sales_document(document.pk, issued_by=self.user)
        document.refresh_from_db()
        self.assertEqual(document.status, "DRAFT")
        self.assertFalse(document.lines.filter(reservations__isnull=False).exists())

    def test_failure_creating_delivery_rolls_back_exit_and_consumption(self):
        document = self.issue()
        with patch("apps.sales.delivery_services.SalesDeliveryLine.objects.create", side_effect=ValueError("fallo")):
            with self.assertRaises(ValueError):
                self.deliver(document)
        self.assertEqual(stock_availability(self.product.pk, self.warehouse.pk),
            {"physical": 500, "committed": 100, "available": 400})
        self.assertFalse(document.inventory_movements.exists())

    def test_void_pending_releases_without_reversal(self):
        document = self.issue()
        void_sales_document(document.pk, reason="Anulada", voided_by=self.user)
        document.refresh_from_db()
        self.assertEqual(delivery_summary(document)["status"], "CANCELLED")
        self.assertEqual(stock_availability(self.product.pk, self.warehouse.pk),
            {"physical": 500, "committed": 0, "available": 500})
        self.assertFalse(document.inventory_movements.exists())

    def test_duplicate_product_lines_share_exit_detail(self):
        draft = self.draft(delivery_mode="DEFERRED", lines=[_make_line(self.product, qty="10"),
            _make_line(self.product, qty="20")])
        document = issue_sales_document(draft.pk, issued_by=self.user)
        delivery = self.deliver(document)
        self.assertEqual(delivery.lines.count(), 2)
        self.assertEqual(delivery.movement.details.count(), 1)
        self.assertEqual(delivery.movement.details.get().stock_quantity, Decimal("30"))

    def test_void_after_delivery_preserves_physical_stock_until_return(self):
        document = self.issue()
        self.deliver(document)
        void_sales_document(document.pk, reason="Anulada", voided_by=self.user)
        self.assertEqual(stock_availability(self.product.pk, self.warehouse.pk),
            {"physical": 400, "committed": 0, "available": 400})
        self.assertEqual(document.inventory_movements.count(), 1)
        self.assertEqual(document.deliveries.count(), 1)

    def test_non_inventory_line_needs_no_reservation_or_delivery(self):
        from apps.inventory.models import Product
        product = Product.objects.create(company=self.company, unit=self.product.unit,
            sku="M3-SERVICE", name="Servicio M3", tracks_inventory=False)
        draft = self.draft(delivery_mode="DEFERRED", lines=[_make_line(product)], register_inventory_movement=False)
        document = issue_sales_document(draft.pk, issued_by=self.user)
        self.assertEqual(delivery_summary(document)["status"], "NOT_REQUIRED")
        self.assertFalse(document.lines.filter(reservations__isnull=False).exists())
        self.assertFalse(document.inventory_movements.exists())

    def test_wrong_company_is_rejected_without_side_effects(self):
        document = self.issue()
        with self.assertRaises(SalesDocument.DoesNotExist):
            deliver_deferred_sale(document_id=document.pk, company_id=uuid4(), store_id=self.store.pk,
                delivered_by=self.user, idempotency_key=uuid4())
        self.assertFalse(document.inventory_movements.exists())

    def test_unauthorized_delivery_is_rejected(self):
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_user(email="no-access@example.test", password="test")
        document = self.issue()
        with self.assertRaises(PermissionDenied):
            self.deliver(document, user=user)
        self.assertFalse(document.inventory_movements.exists())

    def test_sunat_accepted_sale_can_be_delivered(self):
        document = self.issue()
        document.status = "SUNAT_ACCEPTED"
        document.save(update_fields=["status"])
        self.deliver(document)
        self.assertEqual(delivery_summary(document)["status"], "DELIVERED")

    def test_transfer_payment_is_not_repeated_by_delivery(self):
        from apps.pos.models import CashSession, PosRegister
        from apps.pos.selectors import calculate_cash_session_totals
        from apps.pos.services import register_sales_payment
        from apps.sales.models import MeansOfPayment
        from apps.sales.payment_services import document_payment_summary
        register = PosRegister.objects.create(company=self.company, store=self.store, code="M3",
            name="Caja M3", default_warehouse=self.warehouse)
        session = CashSession.objects.create(company=self.company, store=self.store, register=register,
            session_number=1, opened_by=self.user, opening_total=Decimal("1000"))
        means = MeansOfPayment.objects.create(company=self.company, name="Transferencia M3",
            kind=MeansOfPayment.Kind.TRANSFER)
        document = self.issue()
        register_sales_payment(sales_document_id=document.pk, cash_session_id=session.pk,
            means_of_payment_id=means.pk, amount=document.total, created_by=self.user)
        self.deliver(document)
        self.assertEqual(document.pos_payments.count(), 1)
        self.assertEqual(document_payment_summary(document)["paid"], document.total)
        self.assertEqual(calculate_cash_session_totals(session)["cash_payments"], 0)

    def test_pos_checkout_rejects_deferred_document(self):
        from apps.pos.models import CashSession, PosRegister
        from apps.pos.services import start_pos_transaction, PosDomainError
        register = PosRegister.objects.create(company=self.company, store=self.store, code="NO-M3",
            name="Caja inmediata", default_warehouse=self.warehouse)
        session = CashSession.objects.create(company=self.company, store=self.store, register=register,
            session_number=1, opened_by=self.user, opening_total=Decimal("0"))
        document = self.draft(delivery_mode="DEFERRED")
        with self.assertRaises(PosDomainError) as error:
            start_pos_transaction(cash_session_id=session.pk, sales_document_id=document.pk,
                idempotency_key=uuid4(), cashier=self.user)
        self.assertEqual(error.exception.code, "DELIVERY_MODE_UNSUPPORTED")
        immediate = self.draft()
        start_pos_transaction(cash_session_id=session.pk, sales_document_id=immediate.pk,
            idempotency_key=uuid4(), cashier=self.user)
        with self.assertRaises(ValueError):
            update_sales_document_draft(immediate.pk, customer=self.customer, series=self.fac_series,
                lines=[_make_line(self.product)], delivery_mode="DEFERRED")
        SalesDocument.objects.filter(pk=immediate.pk).update(delivery_mode="DEFERRED")
        with self.assertRaises(ValueError):
            issue_sales_document(immediate.pk, issued_by=self.user)


@skipUnless(connection.vendor == "postgresql", "Requiere PostgreSQL")
class DeferredConcurrencyTests(ImmediateFixtures, TransactionTestCase):
    def test_two_confirmations_with_same_key_create_one_exit(self):
        document = issue_sales_document(self.draft(delivery_mode="DEFERRED").pk, issued_by=self.user)
        key, barrier = uuid4(), Barrier(2)

        def deliver():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return deliver_deferred_sale(document_id=document.pk, company_id=self.company.pk,
                    store_id=self.store.pk, delivered_by=self.user, idempotency_key=key).pk
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(deliver) for _ in range(2)]
            self.assertEqual(results[0].result(timeout=30), results[1].result(timeout=30))
        self.assertEqual(document.deliveries.count(), 1)
        self.assertEqual(document.inventory_movements.count(), 1)
