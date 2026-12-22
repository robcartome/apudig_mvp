from decimal import Decimal
from io import BytesIO

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from apps.companies.models import Store, UserCompanyGroupAccess
from apps.inventory.group_stock_selectors import READ_GROUP_STOCK
from apps.inventory.models import GroupProduct, ProductSupplier, ProductUnit, StockByWarehouse, Unit, Warehouse
from apps.partners.models import DocumentType, Supplier
from apps.sales.models import SalesDocument, SalesDocumentLine
from apps.users.models import Permission, Role, RolePermission, User, UserStore

from .test_group_catalog import CatalogOperations, catalog_fixture


class GroupStockTests(CatalogOperations, TestCase):
    @classmethod
    def setUpTestData(cls):
        catalog_fixture(cls)
        cls.permission, _ = Permission.objects.get_or_create(code=READ_GROUP_STOCK)
        RolePermission.objects.create(role=cls.role, permission=cls.permission)
        cls.main_store = Store.objects.create(company=cls.mega, name="Central")
        cls.branch = Store.objects.create(company=cls.mega, name="Sucursal reservada")
        cls.ferretol_store = Store.objects.create(company=cls.ferretol, name="Mostrador")
        cls.main = Warehouse.objects.create(store=cls.main_store, name="Principal")
        cls.secondary = Warehouse.objects.create(store=cls.main_store, name="Anexo")
        cls.hidden = Warehouse.objects.create(store=cls.branch, name="Depósito reservado")
        cls.boxes = Warehouse.objects.create(store=cls.ferretol_store, name="Cajas")
        cls.document_type = DocumentType.objects.create(code="M4-TEST", name="Venta de prueba")

    def setUp(self):
        self.url = reverse("inventory:group_stock")
        self.group_session(self.user)

    def group_session(self, user):
        self.client.force_login(user)
        session = self.client.session
        session["work_context"] = "group"
        session["active_group_id"] = str(self.group.pk)
        session.save()

    def stock(self, product, warehouse, quantity):
        return StockByWarehouse.objects.create(product=product, warehouse=warehouse, quantity=quantity)

    def sale(self, product, warehouse, quantity, **fields):
        document = SalesDocument.objects.create(
            document_type=self.document_type, warehouse=warehouse, issue_date=timezone.now(),
            **{"store": warehouse.store, **fields},
        )
        SalesDocumentLine.objects.create(
            sales_document=document, product=product, unit=product.unit,
            description=product.name, quantity=1, unit_price=1, stock_quantity=quantity,
        )

    def test_consolidates_verified_units_and_reuses_draft_commitments(self):
        master = self.master(sku="AGRUPADO")
        units = self.link(self.product(self.mega), master, factor=1, justification="Ficha NIU")
        boxes = self.link(self.product(self.ferretol, "LOCAL-BX", unit=self.box), master,
                          factor=10, justification="Caja de diez unidades")
        for unit, factor in ((self.unit, 1), (self.box, 10)):
            ProductUnit.objects.create(product=units, unit=unit, conversion_factor=factor)
        for index in (1, 2):
            supplier = Supplier.objects.create(
                company=self.mega, document_number=f"2066666666{index}", name=f"Proveedor {index}",
            )
            ProductSupplier.objects.create(product=units, supplier=supplier, supplier_code=f"FAB-M4-{index}")
        for product, warehouse, quantity in (
            (units, self.main, 300), (units, self.secondary, 100), (boxes, self.boxes, 10), (units, self.hidden, 15),
        ):
            self.stock(product, warehouse, quantity)
        self.sale(units, self.main, Decimal("1.234567"))
        self.sale(boxes, self.boxes, Decimal("2"))
        self.sale(units, self.main, 2, status="ISSUED")
        self.sale(units, self.main, 2, register_inventory_movement=False)
        self.sale(units, self.main, 100, store=self.branch)
        self.stock(boxes, self.main, 99)
        response = self.client.get(self.url, {"q": "LOCAL-BX"})
        self.assertEqual(response.status_code, 200)
        report, = response.context["groups"]
        self.assertEqual(report["master"], master)
        self.assertEqual(len(report["rows"]), 4)
        self.assertEqual(report["totals"], {
            "physical": Decimal("515"), "committed": Decimal("21.234567"), "available": Decimal("493.765433"),
        })
        self.assertEqual(self.client.get(self.url, {"q": "FAB-M4"}).context["groups"][0]["totals"]["physical"], Decimal("515"))
        filtered = self.client.get(self.url, {"company": self.ferretol.pk, "master": master.pk})
        self.assertEqual(filtered.context["groups"][0]["totals"]["available"], Decimal("80"))
        type(self.ferretol).objects.filter(pk=self.ferretol.pk).update(is_active=False)
        self.assertEqual(self.client.get(self.url).context["groups"][0]["totals"]["physical"], Decimal("415"))

    def test_branch_permissions_apply_to_filters_search_and_excel(self):
        master = self.master(name="=1+1", sku="MASTER")
        units = self.link(self.product(self.mega), master, factor=1, justification="Ficha")
        boxes = self.link(self.product(self.ferretol, "SKU-NO-VISIBLE", unit=self.box), master)
        self.stock(units, self.main, 11)
        self.stock(units, self.hidden, 100)
        self.stock(boxes, self.boxes, 500)
        self.stock(units, Warehouse.objects.create(store=self.main_store, name="Cerrado", active=False), 1000)
        user = User.objects.create_user(email="stock-sucursal@example.com")
        UserCompanyGroupAccess.objects.create(user=user, group=self.group)
        branch_role, _ = Role.objects.get_or_create(name="WAREHOUSE")
        RolePermission.objects.get_or_create(role=branch_role, permission=self.permission)
        UserStore.objects.create(user=user, store=self.main_store, role="WAREHOUSE")
        self.group_session(user)
        response = self.client.get(self.url)
        self.assertContains(response, "Exportar Excel")
        self.assertNotContains(response, self.hidden.name)
        self.assertNotContains(response, self.ferretol.name)
        self.assertEqual(response.context["groups"][0]["totals"]["physical"], Decimal("11"))
        self.assertContains(self.client.get(self.url, {"q": boxes.sku}), "No hay productos maestros")
        self.assertEqual(self.client.get(self.url, {"warehouse": self.hidden.pk}).status_code, 400)
        self.assertEqual(self.client.get(self.url, {"warehouse": self.hidden.pk, "format": "xlsx"}).status_code, 404)
        exported = self.client.get(self.url, {"format": "xlsx", "page": 5})
        workbook = load_workbook(BytesIO(b"".join(exported.streaming_content)))
        self.assertEqual(workbook["Resumen"]["A2"].value, "=1+1")
        self.assertEqual(workbook["Resumen"]["A2"].data_type, "s")
        self.assertEqual(workbook["Resumen"]["D2"].value, 11)
        self.assertEqual(list(workbook["Por almacén"].values)[1][3:6], (self.mega.name, self.main_store.name, self.main.name))
        self.assertEqual(workbook["Por almacén"].max_row, 2)

    def test_reports_pending_without_guessing_and_commitment_without_stock(self):
        pending = self.link(self.product(self.mega, "PENDIENTE"), self.master(sku="PENDIENTE"))
        meter = Unit.objects.create(code="MTR", name="Metro")
        incompatible = self.link(self.product(self.ferretol, "METROS", unit=meter), pending.group_product)
        verified = self.link(self.product(self.mega, "VERIFICADO", name="Producto verificado"),
                             self.master(sku="VERIFICADO", name="Producto verificado"),
                             factor=1, justification="Ficha")
        self.stock(pending, self.main, 3)
        self.stock(incompatible, self.boxes, 25)
        self.sale(verified, self.main, 2)
        response = self.client.get(self.url)
        reports = {item["master"].sku: item for item in response.context["groups"]}
        pending_report = reports["PENDIENTE"]
        self.assertEqual(pending_report["pending"], 2)
        self.assertIsNone(pending_report["totals"])
        self.assertCountEqual([row["physical"] for row in pending_report["rows"]], [Decimal("3"), Decimal("25")])
        self.assertEqual(reports["VERIFICADO"]["totals"], {
            "physical": Decimal("0"), "committed": Decimal("2"), "available": Decimal("-2"),
        })

    def test_denies_missing_permission_revoked_membership_and_other_group(self):
        foreign = GroupProduct.objects.create(group=self.foreign_group, name="Ajeno", unit=self.unit)
        self.assertEqual(self.client.get(self.url, {"master": foreign.pk}).status_code, 404)
        RolePermission.objects.filter(role=self.role, permission=self.permission).delete()
        self.assertEqual(self.client.get(self.url, {"format": "xlsx"}).status_code, 404)
        RolePermission.objects.create(role=self.role, permission=self.permission)
        UserCompanyGroupAccess.objects.filter(pk=self.grant.pk).update(is_active=False)
        self.assertEqual(self.client.get(self.url).status_code, 404)
