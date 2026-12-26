from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from unittest import skipUnless
from uuid import uuid4

from django.core.exceptions import PermissionDenied
from django.db import close_old_connections, connection, connections
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from apps.inventory.reservation_services import stock_availability
from apps.companies.models import CompanyOperationalSettings
from apps.sales.delivery_selectors import delivery_summary
from apps.sales.delivery_services import deliver_deferred_sale
from apps.sales.models import PaymentMethod
from apps.sales.services import issue_sales_document, void_sales_document
from apps.sales.tracking_services import Transport, confirm_customer_delivery, track_delivery
from .test_deliveries import ImmediateFixtures
from .test_documents import _make_line


class TrackingFixtures(ImmediateFixtures):
    def setUp(self):
        super().setUp()
        self.settings_row = CompanyOperationalSettings.objects.create(company=self.company, sales_delivery_enabled=True)
        self.stock.quantity = 100
        self.stock.save()
        self.scope = dict(company_id=self.company.pk, store_id=self.store.pk)
        self.transport = Transport(method="THIRD_PARTY", carrier="Motorizado", destination="Calle 10")

    def issue(self, amount="10", **kwargs):
        draft = self.draft(delivery_mode="DEFERRED", lines=[_make_line(self.product, qty=amount)], **kwargs)
        return issue_sales_document(draft.pk, issued_by=self.user)

    def send(self, document, amount=None, transport=None):
        return deliver_deferred_sale(
            document_id=document.pk, delivered_by=self.user, idempotency_key=uuid4(),
            quantities={document.lines.get().pk: amount} if amount else None,
            transport=transport or self.transport, **self.scope,
        )

    def event(self, delivery, state, key=None, **kwargs):
        return track_delivery(document_id=delivery.sales_document_id, delivery_id=delivery.pk,
                              user=self.user, request_id=key or uuid4(), state=state,
                              reason="Operación confirmada", **self.scope, **kwargs)

    def balance(self, physical, committed, available):
        self.assertEqual(stock_availability(self.product.pk, self.warehouse.pk),
                         dict(physical=physical, committed=committed, available=available))


