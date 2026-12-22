from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from unittest import skipUnless
from uuid import uuid4

from django.db import close_old_connections, connection, connections
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from apps.companies.models import Company, Store
from apps.inventory.models import ManualMovementSubmission, Movement, MovementAuditLog, Product, StockByWarehouse, Unit, Warehouse
from apps.inventory.services import (
    confirm_movement, delete_movement, register_adjustment, register_entry, register_exit,
    register_manual_movement, register_transfer,
)
from apps.users.models import User


def movement_fixture(target):
    target.user = User.objects.create_superuser(email="manual-m4@example.com", password="test-password")
    company = Company.objects.create(name="Empresa de prueba", ruc="20100000111")
    target.store = Store.objects.create(company=company, name="Tienda principal")
    target.warehouse = Warehouse.objects.create(store=target.store, name="Bodega")
    unit, _ = Unit.objects.get_or_create(code="NIU", defaults={"name": "Unidad"})
    target.product = Product.objects.create(company=company, unit=unit, name="Producto de prueba", sku="TEST-M4")


class ManualMovementSubmissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        movement_fixture(cls)

    def test_signed_form_replays_one_draft_and_one_stock_change(self):
        self.client.force_login(self.user)
        session = self.client.session
        session["active_company_id"] = str(self.store.company_id)
        session["active_store_id"] = str(self.store.pk)
        session.save()
        url = reverse("inventory:entry_create")
        form = self.client.get(url)
        self.assertContains(form, 'name="movement_submission"')
        data = {
            "movement_submission": form.wsgi_request.manual_movement_token,
            "date": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
            "warehouse": str(self.warehouse.pk),
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-0-product": str(self.product.pk),
            "lines-0-quantity": "5",
            "lines-0-unit_price": "10",
        }
        for _ in range(2):
            self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(self.client.post(reverse("inventory:exit_create"), data).status_code, 400)
        draft = Movement.objects.get()
        self.assertEqual(draft.audit_logs.filter(action=MovementAuditLog.ActionType.CREATE).count(), 1)
        self.assertFalse(StockByWarehouse.objects.exists())
        confirm_movement(draft, confirmed_by=self.user)
        confirm_movement(draft, confirmed_by=self.user)
        self.assertEqual(StockByWarehouse.objects.get().quantity, Decimal("5"))

    def test_manual_operations_keep_stock_in_the_owning_company(self):
        local = Warehouse.objects.create(store=self.store, name="Anexo")
        other_company = Company.objects.create(name="Otra empresa", ruc="20100000112")
        other_store = Store.objects.create(company=other_company, name="Sucursal ajena")
        foreign = Warehouse.objects.create(store=other_store, name="Almacén ajeno")
        StockByWarehouse.objects.create(product=self.product, warehouse=self.warehouse, quantity=10)

        def create(register, quantity, **warehouses):
            return register_manual_movement(
                uuid4(), register, store_id=self.store.pk, date=timezone.now(), created_by=self.user,
                lines=[{"product_id": self.product.pk, "quantity": Decimal(quantity)}], **warehouses,
            )

        self.client.force_login(self.user)
        session = self.client.session
        session["active_company_id"] = str(self.store.company_id)
        session["active_store_id"] = str(self.store.pk)
        session.save()
        response = self.client.post(reverse("inventory:transfer_create"), {
            "date": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
            "warehouse_origin": self.warehouse.pk, "warehouse_dest": foreign.pk,
            "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0",
            "lines-0-product": self.product.pk, "lines-0-quantity": "5",
        })
        self.assertIn("warehouse_dest", response.context["form"].errors)
        with self.assertRaisesMessage(ValueError, "deben pertenecer a la sucursal"):
            create(register_transfer, 3, warehouse_origin_id=self.warehouse.pk, warehouse_dest_id=foreign.pk)
        exit_movement = create(register_exit, 2, warehouse_id=self.warehouse.pk)
        confirm_movement(exit_movement, confirmed_by=self.user)
        transfer = create(register_transfer, 3, warehouse_origin_id=self.warehouse.pk, warehouse_dest_id=local.pk)
        confirm_movement(transfer, confirmed_by=self.user)
        adjustment = create(register_adjustment, 7, warehouse_id=local.pk)
        confirm_movement(adjustment, confirmed_by=self.user)
        self.assertEqual(dict(StockByWarehouse.objects.values_list("warehouse_id", "quantity")), {
            self.warehouse.pk: Decimal("5"), local.pk: Decimal("7"),
        })

    def test_deleted_draft_is_not_recreated_by_a_replay(self):
        submission_id = uuid4()
        data = {
            "store_id": self.store.pk, "warehouse_id": self.warehouse.pk, "date": timezone.now(),
            "created_by": self.user, "lines": [{"product_id": self.product.pk, "quantity": Decimal("5")}],
        }
        draft = register_manual_movement(submission_id, register_entry, **data)
        delete_movement(draft, deleted_by=self.user)
        with self.assertRaisesMessage(ValueError, "el borrador fue eliminado"):
            register_manual_movement(submission_id, register_entry, **data)
        self.assertFalse(Movement.objects.exists())
        self.assertIsNone(ManualMovementSubmission.objects.get(pk=submission_id).movement)


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL row locking")
class ConcurrentManualMovementSubmissionTests(TransactionTestCase):
    def test_simultaneous_submissions_return_same_draft(self):
        movement_fixture(self)
        submission_id = uuid4()
        barrier = Barrier(2, timeout=5)

        def submit():
            close_old_connections()
            try:
                barrier.wait()
                draft = register_manual_movement(
                    submission_id, register_entry, store_id=self.store.pk, warehouse_id=self.warehouse.pk,
                    date=timezone.now(), created_by=self.user,
                    lines=[{"product_id": self.product.pk, "quantity": Decimal("5")}],
                )
                barrier.wait()
                return confirm_movement(draft, confirmed_by=self.user).pk
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(submit)
            second = executor.submit(submit)
            self.assertEqual(first.result(timeout=10), second.result(timeout=10))
        self.assertEqual(Movement.objects.count(), 1)
        self.assertEqual(ManualMovementSubmission.objects.count(), 1)
        self.assertEqual(StockByWarehouse.objects.get().quantity, Decimal("5"))
