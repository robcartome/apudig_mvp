from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from unittest import skipUnless

from django.core.exceptions import PermissionDenied
from django.db import close_old_connections, connection, connections
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from apps.companies.models import CompanyGroup, Store, UserCompanyGroupAccess
from apps.core.models import AuditLog
from apps.inventory.group_catalog_services import change_link, product_version
from apps.inventory.models import GroupProduct, Movement, MovementDetail, Product, ProductReferencePrice, Unit
from apps.inventory.tests.test_group_catalog import catalog_fixture
from apps.partners.models import DocumentType, Supplier
from apps.purchases.group_price_selectors import PUBLISH_REFERENCE, READ_PRICE_HISTORY
from apps.purchases.group_price_services import publish_reference
from apps.purchases.group_purchase_selectors import READ_AMOUNTS, READ_GROUP_PURCHASES, READ_LOCAL_PURCHASES
from apps.purchases.models import PurchaseDocument, PurchaseDocumentLine, PurchaseMode
from apps.sales.models import SalesDocument, SalesDocumentLine
from apps.users.models import Permission, Role, RolePermission, User, UserRole, UserStore


def seed_prices(target):
    catalog_fixture(target)
    for code in (READ_PRICE_HISTORY, PUBLISH_REFERENCE, READ_AMOUNTS, READ_LOCAL_PURCHASES, READ_GROUP_PURCHASES):
        permission, _ = Permission.objects.get_or_create(code=code, defaults={"module": code.split(".", 1)[1]})
        RolePermission.objects.get_or_create(role=target.role, permission=permission)
    admin_role, _ = Role.objects.get_or_create(name="ADMIN")
    UserRole.objects.get_or_create(user=target.user, company=target.mega, role=admin_role)
    target.store = Store.objects.create(company=target.mega, name="Principal")
    target.other_store = Store.objects.create(company=target.mega, name="Alterna")
    target.destination_store = Store.objects.create(company=target.ferretol, name="Ferretol principal")
    target.master = GroupProduct.objects.create(group=target.group, name="Bisagra M6", sku="MAESTRO-M6", unit=target.unit)
    target.origin = Product.objects.create(company=target.mega, sku="CAJA-M6", name="Bisagra M6", unit=target.box)
    target.destination = Product.objects.create(company=target.ferretol, sku="UNIT-M6", name="Bisagra M6", unit=target.unit)
    for product, factor in ((target.origin, 5), (target.destination, 1)):
        change_link(target.user, target.group.pk, product.pk, product_version(product), master_id=target.master.pk,
                    factor=factor, justification="Ficha técnica verificada")
    now = timezone.now()
    AuditLog.objects.filter(entity="GroupProductLink", entity_id__in=(str(target.origin.pk), str(target.destination.pk))).update(
        created_at=now - timedelta(days=20),
    )
    target.origin.refresh_from_db()
    target.destination.refresh_from_db()
    target.pack = Unit.objects.create(code="M6PK", name="Paquete de dos cajas")
    target.supplier = Supplier.objects.create(company=target.mega, name="Proveedor histórico", document_number="20610500001")
    target.bill = DocumentType.objects.create(code="M6-FA", name="Factura M6", category="BILLING", sunat_code="01")
    target.today = timezone.localdate()


class PriceData:
    def line(self, number, *, price="100", day=None, store=None, mode=PurchaseMode.DOCUMENTARY, **fields):
        issue_date = day or self.today
        doc = PurchaseDocument.objects.create(
            company=self.mega, store=store or self.store, supplier=self.supplier, supplier_name=self.supplier.name,
            supplier_document_number=self.supplier.document_number, number=str(number), series="F001",
            document_type=self.bill, issue_date=issue_date, mode=mode, document_status="REGISTERED",
            currency="USD", exchange_rate=Decimal("3.8"),
        )
        return PurchaseDocumentLine.objects.create(
            purchase_document=doc, product=self.origin, position=1, product_code=self.origin.sku,
            description=self.origin.name, quantity=1, unit=self.pack, unit_code=self.pack.code,
            unit_price=Decimal(price), **{"conversion_factor": 2, "tax_type": "10", "igv_rate": 18, **fields},
        )


