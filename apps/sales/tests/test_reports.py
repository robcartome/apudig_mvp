import calendar
import uuid
from datetime import datetime, time, timedelta
from decimal import Decimal
from io import BytesIO

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from apps.companies.models import Company, Store
from apps.inventory.models import Product, Unit, Warehouse
from apps.partners.models import Customer, DocumentType
from apps.pos.models import CashSession, PosRegister, PosTransaction, SalesDocumentSource
from apps.sales.models import PaymentMethod, SalesDocument, SalesDocumentLine
from apps.sales.reports import HEADERS, report_columns
from apps.users.models import Employee, Permission, Role, RolePermission, UserStore


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class SalesReportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name="Reporte", ruc="20111111111")
        cls.store = Store.objects.create(company=cls.company, name="Principal")
        cls.other_store = Store.objects.create(company=cls.company, name="Otra tienda")
        cls.foreign_company = Company.objects.create(name="Otra empresa", ruc="20222222222")
        cls.foreign_store = Store.objects.create(company=cls.foreign_company, name="Privada")
        cls.user = get_user_model().objects.create_superuser(email="report@example.com", password="test")
        cls.customer = Customer.objects.create(company=cls.company, document_type="6", document_number="20333333333", legal_name="Cliente")
        cls.method = PaymentMethod.objects.create(company=cls.company, name="Contado")
        cls.seller = Employee.objects.create(company=cls.company, first_name="Ana", last_name="Venta", document_number="123", document_type="1")
        cls.warehouse = Warehouse.objects.create(store=cls.store, name="Principal")
        cls.unit = Unit.objects.create(code="RPT", name="Unidad reporte")
        cls.product = Product.objects.create(company=cls.company, sku="RPT", name="Producto reporte", unit=cls.unit)
        cls.types = {code: DocumentType.objects.get_or_create(code=code, defaults={"name": code, "category": "SALES"})[0] for code in ("NV", "01", "03", "07", "08")}

    def setUp(self):
        self.client.force_login(self.user)
        session = self.client.session
        session["active_company_id"] = str(self.company.pk)
        session["active_store_id"] = str(self.store.pk)
        session.save()
        self.url = reverse("sales:sales_report")
        self.today = timezone.localdate()

    def document(self, code="01", total="118", **kwargs):
        values = dict(store=self.store, document_type=self.types[code], status="ISSUED",
                      issue_date=timezone.now(), customer=self.customer,
                      customer_document_type="6", customer_document_number="20333333333",
                      customer_legal_name="Cliente", total=Decimal(total), taxable_amount=Decimal("100"),
                      igv_total=Decimal("18"), payment_method=self.method, seller=self.seller,
                      warehouse=self.warehouse)
        values.update(kwargs)
        return SalesDocument.objects.create(**values)

    def pos(self, document):
        register = PosRegister.objects.create(company=self.company, store=self.store, code="RPT", name="Caja")
        session = CashSession.objects.create(company=self.company, store=self.store, register=register, opened_by=self.user, session_number=1)
        return PosTransaction.objects.create(company=self.company, store=self.store, register=register,
            cash_session=session, sales_document=document, cashier=self.user, status="COMPLETED",
            ticket_number=1, ticket_code="POS-1", idempotency_key=uuid.uuid4(), completed_at=timezone.now())

    def test_defaults_current_month_and_net_totals_by_currency(self):
        self.document()
        self.document("07", "18")
        self.document("08", "10")
        self.pos(self.document("NV", "50"))
        self.document(total="20", currency="USD")
        for status in ("DRAFT", "VOIDED", "CANCELLED", "SUNAT_REJECTED"):
            self.document(total="999", status=status)
        self.document(total="999", store=self.foreign_store)
        first_day = self.today.replace(day=1)
        self.document(issue_date=timezone.make_aware(datetime.combine(first_day, time.min)) - timedelta(seconds=1))
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"].cleaned_data["date_from"], first_day)
        self.assertEqual(response.context["form"].cleaned_data["date_to"].day, calendar.monthrange(self.today.year, self.today.month)[1])
        totals = {item["currency"]: item for item in response.context["totals"]}
        self.assertEqual(totals["PEN"]["total"], Decimal("160"))
        self.assertEqual(totals["PEN"]["pos_total"], Decimal("50"))
        self.assertEqual(totals["USD"]["total"], Decimal("20"))

    def test_consolidated_invoice_does_not_double_count_ticket(self):
        ticket = self.document("NV", "50")
        self.pos(ticket)
        invoice = self.document(total="50")
        SalesDocumentSource.objects.create(source_document=ticket, target_document=invoice)
        response = self.client.get(self.url)
        self.assertEqual(response.context["totals"][0]["total"], Decimal("50"))
        self.assertEqual(response.context["totals"][0]["count"], 1)

    def test_all_requested_filters_and_inclusive_dates(self):
        doc = self.document(issue_date=timezone.make_aware(datetime.combine(self.today, time(23, 59, 59))))
        self.document(store=self.other_store)
        params = {"year": self.today.year, "date_from": self.today.isoformat(), "date_to": self.today.isoformat(),
                  "store": self.store.pk, "warehouse": self.warehouse.pk, "customer": self.customer.pk,
                  "seller": self.seller.pk, "payment_method": self.method.pk, "document_type": self.types["01"].pk,
                  "channel": "OTHER"}
        response = self.client.get(self.url, params)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["page_obj"].object_list), [doc])
        params["channel"] = "POS"
        self.assertFalse(self.client.get(self.url, params).context["totals"])

    def test_pos_credit_notes_reduce_the_pos_channel(self):
        ticket = self.document("NV", "50")
        self.pos(ticket)
        self.document("07", "10", reference_document=ticket)
        response = self.client.get(self.url, {"channel": "POS"})
        self.assertEqual(response.context["totals"][0]["pos_total"], Decimal("40"))
        self.assertEqual(response.context["totals"][0]["other_total"], Decimal("0"))
        self.assertEqual(response.context["totals"][0]["count"], 2)

    def test_invalid_filters_cannot_export_or_cross_company(self):
        for params in ({"date_from": "invalid"}, {"store": self.foreign_store.pk},
                       {"year": "invalid"}, {"year": 9999},
                       {"date_from": f"{self.today.year}-12-31", "date_to": f"{self.today.year}-01-01"}):
            response = self.client.get(self.url, {**params, "export": "xlsx"})
            self.assertEqual(response.status_code, 400)
            self.assertNotIn("Content-Disposition", response)

    def test_store_permissions_apply_to_rows_options_and_exports(self):
        user = get_user_model().objects.create_user(email="restricted@example.com", password="test")
        UserStore.objects.create(user=user, store=self.store)
        permission, _ = Permission.objects.get_or_create(code="read.sales.documents", defaults={"module": "sales.documents", "action_name": "read"})
        role, _ = Role.objects.get_or_create(name="SELLER")
        grant, _ = RolePermission.objects.get_or_create(role=role, permission=permission)
        self.client.force_login(user)
        session = self.client.session
        session["active_company_id"] = str(self.company.pk)
        session["active_store_id"] = str(self.store.pk)
        session.save()
        self.document()
        self.document(store=self.other_store, total="999")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["totals"][0]["total"], Decimal("118"))
        self.assertEqual(self.client.get(self.url, {"store": self.other_store.pk, "export": "xlsx"}).status_code, 400)
        grant.delete()
        self.assertEqual(self.client.get(self.url, {"export": "xlsx"}).status_code, 403)

    def test_excel_modes_reconcile_and_keep_text_as_text(self):
        doc = self.document(total="226", global_discount_amount=Decimal("10"), customer_legal_name="=1+1")
        for _ in range(2):
            SalesDocumentLine.objects.create(sales_document=doc, product=self.product, unit=self.unit,
                description="Producto", quantity=1, unit_price=100, subtotal=100, igv_amount=18,
                igv_rate=18, total=113, global_discount_amount=5)
        for include_lines, expected in (("", 1), ("on", 2)):
            headers = [HEADERS[i] for i in report_columns(include_lines)]
            total_index = headers.index("TOTAL")
            response = self.client.get(self.url, {"export": "xlsx", "include_lines": include_lines})
            self.assertEqual(response.status_code, 200)
            book = load_workbook(BytesIO(response.content))
            sheet = book["Registro de ventas"]
            self.assertEqual(sheet.max_row, expected + 2)
            self.assertEqual(sheet.max_column, len(headers))
            rows = list(sheet.iter_rows(min_row=2, max_row=expected + 1, values_only=True))
            self.assertEqual(sum(row[total_index] for row in rows), 226)
            self.assertEqual(sheet.cell(expected + 2, total_index + 1).value, 226)
            self.assertEqual(sheet.cell(2, headers.index("DENOMINACIÓN") + 1).data_type, "s")
            self.assertEqual(sheet.freeze_panes, "A2")

    def test_export_contains_all_pages(self):
        for _ in range(51):
            self.document()
        page = self.client.get(self.url)
        self.assertEqual(len(page.context["rows"]), 50)
        export = self.client.get(self.url, {"export": "xlsx", "page": 2})
        book = load_workbook(BytesIO(export.content))
        self.assertEqual(book["Registro de ventas"].max_row, 53)

    def test_footer_totals_cover_all_filtered_documents_in_both_modes(self):
        for _ in range(51):
            self.document()
        self.document("07", "18", taxable_amount=Decimal("10"), igv_total=Decimal("8"))
        self.document(total="999", currency="USD", store=self.other_store)
        for lines in ("", "on"):
            response = self.client.get(self.url, {"store": self.store.pk, "include_lines": lines, "page": 2})
            item = response.context["totals"][0]
            self.assertEqual(item["sum_taxable_amount"], Decimal("5090"))
            self.assertEqual(item["sum_igv_total"], Decimal("910"))
            self.assertEqual(item["total"], Decimal("6000"))
            self.assertContains(response, "Totales de las ventas filtradas")
            self.assertContains(response, "TOTAL PEN")
            self.assertNotContains(response, "TOTAL USD")

    def test_historical_period_export_keeps_filters_and_signed_lines(self):
        issued = timezone.make_aware(datetime(2024, 2, 29, 23, 59, 59))
        note = self.document("07", "18", issue_date=issued, store=self.other_store)
        self.document(total="999", issue_date=issued)
        params = {"year": 2024, "date_from": "2024-02-01", "date_to": "2024-02-29",
                  "store": self.other_store.pk, "include_lines": "on", "export": "xlsx"}
        response = self.client.get(self.url, params)
        self.assertEqual(response.status_code, 200)
        sheet = load_workbook(BytesIO(response.content))["Registro de ventas"]
        self.assertEqual(sheet.max_row, 3)
        self.assertEqual(sheet.cell(2, HEADERS.index("TOTAL") + 1).value, -18)
        self.assertEqual(sheet.cell(2, 1).value.date(), issued.date())

    def test_excel_totals_are_aligned_and_separate_currencies(self):
        self.document(total="118")
        self.document("07", "18", taxable_amount=Decimal("10"), igv_total=Decimal("8"))
        self.document(total="20", currency="USD")
        book = load_workbook(BytesIO(self.client.get(self.url, {"export": "xlsx"}).content))
        sheet = book["Registro de ventas"]
        headers = [cell.value for cell in sheet[1]]
        label = headers.index("TOTAL GRAVADA")
        pen, usd = sheet[sheet.max_row - 1], sheet[sheet.max_row]
        self.assertEqual(pen[label - 1].value, "TOTAL PEN")
        self.assertEqual(pen[label].value, 90)
        self.assertEqual(pen[headers.index("IGV")].value, 10)
        self.assertEqual(pen[headers.index("TOTAL")].value, 100)
        self.assertEqual(usd[label - 1].value, "TOTAL USD")
        self.assertEqual(usd[headers.index("TOTAL")].value, 20)
        self.assertEqual(sheet.auto_filter.ref.split(":")[1], f"{sheet.cell(1, len(headers)).column_letter}4")
        self.assertEqual(book["Resumen"]["A1"].value, "REPORTE DE VENTAS")

    def test_rejects_warehouse_from_another_selected_store(self):
        response = self.client.get(self.url, {"store": self.other_store.pk, "warehouse": self.warehouse.pk})
        self.assertEqual(response.status_code, 400)
        self.assertIn("warehouse", response.context["form"].errors)

    def test_requires_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