class TrackingTests(TrackingFixtures, TestCase):
    def test_disabled_company_blocks_transport_and_keeps_partial_pickup(self):
        self.settings_row.delete()
        with self.assertRaisesMessage(ValueError, "desactivados"):
            self.draft(fulfillment_method="OWN_DELIVERY", delivery_address="Calle 10")
        document = self.issue()
        with self.assertRaisesMessage(ValueError, "desactivados"):
            self.send(document)
        self.balance(100, 10, 90)
        self.assertFalse(document.inventory_movements.exists())
        self.send(document, 4, Transport())
        self.balance(96, 6, 90)
        self.assertEqual(delivery_summary(document)["status"], "PARTIAL")
        self.client.force_login(self.user)
        session = self.client.session
        session.update({"active_company_id": str(self.company.pk), "active_store_id": str(self.store.pk)})
        session.save()
        form = self.client.get(reverse("sales:document_create"))
        self.assertContains(form, "id_delivery_mode")
        self.assertNotContains(form, "id_fulfillment_method")
        queue = self.client.get(reverse("sales:delivery_list"))
        self.assertContains(queue, document.number)
        self.assertNotContains(queue, "Transporte externo")
        detail = self.client.get(reverse("sales:document_detail", args=[document.pk]))
        self.assertContains(detail, "Confirmar despacho")
        self.assertNotContains(detail, "dispatch-method")
        response = self.client.post(reverse("sales:document_delivery", args=[document.pk]), {
            "delivery_key": uuid4(), "method": "THIRD_PARTY", "destination": "Calle 10",
            "carrier": "Motorizado", f"line_{document.lines.get().pk}": "6",
        })
        self.assertEqual(response.status_code, 302)
        self.balance(96, 6, 90)

    def test_disabling_preserves_existing_dispatch_and_blocks_new_transport(self):
        document = self.issue()
        dispatch = self.send(document, 4)
        draft = self.draft(fulfillment_method="THIRD_PARTY", delivery_address="Calle 10")
        self.settings_row.sales_delivery_enabled = False
        self.settings_row.save(update_fields=["sales_delivery_enabled"])
        with self.assertRaisesMessage(ValueError, "desactivados"):
            issue_sales_document(draft.pk, issued_by=self.user, transport=self.transport)
        with self.assertRaisesMessage(ValueError, "desactivados"):
            self.send(document)
        self.event(dispatch, "DELIVERED", receiver="Ana", channel="CUSTOMER")
        self.assertEqual(dispatch.tracking_state, "DELIVERED")
        self.balance(96, 6, 90)

    def test_paid_transfer_dispatch_and_receipt(self):
        from apps.pos.models import CashSession, PosRegister
        from apps.pos.selectors import calculate_cash_session_totals
        from apps.pos.services import register_sales_payment
        from apps.sales.models import MeansOfPayment
        register = PosRegister.objects.create(**self.scope, code="M5B", name="Caja", default_warehouse=self.warehouse)
        session = CashSession.objects.create(**self.scope, register=register, session_number=1,
                                             opened_by=self.user, opening_total=Decimal("100"))
        means = MeansOfPayment.objects.create(company=self.company, name="Transferencia",
                                               kind=MeansOfPayment.Kind.TRANSFER)
        document = self.issue()
        register_sales_payment(sales_document_id=document.pk, cash_session_id=session.pk,
                               means_of_payment_id=means.pk, amount=document.total, created_by=self.user)
        self.balance(100, 10, 90)
        self.assertEqual(delivery_summary(document)["status"], "PENDING")
        self.assertFalse(document.inventory_movements.exists())
        delivery = self.send(document)
        self.balance(90, 0, 90)
        self.assertEqual(delivery.tracking_state, "IN_TRANSIT")
        self.assertEqual(delivery_summary(document)["rows"][0]["received"], 0)
        key = uuid4()
        data = dict(document_id=document.pk, delivery_id=delivery.pk, user=self.user, request_id=key,
                    reason="Recibido", receiver="Cliente", channel="CUSTOMER", **self.scope)
        self.assertEqual(confirm_customer_delivery(**data), confirm_customer_delivery(**data))
        self.balance(90, 0, 90)
        self.assertEqual(delivery.tracking_state, "DELIVERED")
        receipt = delivery.events.get(state="DELIVERED")
        self.assertEqual(receipt.actor, self.user)
        self.assertIsNotNone(receipt.occurred_at)
        self.assertEqual(document.inventory_movements.count(), 1)
        self.assertEqual(document.pos_payments.count(), 1)
        self.assertEqual(calculate_cash_session_totals(session)["cash_payments"], 0)

    def test_mixed_methods_and_separate_receipts(self):
        document = self.issue("100")
        pickup = self.send(document, 30, Transport())
        external = self.send(document, 40)
        self.assertEqual(pickup.tracking_state, "DELIVERED")
        self.balance(30, 30, 0)
        row = delivery_summary(document)["rows"][0]
        self.assertEqual((row["received"], row["in_transit"], row["pending"]), (30, 40, 30))
        own = self.send(document, 30, Transport(method="OWN_DELIVERY", carrier="Equipo", destination="Calle 5"))
        self.event(external, "DELIVERED", receiver="Ana", channel="DRIVER")
        self.assertEqual(own.tracking_state, "IN_TRANSIT")
        self.assertEqual(delivery_summary(document)["rows"][0]["received"], 70)
        self.assertEqual(document.inventory_movements.count(), 3)

    def test_failed_retry_then_return_is_one_linked_entry(self):
        document = self.issue()
        delivery = self.send(document)
        for state in ("FAILED", "IN_TRANSIT", "FAILED", "RETURN_PENDING"):
            self.event(delivery, state)
            self.balance(90, 0, 90)
        with self.assertRaises(ValueError):
            self.event(delivery, "DELIVERED", receiver="Ana", channel="CUSTOMER")
        key = uuid4()
        returned = self.event(delivery, "RETURNED", key)
        self.assertEqual(self.event(delivery, "RETURNED", key), returned)
        with self.assertRaises(ValueError):
            self.event(delivery, "RETURNED")
        self.assertEqual(returned.return_movement.reversal_of_id, delivery.movement_id)
        self.assertEqual(document.inventory_movements.count(), 2)
        self.balance(100, 0, 100)
        with self.assertRaises(ValueError):
            self.send(document)
        document.refresh_from_db()
        self.assertEqual(document.status, "ISSUED")
        self.assertFalse(document.pos_payments.exists())

    def test_void_transit_and_physical_return_after_receipt(self):
        document = self.issue()
        delivery = self.send(document)
        void_sales_document(document.pk, voided_by=self.user)
        self.balance(90, 0, 90)
        with self.assertRaises(ValueError):
            self.event(delivery, "DELIVERED", receiver="Ana", channel="CUSTOMER")
        self.event(delivery, "FAILED")
        self.event(delivery, "RETURN_PENDING")
        self.event(delivery, "RETURNED")
        self.balance(100, 0, 100)
        credit = PaymentMethod.objects.create(company=self.company, name="Crédito", is_credit=True)
        sale = self.issue(payment_method=credit)
        received = self.send(sale)
        self.event(received, "DELIVERED", receiver="Ana", channel="APP")
        self.event(received, "RETURNED")
        self.assertEqual(delivery_summary(sale)["rows"][0]["returned"], 10)
        self.assertFalse(sale.pos_payments.exists())
        self.balance(100, 0, 100)

    def test_immediate_shipping_keeps_stock_out_on_void(self):
        document = self.draft(fulfillment_method="THIRD_PARTY", delivery_address="Calle 10")
        issue_sales_document(document.pk, issued_by=self.user, transport=self.transport)
        delivery = document.deliveries.get()
        self.assertEqual(delivery.tracking_state, "IN_TRANSIT")
        void_sales_document(document.pk, voided_by=self.user)
        self.balance(98, 0, 98)
        self.assertEqual(delivery.tracking_state, "IN_TRANSIT")

    def test_invalid_context_and_missing_receiver(self):
        from django.contrib.auth import get_user_model
        document = self.issue()
        delivery = self.send(document)
        data = dict(document_id=document.pk, delivery_id=delivery.pk, request_id=uuid4(),
                    reason="Confirmación", receiver="Ana", channel="APP", **self.scope)
        with self.assertRaises(PermissionDenied):
            confirm_customer_delivery(user=get_user_model().objects.create_user(email="other@example.test"), **data)
        with self.assertRaises(type(document).DoesNotExist):
            confirm_customer_delivery(user=self.user, **{**data, "company_id": uuid4()})
        with self.assertRaises(ValueError):
            self.event(delivery, "DELIVERED")
        self.assertEqual(delivery.events.count(), 1)

    def test_document_address_change_does_not_change_dispatch_snapshot(self):
        document = self.issue(fulfillment_method="THIRD_PARTY", delivery_address="Calle 10")
        dispatch = self.send(document)
        self.customer.address = "Otra calle"
        self.customer.save(update_fields=["address"])
        dispatch.refresh_from_db()
        self.assertEqual(dispatch.destination, "Calle 10")
        self.assertEqual(dispatch.tracking_state, "IN_TRANSIT")

    def test_immediate_pickup_confirms_receipt_at_dispatch(self):
        document = issue_sales_document(self.draft().pk, issued_by=self.user)
        dispatch = document.deliveries.get()
        self.assertEqual(dispatch.tracking_state, "DELIVERED")
        self.assertEqual(dispatch.events.get().occurred_at, dispatch.delivered_at)
        self.balance(98, 0, 98)
        void_sales_document(document.pk, voided_by=self.user)
        self.balance(98, 0, 98)
        self.event(dispatch, "RETURNED")
        self.balance(100, 0, 100)

    def test_direct_event_writes_are_blocked(self):
        from django.core.exceptions import ValidationError
        delivery = self.send(self.issue())
        with self.assertRaises(ValidationError):
            delivery.events.update(state="DELIVERED")
        with self.assertRaises(ValidationError):
            delivery.events.all().delete()
        self.assertEqual(delivery.tracking_state, "IN_TRANSIT")

    def test_tracking_http_filters_and_actions(self):
        self.client.force_login(self.user)
        session = self.client.session
        session.update({"active_company_id": str(self.company.pk), "active_store_id": str(self.store.pk)})
        session.save()
        document = self.issue()
        delivery = self.send(document)
        queue = reverse("sales:delivery_list")
        detail = reverse("sales:document_detail", args=[document.pk])
        action = reverse("sales:delivery_event", args=[document.pk, delivery.pk])
        self.assertContains(self.client.get(queue, {"tracking": "IN_TRANSIT", "method": "THIRD_PARTY"}), "Motorizado")
        self.assertContains(self.client.get(detail), "Confirmar recepción")
        self.client.post(action, {"state": "FAILED", "request_id": uuid4(), "reason": "Ausente"})
        self.assertContains(self.client.get(queue, {"tracking": "FAILED"}), "Motorizado")
        self.assertNotContains(self.client.get(queue, {"tracking": "IN_TRANSIT"}), "Motorizado")
        self.assertContains(self.client.get(detail), "Reintentar entrega")
        planned = timezone.localdate().isoformat()
        data = {"state": "SCHEDULE_RETRY", "request_id": uuid4(), "expected_date": planned, "reason": "Cita"}
        self.client.post(action, data)
        self.client.post(action, data)
        delivery.refresh_from_db()
        self.assertEqual(delivery.expected_receipt.isoformat(), planned)
        self.assertEqual(delivery.tracking_state, "FAILED")
        self.assertContains(self.client.get(queue, {"expected": planned}), "Motorizado")
        self.balance(90, 0, 90)
        self.client.post(action, {"state": "IN_TRANSIT", "request_id": uuid4(), "reason": "Segundo intento"})
        self.client.post(action, {"state": "DELIVERED", "request_id": uuid4(), "reason": "Recibido",
                                  "receiver": "Elena", "channel": "CUSTOMER"})
        self.assertContains(self.client.get(detail), "Elena")
        self.assertNotContains(self.client.get(queue), "Motorizado")
        self.assertContains(self.client.get(queue, {"tracking": "DELIVERED"}), "Motorizado")
        self.balance(90, 0, 90)


