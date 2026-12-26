from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import connection, connections, close_old_connections, IntegrityError, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.inventory.models import Movement, StockByWarehouse, Unit, ProductUnit
from apps.inventory.selectors import get_stock_report_enhanced
from apps.partners.models import DocumentType, StoreDocumentType
from apps.pos.models import CashSession, PosRegister
from apps.pos.services import (
    start_pos_transaction, register_sales_payment, complete_pos_transaction,
    void_pos_transaction, refund_pos_transaction, PosDomainError,
    request_consolidated_invoice, create_consolidated_invoice,
)
from apps.sales.delivery_services import deliver_immediate_sale
from apps.sales.delivery_selectors import delivery_summary
from apps.sales.models import SalesDocument, SalesDelivery, DocumentSeries, PaymentMethod, MeansOfPayment
from apps.sales.payment_services import document_payment_summary
from apps.sales.services import create_sales_document_draft, update_sales_document_draft, issue_sales_document, void_sales_document
from . import test_documents as fixtures


class ImmediateFixtures:
    def setUp(self):
        fixtures.SalesDocumentServiceTest.setUp(self)
        category = self.product.category
        category.company = self.company
        category.save()
        self.product.company = self.company
        self.product.save(update_fields=["company"])
        self.nv_type, _ = DocumentType.objects.get_or_create(code="NV", defaults={"name": "Nota", "category": "INTERNAL"})
        self.nv_series = DocumentSeries.objects.create(company=self.company, store=self.store, document_type=self.nv_type, series="NV01")
        for doc_type in (self.fac_series.document_type, self.cn_series.document_type, self.nv_type):
            for operation in ("SALES", "INVENTORY"):
                StoreDocumentType.objects.get_or_create(store=self.store, document_type=doc_type, operation=operation)
        self.user = get_user_model().objects.create_superuser(email="m1@example.test", password="test")
        self.stock = StockByWarehouse.objects.create(product=self.product, warehouse=self.warehouse, quantity=500)

    def draft(self, **kwargs):
        series = kwargs.pop("series", self.fac_series)
        values = dict(store_id=self.store.pk, customer=self.customer, document_type=series.document_type,
            series=series, lines=[fixtures._make_line(self.product)], issue_date=timezone.now(),
            warehouse=self.warehouse, register_inventory_movement=True, created_by=self.user)
        values.update(kwargs)
        return create_sales_document_draft(**values)

    def pos_sale(self, *, fiscal=False, transfer=False):
        register = PosRegister.objects.create(company=self.company, store=self.store,
            code=str(uuid4())[:8], name="Mostrador", default_warehouse=self.warehouse)
        session = CashSession.objects.create(company=self.company, store=self.store, register=register,
            session_number=1, opened_by=self.user, opening_total=Decimal("1000"))
        means = MeansOfPayment.objects.create(company=self.company, name=str(uuid4()),
            kind=MeansOfPayment.Kind.TRANSFER if transfer else MeansOfPayment.Kind.CASH)
        document = self.draft(series=self.fac_series if fiscal else self.nv_series)
        pos, _ = start_pos_transaction(cash_session_id=session.pk, sales_document_id=document.pk,
            idempotency_key=uuid4(), cashier=self.user)
        document = issue_sales_document(document.pk, issued_by=self.user)
        register_sales_payment(sales_document_id=document.pk, cash_session_id=session.pk,
            means_of_payment_id=means.pk, amount=document.total, created_by=self.user)
        complete_pos_transaction(pos.pk, completed_by=self.user)
        return document, pos, session, means


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class ImmediateDeliveryTests(ImmediateFixtures, TestCase):
    def test_issue_creates_exactly_one_confirmed_delivery_and_exit(self):
        document = issue_sales_document(self.draft().pk, issued_by=self.user)
        self.assertEqual(document.deliveries.count(), 1)
        delivery = document.deliveries.get()
        self.assertEqual(delivery.status, "CONFIRMED")
        self.assertEqual(document.inventory_movements.count(), 1)
        self.assertEqual(delivery.movement.status, "CONFIRMED")
        self.assertEqual(delivery.delivered_at, document.issue_date)
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, 498)
        self.assertEqual(delivery_summary(document)["status"], "DELIVERED")

    def test_credit_does_not_create_payments(self):
        credit = PaymentMethod.objects.create(company=self.company, name="Crédito", is_credit=True, immediate_payment=False)
        document = issue_sales_document(self.draft(payment_method=credit).pk)
        self.assertFalse(document.pos_payments.exists())
        self.assertEqual(document_payment_summary(document)["status"], "PENDING")
        self.assertEqual(document.deliveries.count(), 1)

    def test_pos_paid_and_transfer_preserve_finances(self):
        from apps.pos.selectors import calculate_cash_session_totals
        for transfer in (False, True):
            document, pos, session, means = self.pos_sale(transfer=transfer)
            self.assertEqual(document.pos_payments.count(), 1)
            self.assertEqual(document_payment_summary(document)["paid"], document.total)
            self.assertEqual(calculate_cash_session_totals(session)["cash_payments"], 0 if transfer else document.total)
            deliver_immediate_sale(document.pk)
            self.assertEqual(document.pos_payments.count(), 1)

    def test_repeated_issue_and_delivery_do_not_duplicate_stock(self):
        document = issue_sales_document(self.draft().pk)
        original = deliver_immediate_sale(document.pk)
        self.assertEqual(deliver_immediate_sale(document.pk).pk, original.pk)
        with self.assertRaises(ValueError):
            issue_sales_document(document.pk)
        self.assertEqual(document.inventory_movements.count(), 1)
        self.assertEqual(document.deliveries.count(), 1)

    def test_failure_after_physical_exit_rolls_back_whole_issue(self):
        document = self.draft()
        with patch("apps.sales.delivery_services.SalesDeliveryLine.objects.create", side_effect=ValueError("fallo")):
            with self.assertRaises(ValueError):
                issue_sales_document(document.pk)
        document.refresh_from_db()
        self.stock.refresh_from_db()
        self.assertEqual(document.status, "DRAFT")
        self.assertEqual(self.stock.quantity, 500)
        self.assertFalse(Movement.objects.exists())
        self.assertFalse(SalesDelivery.objects.exists())

    def test_duplicate_products_keep_commercial_line_traceability(self):
        document = issue_sales_document(self.draft(lines=[fixtures._make_line(self.product, qty="1"), fixtures._make_line(self.product, qty="3")]).pk)
        delivery = document.deliveries.get()
        self.assertEqual(delivery.lines.count(), 2)
        self.assertEqual(delivery.movement.details.count(), 1)
        self.assertEqual(sum(row.stock_quantity for row in delivery.lines.all()), 4)
        self.assertEqual({row.sales_document_line_id for row in delivery.lines.all()}, set(document.lines.values_list("pk", flat=True)))

    def test_non_inventory_and_mixed_documents(self):
        from apps.inventory.models import Product
        service = Product.objects.create(company=self.company, unit=self.product.unit, sku="SERVICE", name="Servicio", tracks_inventory=False)
        only_service = issue_sales_document(self.draft(lines=[fixtures._make_line(service)]).pk)
        self.assertFalse(only_service.deliveries.exists())
        self.assertEqual(delivery_summary(only_service)["status"], "NOT_REQUIRED")
        mixed = issue_sales_document(self.draft(lines=[fixtures._make_line(service), fixtures._make_line(self.product)]).pk)
        self.assertEqual(mixed.deliveries.get().lines.count(), 1)

    def test_consolidation_does_not_duplicate_deliveries_or_stock(self):
        document, pos, session, means = self.pos_sale()
        request_consolidated_invoice(source_document_ids=[document.pk], requested_by=self.user)
        invoice, links = create_consolidated_invoice(source_document_ids=[document.pk], invoice_series_id=self.fac_series.pk, created_by=self.user)
        self.assertFalse(invoice.deliveries.exists())
        self.assertFalse(invoice.inventory_movements.exists())
        self.assertEqual(delivery_summary(invoice)["reason"], "CONSOLIDATED_DOCUMENT")
        self.assertEqual(SalesDelivery.objects.count(), 1)

    def test_void_sale_reverses_once_and_retains_delivery(self):
        document = issue_sales_document(self.draft().pk)
        void_sales_document(document.pk, voided_by=self.user, physical_return_confirmed=True)
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, 500)
        self.assertEqual(document.deliveries.count(), 1)
        self.assertEqual(document.inventory_movements.count(), 2)

    def test_pos_void_cancels_payment_and_restores_stock(self):
        document, pos, session, means = self.pos_sale()
        void_pos_transaction(pos_transaction_id=pos.pk, reason="Anulación", voided_by=self.user)
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, 500)
        self.assertFalse(document.pos_payments.filter(status="REGISTERED").exists())

    def test_refund_only_remaining_delivered_quantity(self):
        for fiscal in (False, True):
            document, pos, session, means = self.pos_sale(fiscal=fiscal)
            line = document.lines.get()
            args = dict(pos_transaction_id=pos.pk, cash_session_id=session.pk,
                refund_means_of_payment_id=means.pk, reason="Devolución", created_by=self.user,
                credit_note_series_id=self.cn_series.pk if fiscal else None)
            refund, _ = refund_pos_transaction(**args, idempotency_key=uuid4(), line_items=[{"line_id": str(line.pk), "quantity": "1"}])
            if fiscal:
                self.assertFalse(refund.credit_note.deliveries.exists())
            with self.assertRaises(PosDomainError):
                refund_pos_transaction(**args, idempotency_key=uuid4(), line_items=[{"line_id": str(line.pk), "quantity": "2"}])
            self.assertEqual(document.deliveries.count(), 1)

    def test_historical_issued_document_cannot_be_dispatched(self):
        document = self.draft()
        SalesDocument.objects.filter(pk=document.pk).update(logistics_managed=False, status="ISSUED")
        with self.assertRaises(ValueError):
            deliver_immediate_sale(document.pk)
        self.assertFalse(Movement.objects.exists())

    def test_historical_draft_with_exit_evidence_requires_reconciliation(self):
        document = issue_sales_document(self.draft().pk)
        SalesDocument.objects.filter(pk=document.pk).update(status="DRAFT", logistics_managed=False)
        with self.assertRaises(ValueError):
            issue_sales_document(document.pk)
        self.assertEqual(document.inventory_movements.count(), 1)

    def test_context_and_existing_http_permissions(self):
        document = issue_sales_document(self.draft().pk)
        with self.assertRaises(SalesDocument.DoesNotExist):
            deliver_immediate_sale(document.pk, company_id=uuid4())
        user = get_user_model().objects.create_user(email="blocked@example.test")
        self.client.force_login(user)
        session = self.client.session
        session["active_company_id"], session["active_store_id"] = str(self.company.pk), str(self.store.pk)
        session.save()
        self.assertEqual(self.client.post(reverse("sales:document_issue", args=[document.pk])).status_code, 403)

    def test_invalid_delivery_mode_rejected_by_creation_update_and_database(self):
        with self.assertRaises(ValueError):
            self.draft(delivery_mode="INVALID")
        document = self.draft()
        with self.assertRaises(ValueError):
            update_sales_document_draft(document.pk, customer=self.customer, series=self.fac_series,
                lines=[fixtures._make_line(self.product)], delivery_mode="INVALID")
        with self.assertRaises(IntegrityError), transaction.atomic():
            SalesDocument.objects.filter(pk=document.pk).update(delivery_mode="INVALID")
        self.assertFalse(Movement.objects.exists())

    def test_delivery_list_and_separate_draft_demand(self):
        self.assertTrue(reverse("sales:delivery_list"))
        document = self.draft()
        row, = get_stock_report_enhanced(self.store.pk)
        self.assertEqual(row["committed"], 0)
        self.assertEqual(row["draft_demand"], 2)
        self.assertEqual(row["available"], 500)
        issue_sales_document(document.pk)
        row, = get_stock_report_enhanced(self.store.pk)
        self.assertEqual(row["quantity"], 498)
        self.assertEqual(row["committed"], 0)

    def test_disabled_inventory_does_not_mean_no_obligation(self):
        document = issue_sales_document(self.draft(register_inventory_movement=False).pk)
        self.assertFalse(document.deliveries.exists())
        self.assertEqual(delivery_summary(document)["status"], "REVIEW_REQUIRED")

    def test_frozen_conversion_and_fractional_accumulation(self):
        box = Unit.objects.create(code="BOX", name="Caja")
        conversion = ProductUnit.objects.create(product=self.product, unit=box, conversion_factor=10)
        raw = fixtures._make_line(self.product, qty="0.25")
        raw["unit"] = box.pk
        document = self.draft(lines=[raw])
        conversion.conversion_factor = 20
        conversion.save()
        document = issue_sales_document(document.pk)
        self.assertEqual(document.deliveries.get().lines.get().stock_quantity, Decimal("2.5"))
        document = issue_sales_document(self.draft(lines=[fixtures._make_line(self.product, qty="0.0005"), fixtures._make_line(self.product, qty="0.0005")]).pk)
        self.assertEqual(document.deliveries.get().movement.details.get().stock_quantity, Decimal("0.001"))

    def test_unrepresentable_physical_quantity_is_rejected_atomically(self):
        document = self.draft(lines=[fixtures._make_line(self.product, qty="0.0005")])
        with self.assertRaises(ValueError):
            issue_sales_document(document.pk)
        document.refresh_from_db()
        self.assertEqual(document.status, "DRAFT")
        self.assertFalse(Movement.objects.exists())

    def test_negative_stock_policy_is_preserved(self):
        self.warehouse.allow_negative_stock = True
        self.warehouse.save()
        document = issue_sales_document(self.draft(lines=[fixtures._make_line(self.product, qty="501")]).pk)
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, -1)
        self.assertEqual(document.deliveries.count(), 1)

    def test_immediate_default_in_form_and_deferred_pos_payload_rejected(self):
        from apps.sales.forms import SalesDocumentHeaderForm
        from apps.api.v1.pos.serializers import PosCheckoutRequestSerializer
        from rest_framework.exceptions import ValidationError
        form = SalesDocumentHeaderForm(company_id=self.company.pk, store_id=self.store.pk)
        self.assertEqual(form["delivery_mode"].value(), "IMMEDIATE")
        serializer = PosCheckoutRequestSerializer(data={"delivery_mode": "DEFERRED"})
        with self.assertRaises(ValidationError):
            serializer.validate({})

    def test_historical_audit_is_read_only(self):
        import io
        from django.core.management import call_command
        document = issue_sales_document(self.draft().pk)
        SalesDocument.objects.filter(pk=document.pk).update(logistics_managed=False)
        counts = (Movement.objects.count(), SalesDelivery.objects.count(), document.pos_payments.count())
        output = io.StringIO()
        call_command("audit_sales_deliveries", company=str(self.company.pk), stdout=output)
        self.assertIn(str(document.pk), output.getvalue())
        self.assertEqual(counts, (Movement.objects.count(), SalesDelivery.objects.count(), document.pos_payments.count()))
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, 498)

    def test_sold_quantities_are_not_multiplied_by_delivery_relationships(self):
        from apps.sales.product_report import product_report_lines
        document = issue_sales_document(self.draft().pk)
        lines = product_report_lines(self.company.pk, [self.store], {
            "date_from": timezone.localdate(), "date_to": timezone.localdate(),
        })
        self.assertEqual(sum(row.net_quantity for row in lines), 2)