class GroupPriceTests(PriceData, TestCase):
    @classmethod
    def setUpTestData(cls):
        seed_prices(cls)

    def group_login(self, user):
        self.client.force_login(user)
        session = self.client.session
        session["work_context"] = "group"
        session["active_group_id"] = str(self.group.pk)
        session.save()

    def setUp(self):
        self.group_login(self.user)
        self.history = reverse("purchases:group_price_history")

    def report(self):
        response = self.client.get(self.history, {"master": self.master.pk})
        self.assertEqual(response.status_code, 200)
        return response

    def test_latest_company_purchase_and_traceability_use_document_scopes(self):
        self.line("older", day=self.today - timedelta(days=2))
        latest = self.line("recent")
        self.assertEqual([row["line"].pk for row in self.report().context["latest_prices"]], [latest.pk])

        sale = SalesDocument.objects.create(store=self.destination_store, document_type=self.bill,
                                            issue_date=timezone.now(), number="VENTA123")
        SalesDocumentLine.objects.create(sales_document=sale, product=self.destination, quantity=1,
                                         unit=self.unit, unit_price=42)
        movement = Movement.objects.create(store=self.destination_store, date=timezone.now(), type="EXIT")
        MovementDetail.objects.create(movement=movement, product=self.destination, quantity=1, unit=self.unit)
        for code in ("read.sales.documents", "read.company_groups.sales", "read.company_groups.movements"):
            permission, _ = Permission.objects.get_or_create(code=code)
            RolePermission.objects.get_or_create(role=self.role, permission=permission)

        url = reverse("inventory:group_traceability")
        response = self.client.get(url, {"master": self.master.pk})
        self.assertContains(response, "VENTA123")
        self.assertContains(response, movement.operation_code)
        self.assertContains(response, "F001-recent")
        self.assertContains(self.client.get(url, {"q": self.destination.sku}), "VENTA123")
        UserRole.objects.filter(user=self.user, role__name="ADMIN").delete()
        self.assertEqual(self.client.get(self.history).status_code, 404)
        self.assertEqual(self.client.get(reverse("purchases:group_purchase_list")).status_code, 404)
        self.assertNotContains(self.client.get(url, {"master": self.master.pk}), "F001-recent")

    def test_product_detail_prices_respect_sale_and_purchase_permissions(self):
        self.line("MODAL-PRECIO")
        permission, _ = Permission.objects.get_or_create(code="read.inventory.products")
        RolePermission.objects.get_or_create(role=self.role, permission=permission)
        session = self.client.session
        session["work_context"] = "company"
        session.pop("active_group_id", None)
        session["active_company_id"] = str(self.mega.pk)
        session["active_store_id"] = str(self.store.pk)
        session.save()
        url = reverse("inventory:product_detail", args=[self.origin.pk])
        response = self.client.get(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertContains(response, self.destination.sku)
        self.assertContains(response, "MODAL-PRECIO")
        RolePermission.objects.filter(role=self.role, permission__code=READ_AMOUNTS).delete()
        self.assertNotContains(self.client.get(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest"), "MODAL-PRECIO")

    def test_purchase_traceability_defaults_to_current_month_and_paginates_in_scope(self):
        previous_month = self.today.replace(day=1) - timedelta(days=1)
        old = self.line("MES-ANT", day=previous_month)
        for number in range(26):
            self.line(f"current{number:02d}")
        url = reverse("inventory:group_traceability")
        response = self.client.get(url, {"kind": "purchases", "master": self.master.pk})
        self.assertNotContains(response, "MES-ANT")
        section, = response.context["sections"]
        self.assertEqual(section["page"].paginator.count, 26)
        self.assertEqual(len(section["rows"]), 25)
        self.assertIn(f"date_from={self.today.replace(day=1).isoformat()}", section["next"])
        self.assertEqual(len(self.client.get(url + section["next"]).context["sections"][0]["rows"]), 1)

        response = self.client.get(url, {
            "kind": "purchases", "q": "F001-MES-ANT",
            "date_from": previous_month.isoformat(), "date_to": previous_month.isoformat(),
        })
        self.assertContains(response, reverse("purchases:group_purchase_detail", args=[old.purchase_document_id]))
        self.assertContains(response, self.mega.name)
        self.assertContains(response, self.supplier.name)
        self.assertNotContains(response, "current00")

    def test_compares_historical_tax_currency_and_pack_without_using_later_equivalence(self):
        historic = self.line("1", day=self.today - timedelta(days=10), discount_amount=6)
        old = self.line("2", day=self.today - timedelta(days=30))
        line = self.line("3", day=self.today - timedelta(days=4), tax_type="40")
        change_link(self.user, self.group.pk, self.origin.pk, product_version(self.origin), master_id=self.master.pk,
                    factor=6, justification="Nueva equivalencia", reason="Revisión")
        result = {item["line"].pk: item for item in self.report().context["comparisons"]}
        self.assertEqual(result[historic.pk]["amount"], Decimal("44.84000000"))
        self.assertEqual(result[historic.pk]["snapshot"]["group_factor"], "5")
        self.assertIsNone(result[old.pk]["amount"])
        self.assertIsNone(result[line.pk]["amount"])

    def test_returns_five_changes_by_branch_and_preserves_documentary_history(self):
        for i, price in enumerate((10, 20, 20, 30, 40, 50, 60)):
            self.line(i, price=str(price), day=self.today - timedelta(days=7-i))
        extra = self.line("another", store=self.other_store)
        response = self.report()
        changes = response.context["changes"]
        self.assertCountEqual([len(series) for series in changes], [5, 1])
        self.assertContains(response, "Documentaria")
        user = User.objects.create_user(email="m6-branch@example.com")
        UserCompanyGroupAccess.objects.create(user=user, group=self.group)
        role, _ = Role.objects.get_or_create(name="ADMIN")
        for code in (READ_PRICE_HISTORY, READ_AMOUNTS, READ_LOCAL_PURCHASES, READ_GROUP_PURCHASES, PUBLISH_REFERENCE):
            RolePermission.objects.get_or_create(role=role, permission=Permission.objects.get(code=code))
        UserStore.objects.create(user=user, store=self.store, role=role.name)
        self.group_login(user)
        restricted = self.report()
        self.assertNotContains(restricted, extra.purchase_document.number)
        self.assertEqual(len(restricted.context["changes"]), 1)
        self.assertFalse(restricted.context["comparisons"][0]["can_publish"])

    def test_publish_replay_replace_and_revoke_preserve_local_prices(self):
        source = self.line("1")
        url = reverse("purchases:group_price_publish", args=[source.pk])
        self.assertContains(self.client.get(url), self.destination.sku)
        for _ in range(2):
            self.assertEqual(self.client.post(url, {"destination": self.destination.pk}).status_code, 302)
        first = ProductReferencePrice.objects.get()
        self.assertEqual(first.amount, Decimal("44.84"))
        other = self.line("2", price="80")
        second = publish_reference(self.user, self.group.pk, other.pk, self.destination.pk)
        first.refresh_from_db()
        self.assertIsNotNone(first.closed_at)
        report = self.report()
        self.assertTrue(report.context["references"][0]["effective"])
        revoke_url = reverse("purchases:group_price_revoke", args=[second.pk])
        self.assertEqual(self.client.get(revoke_url).status_code, 405)
        for _ in range(2):
            self.assertEqual(self.client.post(revoke_url).status_code, 302)
        self.assertEqual(set(AuditLog.objects.filter(entity="ProductReferencePrice").values_list("action", flat=True)),
                         {"PUBLISH", "SUPERSEDE", "REVOKE"})
        destination = Product.objects.get(pk=self.destination.pk)
        for field in ("price_purchase", "last_purchase_unit_value", "inventory_unit_cost", "price_sale"):
            self.assertEqual(getattr(destination, field), getattr(self.destination, field))

    def test_reference_becomes_unavailable_after_source_cancellation_or_revocation(self):
        line = self.line("1")
        reference = publish_reference(self.user, self.group.pk, line.pk, self.destination.pk)
        PurchaseDocument.objects.filter(pk=line.purchase_document_id).update(document_status="CANCELLED")
        row = self.report().context["references"][0]
        self.assertIsNone(row["source"])
        self.assertFalse(row["effective"])
        self.assertTrue(row["can_revoke"])
        self.assertEqual(ProductReferencePrice.objects.get(pk=reference.pk).amount, Decimal("44.84"))
        PurchaseDocument.objects.filter(pk=line.purchase_document_id).update(document_status="REGISTERED")
        RolePermission.objects.filter(role=self.role, permission__code=READ_AMOUNTS).delete()
        self.assertIsNone(self.report().context["references"][0]["source"])
        self.assertEqual(self.client.get(reverse("purchases:group_price_publish", args=[line.pk])).status_code, 404)

    def test_outside_group_and_revoked_publication_permissions_fail_closed(self):
        line = self.line("1")
        self.destination = change_link(
            self.user, self.group.pk, self.destination.pk, product_version(self.destination),
            master_id=None, reason="Retiro de empresa",
        )
        self.ferretol.group = CompanyGroup.objects.create(name="Otro grupo M6")
        self.ferretol.save(update_fields=["group"])
        with self.assertRaises(PermissionDenied):
            publish_reference(self.user, self.group.pk, line.pk, self.destination.pk)
        self.ferretol.group = self.group
        self.ferretol.save(update_fields=["group"])
        self.destination = change_link(
            self.user, self.group.pk, self.destination.pk, product_version(self.destination),
            master_id=self.master.pk, factor=1, justification="Ficha local",
        )
        RolePermission.objects.filter(role=self.role, permission__code=PUBLISH_REFERENCE).delete()
        with self.assertRaises(PermissionDenied):
            publish_reference(self.user, self.group.pk, line.pk, self.destination.pk)
        self.assertFalse(ProductReferencePrice.objects.exists())


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL company row locks")
class ConcurrentPriceTests(PriceData, TransactionTestCase):
    def test_two_publishers_leave_one_current_reference(self):
        seed_prices(self)
        sources = [self.line("1").pk, self.line("2", price="90").pk]
        barrier = Barrier(2, timeout=10)

        def publish(line_id):
            close_old_connections()
            try:
                barrier.wait()
                return publish_reference(self.user, self.group.pk, line_id, self.destination.pk).pk
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            pending = [executor.submit(publish, line_id) for line_id in sources]
            self.assertEqual(len({operation.result(timeout=20) for operation in pending}), 2)
        self.assertEqual(ProductReferencePrice.objects.filter(closed_at__isnull=True).count(), 1)
