from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import close_old_connections, connection, connections
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook
from reportlab.pdfgen.canvas import Canvas

from apps.companies.models import Company, CompanyGroup, Store, UserCompanyGroupAccess
from apps.inventory.group_catalog_selectors import INCORPORATE_PRODUCTS, READ_CATALOG
from apps.inventory.models import GroupProduct, Movement, Product, StockByWarehouse, Unit, Warehouse
from apps.inventory.services import confirm_movement, register_entry
from apps.partners.models import DocumentType, Supplier
from apps.purchases.group_purchase_selectors import READ_AMOUNTS, READ_PAYMENTS
from apps.purchases.group_registration import (
    AUTHORIZE_LOCAL, CREATE_PURCHASE, MANAGE_LOCAL, MANAGE_RECEIPTS, OPERATIONAL_PURCHASE, ORIGINAL_PERMISSIONS,
    READ_GROUP_PURCHASES, READ_LOCAL_PURCHASES, UPDATE_PRICES, register_group_purchase,
)
from apps.purchases.group_write_views import CREATE_SUPPLIER, MANAGE_LOCAL_SUPPLIERS
from apps.purchases.models import PurchaseAttachment, PurchaseCategory, PurchaseDocument, PurchaseMode, PurchasePaymentStatus
from apps.purchases.payment_services import replace_installment_schedule
from apps.purchases.services import create_purchase_document_draft, reconcile_purchase_document_receipts
from apps.users.models import Permission, Role, RolePermission, User, UserRole, UserStore


def setup_registration(target):
    target.group = CompanyGroup.objects.create(name="Grupo Tolentino M5b")
    target.mega = Company.objects.create(name="Mega", ruc="20110100001", group=target.group)
    target.ft = Company.objects.create(name="FT", ruc="20110100002", group=target.group)
    target.fer = Company.objects.create(name="Ferretol", ruc="20110100003", group=target.group)
    target.kumo = Company.objects.create(name="Kumo", ruc="20110100004")
    target.main = Store.objects.create(company=target.mega, name="Central")
    target.alternate = Store.objects.create(company=target.mega, name="Alterna")
    target.ft_store = Store.objects.create(company=target.ft, name="FT Central")
    target.fer_store = Store.objects.create(company=target.fer, name="Ferretol Central")
    target.kumo_store = Store.objects.create(company=target.kumo, name="Kumo Central")
    target.warehouse = Warehouse.objects.create(store=target.main, name="Principal")
    target.unit, _ = Unit.objects.get_or_create(code="NIU", defaults={"name": "Unidad"})
    target.suppliers = {
        company.pk: Supplier.objects.create(company=company, document_number="20610100001", name=f"Proveedor {company.name}")
        for company in (target.mega, target.ft, target.fer, target.kumo)
    }
    target.products = {
        company.pk: Product.objects.create(company=company, sku="TEST-M5B", name=f"Producto {company.name}", unit=target.unit)
        for company in (target.mega, target.ft, target.fer, target.kumo)
    }
    target.bill = DocumentType.objects.create(code="M5B-01", sunat_code="01", name="Factura de prueba", category="BILLING")
    target.archive_category = PurchaseCategory.objects.create(company=target.ft, code="ARCHIVO", name="Concepto documentado")
    target.actor = User.objects.create_user(email="m5b-operador@example.com")
    target.partial = User.objects.create_user(email="m5b-parcial@example.com")
    target.viewer = User.objects.create_user(email="m5b-lector@example.com")
    target.main_role, _ = Role.objects.get_or_create(name="WAREHOUSE")
    role_codes = (
        (target.main_role, (READ_LOCAL_PURCHASES, READ_GROUP_PURCHASES, CREATE_PURCHASE, MANAGE_LOCAL, AUTHORIZE_LOCAL,
                            OPERATIONAL_PURCHASE, MANAGE_RECEIPTS, UPDATE_PRICES, READ_AMOUNTS, READ_PAYMENTS,
                            INCORPORATE_PRODUCTS, READ_CATALOG, "manage.inventory.products",
                            CREATE_SUPPLIER, MANAGE_LOCAL_SUPPLIERS,
                            *(code for pair in ORIGINAL_PERMISSIONS.values() for code in pair))),
        (Role.objects.get_or_create(name="SELLER")[0], (
            READ_LOCAL_PURCHASES, READ_GROUP_PURCHASES, *ORIGINAL_PERMISSIONS["read"],
        )),
    )
    for role, codes in role_codes:
        for code in codes:
            permission, _ = Permission.objects.get_or_create(code=code, defaults={"module": code.split(".", 1)[1]})
            RolePermission.objects.get_or_create(role=role, permission=permission)
    for user in (target.actor, target.partial, target.viewer):
        UserCompanyGroupAccess.objects.create(user=user, group=target.group)
    for store in (target.main, target.alternate, target.ft_store, target.fer_store, target.kumo_store):
        UserStore.objects.create(user=target.actor, store=store, role="WAREHOUSE")
    UserStore.objects.create(user=target.partial, store=target.main, role="WAREHOUSE")
    UserStore.objects.create(user=target.viewer, store=target.ft_store, role="SELLER")