@skipUnless(connection.vendor == "postgresql", "Requiere bloqueos PostgreSQL")
class ImmediateConcurrencyTests(ImmediateFixtures, TransactionTestCase):
    def test_distinct_series_compete_safely_for_last_stock(self):
        series = DocumentSeries.objects.create(company=self.company, store=self.store,
            document_type=self.fac_series.document_type, series="F002")
        documents = [self.draft(), self.draft(series=series)]
        self.stock.quantity = 2
        self.stock.save(update_fields=["quantity"])
        barrier = Barrier(2)
        def issue(document):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                try:
                    issue_sales_document(document.pk, issued_by=self.user)
                    return True
                except ValueError:
                    return False
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(issue, document) for document in documents]
            self.assertEqual(sorted(f.result(timeout=30) for f in results), [False, True])
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, 0)
        self.assertEqual(SalesDelivery.objects.count(), 1)
        self.assertEqual(Movement.objects.count(), 1)

    def test_two_issuers_do_not_duplicate_delivery(self):
        document = self.draft()
        barrier = Barrier(2)
        def issue():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                try:
                    issue_sales_document(document.pk, issued_by=self.user)
                    return True
                except ValueError:
                    return False
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(issue) for _ in range(2)]
            self.assertEqual(sorted(f.result(timeout=30) for f in results), [False, True])
        self.assertEqual(document.deliveries.count(), 1)
        self.assertEqual(document.inventory_movements.count(), 1)


