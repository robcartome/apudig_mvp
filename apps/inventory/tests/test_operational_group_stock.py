from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.core import signing
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.companies.models import Store, UserCompanyAccess, UserCompanyGroupAccess
from apps.inventory.group_stock_selectors import READ_GROUP_STOCK
from apps.inventory.models import ProductUnit, StockByWarehouse, Warehouse
from apps.inventory.views.operational_group_stock import DRAFT_SALT
from apps.partners.models import DocumentType
from apps.pos.models import CashSession, PosRegister, PosTransaction
from apps.sales.models import DocumentSeries, SalesDocument, SalesDocumentLine
from apps.sales.services import issue_sales_document
from apps.users.models import Permission, Role, RolePermission, User, UserRole, UserStore

from .test_group_catalog import CatalogOperations, catalog_fixture


class OperationalGroupStockTests(CatalogOperations, TestCase):
    @classmethod
    def setUpTestData(cls):
        catalog_fixture(cls)
        for code in (READ_GROUP_STOCK, "read.inventory.products", "manage.sales.documents", "read.pos"):
            permission, _ = Permission.objects.get_or_create(code=code, defaults={"module": code.split(".", 1)[1]})
            RolePermission.objects.create(role=cls.role, permission=permission)
        UserCompanyAccess.objects.create(user=cls.user, company=cls.ft)
        UserRole.objects.create(user=cls.user, company=cls.ft, role=cls.role)
        cls.store = Store.objects.create(company=cls.ferretol, name="La Soledad")
        branch_role, _ = Role.objects.get_or_create(name="WAREHOUSE")
        RolePermission.objects.get_or_create(role=branch_role, permission=Permission.objects.get(code="read.pos"))
        UserStore.objects.create(user=cls.user, store=cls.store, role="WAREHOUSE")
        UserCompanyAccess.objects.create(user=cls.user, company=cls.ferretol, store=cls.store)
        cls.warehouse = Warehouse.objects.create(store=cls.store, name="Tienda", is_default=True)
        cls.mega_store = Store.objects.create(company=cls.mega, name="Sucursal Mega")
        cls.mega_warehouse = Warehouse.objects.create(store=cls.mega_store, name="Depósito Mega")
        cls.ft_store = Store.objects.create(company=cls.ft, name="Sucursal FT")
        cls.ft_warehouse = Warehouse.objects.create(store=cls.ft_store, name="Depósito FT")
        cls.doc_type = DocumentType.objects.create(code="M7-01", name="Factura de pruebas")

    def setUp(self):
        self.client.force_login(self.user)
        self.set_context(self.store)

    def set_context(self, store):
        session = self.client.session
        session["active_company_id"], session["active_store_id"] = str(store.company_id), str(store.pk)
        session.save()

    def lookup(self, product, **extra):
        return self.client.get(reverse("inventory:operational_group_stock", args=[product.pk]), {
            "company": self.ferretol.pk, "store": self.store.pk, **extra,
        })

    def draft(self, product, quantity, *, store=None, warehouse=None):
        document = SalesDocument.objects.create(
            store=store or self.store, warehouse=warehouse or self.warehouse, issue_date=timezone.now(),
            document_type=self.doc_type, register_inventory_movement=True, created_by=self.user,
        )
        SalesDocumentLine.objects.create(
            sales_document=document, product=product, unit=product.unit, quantity=quantity,
            unit_price=1234, stock_quantity=quantity,
        )
        return document

    def test_product_screens_only_render_action_and_lookup_reads_no_financial_columns(self):
        product = self.product(self.ferretol, sku="TOL-FICHA", description="Meta confidencial")
        StockByWarehouse.objects.create(product=product, warehouse=self.warehouse, quantity=5)
        for url in [reverse("inventory:product_detail", args=[product.pk]), reverse("inventory:product_list")]:
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(url)
            self.assertContains(response, str(product.pk))
            self.assertContains(response, 'id="group-stock-dialog"')
            self.assertFalse(any("UNION ALL" in row["sql"] and "stock_by_warehouse" in row["sql"] for row in queries))
        with CaptureQueriesContext(connection) as queries:
            response = self.lookup(product)
        self.assertContains(response, "no tiene una vinculación grupal activa")
        self.assertNotContains(response, "Meta confidencial")
        self.assertEqual(response.context["active_row"]["physical"], 5)
        self.assertFalse(any(row["sql"].split()[0] in ("INSERT", "UPDATE", "DELETE") for row in queries))
        self.assertIn("no-store", response["Cache-Control"])

    def test_same_and_different_skus_are_resolved_by_the_master(self):
        master = self.master(sku="M7-CANON")
        mega = self.link(self.product(self.mega), master, factor=1, justification="Ficha")
        fer = self.link(self.product(self.ferretol, unit=self.box), master, factor=10, justification="Caja de diez")
        ft = self.link(self.product(self.ft, "UNI00015"), master, factor=1, justification="Ficha")
        conflict = self.link(self.product(self.ft, mega.sku, name="Tornillo"), self.master(name="Tornillo"), factor=1, justification="Ficha")
        for product, warehouse, quantity in ((mega, self.mega_warehouse, 100), (fer, self.warehouse, 5),
                                             (ft, self.ft_warehouse, 30), (conflict, self.ft_warehouse, 500)):
            StockByWarehouse.objects.create(product=product, warehouse=warehouse, quantity=quantity)
        self.draft(fer, 1)
        response = self.lookup(fer, warehouse=self.warehouse.pk, quantity=6, cart="true")
        self.assertContains(response, "insuficiente")
        self.assertContains(response, "compromisos guardados")
        self.assertEqual(response.context["report"]["totals"]["physical"], 180)
        self.assertEqual(response.context["local_totals"]["totals"]["available"], 50)
        self.assertEqual(response.context["other_totals"]["totals"]["physical"], 130)
        self.assertEqual(response.context["active_row"]["available"], 5)
        self.assertNotContains(response, "1234")
        self.assertEqual(self.client.session["active_store_id"], str(self.store.pk))

    def test_scope_is_revalidated_for_products_warehouses_and_revocations(self):
        product = self.product(self.ferretol)
        for company in (self.mega, self.other, self.kumo):
            self.assertEqual(self.lookup(self.product(company)).status_code, 404)
        self.assertEqual(self.lookup(product, warehouse=self.mega_warehouse.pk).status_code, 404)
        self.assertEqual(self.lookup(product, store=self.mega_store.pk).status_code, 409)
        self.grant.is_active = False
        self.grant.save(update_fields=["is_active"])
        self.assertEqual(self.lookup(product).status_code, 403)
        self.grant.is_active = True
        self.grant.save(update_fields=["is_active"])
        self.group.is_active = False
        self.group.save(update_fields=["is_active"])
        self.assertEqual(self.lookup(product).status_code, 403)
        self.group.is_active = True
        self.group.save(update_fields=["is_active"])
        RolePermission.objects.filter(role=self.role, permission__code=READ_GROUP_STOCK).delete()
        self.assertEqual(self.lookup(product).status_code, 403)

    def test_quotation_and_sales_forms_load_lookup_without_consolidation(self):
        for name in ("sales:quotation_create", "sales:document_create"):
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(reverse(name))
            self.assertContains(response, 'data-related-stock hidden')
            self.assertNotContains(response, 'id="group-stock-dialog"')
            self.assertFalse(any("UNION ALL" in row["sql"] and "stock_by_warehouse" in row["sql"] for row in queries))

    def test_sale_draft_and_its_selected_unit_are_used_for_an_estimate_only(self):
        master = self.master()
        product = self.link(self.product(self.ferretol), master, factor=1, justification="Ficha")
        remote = self.link(self.product(self.mega), master, factor=1, justification="Ficha")
        ProductUnit.objects.create(product=product, unit=self.box, conversion_factor=5)
        StockByWarehouse.objects.create(product=product, warehouse=self.warehouse, quantity=10)
        StockByWarehouse.objects.create(product=remote, warehouse=self.mega_warehouse, quantity=100)
        document = self.draft(product, 12)
        self.draft(product, 2)
        series = DocumentSeries.objects.create(company=self.ferretol, store=self.store, document_type=self.doc_type, series="F001")
        document.series = series
        document.save(update_fields=["series"])
        edit = self.client.get(reverse("sales:document_edit", args=[document.pk]))
        self.assertContains(edit, "Stock en otras empresas del grupo")
        token = signing.dumps([str(self.user.pk), str(self.store.pk), str(document.pk)], salt=DRAFT_SALT)
        report = self.lookup(product, draft=token, unit=self.box.pk, quantity=2)
        self.assertEqual(report.context["active_row"]["draft_demand"], 2)
        self.assertEqual(report.context["requested"], 10)
        self.assertEqual(report.context["equivalent"], Decimal("2"))
        self.assertEqual(self.lookup(product).context["active_row"]["draft_demand"], 14)
        self.assertEqual(self.lookup(product, draft=token + "invalid").status_code, 403)
        foreign = self.draft(remote, 1, store=self.mega_store, warehouse=self.mega_warehouse)
        other_token = signing.dumps([str(self.user.pk), str(self.store.pk), str(foreign.pk)], salt=DRAFT_SALT)
        self.assertEqual(self.lookup(product, draft=other_token).status_code, 403)
        from apps.partners.models import StoreDocumentType
        self.doc_type.category = "INTERNAL"
        self.doc_type.save(update_fields=["category"])
        StoreDocumentType.objects.get_or_create(store=self.store, document_type=self.doc_type, operation="SALES")
        with self.assertRaisesMessage(ValueError, "Stock insuficiente"):
            issue_sales_document(document.pk, issued_by=self.user)
        document.refresh_from_db()
        self.assertEqual(document.status, "DRAFT")
        self.assertEqual(StockByWarehouse.objects.get(product=product).quantity, 10)
        self.assertFalse(document.inventory_movements.exists())

    def test_pos_shell_queries_only_capability_and_pos_draft_stays_in_its_open_session(self):
        product = self.link(self.product(self.ferretol), self.master(), factor=1, justification="Ficha")
        StockByWarehouse.objects.create(product=product, warehouse=self.warehouse, quantity=10)
        document = self.draft(product, 5)
        register = PosRegister.objects.create(company=self.ferretol, store=self.store, code="M7", name="Caja",
                                              default_warehouse=self.warehouse)
        session = CashSession.objects.create(
            register=register, company=self.ferretol, store=self.store, opened_by=self.user, session_number=1,
        )
        transaction = PosTransaction.objects.create(
            company=self.ferretol, store=self.store, register=register, cash_session=session, cashier=self.user,
            sales_document=document, status="DRAFT", idempotency_key=uuid4(), ticket_number=1, ticket_code="T-0001",
        )
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("pos:sale"))
        self.assertNotContains(response, 'id="group-stock-dialog"')
        self.assertContains(response, 'data-related-stock hidden')
        self.assertFalse(any("UNION ALL" in row["sql"] and "stock_by_warehouse" in row["sql"] for row in queries))
        report = self.lookup(product, cart="true", pos_draft=transaction.pk, pos_session=session.pk, quantity="3")
        self.assertEqual(report.context["active_row"]["committed"], 0)
        self.assertEqual(report.context["requested"], 3)
        self.assertEqual(self.lookup(product, pos_draft=transaction.pk, pos_session=uuid4()).status_code, 403)
        self.assertEqual(self.lookup(product, cart="true", quantity="3").context["active_row"]["draft_demand"], 5)
        transaction.refresh_from_db()
        session.refresh_from_db()
        self.assertEqual(transaction.status, "DRAFT")
        self.assertEqual(transaction.cash_session_id, session.pk)
        self.assertEqual(session.status, "OPEN")
        self.assertEqual(document.lines.get().quantity, 5)
        self.assertEqual(document.lines.get().unit_price, 1234)
        self.assertEqual(self.client.session["active_company_id"], str(self.ferretol.pk))

    def test_branch_scope_and_pending_equivalence_are_independent(self):
        master = self.master()
        local = self.link(self.product(self.ferretol), master, factor=1, justification="Ficha")
        remote = self.link(self.product(self.mega), master)
        StockByWarehouse.objects.create(product=remote, warehouse=self.mega_warehouse, quantity=100)
        StockByWarehouse.objects.create(product=local, warehouse=self.warehouse, quantity=5)
        all_stores = self.lookup(local)
        self.assertContains(all_stores, "Pendiente")
        self.assertEqual(all_stores.context["report"]["totals"]["physical"], 5)
        self.assertIsNone(all_stores.context["other_totals"]["totals"])
        self.assertContains(all_stores, "con equivalencia pendiente, fuera del subtotal.", count=2)
        limited = User.objects.create_user(email="m7-branch@example.com")
        role, _ = Role.objects.get_or_create(name="WAREHOUSE")
        RolePermission.objects.get_or_create(role=role, permission=Permission.objects.get(code=READ_GROUP_STOCK))
        UserStore.objects.create(user=limited, store=self.store, role=role.name)
        self.client.force_login(limited)
        self.set_context(self.store)
        self.assertEqual(self.lookup(local).status_code, 403)
        UserCompanyGroupAccess.objects.create(user=limited, group=self.group)
        restricted = self.lookup(local)
        self.assertNotContains(restricted, self.mega_warehouse.name)
        self.assertEqual(restricted.context["other_rows"], [])
        self.store.active = False
        self.store.save(update_fields=["active"])
        self.assertEqual(self.lookup(local).status_code, 403)

    def test_multiple_local_warehouses_and_inactive_destinations_keep_subtotals_in_scope(self):
        master = self.master()
        local = self.link(self.product(self.ferretol), master, factor=1, justification="Ficha")
        remote = self.link(self.product(self.mega), master, factor=1, justification="Ficha")
        extra = Warehouse.objects.create(store=self.store, name="Segundo almacén local")
        for product, warehouse, quantity in (
            (local, self.warehouse, 5), (local, extra, 7), (remote, self.mega_warehouse, 100),
        ):
            StockByWarehouse.objects.create(product=product, warehouse=warehouse, quantity=quantity)
        response = self.lookup(local, warehouse=self.warehouse.pk)
        self.assertEqual(response.context["active_row"]["physical"], 5)
        self.assertEqual([row["warehouse"] for row in response.context["local_rows"]], [extra])
        self.assertEqual(response.context["local_totals"]["totals"]["physical"], 12)
        self.assertEqual(response.context["other_totals"]["totals"]["physical"], 100)
        self.assertEqual(response.context["report"]["totals"]["physical"], 112)
        self.mega.is_active = False
        self.mega.save(update_fields=["is_active"])
        response = self.lookup(local, warehouse="")
        self.assertIsNone(response.context["active_row"])
        self.assertEqual(len(response.context["local_rows"]), 2)
        self.assertEqual(response.context["other_rows"], [])
        self.assertEqual(response.context["report"]["totals"]["physical"], 12)
        self.ferretol.is_active = False
        self.ferretol.save(update_fields=["is_active"])
        self.assertEqual(self.lookup(local).status_code, 403)

    def test_independent_product_and_pos_keep_their_ordinary_shells(self):
        store = Store.objects.create(company=self.kumo, name="Local Kumo")
        UserStore.objects.create(user=self.user, store=store, role="WAREHOUSE")
        self.set_context(store)
        self.product(self.kumo)
        for name in ("inventory:product_list", "pos:sale"):
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(reverse(name))
            self.assertNotContains(response, 'id="group-stock-dialog"')
            self.assertFalse(any(READ_GROUP_STOCK in row["sql"] for row in queries))

    def test_query_budget_is_fixed_and_shells_do_not_load_group_stock(self):
        master = self.master()
        product = self.link(self.product(self.ferretol), master, factor=1, justification="Ficha")
        StockByWarehouse.objects.create(product=product, warehouse=self.warehouse, quantity=5)
        for name in ("inventory:product_list",):
            url = reverse(name)
            self.client.get(url)  # Warm quotation setup before comparing the same shell.
            with patch("apps.inventory.templatetags.group_stock_ui.group_stock_stores", return_value=Store.objects.none()):
                with CaptureQueriesContext(connection) as baseline:
                    self.client.get(url)
            with CaptureQueriesContext(connection) as enabled:
                self.assertContains(self.client.get(url), 'id="group-stock-dialog"')
            with self.subTest(view=name):
                self.assertEqual(len(enabled) - len(baseline), 3)
                self.assertFalse(any("UNION ALL" in row["sql"] and "stock_by_warehouse" in row["sql"] for row in enabled))
        with CaptureQueriesContext(connection) as small:
            self.assertEqual(self.lookup(product).status_code, 200)
        for i in range(7):
            warehouse = Warehouse.objects.create(store=self.store, name=f"Anexo {i}")
            StockByWarehouse.objects.create(product=product, warehouse=warehouse, quantity=i)
        with CaptureQueriesContext(connection) as large:
            self.assertEqual(self.lookup(product).status_code, 200)
        self.assertEqual(len(small), len(large))
        self.assertEqual(sum("UNION ALL" in row["sql"] and "stock_by_warehouse" in row["sql"] for row in large), 1)

    def test_related_stock_is_informational_and_uses_active_company_group(self):
        master = self.master()
        product = self.link(self.product(self.ferretol), master, factor=1, justification="Ficha")
        remote = self.link(self.product(self.mega), master, factor=2, justification="Ficha")
        StockByWarehouse.objects.create(product=product, warehouse=self.warehouse, quantity=11)
        StockByWarehouse.objects.create(product=remote, warehouse=self.mega_warehouse, quantity=20)
        StockByWarehouse.objects.create(
            product=remote, warehouse=Warehouse.objects.create(store=self.mega_store, name="Archivado", active=False),
            quantity=90,
        )
        self.grant.delete()
        RolePermission.objects.filter(role=self.role, permission__code=READ_GROUP_STOCK).delete()
        UserStore.objects.filter(user=self.user, store=self.store).update(role="CASHIER")
        url = reverse("inventory:api_related_company_stock", args=[product.pk])
        response = self.client.get(url, {"company": self.ferretol.pk})
        self.assertContains(response, self.mega_warehouse.name)
        self.assertContains(response, "40 NIU")
        self.assertNotContains(response, self.warehouse.name)
        self.assertNotContains(response, "Archivado")
        self.assertEqual(self.client.get(url, {"company": self.mega.pk}).status_code, 409)
        remote_url = reverse("inventory:api_related_company_stock", args=[remote.pk])
        self.assertEqual(self.client.get(remote_url, {"company": self.ferretol.pk}).status_code, 404)

        self.set_context(self.store)
        UserStore.objects.filter(user=self.user, store=self.store).update(is_active=False)
        self.assertEqual(self.client.get(url, {"company": self.ferretol.pk}).status_code, 403)