class RegistrationData:
    def header(self, store, number="1", **overrides):
        return {
            "supplier": self.suppliers[store.company_id], "document_type": self.bill, "series": "F001", "number": number,
            "issue_date": timezone.localdate(), "currency": "PEN", **overrides,
        }

    def lines(self, store, **overrides):
        return [{
            "product": self.products[store.company_id], "quantity": Decimal("5"), "unit_price": Decimal("20"),
            "tax_type": "20", **overrides,
        }]

    def register(self, store, *, actor=None, nonce=None, mode=PurchaseMode.DOCUMENTARY, originals=(), lines=None, **header):
        return register_group_purchase(
            actor or self.actor, self.group.pk, store, nonce or uuid4(), mode=mode, recipient=store.company.ruc,
            header=self.header(store, **header), lines=lines or self.lines(store), originals=originals,
        )

    def invoice(self, receiver, number="1", *, date=None):
        return SimpleUploadedFile("factura.xml", f"""<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
            xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
            xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
            <cbc:ID>F001-{number}</cbc:ID><cbc:InvoiceTypeCode>01</cbc:InvoiceTypeCode>
            <cbc:IssueDate>{date or timezone.localdate()}</cbc:IssueDate><cbc:DocumentCurrencyCode>PEN</cbc:DocumentCurrencyCode>
            <cac:AccountingSupplierParty><cbc:CustomerAssignedAccountID>20610100001</cbc:CustomerAssignedAccountID></cac:AccountingSupplierParty>
            <cac:AccountingCustomerParty><cbc:CustomerAssignedAccountID>{receiver}</cbc:CustomerAssignedAccountID></cac:AccountingCustomerParty>
            <cac:LegalMonetaryTotal><cbc:PayableAmount>100.00</cbc:PayableAmount></cac:LegalMonetaryTotal>
            </Invoice>""".encode(), content_type="application/xml")

    def cdr(self):
        return SimpleUploadedFile("cdr.xml", b"""<ApplicationResponse xmlns="urn:oasis:names:specification:ubl:schema:xsd:ApplicationResponse-2"
            xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
            xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
            <cac:DocumentResponse><cac:DocumentReference><cbc:ID>F001-1</cbc:ID></cac:DocumentReference></cac:DocumentResponse>
            </ApplicationResponse>""", content_type="application/xml")

    def pdf(self, text="Factura sintética"):
        output = BytesIO()
        canvas = Canvas(output)
        canvas.drawString(20, 100, text)
        canvas.save()
        return SimpleUploadedFile("factura.pdf", output.getvalue(), content_type="application/pdf")


