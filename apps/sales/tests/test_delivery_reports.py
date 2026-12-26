from datetime import timedelta
from io import BytesIO
from uuid import uuid4

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from apps.companies.models import Company, Store
from apps.inventory.models import Warehouse
from apps.notifications.models import Notification, NotificationRecipient
from apps.sales.delivery_reports import report_rows
from apps.sales.models import SalesDocument
from apps.sales.notification_providers import sync_delivery_notifications
from apps.sales.services import void_sales_document
from apps.sales.tracking_services import Transport, schedule_retry
from .test_tracking import TrackingFixtures


class DeliveryReportTests(TrackingFixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        session = self.client.session
        session.update({"active_company_id": str(self.company.pk), "active_store_id": str(self.store.pk)})
        session.save()
        self.url = reverse("sales:delivery_report")

    def rows(self, view, **filters):
        return report_rows(self.store, {"view": view, **filters})[0]

    def test_old_reservations_and_mixed_dispatches(self):
        document = self.issue("100")
        SalesDocument.objects.filter(pk=document.pk).update(issue_date=timezone.now() - timedelta(days=90))
        self.send(document, 30, Transport())
        shipment = self.send(document, 40)
        self.event(shipment, "FAILED")
        self.event(shipment, "IN_TRANSIT")
        row, = self.rows("pending")
        self.assertEqual((row["sold"], row["delivered"], row["pending"], row["reserved_base"]), (100, 70, 30, 30))
        stock = self.rows("reserved")[0]["stock"]
        self.assertEqual((stock.quantity, stock.committed, stock.available), (30, 30, 0))
        self.assertEqual(self.rows("transit")[0]["quantity"], 40)
        self.assertEqual(self.rows("received")[0]["quantity"], 30)
        self.assertEqual(dict(report_rows(self.store, {})[1])["Despachos en tránsito"], 1)
        self.assertContains(self.client.get(self.url), self.product.sku)
        self.assertContains(self.client.get(reverse("sales:delivery_list")), document.number)

    def test_receipt_evidence_and_commercial_return(self):
        document = self.issue()
        shipment = self.send(document)
        self.assertFalse(self.rows("received"))
        self.event(shipment, "DELIVERED", receiver="Ana", channel="CUSTOMER")
        self.event(shipment, "RETURNED")
        row, = self.rows("received")
        self.assertEqual((row["quantity"], row["current"]), (10, 0))
        self.assertEqual(self.rows("issues")[0]["issue"], "Por resolver")
        self.assertContains(self.client.get(reverse("sales:delivery_list")), document.number)
        self.assertFalse(self.rows("pending"))
        self.assertFalse(self.rows("reserved"))
        self.assertEqual(document.inventory_movements.count(), 2)
        void_sales_document(document.pk, voided_by=self.user)
        self.assertEqual(self.rows("issues")[0]["issue"], "Retornada")

    def test_export_scope_and_filters(self):
        document = self.issue()
        self.issue()
        response = self.client.get(self.url, {"view": "reserved", "number": document.number, "export": "xlsx"})
        workbook = load_workbook(BytesIO(b"".join(response.streaming_content)), read_only=True)
        headers, values = list(workbook.active.values)
        self.assertEqual(values[headers.index("SKU")], self.product.sku)
        self.assertEqual(values[headers.index("Reservado (base)")], 10)
        other = Company.objects.create(name="Externa", ruc="20123456789")
        branch = Store.objects.create(company=other, name="Externa")
        warehouse = Warehouse.objects.create(store=branch, name="Externo")
        self.assertEqual(self.client.get(self.url, {"warehouse": warehouse.pk, "export": "xlsx"}).status_code, 403)
        session = self.client.session
        session["active_store_id"] = str(branch.pk)
        session.save()
        self.assertIn(self.client.get(self.url).status_code, (302, 403, 404))

    def test_alert_lifecycle_and_idempotency(self):
        document = self.issue()
        today = timezone.localdate()
        sync = lambda: sync_delivery_notifications(**self.scope, today=today)
        self.assertEqual(sync(), 0)
        SalesDocument.objects.filter(pk=document.pk).update(expected_delivery_date=today - timedelta(days=1))
        self.assertEqual(sync(), 1)
        self.assertEqual(sync(), 1)
        alert = Notification.objects.get(is_active=True)
        self.assertEqual(alert.metadata["state"], "DISPATCH")
        self.assertTrue(NotificationRecipient.objects.filter(user=self.user, notification=alert).exists())
        shipment = self.send(document)
        self.assertEqual(sync(), 0)
        self.event(shipment, "FAILED")
        self.assertEqual(sync(), 1)
        self.assertEqual(Notification.objects.get(is_active=True).metadata["state"], "FAILED")
        self.event(shipment, "RETURN_PENDING")
        self.assertEqual(sync(), 1)
        self.event(shipment, "RETURNED")
        self.assertEqual(sync(), 1)
        self.assertEqual(Notification.objects.get(is_active=True).metadata["state"], "RETURNED")
        void_sales_document(document.pk, voided_by=self.user)
        self.assertEqual(sync(), 0)
        self.assertFalse(Notification.objects.filter(is_active=True).exists())

    def test_overdue_receipt_and_disabled_transport(self):
        document = self.issue()
        today = timezone.localdate()
        shipment = self.send(document, transport=Transport(
            method="OWN_DELIVERY", carrier="Personal", destination="Calle 1", expected_receipt=today))
        self.settings_row.sales_delivery_enabled = False
        self.settings_row.save()
        self.assertEqual(sync_delivery_notifications(**self.scope, today=today), 0)
        self.assertEqual(sync_delivery_notifications(**self.scope, today=today + timedelta(days=1)), 1)
        self.assertContains(self.client.get(self.url, {"view": "transit"}), "Personal")
        self.assertEqual(self.rows("transit")[0]["shipment"].pk, shipment.pk)
        self.event(shipment, "DELIVERED", receiver="Ana", channel="DRIVER")
        self.assertEqual(sync_delivery_notifications(**self.scope, today=today + timedelta(days=1)), 0)

    def test_report_permissions_and_csrf(self):
        from django.contrib.auth import get_user_model
        from django.test import Client
        document = self.issue()
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(reverse("sales:document_delivery", args=[document.pk])).status_code, 403)
        restore = reverse("sales:document_restore_reservations", args=[document.pk])
        self.assertEqual(client.post(restore).status_code, 403)
        self.client.force_login(get_user_model().objects.create_user(email="outsider@example.test"))
        self.assertNotEqual(self.client.get(self.url, {"export": "xlsx"}).status_code, 200)
        self.assertNotEqual(self.client.post(restore).status_code, 200)
        self.assertFalse(document.inventory_movements.exists())

    def test_multiple_lines_and_retry_count_once(self):
        from .test_documents import _make_line
        from apps.sales.services import issue_sales_document
        document = self.draft(delivery_mode="DEFERRED", lines=[
            _make_line(self.product, qty="3"), _make_line(self.product, qty="7"),
        ])
        issue_sales_document(document.pk, issued_by=self.user)
        shipment = self.send(document)
        self.event(shipment, "FAILED")
        expected = timezone.localdate() + timedelta(days=1)
        schedule_retry(document_id=document.pk, delivery_id=shipment.pk, user=self.user,
                       request_id=uuid4(), expected_date=expected, reason="Nuevo horario", **self.scope)
        self.event(shipment, "IN_TRANSIT")
        rows, indicators = report_rows(self.store, {"view": "transit"})
        self.assertEqual(rows[0]["due"], expected)
        self.assertEqual(sum(row["quantity"] for row in rows), 10)
        self.assertEqual(dict(indicators)["Despachos en tránsito"], 1)
        self.assertEqual(len(rows), 2)
        self.assertFalse(self.rows("issues"))
        self.event(shipment, "DELIVERED", receiver="Cliente", channel="CUSTOMER")
        self.assertEqual(sum(row["quantity"] for row in self.rows("received")), 10)
        self.assertEqual(document.inventory_movements.count(), 1)
        self.balance(90, 0, 90)

    def test_unreserved_pending_and_notifications(self):
        from apps.inventory.reservation_services import release_reservations
        from apps.core.models import AuditLog
        document = self.issue()
        reservation = document.lines.get().reservations.get()
        release_reservations(document_id=document.pk, user=self.user, idempotency_key=uuid4(),
                             quantities={reservation.pk: 10}, reason="Conciliación", **self.scope)
        self.assertEqual(self.rows("pending")[0]["pending"], 10)
        self.assertFalse(self.rows("reserved"))
        self.assertContains(self.client.get(reverse("sales:delivery_list")), document.number)
        self.assertNotContains(self.client.get(reverse("sales:document_detail", args=[document.pk])), "Confirmar despacho")
        self.assertEqual(sync_delivery_notifications(**self.scope), 0)
        self.assertIn("Reserva insuficiente", self.rows("issues")[0]["issue"])
        detail = reverse("sales:document_detail", args=[document.pk])
        response = self.client.get(detail)
        self.assertContains(response, "Recuperar reserva")
        url = reverse("sales:document_restore_reservations", args=[document.pk])
        data = {"restore_key": response.context["restore_key"], "reason": "Confirmar pedido"}
        self.assertEqual(self.client.get(url).status_code, 405)
        for _ in range(2):
            self.assertRedirects(self.client.post(url, data), detail)
        self.assertContains(self.client.post(url, dict(data, reason="Cambio de motivo"), follow=True),
                            "Clave de idempotencia utilizada por otra operación.")
        self.assertEqual(AuditLog.objects.filter(entity_id=str(document.pk), action="RESTORE").count(), 1)
        self.assertEqual(document.lines.get().reservations.count(), 1)
        self.assertFalse(self.rows("issues"))
        self.balance(100, 10, 90)
        self.assertFalse(document.inventory_movements.exists())
        self.assertContains(self.client.get(detail), "Confirmar despacho")
        self.send(document, transport=Transport())
        self.balance(90, 0, 90)

    def test_disabled_shipping_requires_explicit_pickup_for_remaining_balance(self):
        document = self.issue(fulfillment_method="THIRD_PARTY", delivery_address="Calle 10")
        shipment = self.send(document, 4)
        self.settings_row.sales_delivery_enabled = False
        self.settings_row.save()
        detail = self.client.get(reverse("sales:document_detail", args=[document.pk]))
        self.assertContains(detail, 'id="confirm-pickup"')
        url = reverse("sales:document_delivery", args=[document.pk])
        data = {"delivery_key": detail.context["delivery_key"], f"line_{document.lines.get().pk}": "6"}
        self.client.post(url, data)
        self.balance(96, 6, 90)
        self.client.post(url, dict(data, method="PICKUP"))
        self.balance(90, 0, 90)
        self.assertEqual(shipment.tracking_state, "IN_TRANSIT")
        self.assertEqual(self.rows("received")[0]["quantity"], 6)

    def test_partial_dispatch_keeps_status_with_date_method_and_overdue_filters(self):
        document = self.issue()
        due = timezone.localdate() - timedelta(days=2)
        SalesDocument.objects.filter(pk=document.pk).update(expected_delivery_date=due)
        self.send(document, 4, Transport())
        url = reverse("sales:delivery_list")
        filters = {"expected": due.isoformat(), "overdue": "1", "method": "PICKUP"}
        self.assertContains(self.client.get(url, dict(filters, tracking="PARTIAL")), document.number)
        self.assertNotContains(self.client.get(url, dict(filters, tracking="PENDING")), document.number)

    def test_void_in_transit_alert_is_distinct_from_overdue_and_resolves(self):
        document = self.issue()
        shipment = self.send(document)
        void_sales_document(document.pk, voided_by=self.user)
        self.assertEqual(self.rows("issues")[0]["issue"], "Anulada en tránsito")
        self.assertFalse(self.rows("issues", overdue=True))
        for _ in range(2):
            self.assertEqual(sync_delivery_notifications(**self.scope), 1)
        alert = Notification.objects.get(is_active=True)
        self.assertEqual(alert.metadata["state"], "VOID_IN_TRANSIT")
        self.assertIsNone(alert.due_date)
        self.balance(90, 0, 90)
        for state in ("FAILED", "RETURN_PENDING", "RETURNED"):
            self.event(shipment, state)
        self.assertEqual(sync_delivery_notifications(**self.scope), 0)
        self.assertFalse(Notification.objects.filter(is_active=True).exists())
        self.balance(100, 0, 100)

    def test_restore_rejects_shortage_and_invalid_context(self):
        from django.contrib.auth import get_user_model
        from django.core.exceptions import PermissionDenied
        from apps.inventory.reservation_services import release_reservations, restore_released_reservations
        document = self.issue()
        self.send(document, 4, Transport())
        reservation = document.lines.get().reservations.get()
        release_reservations(document_id=document.pk, user=self.user, idempotency_key=uuid4(),
                             quantities={reservation.pk: 6}, reason="Conciliación", **self.scope)
        self.issue("95")
        data = dict(document_id=document.pk, user=self.user, idempotency_key=uuid4(), reason="Revisión", **self.scope)
        with self.assertRaises(SalesDocument.DoesNotExist):
            restore_released_reservations(**dict(data, company_id=uuid4()))
        with self.assertRaises(PermissionDenied):
            restore_released_reservations(**dict(data, user=get_user_model().objects.create_user(email="sin-rol@example.test")))
        with self.assertRaisesMessage(ValueError, "Debe indicar un motivo"):
            restore_released_reservations(**dict(data, reason=""))
        with self.assertRaisesMessage(ValueError, "Stock disponible insuficiente"):
            restore_released_reservations(**data)
        reservation.refresh_from_db()
        self.assertEqual((reservation.consumed_quantity, reservation.released_quantity), (4, 6))
        self.balance(96, 95, 1)

    def test_notification_scope_and_read_preservation(self):
        from django.core.management import call_command
        from io import StringIO
        document = self.issue()
        shipment = self.send(document)
        self.event(shipment, "FAILED")
        for _ in range(2):
            call_command("sync_notifications", company_id=self.company.pk, store_id=self.store.pk, stdout=StringIO())
            notification = Notification.objects.get(is_active=True)
            self.assertIn(str(shipment.pk), notification.target_url)
            self.assertContains(self.client.get(reverse("notifications:list")), "Entrega fallida")
            self.assertNotContains(self.client.get(reverse("notifications:list")), "Vencimiento  ·")
            self.client.post(reverse("notifications:mark_read", args=[notification.pk]))
        self.assertEqual(Notification.objects.count(), 1)
        self.assertEqual(NotificationRecipient.objects.filter(read_at__isnull=False).count(), 1)

    def test_read_only_audit_identifies_unresolved_return(self):
        from django.core.management import call_command
        from io import StringIO
        import json
        document = self.issue()
        shipment = self.send(document)
        self.event(shipment, "FAILED")
        self.event(shipment, "RETURN_PENDING")
        self.event(shipment, "RETURNED")
        output = StringIO()
        call_command("audit_sales_deliveries", company=str(self.company.pk), stdout=output)
        result = json.loads(output.getvalue())
        self.assertEqual(result["issues"], ["RETURN_UNRESOLVED"])
        self.assertEqual(document.inventory_movements.count(), 2)
        self.balance(100, 0, 100)

    def test_paid_pickup_and_partial_payment(self):
        from apps.pos.models import CashSession, PosRegister
        from apps.pos.services import register_sales_payment
        from apps.sales.models import MeansOfPayment
        register = PosRegister.objects.create(**self.scope, code="M7", name="Caja", default_warehouse=self.warehouse)
        session = CashSession.objects.create(**self.scope, register=register, session_number=1,
                                             opened_by=self.user, opening_total=0)
        means = MeansOfPayment.objects.create(company=self.company, name="Efectivo", kind="CASH")
        document = self.issue()
        for status in ("Parcial", "Pagado"):
            register_sales_payment(sales_document_id=document.pk, cash_session_id=session.pk,
                                   means_of_payment_id=means.pk, amount=document.total / 2, created_by=self.user)
            self.assertEqual(self.rows("pending")[0]["payment"], status)
        self.balance(100, 10, 90)
        self.send(document, transport=Transport())
        self.balance(90, 0, 90)
        self.assertEqual(document.inventory_movements.count(), 1)
        self.assertEqual(document.pos_payments.count(), 2)
        self.assertEqual(self.rows("received")[0]["current"], 10)
