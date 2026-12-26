from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections, close_old_connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from apps.core.models import AuditLog
from apps.inventory.models import StockReservation, StockByWarehouse, Warehouse, Movement, ProductUnit, Unit
from apps.inventory.reservation_services import (allocate_document, release_reservations, confirm_reserved_exit,
    stock_availability, reserved_quantity, ReservationConflict)
from apps.inventory.services import register_exit, register_entry, register_transfer, register_adjustment, confirm_movement
from apps.sales.tests.test_deliveries import ImmediateFixtures
from apps.sales.tests.test_documents import _make_line
from apps.sales.services import issue_sales_document, cancel_sales_document


class ReservationFixtures(ImmediateFixtures):
    def pos_checkout(self):
        from apps.pos.models import CashSession, PosRegister
        from apps.pos.services import checkout_pos_sale
        from apps.sales.models import MeansOfPayment

        register = PosRegister.objects.create(company=self.company, store=self.store, code="R-POS", name="Caja",
            default_warehouse=self.warehouse, default_customer=self.customer, default_document_type=self.nv_type)
        session = CashSession.objects.create(company=self.company, store=self.store, register=register,
            session_number=1, opened_by=self.user)
        means = MeansOfPayment.objects.create(company=self.company, name="Efectivo reserva", kind="CASH")
        return lambda: checkout_pos_sale(
            company_id=self.company.pk, store_id=self.store.pk, register_id=register.pk,
            cash_session_id=session.pk, idempotency_key=uuid4(), document_type_code="NV",
            series_id=self.nv_series.pk, customer_id=self.customer.pk, warehouse_id=self.warehouse.pk,
            line_items=[{"product_id": self.product.pk, "unit_id": self.product.unit_id, "quantity": "2",
                         "tax_type": "10", "igv_rate": "18"}],
            payment_items=[{"means_of_payment_id": means.pk, "amount": "200", "received_amount": "200"}],
            cashier=self.user,
        )

    def reserve(self, amount="100", document=None, key=None):
        document = document or self.draft(lines=[_make_line(self.product, qty=amount)])
        rows = allocate_document(document_id=document.pk, company_id=self.company.pk, store_id=self.store.pk,
            user=self.user, idempotency_key=key or uuid4(), reason="Preparación interna M2")
        return document, rows

    def release(self, document, rows, amount, key=None):
        return release_reservations(document_id=document.pk, company_id=self.company.pk, store_id=self.store.pk,
            user=self.user, idempotency_key=key or uuid4(), reason="Liberación explícita", quantities={str(rows[0].pk): amount})

    def exit(self, quantity, document=None):
        return register_exit(store_id=self.store.pk, warehouse_id=self.warehouse.pk, date=timezone.now(),
            lines=[{"product_id": self.product.pk, "quantity": quantity}],
            **({"sales_document": document, "origin": "SALE"} if document else {}))

    def consume(self, document, reservation, movement, amount, key=None):
        return confirm_reserved_exit(document_id=document.pk, company_id=self.company.pk, store_id=self.store.pk,
            user=self.user, idempotency_key=key or uuid4(), reason="Salida controlada interna", movement_id=movement.pk,
            quantities={str(reservation.pk): amount})