class GroupRegistrationTest(RegistrationData, TestCase):
    @classmethod
    def setUpTestData(cls):
        setup_registration(cls)

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.enterContext(self.settings(PURCHASE_ORIGINALS_ROOT=self.root))
        self.group_login(self.actor)

    def group_login(self, user):
        self.client.force_login(user)
        session = self.client.session
        session["work_context"], session["active_group_id"] = "group", str(self.group.pk)
        session.save()

    def local_login(self, user, store):
        self.client.force_login(user)
        session = self.client.session
        session.pop("work_context", None)
        session["active_company_id"], session["active_store_id"] = str(store.company_id), str(store.pk)
        session.save()

    def test_http_form_registers_ft_document_and_preserves_the_group_on_replay(self):
        url = reverse("purchases:group_register", args=[self.ft_store.pk, PurchaseMode.DOCUMENTARY])
        response = self.client.get(url)
        self.assertContains(response, "Confirmar registro")
        self.assertContains(response, self.suppliers[self.ft.pk].name)
        self.assertNotContains(response, self.suppliers[self.mega.pk].name)
        token = response.context["form"]["token"].value()
        data = {
            "token": token, "recipient": self.ft.ruc, "supplier": self.suppliers[self.ft.pk].pk,
            "document_type": self.bill.pk, "series": "F001", "number": "4", "currency": "PEN", "exchange_rate": "1",
            "issue_date": timezone.localdate().isoformat(),
            "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0",
            "lines-0-purchase_category": self.archive_category.pk, "lines-0-description": "Concepto no catalogado",
            "lines-0-quantity": "5", "lines-0-unit_price": "20", "lines-0-tax_type": "20",
        }
        for _ in range(2):
            result = self.client.post(url, data)
            self.assertEqual(result.status_code, 302, getattr(result, "context", None) and result.context["form"].errors)
        document = PurchaseDocument.objects.get(company=self.ft)
        self.assertEqual(document.mode, PurchaseMode.DOCUMENTARY)
        self.assertEqual(document.recipient_verification, "MANUAL")
        self.assertIsNone(document.lines.get().product)
        self.assertEqual(document.lines.get().description, "Concepto no catalogado")
        self.assertEqual(document.payment_status, PurchasePaymentStatus.NOT_APPLICABLE)
        self.assertFalse(document.installments.exists())
        self.assertFalse(Movement.objects.exists())
        self.assertEqual(self.client.session["work_context"], "group")
        self.assertNotIn("active_company_id", self.client.session)
        self.assertContains(self.client.get(reverse("purchases:group_purchase_detail", args=[document.pk])), "Concepto no catalogado")
        self.local_login(self.actor, self.ft_store)
        self.assertContains(self.client.get(reverse("purchases:document_list")), "Documentaria")
        self.assertEqual(self.client.get(reverse("purchases:accounts_payable_list")).context["rows"], [])
        self.local_login(self.actor, self.main)
        self.assertEqual(self.client.get(reverse("purchases:document_detail", args=[document.pk])).status_code, 404)

    def test_operational_modes_reuse_local_stock_receipts_and_finance(self):
        previous = register_entry(
            store_id=self.main.pk, warehouse_id=self.warehouse.pk, date=timezone.now(),
            supplier=self.suppliers[self.mega.pk], lines=[{"product_id": self.products[self.mega.pk].pk, "quantity": Decimal("10")}],
        )
        confirm_movement(previous)
        first = self.register(self.main, mode=PurchaseMode.OPERATIONAL, receipt_movements=[previous])
        second = self.register(self.main, number="2", mode=PurchaseMode.OPERATIONAL, receipt_movements=[previous],
                               lines=self.lines(self.main, quantity=Decimal("7")))
        self.assertEqual(first.lines.get().receipt_matches.get().stock_quantity, Decimal("5"))
        self.assertEqual(second.lines.get().receipt_matches.get().stock_quantity, Decimal("5"))
        self.assertEqual(StockByWarehouse.objects.get().quantity, Decimal("10"))
        self.assertEqual(first.installments.get().amount, Decimal("100"))
        self.assertFalse(first.inventory_movements.exists())
        self.assertEqual(Product.objects.get(pk=self.products[self.mega.pk].pk).last_purchase_unit_value, Decimal("0"))
        new = self.register(self.main, number="3", mode=PurchaseMode.OPERATIONAL, register_inventory_movement=True,
                            inventory_receipt_date=timezone.localdate(), warehouse=self.warehouse)
        self.assertEqual(new.inventory_movements.count(), 1)
        self.assertEqual(StockByWarehouse.objects.get().quantity, Decimal("15"))
        fer = self.register(self.fer_store, mode=PurchaseMode.OPERATIONAL, lines=self.lines(self.fer_store, update_purchase_price=True))
        self.assertTrue(fer.installments.exists())
        self.assertFalse(fer.inventory_movements.exists())
        self.assertEqual(Product.objects.get(pk=self.products[self.fer.pk].pk).last_purchase_unit_value, Decimal("20"))
        self.assertEqual(Product.objects.get(pk=self.products[self.ft.pk].pk).last_purchase_unit_value, Decimal("0"))

    def test_fiscal_identity_spans_store_supplier_mode_and_local_historical_records(self):
        document = self.register(self.main, number="0001")
        duplicate = Supplier.objects.create(company=self.mega, document_number="206-10100001", name="Duplicado")
        with self.assertRaisesMessage(ValueError, "Ya existe un comprobante"):
            self.register(self.alternate, supplier=duplicate, number="1", mode=PurchaseMode.OPERATIONAL)
        with self.assertRaisesMessage(ValueError, "Ya existe un comprobante"):
            create_purchase_document_draft(
                company_id=self.mega.pk, store=self.alternate, lines=self.lines(self.alternate),
                **self.header(self.alternate, supplier=duplicate, number="1"),
            )
        historical = create_purchase_document_draft(
            company_id=self.ft.pk, store=self.ft_store, lines=self.lines(self.ft_store),
            **self.header(self.ft_store, series="f-001", number="0007"),
        )
        with self.assertRaisesMessage(ValueError, "Ya existe un comprobante"):
            self.register(self.ft_store, number="7")
        historical.refresh_from_db()
        self.assertIsNone(historical.fiscal_key)
        self.assertEqual(historical.series, "f-001")
        self.assertEqual(document.number, "0001")

    def test_forged_scopes_and_revoked_permissions(self):
        destination = self.client.get(reverse("purchases:group_purchase_destination"))
        self.assertNotContains(destination, self.kumo_store.name)
        for store in (self.kumo_store, self.ft_store):
            with self.assertRaises(PermissionDenied):
                self.register(store, actor=self.partial)
        with self.assertRaises(PermissionDenied):
            self.register(self.ft_store, actor=self.viewer)
        with self.assertRaisesMessage(ValueError, "proveedor"):
            self.register(self.main, supplier=self.suppliers[self.ft.pk])
        with self.assertRaisesMessage(ValueError, "producto"):
            self.register(self.main, lines=self.lines(self.ft_store))
        RolePermission.objects.filter(role=self.main_role, permission__code=MANAGE_RECEIPTS).delete()
        with self.assertRaises(PermissionDenied):
            self.register(self.main, mode=PurchaseMode.OPERATIONAL, register_inventory_movement=True, warehouse=self.warehouse)
        UserCompanyGroupAccess.objects.filter(user=self.actor, group=self.group).update(is_active=False)
        with self.assertRaises(PermissionDenied):
            self.register(self.main)
        self.assertFalse(PurchaseDocument.objects.exists())

    def test_documentary_cannot_be_reconciled_or_scheduled_as_debt(self):
        document = self.register(self.ft_store, lines=self.lines(self.ft_store, update_purchase_price=False))
        with self.assertRaises(ValueError):
            replace_installment_schedule(document.pk, company_id=self.ft.pk, schedule=[{"due_date": timezone.localdate(), "amount": 100}])
        with self.assertRaises(ValueError):
            reconcile_purchase_document_receipts(document.pk, company_id=self.ft.pk, receipt_movements=[])
        self.assertFalse(document.installments.exists())
        self.assertFalse(StockByWarehouse.objects.exists())
        self.assertEqual(Product.objects.get(pk=self.products[self.ft.pk].pk).last_purchase_unit_value, Decimal("0"))

    def test_originals_check_buyer_and_are_private_in_both_contexts(self):
        with self.assertRaisesMessage(ValueError, "RUC receptor"):
            self.register(self.ft_store, originals=[("PDF", self.pdf()), ("XML", self.invoice(self.mega.ruc))])
        self.assertFalse(PurchaseDocument.objects.exists())
        self.assertFalse(list(self.root.rglob("*.pdf")))
        document = self.register(self.ft_store, originals=[
            ("PDF", self.pdf()), ("XML", self.invoice(self.ft.ruc)), ("CDR", self.cdr()),
        ])
        self.assertEqual(document.recipient_verification, "XML_MATCH")
        for original in document.originals.all():
            group_url = reverse("purchases:group_original_download", args=[document.pk, original.pk])
            response = self.client.get(group_url)
            self.assertEqual(response.status_code, 200)
            self.assertIn("attachment", response["Content-Disposition"])
            self.assertEqual(len(b"".join(response.streaming_content)), original.size)
        self.group_login(self.viewer)
        self.assertEqual(self.client.get(group_url).status_code, 404)
        self.local_login(self.actor, self.ft_store)
        url = reverse("purchases:original_list", args=[document.pk])
        self.assertContains(self.client.get(url), "XML del comprobante")
        attachment = document.originals.get(kind="PDF")
        path = reverse("purchases:original_download", args=[document.pk, attachment.pk])
        self.assertTrue(b"".join(self.client.get(path).streaming_content).startswith(b"%PDF"))
        self.local_login(self.actor, self.main)
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_upload_is_idempotent_and_replace_and_remove_keep_metadata(self):
        document = self.register(self.ft_store)
        url = reverse("purchases:group_original_list", args=[document.pk])
        payload = self.pdf().read()
        for _ in range(2):
            resp = self.client.post(url, {"kind": "PDF", "file": SimpleUploadedFile("factura.pdf", payload)})
            self.assertEqual(resp.status_code, 302)
        original = document.originals.get()
        self.assertEqual(self.client.post(url, {"kind": "PDF", "file": self.pdf("Reemplazo"), "replace": "on"}).status_code, 302)
        original.refresh_from_db()
        self.assertIsNotNone(original.removed_at)
        new = document.originals.get(removed_at__isnull=True)
        self.assertEqual(self.client.post(reverse("purchases:group_original_remove", args=[document.pk, new.pk])).status_code, 302)
        self.assertFalse(document.originals.filter(removed_at__isnull=True).exists())
        self.assertTrue((self.root / original.storage_key).exists())

    def test_bad_files_and_persistence_error_leave_no_document_or_original(self):
        for kind, upload in (
            ("XML", SimpleUploadedFile("bad.xml", b"<Invoice")),
            ("XML", SimpleUploadedFile("bad.xml", b"<!DOCTYPE Invoice><Invoice/>")),
            ("PDF", SimpleUploadedFile("bad.pdf", b"<html/>")),
        ):
            with self.assertRaises(ValueError):
                self.register(self.ft_store, originals=[(kind, upload)])
        with self.settings(PURCHASE_ORIGINALS_MAX_SIZE=4), self.assertRaises(ValueError):
            self.register(self.ft_store, originals=[("PDF", self.pdf())])
        with patch("apps.purchases.originals._audit", side_effect=RuntimeError("fallo de almacenamiento")):
            with self.assertRaises(RuntimeError):
                self.register(self.ft_store, originals=[("PDF", self.pdf())])
        self.assertFalse(PurchaseAttachment.objects.exists())
        self.assertFalse(PurchaseDocument.objects.exists())
        self.assertFalse(list(self.root.rglob("*.pdf")))

    def test_master_incorporation_creates_only_local_product_and_keeps_context(self):
        master = GroupProduct.objects.create(group=self.group, name="Bisagra maestra", sku="MAESTRO-M5B", unit=self.unit)
        url = reverse("purchases:group_add_product", args=[self.ft_store.pk, PurchaseMode.DOCUMENTARY])
        response = self.client.post(url, {"master": master.pk, "sku": "FT-NUEVO"})
        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["form"].errors)
        product = Product.objects.get(group_product=master)
        self.assertEqual(product.company, self.ft)
        self.assertEqual(product.sku, "FT-NUEVO")
        self.assertFalse(StockByWarehouse.objects.filter(product=product).exists())
        self.assertEqual(self.client.session["work_context"], "group")
        url = reverse("purchases:group_add_supplier", args=[self.ft_store.pk, PurchaseMode.DOCUMENTARY])
        response = self.client.post(url, {"name": "Proveedor nuevo", "document_number": "20610100009", "active": "on"})
        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["form"].errors)
        self.assertEqual(Supplier.objects.get(document_number="20610100009").company, self.ft)

    def test_excel_separates_documented_and_operational_amounts(self):
        admin, _ = Role.objects.get_or_create(name="ADMIN")
        for store in (self.fer_store, self.ft_store):
            UserRole.objects.get_or_create(user=self.actor, role=admin, company_id=store.company_id)
        archived = self.register(self.ft_store)
        self.register(self.fer_store, mode=PurchaseMode.OPERATIONAL)
        url = reverse("purchases:group_purchase_list")
        response = self.client.get(url, {"mode": "DOCUMENTARY"})
        self.assertEqual(list(response.context["page_obj"]), [archived])
        self.assertFalse(response.context["totals"])
        self.assertEqual(response.context["archived_totals"][0]["total"], Decimal("100"))
        excel = self.client.get(url, {"format": "xlsx"})
        book = load_workbook(BytesIO(b"".join(excel.streaming_content)))
        self.assertEqual(book["Registrados por moneda"]["C2"].value, 100)
        self.assertEqual(book["Documentarios por moneda"]["C2"].value, 100)


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL row locks")
class ConcurrentGroupRegistrationTest(RegistrationData, TransactionTestCase):
    def test_same_identity_and_shared_receipt_are_serialized(self):
        setup_registration(self)
        previous = register_entry(
            store_id=self.main.pk, warehouse_id=self.warehouse.pk, date=timezone.now(),
            supplier=self.suppliers[self.mega.pk], lines=[{"product_id": self.products[self.mega.pk].pk, "quantity": Decimal("5")}],
        )
        confirm_movement(previous)

        def jointly(operation):
            barrier = Barrier(2, timeout=5)

            def run(index):
                close_old_connections()
                try:
                    barrier.wait()
                    return operation(index).pk
                except ValueError:
                    return None
                finally:
                    connections.close_all()
            with ThreadPoolExecutor(max_workers=2) as pool:
                return list(pool.map(run, (1, 2)))

        matches = jointly(lambda index: self.register(self.main if index == 1 else self.alternate))
        self.assertEqual(len([result for result in matches if result]), 1)
        receipts = jointly(lambda index: self.register(self.main, number=str(index + 1), mode=PurchaseMode.OPERATIONAL,
                                                      receipt_movements=[previous]))
        self.assertEqual(len([result for result in receipts if result]), 1)
        self.assertEqual(PurchaseDocument.objects.count(), 2)
        self.assertEqual(StockByWarehouse.objects.get().quantity, Decimal("5"))