class HistoricalMigrationTests(ImmediateFixtures, TransactionTestCase):
    def test_additive_migration_preserves_existing_exit_without_delivery_backfill(self):
        from django.db.migrations.executor import MigrationExecutor
        executor = MigrationExecutor(connection)
        leaves = executor.loader.graph.leaf_nodes()
        before = [node for node in leaves if node[0] not in ("sales", "inventory")] + [
            ("sales", "0020_group_sales_permissions"), ("inventory", "0033_group_movement_permission")]
        executor.migrate(before)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(leaves))
        old_apps = executor.loader.project_state(before).apps
        document = old_apps.get_model("sales", "SalesDocument").objects.create(
            store_id=self.store.pk, document_type_id=self.fac_series.document_type_id,
            status="ISSUED", issue_date=timezone.now(), register_inventory_movement=True,
            warehouse_id=self.warehouse.pk)
        movement = old_apps.get_model("inventory", "Movement").objects.create(
            store_id=self.store.pk, warehouse_id=self.warehouse.pk, sales_document_id=document.pk,
            operation_year=timezone.localdate().year, operation_number=1,
            type="EXIT", origin="SALE", status="CONFIRMED", date=timezone.now())
        old_apps.get_model("inventory", "MovementDetail").objects.create(
            movement_id=movement.pk, product_id=self.product.pk, unit_id=self.product.unit_id,
            quantity=2, stock_quantity=2)
        old_apps.get_model("inventory", "StockByWarehouse").objects.filter(pk=self.stock.pk).update(quantity=498)
        MigrationExecutor(connection).migrate(leaves)
        restored = SalesDocument.objects.get(pk=document.pk)
        self.assertFalse(restored.logistics_managed)
        self.assertEqual(restored.status, "ISSUED")
        self.assertFalse(restored.deliveries.exists())
        self.assertFalse(restored.pos_payments.exists())
        self.assertEqual(restored.inventory_movements.get().pk, movement.pk)
        self.assertEqual(Movement.objects.get(pk=movement.pk).status, "CONFIRMED")
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, 498)