class ReservationTests(ReservationFixtures, TestCase):
    def test_full_allocation_has_no_physical_or_financial_effect(self):
        document, rows = self.reserve()
        self.assertEqual(rows[0].active_quantity, 100)
        self.assertEqual(stock_availability(self.product.pk, self.warehouse.pk),
            {"physical": 500, "committed": 100, "available": 400})
        self.assertFalse(Movement.objects.exists())
        self.assertFalse(document.pos_payments.exists())

    def test_shortage_rolls_back_complete_multi_line_allocation(self):
        document = self.draft(lines=[_make_line(self.product, qty="300"), _make_line(self.product, qty="300")])
        with self.assertRaises(ValueError):
            self.reserve(document=document)
        self.assertFalse(StockReservation.objects.exists())
        self.assertFalse(AuditLog.objects.filter(entity="StockReservationOperation").exists())

    def test_release_partial_total_and_replay(self):
        document, rows = self.reserve()
        key = uuid4()
        self.release(document, rows, 30, key)
        self.release(document, rows, 30, key)
        self.assertEqual(reserved_quantity(self.product.pk, self.warehouse.pk), 70)
        self.release(document, rows, 70)
        rows[0].refresh_from_db()
        self.assertEqual(rows[0].status, "RELEASED")
        self.assertFalse(Movement.objects.exists())
        document.refresh_from_db()
        self.assertEqual(document.status, "DRAFT")

    def test_consumption_is_atomic_with_its_physical_exit(self):
        document, rows = self.reserve()
        movement = self.exit(30, document)
        key = uuid4()
        self.consume(document, rows[0], movement, 30, key)
        self.consume(document, rows[0], movement, 30, key)
        self.assertEqual(stock_availability(self.product.pk, self.warehouse.pk),
            {"physical": 470, "committed": 70, "available": 400})
        self.assertEqual(Movement.objects.count(), 1)

    def test_foreign_reservation_cannot_be_consumed(self):
        document, rows = self.reserve()
        other, other_rows = self.reserve(amount="10")
        movement = self.exit(10, other)
        with self.assertRaises(StockReservation.DoesNotExist):
            self.consume(other, rows[0], movement, 10)
        self.assertEqual(reserved_quantity(self.product.pk, self.warehouse.pk), 110)
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, 500)

    def test_mismatched_exit_cannot_consume_less_than_it_removes(self):
        document, rows = self.reserve()
        movement = self.exit(40, document)
        with self.assertRaises(ValueError):
            self.consume(document, rows[0], movement, 30)
        rows[0].refresh_from_db()
        self.assertEqual(rows[0].consumed_quantity, 0)
        movement.refresh_from_db()
        self.assertEqual(movement.status, "DRAFT")

    def test_idempotency_replay_and_conflicting_request(self):
        document = self.draft()
        key = uuid4()
        _, rows = self.reserve(document=document, key=key)
        _, again = self.reserve(document=document, key=key)
        self.assertEqual(rows[0].pk, again[0].pk)
        with self.assertRaises(ValueError):
            allocate_document(document_id=document.pk, company_id=self.company.pk, store_id=self.store.pk,
                user=self.user, idempotency_key=key, reason="Otra solicitud")
        with self.assertRaises(ValueError):
            self.reserve(document=document)

    def test_immediate_sale_respects_other_customers_reservations(self):
        self.reserve("499")
        document = self.draft()
        with self.assertRaises(ReservationConflict):
            issue_sales_document(document.pk)
        self.assertFalse(document.deliveries.exists())
        self.assertFalse(Movement.objects.exists())

    def test_pos_sale_respects_reservations(self):
        self.reserve("499")
        with self.assertRaises(ReservationConflict):
            self.pos_sale()
        self.assertFalse(Movement.objects.exists())

    def test_transfer_cannot_use_reserved_stock(self):
        self.reserve("100")
        destination = Warehouse.objects.create(store=self.store, name="Destino")
        movement = register_transfer(store_id=self.store.pk, warehouse_origin_id=self.warehouse.pk,
            warehouse_dest_id=destination.pk, date=timezone.now(), lines=[{"product_id": self.product.pk, "quantity": 401}])
        with self.assertRaises(ReservationConflict):
            confirm_movement(movement)
        self.assertFalse(StockByWarehouse.objects.filter(warehouse=destination).exists())

    def test_manual_draft_is_revalidated_at_confirmation(self):
        movement = self.exit(450)
        self.reserve("100")
        with self.assertRaises(ReservationConflict):
            confirm_movement(movement)

    def test_purchase_reversal_uses_the_same_guard(self):
        original = register_entry(store_id=self.store.pk, warehouse_id=self.warehouse.pk,
            date=timezone.now(), lines=[{"product_id": self.product.pk, "quantity": 10}], origin="PURCHASE")
        confirm_movement(original)
        self.reserve("505")
        reversal = register_exit(store_id=self.store.pk, warehouse_id=self.warehouse.pk,
            date=timezone.now(), lines=[{"product_id": self.product.pk, "quantity": 10}], origin="PURCHASE_REVERSAL", reversal_of=original)
        with self.assertRaises(ReservationConflict):
            confirm_movement(reversal)
        original.refresh_from_db()
        self.assertEqual(original.status, "CONFIRMED")

    def test_adjustment_reports_affected_reservations_and_never_releases(self):
        _, rows = self.reserve("100")
        movement = register_adjustment(store_id=self.store.pk, warehouse_id=self.warehouse.pk,
            date=timezone.now(), lines=[{"product_id": self.product.pk, "quantity": 90}])
        with self.assertRaises(ReservationConflict) as error:
            confirm_movement(movement)
        self.assertIn(rows[0].pk, error.exception.reservations)
        self.assertEqual(reserved_quantity(self.product.pk, self.warehouse.pk), 100)

    def test_negative_stock_policy_without_and_with_reservations(self):
        self.warehouse.allow_negative_stock = True
        self.warehouse.save()
        self.reserve("100")
        with self.assertRaises(ReservationConflict):
            confirm_movement(self.exit(501))
        document = StockReservation.objects.get().sales_document_line.sales_document
        self.release(document, list(StockReservation.objects.all()), 100)
        confirm_movement(self.exit(501))
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, -1)

    def test_frozen_units_and_repeated_products(self):
        box = Unit.objects.create(code="RBOX", name="Caja de reserva")
        conversion = ProductUnit.objects.create(product=self.product, unit=box, conversion_factor=10)
        raw = _make_line(self.product, qty="0.25")
        raw["unit"] = box.pk
        document = self.draft(lines=[raw, _make_line(self.product, qty="1")])
        conversion.conversion_factor = 20
        conversion.save()
        self.reserve(document=document)
        self.assertEqual(reserved_quantity(self.product.pk, self.warehouse.pk), Decimal("3.5"))

    def test_line_reservation_precision_and_remaining_balance(self):
        document = self.draft(lines=[_make_line(self.product, qty="0.0005"), _make_line(self.product, qty="0.0005")])
        with self.assertRaises(ValueError):
            self.reserve(document=document)
        document, rows = self.reserve("0.003")
        self.release(document, rows, "0.001")
        self.assertEqual(reserved_quantity(self.product.pk, self.warehouse.pk), Decimal("0.002"))

    def test_company_and_warehouse_scope(self):
        document = self.draft()
        with self.assertRaises(type(document).DoesNotExist):
            allocate_document(document_id=document.pk, company_id=uuid4(), store_id=self.store.pk,
                user=self.user, idempotency_key=uuid4(), reason="Contexto inválido")
        other = Warehouse.objects.create(store=self.store, name="Otra ubicación")
        self.reserve()
        self.assertEqual(reserved_quantity(self.product.pk, other.pk), 0)

    def test_drafts_do_not_create_firm_commitments(self):
        from apps.inventory.selectors import get_stock_report_enhanced
        self.draft()
        row, = get_stock_report_enhanced(self.store.pk)
        self.assertEqual(row["draft_demand"], 2)
        self.assertEqual(row["committed"], 0)
        self.assertEqual(row["available"], 500)

    def test_historical_delivered_and_non_inventory_documents_cannot_reserve(self):
        document = issue_sales_document(self.draft().pk)
        with self.assertRaises(ValueError):
            self.reserve(document=document)
        document = self.draft()
        type(document).objects.filter(pk=document.pk).update(logistics_managed=False)
        with self.assertRaises(ValueError):
            self.reserve(document=document)
        self.product.tracks_inventory = False
        self.product.save()
        with self.assertRaises(ValueError):
            self.reserve()

    def test_unauthorized_user_and_direct_mutation_are_blocked(self):
        document = self.draft()
        user = get_user_model().objects.create_user(email="no-reservation@example.test")
        with self.assertRaises(PermissionDenied):
            allocate_document(document_id=document.pk, company_id=self.company.pk, store_id=self.store.pk,
                user=user, idempotency_key=uuid4(), reason="No autorizado")
        _, rows = self.reserve(document=document)
        with self.assertRaises(ValidationError):
            StockReservation.objects.filter(pk=rows[0].pk).update(consumed_quantity=1)
        with self.assertRaises(ValidationError):
            rows[0].delete()

    def test_audit_failure_rolls_back_reservation_and_stock(self):
        with patch("apps.inventory.reservation_services._audit", side_effect=ValueError("fallo de auditoría")):
            with self.assertRaises(ValueError):
                self.reserve()
        self.assertFalse(StockReservation.objects.exists())
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, 500)

    def test_consume_failure_rolls_back_all_changes(self):
        document, rows = self.reserve()
        movement = self.exit(30, document)
        with patch("apps.inventory.reservation_services._audit", side_effect=ValueError("fallo")):
            with self.assertRaises(ValueError):
                self.consume(document, rows[0], movement, 30)
        self.assertEqual(stock_availability(self.product.pk, self.warehouse.pk),
            {"physical": 500, "committed": 100, "available": 400})
        movement.refresh_from_db()
        self.assertEqual(movement.status, "DRAFT")

    def test_reserved_draft_cannot_be_issued_or_cancelled_implicitly(self):
        document, rows = self.reserve()
        with self.assertRaises(ValueError):
            issue_sales_document(document.pk)
        with self.assertRaises(ValueError):
            cancel_sales_document(document.pk)
        self.assertEqual(reserved_quantity(self.product.pk, self.warehouse.pk), 100)

    def test_real_purchase_cancellation_cannot_remove_committed_stock(self):
        from apps.partners.models import Supplier
        from apps.purchases.models import PurchaseDocument
        from apps.purchases.services import cancel_purchase_document
        supplier = Supplier.objects.create(company=self.company, document_number="20999999999", name="Proveedor")
        purchase = PurchaseDocument.objects.create(company=self.company, store=self.store, supplier=supplier,
            document_type=self.fac_series.document_type, issue_date=timezone.localdate(),
            warehouse=self.warehouse, document_status="REGISTERED", register_inventory_movement=True)
        original = register_entry(store_id=self.store.pk, warehouse_id=self.warehouse.pk,
            date=timezone.now(), lines=[{"product_id": self.product.pk, "quantity": 10}],
            origin="PURCHASE", purchase_document=purchase)
        confirm_movement(original)
        self.reserve("505")
        with self.assertRaises(ReservationConflict):
            cancel_purchase_document(purchase.pk, company_id=self.company.pk, cancelled_by=self.user)
        purchase.refresh_from_db()
        self.assertEqual(purchase.document_status, "REGISTERED")
        self.assertEqual(purchase.inventory_movements.count(), 1)

    def test_inventory_admin_cannot_bypass_stock_application(self):
        from django.contrib import admin
        from types import SimpleNamespace
        request = SimpleNamespace(user=self.user)
        for model in (StockByWarehouse, Movement):
            self.assertFalse(admin.site._registry[model].has_change_permission(request))
            self.assertFalse(admin.site._registry[model].has_add_permission(request))
        self.assertNotIn(StockReservation, admin.site._registry)

    def test_non_superuser_needs_both_permission_and_store_access(self):
        from apps.companies.models import UserCompanyAccess
        from apps.users.models import Role, Permission, RolePermission, UserRole, UserStore
        user = get_user_model().objects.create_user(email="sales-authorizer@example.test")
        role = Role.objects.create(name="Reserva autorizada")
        permission, _ = Permission.objects.get_or_create(code="authorize.sales.documents",
            defaults={"action_name": "authorize", "module": "sales.documents"})
        RolePermission.objects.create(role=role, permission=permission)
        UserCompanyAccess.objects.create(user=user, company=self.company)
        UserRole.objects.create(user=user, role=role, company=self.company)
        document = self.draft()
        with self.assertRaises(PermissionDenied):
            allocate_document(document_id=document.pk, company_id=self.company.pk, store_id=self.store.pk,
                user=user, idempotency_key=uuid4(), reason="Falta pertenencia a sucursal")
        UserStore.objects.create(user=user, store=self.store, role=role.name)
        rows = allocate_document(document_id=document.pk, company_id=str(self.company.pk), store_id=str(self.store.pk),
            user=user, idempotency_key=uuid4(), reason="Autorización en contexto")
        self.assertEqual(rows[0].created_by, user)

    def test_real_pos_checkout_rolls_back_on_reserved_stock(self):
        from apps.pos.models import SalesPayment
        from apps.sales.models import SalesDocument
        self.reserve("499")
        checkout = self.pos_checkout()
        before = SalesDocument.objects.count()
        with self.assertRaises(ValueError) as failure:
            checkout()
        self.assertIn("reservas", str(failure.exception))
        self.assertEqual(SalesDocument.objects.count(), before)
        self.assertFalse(SalesPayment.objects.exists())

    def test_http_confirmation_reports_reservation_incident(self):
        from django.urls import reverse
        from django.contrib.messages import get_messages
        self.reserve("100")
        movement = self.exit(450)
        self.client.force_login(self.user)
        session = self.client.session
        session["active_company_id"], session["active_store_id"] = str(self.company.pk), str(self.store.pk)
        session.save()
        response = self.client.post(reverse("inventory:movement_confirm", args=[movement.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(any("Incidencia" in str(message) for message in get_messages(response.wsgi_request)))
        movement.refresh_from_db()
        self.assertEqual(movement.status, "DRAFT")

    def test_api_additions_keep_physical_quantity_contract(self):
        from apps.api.v1.inventory.serializers import StockByWarehouseSerializer
        self.reserve()
        data = StockByWarehouseSerializer(self.stock).data
        self.assertEqual(Decimal(data["quantity"]), 500)
        self.assertEqual(Decimal(data["committed"]), 100)
        self.assertEqual(Decimal(data["available"]), 400)

    def test_direct_schema_constraints_remain_effective(self):
        from django.db import IntegrityError, transaction
        from apps.inventory.reservation_access import _writing_reservations
        _, rows = self.reserve()
        with self.assertRaises(IntegrityError), transaction.atomic(), _writing_reservations():
            StockReservation.objects.filter(pk=rows[0].pk).update(consumed_quantity=101)

    def test_release_remains_possible_after_original_creator_is_deleted(self):
        document, rows = self.reserve()
        original_actor = str(self.user.pk)
        self.user.delete()
        self.user = get_user_model().objects.create_superuser(email="replacement@example.test", password="test")
        self.release(document, rows, 100)
        rows[0].refresh_from_db()
        self.assertIsNone(rows[0].created_by_id)
        self.assertEqual(rows[0].active_quantity, 0)
        self.assertEqual(AuditLog.objects.get(entity="StockReservationOperation", action="ALLOCATE").meta_data["actor_id"], original_actor)

    def test_consumed_internal_draft_cannot_be_cancelled_as_an_empty_draft(self):
        document, rows = self.reserve()
        self.consume(document, rows[0], self.exit(100, document), 100)
        with self.assertRaises(ValueError):
            cancel_sales_document(document.pk)
        document.refresh_from_db()
        self.assertEqual(document.status, "DRAFT")


from apps.inventory.tests.test_group_catalog import CatalogOperations, catalog_fixture


class GroupReservationTests(CatalogOperations, TestCase):
    def setUp(self):
        catalog_fixture(self)
        self.allocator = get_user_model().objects.create_superuser(email="group-reserve@example.test", password="test")

    def allocation(self, product, physical, allocated):
        from apps.companies.models import Store
        from apps.partners.models import Customer, DocumentType, StoreDocumentType
        from apps.sales.models import DocumentSeries
        from apps.sales.services import create_sales_document_draft
        store = Store.objects.create(company=product.company, name="Sucursal de reserva")
        warehouse = Warehouse.objects.create(store=store, name="Almacén de reserva")
        StockByWarehouse.objects.create(product=product, warehouse=warehouse, quantity=physical)
        customer = Customer.objects.create(company=product.company, document_type="1", document_number="12345678", legal_name="Cliente")
        doc_type, _ = DocumentType.objects.get_or_create(code="NV", defaults={"name": "Nota", "category": "INTERNAL"})
        StoreDocumentType.objects.get_or_create(store=store, document_type=doc_type, operation="SALES")
        series = DocumentSeries.objects.create(company=product.company, store=store, document_type=doc_type, series="RS01")
        document = create_sales_document_draft(store_id=store.pk, customer=customer, document_type=doc_type,
            series=series, lines=[_make_line(product, qty=str(allocated))], issue_date=timezone.now(),
            register_inventory_movement=True, warehouse=warehouse)
        allocate_document(document_id=document.pk, company_id=product.company_id, store_id=store.pk,
            user=self.allocator, idempotency_key=uuid4(), reason="Reserva grupal local explícita")
        return warehouse

    def test_verified_group_has_400_physical_80_committed_320_available(self):
        from apps.inventory.group_stock_selectors import stock_rows, summarize_group_stock
        from apps.inventory.models import Product
        master = self.master(sku="RESERVA-GRUPO")
        a = self.link(self.product(self.mega, sku="MISMO-SKU"), master, factor=1, justification="Equivalencia verificada")
        b = self.link(self.product(self.ferretol, sku="MISMO-SKU"), master, factor=1, justification="Equivalencia verificada")
        wa = self.allocation(a, 300, 50)
        wb = self.allocation(b, 100, 30)
        external = self.product(self.kumo, sku="MISMO-SKU")
        wc = self.allocation(external, 200, 60)
        for product, warehouse, physical, committed in ((a, wa, 300, 50), (b, wb, 100, 30), (external, wc, 200, 60)):
            self.assertEqual(stock_availability(product.pk, warehouse.pk), {
                "physical": physical, "committed": committed, "available": physical - committed,
            })
        rows = stock_rows(Product.objects.filter(pk__in=[a.pk, b.pk]), Warehouse.objects.filter(pk__in=[wa.pk, wb.pk]))
        self.assertEqual(summarize_group_stock(rows)["totals"], {"physical": 400, "committed": 80, "available": 320})

    def test_pending_equivalence_keeps_local_reservation_out_of_canonical_sum(self):
        from apps.inventory.group_stock_selectors import stock_rows, summarize_group_stock
        from apps.inventory.models import Product
        product = self.link(self.product(self.mega), self.master())
        warehouse = self.allocation(product, 100, 30)
        rows = stock_rows(Product.objects.filter(pk=product.pk), Warehouse.objects.filter(pk=warehouse.pk))
        report = summarize_group_stock(rows)
        self.assertEqual(report["pending"], 1)
        self.assertIsNone(report["totals"])
        self.assertEqual(rows[0]["committed"], 30)


@skipUnless(connection.vendor == "postgresql", "Requiere PostgreSQL")
class ReservationConcurrencyTests(ReservationFixtures, TransactionTestCase):
    def race(self, left, right):
        barrier = Barrier(2)
        def run(operation):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                try:
                    operation()
                    return True
                except ValueError:
                    return False
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(run, operation) for operation in (left, right)]
            return [task.result(timeout=30) for task in tasks]

    def test_two_allocations_compete_for_same_stock(self):
        documents = [self.draft(lines=[_make_line(self.product, qty="400")]) for _ in range(2)]
        self.assertEqual(sorted(self.race(lambda: self.reserve(document=documents[0]), lambda: self.reserve(document=documents[1]))), [False, True])
        self.assertEqual(reserved_quantity(self.product.pk, self.warehouse.pk), 400)

    def test_allocation_competes_with_immediate_sale(self):
        reserved = self.draft(lines=[_make_line(self.product, qty="400")])
        immediate = self.draft(lines=[_make_line(self.product, qty="400")])
        self.assertEqual(sorted(self.race(lambda: self.reserve(document=reserved), lambda: issue_sales_document(immediate.pk))), [False, True])
        balance = stock_availability(self.product.pk, self.warehouse.pk)
        self.assertGreaterEqual(balance["available"], 0)

    def test_allocation_competes_with_pos_checkout(self):
        from apps.pos.models import SalesPayment
        document = self.draft(lines=[_make_line(self.product, qty="499")])
        reserved, sold = self.race(lambda: self.reserve(document=document), self.pos_checkout())
        self.assertNotEqual(reserved, sold)
        self.assertEqual(SalesPayment.objects.count(), int(sold))
        self.assertEqual(stock_availability(self.product.pk, self.warehouse.pk), {
            "physical": 498 if sold else 500,
            "committed": 499 if reserved else 0,
            "available": 1 if reserved else 498,
        })

    def test_allocation_competes_with_transfer(self):
        document = self.draft(lines=[_make_line(self.product, qty="400")])
        warehouse = Warehouse.objects.create(store=self.store, name="Destino concurrente")
        movement = register_transfer(store_id=self.store.pk, warehouse_origin_id=self.warehouse.pk,
            warehouse_dest_id=warehouse.pk, date=timezone.now(), lines=[{"product_id": self.product.pk, "quantity": 400}])
        self.assertEqual(sorted(self.race(lambda: self.reserve(document=document), lambda: confirm_movement(movement))), [False, True])

    def test_first_balance_creation_is_serialized(self):
        # This test isolates missing-row locking from the separate chronological
        # rule that legitimately rejects confirmation of an older draft.
        self.store.lock_movement_edits = False
        self.store.save(update_fields=["lock_movement_edits"])
        self.stock.delete()
        self.warehouse.allow_negative_stock = True
        self.warehouse.save()
        movements = [self.exit(1), self.exit(1)]
        self.assertEqual(self.race(lambda: confirm_movement(movements[0]), lambda: confirm_movement(movements[1])), [True, True])
        self.assertEqual(StockByWarehouse.objects.get(product=self.product, warehouse=self.warehouse).quantity, -2)


class ReservationMigrationTests(ReservationFixtures, TransactionTestCase):
    def test_existing_draft_is_not_backfilled_into_a_reservation(self):
        from django.db.migrations.executor import MigrationExecutor
        executor = MigrationExecutor(connection)
        leaves = executor.loader.graph.leaf_nodes()
        before = [node for node in leaves if node[0] not in ("inventory", "sales")] + [
            ("inventory", "0033_group_movement_permission"),
            ("sales", "0021_salesdelivery_salesdeliveryline_and_more")]
        executor.migrate(before)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(leaves))
        apps = executor.loader.project_state(before).apps
        document = apps.get_model("sales", "SalesDocument").objects.create(
            store_id=self.store.pk, document_type_id=self.fac_series.document_type_id,
            issue_date=timezone.now(), status="DRAFT", warehouse_id=self.warehouse.pk,
            register_inventory_movement=True, logistics_managed=False)
        apps.get_model("sales", "SalesDocumentLine").objects.create(sales_document_id=document.pk,
            product_id=self.product.pk, unit_id=self.product.unit_id, quantity=100, stock_quantity=100, unit_price=1)
        MigrationExecutor(connection).migrate(leaves)
        self.assertFalse(StockReservation.objects.exists())
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.quantity, 500)
        from apps.sales.models import SalesDocument
        restored = SalesDocument.objects.get(pk=document.pk)
        self.assertFalse(restored.logistics_managed)
        self.assertEqual(restored.status, "DRAFT")