@skipUnless(connection.vendor == "postgresql", "Requiere PostgreSQL")
class TrackingConcurrencyTests(TrackingFixtures, TransactionTestCase):
    def race(self, first, second):
        barrier = Barrier(2)

        def run(operation):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                operation()
                return True
            except ValueError:
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(run, op) for op in (first, second)]
            return [future.result(timeout=30) for future in futures]

    def test_restore_races_void_without_leaving_active_reservations(self):
        from apps.inventory.reservation_services import release_reservations, restore_released_reservations
        document = self.issue()
        reservation = document.lines.get().reservations.get()
        params = dict(document_id=document.pk, user=self.user, reason="Conciliación", **self.scope)
        release_reservations(**params, idempotency_key=uuid4(), quantities={reservation.pk: 10})
        _, voided = self.race(
            lambda: restore_released_reservations(**params, idempotency_key=uuid4()),
            lambda: void_sales_document(document.pk, voided_by=self.user),
        )
        self.assertTrue(voided)
        self.balance(100, 0, 100)
        self.assertFalse(document.inventory_movements.exists())

    def test_dispatch_races_void(self):
        document = self.issue()
        sent, voided = self.race(lambda: self.send(document), lambda: void_sales_document(document.pk, voided_by=self.user))
        self.assertTrue(voided)
        self.assertEqual(document.inventory_movements.count(), int(sent))
        self.balance(90 if sent else 100, 0, 90 if sent else 100)

    def test_receipt_races_return(self):
        document = self.issue()
        delivery = self.send(document)
        self.event(delivery, "FAILED")
        self.event(delivery, "RETURN_PENDING")
        received, returned = self.race(lambda: self.event(delivery, "DELIVERED", receiver="Ana", channel="CUSTOMER"),
                                       lambda: self.event(delivery, "RETURNED"))
        self.assertFalse(received)
        self.assertTrue(returned)
        self.balance(100, 0, 100)


