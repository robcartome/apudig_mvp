from datetime import timedelta
from decimal import Decimal
from io import BytesIO

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from apps.companies.models import Company, CompanyGroup, Store, UserCompanyAccess, UserCompanyGroupAccess
from apps.inventory.group_catalog_services import CATALOG_PERMISSIONS, change_link, product_version
from apps.inventory.models import GroupProduct, Movement, MovementDetail, Product, StockByWarehouse, Unit, Warehouse
from apps.inventory.services import set_product_active
from apps.partners.models import DocumentType, Supplier
from apps.purchases.group_purchase_selectors import (
    READ_AMOUNTS, READ_GROUP_PURCHASES, READ_LOCAL_PURCHASES, READ_PAYMENTS, READ_PDF,
)
from apps.purchases.models import (
    PurchaseCategory, PurchaseDocument, PurchaseDocumentLine, PurchaseDocumentReceiptMatch,
    PurchasePayableInstallment, SupplierPayment, SupplierPaymentAllocation,
)
from apps.sales.models import MeansOfPayment
from apps.users.models import Permission, Role, RolePermission, User, UserRole, UserStore


class GroupPurchasesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.group = CompanyGroup.objects.create(name="Grupo Tolentino")
        other_group = CompanyGroup.objects.create(name="Otro grupo")
        cls.mega = Company.objects.create(name="Mega Ferretero Tolentino", ruc="20100000001", group=cls.group)
        cls.fer = Company.objects.create(name="Ferretol", ruc="20100000002", group=cls.group)
        cls.ft = Company.objects.create(name="Ferretería Tolentino", ruc="20100000003", group=cls.group)
        cls.other = Company.objects.create(name="Otro negocio", ruc="20100000004", group=other_group)
        cls.kumo = Company.objects.create(name="Kumo", ruc="20100000005")
        cls.stores = {
            name: Store.objects.create(company=company, name=label)
            for name, company, label in (
                ("mega", cls.mega, "Mega Principal"), ("second", cls.mega, "Mega Alterna"),
                ("fer", cls.fer, "Fer Central"), ("ft", cls.ft, "FT Central"),
                ("other", cls.other, "Tienda ajena"), ("kumo", cls.kumo, "Kumo Central"),
            )
        }
        cls.suppliers = {
            company.pk: Supplier.objects.create(company=company, name=f"Proveedor de {company.name}",
                                                document_number="20600000001")
            for company in (cls.mega, cls.fer, cls.ft, cls.other, cls.kumo)
        }
        cls.bill = DocumentType.objects.create(code="M5A", name="Factura M5a", category="BILLING")
        cls.unit, _ = Unit.objects.get_or_create(code="NIU", defaults={"name": "Unidad"})
        master = GroupProduct.objects.create(group=cls.group, sku="PVC-12", name='Unión PVC 1/2" NICOLL', unit=cls.unit)
        alternate = GroupProduct.objects.create(group=cls.group, sku="METAL", name="Unión metal", unit=cls.unit)
        cls.products = {
            key: Product.objects.create(company=cls.stores[key].company, name=name, sku=sku, unit=cls.unit)
            for key, name, sku in (
                ("mega", 'Unión PVC 1/2"', "GA00001"), ("fer", "Unión metal", "GA00001"),
                ("ft", 'Unión PVC 1/2"', "UNI00015"), ("kumo", "Producto Kumo", "KUMO001"),
            )
        }
        cls.today = timezone.localdate()
        cls.main = cls.buy("mega", "010", total="118.50", payment_status="PAID", supplier_name="=PROVEEDOR")
        cls.branch = cls.buy("second", "011", total="20")
        cls.dollars = cls.buy("fer", "012", total="30.20", currency="USD")
        cls.historical = cls.buy("ft", "013", total="40")
        cls.draft = cls.buy("ft", "014", total="999", document_status="DRAFT")
        cls.cancelled = cls.buy("ft", "015", total="888", document_status="CANCELLED")
        cls.foreign = cls.buy("other", "016", total="2500")
        cls.independent = cls.buy("kumo", "017", total="2600")
        cls.old = cls.buy("mega", "018", issue_date=cls.today.replace(day=1) - timedelta(days=1))
        cls.line = cls.add_line(cls.main, "mega", 1, "Unión histórica")
        cls.add_line(cls.main, "mega", 2, "Segunda línea histórica")
        cls.add_line(cls.dollars, "fer", 1, "Descripción metal")
        cls.add_line(cls.historical, "ft", 1, "Descripción histórica FT")
        cls.add_line(cls.independent, "kumo", 1, "Producto exclusivo")
        catalog_user = User.objects.create_user(email="m5a-catalog@example.com")
        UserCompanyGroupAccess.objects.create(user=catalog_user, group=cls.group, can_manage_catalog=True)
        catalog_role = Role.objects.create(name="M5A_CATALOG_TEST")
        for code in CATALOG_PERMISSIONS:
            permission, _ = Permission.objects.get_or_create(code=code)
            RolePermission.objects.create(role=catalog_role, permission=permission)
        # Los vínculos se crean después de las líneas y FT conserva su historial al desactivarse.
        for key, link in (("mega", master), ("fer", alternate), ("ft", master)):
            product = cls.products[key]
            UserCompanyAccess.objects.create(user=catalog_user, company_id=product.company_id)
            UserRole.objects.create(user=catalog_user, role=catalog_role, company_id=product.company_id)
            product = change_link(catalog_user, cls.group.pk, product.pk, product_version(product), master_id=link.pk)
            if key == "ft":
                set_product_active(product, active=False)
        category = PurchaseCategory.objects.create(company=cls.ft, name="Servicios", code="SERV-M5A")
        PurchaseDocumentLine.objects.create(
            purchase_document=cls.branch, purchase_category=PurchaseCategory.objects.create(
                company=cls.mega, name="Servicio de flete", code="M5A-FLETE",
            ), position=1, description="Flete especial de línea libre", memo="Transporte seguro",
            unit_code="ZZ", quantity=1, unit_price=20,
        )
        PurchaseDocumentLine.objects.create(
            purchase_document=cls.historical, purchase_category=category, position=2,
            description="Instalación histórica", unit_code="ZZ", quantity=1, unit_price=5,
        )
        cls.user = User.objects.create_user(email="m5a@example.com")
        cls.mega_only = User.objects.create_user(email="m5a-mega@example.com")
        cls.partial = User.objects.create_user(email="m5a-branch@example.com")
        cls.without_group = User.objects.create_user(email="m5a-local@example.com")
        cls.admin = User.objects.create_superuser(email="m5a-admin@example.com", password="test-only")
        for user in (cls.user, cls.mega_only, cls.partial, cls.admin):
            UserCompanyGroupAccess.objects.create(user=user, group=cls.group)
        cls.local_role, _ = Role.objects.get_or_create(name="SELLER")
        cls.group_role, _ = Role.objects.get_or_create(name="WAREHOUSE")
        cls.financial_role, _ = Role.objects.get_or_create(name="CASHIER")
        cls.permissions = {}
        for role, codes in (
            (cls.local_role, [READ_LOCAL_PURCHASES]),
            (cls.group_role, [READ_LOCAL_PURCHASES, READ_GROUP_PURCHASES]),
            (cls.financial_role, [READ_LOCAL_PURCHASES, READ_GROUP_PURCHASES, READ_AMOUNTS, READ_PAYMENTS, READ_PDF]),
        ):
            for code in codes:
                perm, _ = Permission.objects.get_or_create(code=code, defaults={"module": code.split(".", 1)[1]})
                cls.permissions[code] = perm
                RolePermission.objects.get_or_create(role=role, permission=perm)
        for key, store in cls.stores.items():
            UserStore.objects.create(user=cls.user, store=store, role="CASHIER" if key != "fer" else "WAREHOUSE")
        for key in ("mega", "second"):
            UserStore.objects.create(user=cls.mega_only, store=cls.stores[key], role="WAREHOUSE")
        UserStore.objects.create(user=cls.partial, store=cls.stores["mega"], role="WAREHOUSE")
        UserStore.objects.create(user=cls.partial, store=cls.stores["second"], role="SELLER")
        UserStore.objects.create(user=cls.without_group, store=cls.stores["mega"], role="WAREHOUSE")
        admin_role, _ = Role.objects.get_or_create(name="ADMIN")
        for user, companies in (
            (cls.user, (cls.mega, cls.fer, cls.ft)), (cls.mega_only, (cls.mega,)),
            (cls.partial, (cls.mega,)), (cls.without_group, (cls.mega,)),
        ):
            for company in companies:
                UserRole.objects.get_or_create(user=user, company=company, role=admin_role)

    @classmethod
    def buy(cls, key, number, **fields):
        store = cls.stores[key]
        supplier = cls.suppliers[store.company_id]
        return PurchaseDocument.objects.create(
            company=store.company, series="F001", number=number, **{
                "store": store, "supplier": supplier, "document_type": cls.bill,
                "supplier_name": supplier.name, "supplier_document_number": supplier.document_number,
                "issue_date": cls.today, "document_status": "REGISTERED", "total": Decimal("10"), **fields,
            },
        )

    @classmethod
    def add_line(cls, document, key, position, description):
        product = cls.products[key]
        return PurchaseDocumentLine.objects.create(
            purchase_document=document, product=product, position=position, description=description,
            product_code=product.sku, unit=cls.unit, unit_code=cls.unit.code, quantity=1, unit_price=25, total=25,
        )

    def setUp(self):
        self.url = reverse("purchases:group_purchase_list")
        self.use_group(self.user)

    def use_group(self, user):
        self.client.force_login(user)
        session = self.client.session
        session["work_context"] = "group"
        session["active_group_id"] = str(self.group.pk)
        session.save()

    def detail(self, document, pdf=False):
        return reverse("purchases:group_purchase_pdf" if pdf else "purchases:group_purchase_detail", args=[document.pk])

    def test_superuser_reads_purchases_with_active_group_grant(self):
        self.use_group(self.admin)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.main, list(response.context["page_obj"]))
        report = self.client.get(reverse("inventory:group_traceability"), {"kind": "purchases"})
        self.assertEqual(report.status_code, 200)
        self.assertEqual(report.context["sections"][0]["kind"], "purchases")
        UserCompanyGroupAccess.objects.filter(user=self.admin, group=self.group).update(is_active=False)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_superuser_named_role_requires_permissions_and_is_scoped_to_assigned_company(self):
        role = Role.objects.create(name="SUPERUSER")
        for code in (READ_LOCAL_PURCHASES, READ_GROUP_PURCHASES):
            RolePermission.objects.create(role=role, permission=self.permissions[code])
        user = User.objects.create_user(email="m5a-role-superuser@example.com")
        UserCompanyGroupAccess.objects.create(user=user, group=self.group)
        UserRole.objects.create(user=user, company=self.mega, role=role)
        UserCompanyAccess.objects.create(user=user, company=self.mega)
        self.use_group(user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual({doc.company_id for doc in response.context["page_obj"]}, {self.mega.pk})
        RolePermission.objects.filter(role=role, permission=self.permissions[READ_GROUP_PURCHASES]).delete()
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def report(self, **filters):
        response = self.client.get(self.url, filters)
        self.assertEqual(response.status_code, 200, response.content[:500])
        return response

    def documents(self, **filters):
        return {doc.pk for doc in self.report(**filters).context["page_obj"]}

    def test_three_companies_default_month_and_totals_by_currency_and_permission(self):
        report = self.report()
        self.assertEqual({doc.pk for doc in report.context["page_obj"]}, {
            self.main.pk, self.branch.pk, self.dollars.pk, self.historical.pk, self.draft.pk, self.cancelled.pk,
        })
        self.assertEqual(list(report.context["totals"]), [{"currency": "PEN", "count": 3, "total": Decimal("178.50")}])
        self.assertEqual(set(report.context["form"].fields["company"].queryset), {self.mega, self.fer, self.ft})
        self.assertNotContains(report, self.suppliers[self.kumo.pk].name)
        self.assertContains(self.client.get(reverse("company_group_workspace")), self.url)
        self.assertEqual(self.documents(status="DRAFT"), {self.draft.pk})
        self.assertEqual(self.report(status="CANCELLED").context["totals"], [])
        credit_note, _ = DocumentType.objects.get_or_create(code="07", defaults={"name": "Nota de crédito"})
        credit = self.buy("mega", "019", document_type=credit_note, total=100)
        self.assertEqual(self.documents(document_type=credit_note.pk), {credit.pk})
        self.assertEqual(self.report(document_type=credit_note.pk).context["totals"], [])
        self.assertIn(self.old.pk, self.documents(date_from="", date_to=""))
        RolePermission.objects.create(role=self.group_role, permission=self.permissions[READ_AMOUNTS])
        totals = {row["currency"]: row["total"] for row in self.report().context["totals"]}
        self.assertEqual(totals, {"PEN": Decimal("178.50"), "USD": Decimal("30.20")})

    def test_branch_partial_megapermission_and_scope_pairs(self):
        forged = self.buy("mega", "090", store=self.stores["fer"])
        wrong_supplier = self.buy("mega", "091", supplier=self.suppliers[self.kumo.pk])
        for doc in (forged, wrong_supplier, self.foreign, self.independent):
            self.assertEqual(self.client.get(self.detail(doc)).status_code, 404)
            self.assertEqual(self.client.get(self.detail(doc, pdf=True)).status_code, 404)
        self.use_group(self.mega_only)
        self.assertEqual(self.documents(), {self.main.pk, self.branch.pk})
        self.use_group(self.partial)
        self.assertEqual(self.documents(), {self.main.pk})
        for filters in (
            {"company": self.fer.pk}, {"store": self.stores["second"].pk}, {"supplier": self.suppliers[self.ft.pk].pk},
        ):
            self.assertEqual(self.client.get(self.url, filters).status_code, 400)
            self.assertEqual(self.client.get(self.url, {**filters, "format": "xlsx"}).status_code, 404)
        self.assertEqual(self.client.get(self.detail(self.branch)).status_code, 404)
        self.assertEqual(self.client.get(self.detail(self.main, pdf=True)).status_code, 404)

    def test_requires_group_local_permission_and_explicit_consolidated_permission(self):
        for user in (self.without_group,):
            self.use_group(user)
            self.assertEqual(self.client.get(self.url).status_code, 404)
        self.use_group(self.partial)
        RolePermission.objects.filter(role=self.group_role, permission=self.permissions[READ_GROUP_PURCHASES]).delete()
        self.assertEqual(self.client.get(self.url).status_code, 404)
        RolePermission.objects.create(role=self.group_role, permission=self.permissions[READ_GROUP_PURCHASES])
        RolePermission.objects.filter(role=self.group_role, permission=self.permissions[READ_LOCAL_PURCHASES]).delete()
        self.assertEqual(self.client.get(self.detail(self.main)).status_code, 404)

    def test_revocation_and_inactive_contexts_take_effect_on_each_request(self):
        self.assertIn(self.main.pk, self.documents())
        Store.objects.filter(pk=self.stores["mega"].pk).update(active=False)
        self.assertEqual(self.client.get(self.detail(self.main)).status_code, 404)
        Company.objects.filter(pk=self.ft.pk).update(is_active=False)
        self.assertNotIn(self.historical.pk, self.documents())
        UserCompanyGroupAccess.objects.filter(user=self.user, group=self.group).update(is_active=False)
        self.assertEqual(self.client.get(self.url, {"format": "xlsx"}).status_code, 404)
        UserCompanyGroupAccess.objects.filter(user=self.user, group=self.group).update(is_active=True)
        self.use_group(self.user)
        CompanyGroup.objects.filter(pk=self.group.pk).update(is_active=False)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_local_lists_of_group_companies_and_independent_company_remain_local(self):
        for key, expected in (("mega", self.main), ("fer", self.dollars), ("ft", self.historical), ("kumo", self.independent)):
            self.use_group(self.user)
            session = self.client.session
            session.pop("work_context")
            session["active_company_id"] = str(self.stores[key].company_id)
            session["active_store_id"] = str(self.stores[key].pk)
            session.save()
            response = self.client.get(reverse("purchases:document_list"))
            self.assertEqual(response.status_code, 200)
            docs = list(response.context["page_obj"])
            self.assertIn(expected, docs)
            self.assertEqual({doc.store_id for doc in docs}, {self.stores[key].pk})
            notice = self.client.get(self.url)
            self.assertContains(notice, "Esta página pertenece a un grupo empresarial")
            self.assertNotIn("page_obj", notice.context)

    def test_supplier_and_line_filters_keep_history_and_distinguish_same_sku(self):
        self.assertEqual(self.documents(supplier_query="=PROVEEDOR"), {self.main.pk})
        self.assertEqual(self.documents(supplier_query="20.600 000-001"), self.documents())
        self.assertEqual(self.documents(supplier=self.suppliers[self.fer.pk].pk, currency="USD"), {self.dollars.pk})
        self.assertEqual(self.documents(master_sku="PVC-12"), {self.main.pk, self.historical.pk})
        self.assertEqual(self.documents(master_name="NICOLL"), {self.main.pk, self.historical.pk})
        self.assertEqual(self.documents(master_sku="METAL"), {self.dollars.pk})
        local = self.report(local_sku="GA00001")
        self.assertEqual({doc.pk for doc in local.context["page_obj"]}, {self.main.pk, self.dollars.pk})
        self.assertContains(local, "Descripción metal")
        self.assertContains(local, "Unión histórica")
        self.assertEqual(self.documents(product="Flete especial"), {self.branch.pk})
        self.assertEqual(self.documents(product="Instalación histórica", master_sku="PVC-12"), set())
        self.assertEqual(self.documents(document_type=self.bill.pk, number="010", series="F001"), {self.main.pk})

    def test_financial_fields_are_redacted_in_list_detail_pdf_and_filters(self):
        finance_filtered = self.documents(payment_status="PAID")
        self.assertEqual(finance_filtered, {self.main.pk})
        self.assertNotContains(self.client.get(self.detail(self.dollars)), "Valor unitario neto")
        self.assertNotContains(self.client.get(self.detail(self.dollars)), "Estado de pago")
        self.use_group(self.partial)
        report = self.report()
        self.assertNotContains(report, "Estado de pago")
        self.assertNotContains(report, "118,50")
        self.assertNotContains(report, "118.50")
        self.assertEqual(self.client.get(self.url, {"payment_status": "PAID"}).status_code, 400)
        self.assertEqual(self.client.get(self.url, {"payment_status": "PAID", "format": "xlsx"}).status_code, 404)
        self.assertNotContains(self.client.get(self.detail(self.main)), "Valor unitario neto")
        exported = self.client.get(self.url, {"format": "xlsx"})
        workbook = load_workbook(BytesIO(b"".join(exported.streaming_content)))
        self.assertEqual(workbook.sheetnames, ["Comprobantes"])
        self.assertNotIn("Estado de pago", [cell.value for cell in workbook.active[1]])
        RolePermission.objects.create(role=self.group_role, permission=self.permissions[READ_PDF])
        pdf = self.client.get(self.detail(self.main, pdf=True))
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertTrue(b"".join(pdf.streaming_content).startswith(b"%PDF"))

    def test_receipts_and_payments_do_not_duplicate_purchases_or_mutate_data(self):
        warehouse = Warehouse.objects.create(store=self.stores["mega"], name="Almacén autorizado")
        foreign_warehouse = Warehouse.objects.create(store=self.stores["second"], name="Almacén excluido")
        for index, dest in enumerate((warehouse, warehouse, foreign_warehouse)):
            movement = Movement.objects.create(
                type="ENTRY", store=dest.store, warehouse=dest, date=timezone.now(), reason=f"Recepción {index}",
            )
            detail = MovementDetail.objects.create(movement=movement, product=self.products["mega"], unit=self.unit, quantity=1)
            PurchaseDocumentReceiptMatch.objects.create(
                purchase_document_line=self.line, movement_detail=detail, stock_quantity=1,
            )
        installments = [
            PurchasePayableInstallment.objects.create(purchase_document=self.main, sequence=i, due_date=self.today, amount=50)
            for i in (1, 2)
        ]
        means = MeansOfPayment.objects.create(company=self.mega, name="Transferencia")
        for i, store in enumerate((self.stores["mega"], self.stores["mega"], self.stores["second"])):
            payment = SupplierPayment.objects.create(
                company=self.mega, store=store, supplier=self.main.supplier, payment_number=f"M5A-PAGO-{i}",
                payment_date=timezone.now(), means_of_payment=means, amount=30,
            )
            for installment in installments:
                SupplierPaymentAllocation.objects.create(payment=payment, installment=installment, amount=15)
        StockByWarehouse.objects.create(product=self.products["mega"], warehouse=warehouse, quantity=50)
        with CaptureQueriesContext(connection) as queries:
            response = self.report(master_sku="PVC-12", number="010")
            self.assertEqual(response.context["page_obj"].paginator.count, 1)
            self.assertEqual(response.context["totals"][0]["total"], Decimal("118.50"))
            detail_response = self.client.get(self.detail(self.main))
            self.assertContains(detail_response, "M5A-PAGO-0", count=1)
            self.assertNotContains(detail_response, "M5A-PAGO-2")
            self.assertContains(detail_response, "Estado de pago no disponible")
            self.assertNotIn(self.main.pk, self.documents(payment_status="PAID"))
            self.assertContains(detail_response, "Almacén autorizado", count=2)
            self.assertNotContains(detail_response, "Almacén excluido")
            self.assertEqual(len(detail_response.context["payments"]), 2)
            self.assertEqual(detail_response.context["payments"][0]["applied"], Decimal("30"))
            pdf = self.client.get(self.detail(self.main, pdf=True))
            self.assertTrue(b"".join(pdf.streaming_content).startswith(b"%PDF"))
            excel = self.client.get(self.url, {"format": "xlsx", "master_sku": "PVC-12"})
            self.assertTrue(b"".join(excel.streaming_content).startswith(b"PK"))
        self.assertFalse([query for query in queries if query["sql"].split()[0] in {"UPDATE", "INSERT", "DELETE"}])
        self.assertEqual(self.client.post(self.detail(self.main)).status_code, 405)
        self.assertEqual(self.client.session["active_group_id"], str(self.group.pk))
        self.assertNotIn("active_company_id", self.client.session)

    def test_export_exceeds_page_size_and_keeps_dates_numbers_and_formula_text(self):
        url_filters = {"company": self.mega.pk, "status": "REGISTERED", "page": 2}
        for number in range(100, 127):
            self.buy("mega", str(number))
        response = self.report(**url_filters)
        self.assertEqual(response.context["page_obj"].paginator.count, 29)
        self.assertEqual(len(response.context["page_obj"].object_list), 4)
        excel = self.client.get(self.url, {**url_filters, "format": "xlsx"})
        workbook = load_workbook(BytesIO(b"".join(excel.streaming_content)))
        rows = list(workbook.active.rows)
        self.assertEqual(len(rows), 30)
        row = next(row for row in rows if row[7].value == self.main.number)
        self.assertEqual(row[3].value, "=PROVEEDOR")
        self.assertEqual(row[3].data_type, "s")
        self.assertEqual(row[0].value.date(), self.today)
        self.assertEqual(row[10].value, 118.50)
        self.assertEqual(workbook["Registrados por moneda"]["C2"].value, 408.50)

    def test_query_count_does_not_grow_per_document_or_line(self):
        with CaptureQueriesContext(connection) as small:
            self.report(product="Unión")
        for number in range(101, 121):
            document = self.buy("mega", str(number))
            self.add_line(document, "mega", 1, "Unión añadida")
            self.add_line(document, "mega", 2, "Otra unión")
        with CaptureQueriesContext(connection) as large:
            self.report(product="Unión")
        self.assertEqual(len(large), len(small))