class TrackingMigrationTests(TrackingFixtures, TransactionTestCase):
    def test_previous_dispatch_has_no_invented_receipt(self):
        from django.db.migrations.executor import MigrationExecutor
        from apps.sales.models import SalesDelivery

        executor = MigrationExecutor(connection)
        leaves = executor.loader.graph.leaf_nodes()
        before = [node for node in leaves if node[0] != "sales"] + [
            ("sales", "0023_salesdocument_delivery_notes_and_more"),
        ]
        executor.migrate(before)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(leaves))
        models = executor.loader.project_state(before).apps
        document = models.get_model("sales", "SalesDocument").objects.create(
            store_id=self.store.pk, document_type_id=self.fac_series.document_type_id,
            issue_date=timezone.now(), status="ISSUED", warehouse_id=self.warehouse.pk,
            logistics_managed=True, delivery_mode="DEFERRED",
        )
        movement = models.get_model("inventory", "Movement").objects.create(
            store_id=self.store.pk, warehouse_id=self.warehouse.pk, sales_document_id=document.pk,
            operation_year=timezone.localdate().year, operation_number=1, type="EXIT",
            origin="SALE", status="CONFIRMED", date=timezone.now(),
        )
        dispatch = models.get_model("sales", "SalesDelivery").objects.create(
            sales_document_id=document.pk, warehouse_id=self.warehouse.pk,
            movement_id=movement.pk, delivered_at=movement.date, idempotency_key=uuid4(),
        )
        MigrationExecutor(connection).migrate(leaves)
        restored = SalesDelivery.objects.get(pk=dispatch.pk)
        self.assertEqual(restored.tracking_state, "REVIEW_REQUIRED")
        self.assertFalse(restored.events.exists())
        self.assertEqual(restored.movement_id, movement.pk)
        self.balance(100, 0, 100)
