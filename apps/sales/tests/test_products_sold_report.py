from datetime import datetime, time, timedelta
from decimal import Decimal
from io import BytesIO

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from apps.inventory.models import Product, Unit
from apps.pos.models import SalesDocumentSource
from apps.sales.models import SalesDocumentLine
from apps.users.models import Permission, Role, RolePermission, UserStore
from . import test_reports


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class ProductsSoldReportTests(TestCase):
    setUpTestData = classmethod(test_reports.SalesReportTests.setUpTestData.__func__)
    document = test_reports.SalesReportTests.document
    pos = test_reports.SalesReportTests.pos

    def setUp(self):
        test_reports.SalesReportTests.setUp(self)
        self.url = reverse("sales:products_sold_report")

    def line(self, document=None, **kwargs):
        values = dict(sales_document=document or self.document(), product=self.product,
                      unit=self.unit, description="Producto reporte", quantity=Decimal("2"), unit_price=10)
        values.update(kwargs)
        return SalesDocumentLine.objects.create(**values)

    def rows(self, **params):
        response = self.client.get(self.url, params)
        self.assertEqual(response.status_code, 200)
        return response.context["rows"]

    def detail(self, row, **params):
        response = self.client.get(self.url, {**params, "group": row["token"]})
        self.assertEqual(response.status_code, 200)
        return response

    def free_product(self):
        return Product.objects.create(company=self.company, sku="VARIOS-POS", name="Técnico",
                                      unit=self.unit, tracks_inventory=False, active=False)

    def priced_export(self, **params):
        response = self.client.get(self.url, {"export": "xlsx", "include_prices": "on", **params})
        self.assertEqual(response.status_code, 200)
        book = load_workbook(BytesIO(response.content))
        sheet = book["Productos vendidos"]
        values = list(sheet.values)
        return book, [dict(zip(values[0], row)) for row in values[1:]]

    def test_defaults_use_local_month_to_today(self):
        response = self.client.get(self.url)
        data = response.context["form"].cleaned_data
        self.assertEqual(data["date_from"], self.today.replace(day=1))
        self.assertEqual(data["date_to"], self.today)

    def test_product_accumulates_dates_documents_and_repeated_lines(self):
        first = self.document(issue_date=timezone.make_aware(datetime.combine(self.today.replace(day=1), time.min)))
        self.line(first, quantity=10)
        self.line(first, quantity=3)
        self.line(quantity=5)
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["quantity"], Decimal("18"))
        self.assertEqual(rows[0]["document_count"], 2)
        documents = list(self.detail(rows[0]).context["page_obj"])
        self.assertEqual(len(documents), 2)
        self.assertEqual(sum(row["quantity"] for row in documents), rows[0]["quantity"])
        self.assertEqual(next(row for row in documents if row["sales_document_id"] == first.pk)["quantity"], 13)

    def test_free_lines_normalize_spaces_case_and_stay_separate(self):
        free = self.free_product()
        for description in ("  Tornillo   rojo  ", "TORNILLO rojo", "Tornillo\trojo"):
            self.line(product=free, description=description)
        self.line(description="Tornillo rojo")
        rows = self.rows()
        self.assertEqual(len(rows), 2)
        manual = next(row for row in rows if not row["report_product"])
        self.assertEqual(manual["quantity"], 6)
        self.assertEqual(manual["sku"], "")
        self.assertEqual(manual["report_description"], "tornillo rojo")
        self.assertEqual(len(self.rows(line_type="free")), 1)
        self.assertEqual(len(self.rows(line_type="registered")), 1)

    def test_invalid_commercial_states_are_excluded(self):
        for status in ("VOIDED", "CANCELLED", "SUNAT_REJECTED", "DRAFT"):
            self.line(self.document(status=status), quantity=99)
        self.line(quantity=3)
        self.assertEqual(self.rows()[0]["quantity"], 3)

    def test_only_explicit_returns_reduce_quantities(self):
        original = self.document()
        self.line(original, quantity=10)
        for reason in ("06", "07"):
            self.line(self.document("07", reference_document=original, note_reason_code=reason), quantity=2)
        for reason in ("01", "02", "03", "04", "05", "08", "13", ""):
            self.line(self.document("07", reference_document=original, note_reason_code=reason), quantity=99)
        self.line(self.document("08", reference_document=original), quantity=99)
        row = self.rows()[0]
        self.assertEqual(row["quantity"], 6)
        self.assertEqual(row["document_count"], 3)
        self.assertEqual(sum(doc["quantity"] for doc in self.detail(row).context["page_obj"]), 6)

    def test_return_from_other_period_uses_note_issue_date(self):
        original = self.document(issue_date=timezone.now() - timedelta(days=400))
        self.line(original, quantity=10)
        self.line(self.document("07", reference_document=original, note_reason_code="07"), quantity=3)
        self.assertEqual(self.rows()[0]["quantity"], -3)

    def test_return_with_voided_or_foreign_reference_is_excluded(self):
        for original in (self.document(status="VOIDED"), self.document(store=self.foreign_store)):
            self.line(self.document("07", reference_document=original, note_reason_code="06"))
        self.assertEqual(self.rows(), [])

    def test_frozen_conversion_and_unconvertible_units_are_separate(self):
        box = Unit.objects.create(code="BOX-RPT", name="Caja")
        self.line(quantity=3, stock_quantity=3, conversion_factor=1)
        self.line(unit=box, quantity=2, conversion_factor=12, stock_quantity=24)
        self.line(unit=box, quantity=5, stock_quantity=0)
        rows = self.rows()
        self.assertEqual({row["report_unit"]: row["quantity"] for row in rows}, {self.unit.code: 27, box.code: 5})
        for row in rows:
            self.assertEqual(sum(doc["quantity"] for doc in self.detail(row).context["page_obj"]), row["quantity"])

    def test_free_lines_never_convert_with_technical_product_factor(self):
        free = self.free_product()
        box = Unit.objects.create(code="BOX-FREE", name="Caja libre")
        self.line(product=free, quantity=2)
        self.line(product=free, unit=box, quantity=3, conversion_factor=12, stock_quantity=36)
        self.assertEqual(len(self.rows()), 2)

    def test_fractional_frozen_conversion_respects_storage_precision(self):
        box = Unit.objects.create(code="FRACTION", name="Fracción")
        self.line(unit=box, quantity=Decimal("1.3333"), conversion_factor=Decimal("0.333333"),
                  stock_quantity=Decimal("0.444433"))
        row = self.rows()[0]
        self.assertEqual(row["report_unit"], self.unit.code)
        self.assertEqual(row["quantity"], Decimal("0.444433"))

    def test_spanish_case_normalization_keeps_accents(self):
        free = self.free_product()
        self.line(product=free, description="  PIÑÓN  ÁZUL ")
        self.line(product=free, description="piñón ázul")
        self.line(product=free, description="pinon azul")
        rows = self.rows(line_type="free")
        self.assertEqual(len(rows), 2)
        self.assertEqual(next(row["quantity"] for row in rows if row["report_description"] == "piñón ázul"), 4)

    def test_inclusive_dates_search_and_store_warehouse_filters(self):
        target = self.document(issue_date=timezone.make_aware(datetime.combine(self.today, time(23, 59, 59))))
        self.line(target, quantity=7)
        self.line(self.document(store=self.other_store), quantity=99)
        self.line(self.document(issue_date=target.issue_date - timedelta(days=1)), quantity=99)
        params = dict(date_from=self.today.isoformat(), date_to=self.today.isoformat(), store=self.store.pk,
                      warehouse=self.warehouse.pk, search=self.product.sku)
        self.assertEqual(self.rows(**params)[0]["quantity"], 7)
        self.assertEqual(self.rows(search="missing"), [])

    def test_invalid_filters_reject_summary_detail_and_export(self):
        for params in ({"date_from": "invalid"}, {"date_to": "9999-12-31"},
                       {"store": self.foreign_store.pk}, {"store": self.other_store.pk, "warehouse": self.warehouse.pk},
                       {"date_from": "2024-01-01", "date_to": "2026-01-01"},
                       {"date_from": "2026-02-01", "date_to": "2026-01-01"}, {"line_type": "unknown"}):
            for extra in ({}, {"export": "xlsx"}, {"group": "bad"}):
                self.assertEqual(self.client.get(self.url, {**params, **extra}).status_code, 400)

    def test_multi_company_scope_and_group_tampering(self):
        self.line(quantity=7)
        self.line(self.document(store=self.foreign_store), quantity=99)
        # Even malformed cross-company product references are not exposed.
        foreign = Product.objects.create(company=self.foreign_company, sku="FOREIGN", name="Privado", unit=self.unit)
        self.line(product=foreign, quantity=99)
        row = self.rows()[0]
        self.assertEqual(row["quantity"], 7)
        self.assertEqual(self.client.get(self.url, {"group": row["token"] + "bad"}).status_code, 404)
        session = self.client.session
        session["active_company_id"] = str(self.foreign_company.pk)
        session["active_store_id"] = str(self.foreign_store.pk)
        session.save()
        self.assertEqual(self.client.get(self.url, {"group": row["token"]}).status_code, 404)

    def test_permissions_cover_summary_detail_and_export(self):
        self.line()
        self.line(self.document(store=self.other_store), quantity=99)
        row = self.rows()[0]
        user = get_user_model().objects.create_user(email="products-reader@example.com", password="test")
        UserStore.objects.create(user=user, store=self.store)
        permission, _ = Permission.objects.get_or_create(code="read.sales.documents", defaults={"module": "sales.documents", "action_name": "read"})
        role, _ = Role.objects.get_or_create(name="SELLER")
        grant, _ = RolePermission.objects.get_or_create(role=role, permission=permission)
        self.client.force_login(user)
        session = self.client.session
        session["active_company_id"] = str(self.company.pk)
        session["active_store_id"] = str(self.store.pk)
        session.save()
        self.assertEqual(self.rows()[0]["quantity"], 2)
        self.assertEqual(self.detail(row).context["page_obj"].paginator.count, 1)
        self.assertEqual(self.client.get(self.url, {"export": "xlsx"}).status_code, 200)
        for extra in ({}, {"group": row["token"]}, {"export": "xlsx"}):
            self.assertEqual(self.client.get(self.url, {**extra, "store": self.other_store.pk}).status_code, 400)
        grant.delete()
        for params in ({}, {"group": row["token"]}, {"export": "xlsx"}):
            self.assertEqual(self.client.get(self.url, params).status_code, 403)

    def test_summary_detail_and_excel_reconcile_and_text_is_safe(self):
        free = self.free_product()
        self.line(product=free, description="=1+1", quantity=7)
        self.line(quantity=5)
        rows = self.rows()
        response = self.client.get(self.url, {"export": "xlsx"})
        sheet = load_workbook(BytesIO(response.content))["Productos vendidos"]
        self.assertEqual(sheet.max_row, 3)
        self.assertEqual(sum(row[5] for row in list(sheet.values)[1:]), sum(row["quantity"] for row in rows))
        self.assertEqual(sheet.cell(2, 3).data_type, "s")
        for row in rows:
            self.assertEqual(sum(doc["quantity"] for doc in self.detail(row).context["page_obj"]), row["quantity"])

    def test_server_pagination_and_lazy_document_loading(self):
        free = self.free_product()
        for index in range(55):
            self.line(product=free, description=f"Artículo {index:03}")
        with CaptureQueriesContext(connection) as captured:
            response = self.client.get(self.url)
        self.assertEqual(len(response.context["rows"]), 50)
        self.assertEqual(response.context["page_obj"].paginator.count, 55)
        # No document instances, payment histories or line prefetches on summary.
        self.assertFalse(any('FROM "sales_payments"' in query["sql"] for query in captured))
        self.assertFalse(any('SELECT "sales_documents".' in query["sql"] for query in captured))
        self.assertEqual(len(self.rows(page=2)), 5)
        sheet = load_workbook(BytesIO(self.client.get(self.url, {"page": 2, "export": "xlsx"}).content))["Productos vendidos"]
        self.assertEqual(sheet.max_row, 56)

    def test_detail_paginates_documents(self):
        for _ in range(55):
            self.line()
        row = self.rows()[0]
        response = self.detail(row, page=2)
        self.assertEqual(len(response.context["page_obj"]), 5)
        self.assertEqual(response.context["page_obj"].paginator.count, 55)

    def test_pos_consolidation_does_not_duplicate_quantity(self):
        ticket = self.document("NV")
        self.line(ticket, quantity=4)
        invoice = self.document("01")
        self.line(invoice, quantity=4)
        SalesDocumentSource.objects.create(source_document=ticket, target_document=invoice)
        self.assertEqual(self.rows()[0]["quantity"], 4)

    def test_requires_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_product_picker_filters_exact_id_and_preserves_selection(self):
        self.line(quantity=3)
        second = Product.objects.create(company=self.company, sku="RPT-2", name="Producto reporte adicional", unit=self.unit)
        self.line(product=second, quantity=9)
        response = self.client.get(self.url, {"search": str(self.product.pk)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["rows"]), 1)
        self.assertEqual(response.context["rows"][0]["quantity"], 3)
        self.assertContains(response, 'id="id_search"')
        self.assertContains(response, 'product-picker.js')
        self.assertContains(response, f'{self.product.sku} | {self.product.name}')
        self.assertContains(response, 'css/components/alerts.css')
        self.assertContains(response, '<details class="alert alert-info">')
        _, exported = self.priced_export(search=str(self.product.pk))
        self.assertEqual(len(exported), 1)
        self.assertEqual(exported[0]["Cantidad neta"], 3)

    def test_product_picker_rejects_foreign_or_technical_product(self):
        foreign = Product.objects.create(company=self.foreign_company, sku="PICKER-PRIVATE", name="Privado", unit=self.unit)
        for product in (foreign, self.free_product()):
            response = self.client.get(self.url, {"search": str(product.pk), "export": "xlsx"})
            self.assertEqual(response.status_code, 400)
            self.assertIn("search", response.context["form"].errors)
            self.assertNotContains(response, "PICKER-PRIVATE", status_code=400)

    def test_product_picker_accepts_inactive_historical_product_and_free_text(self):
        self.product.active = False
        self.product.save(update_fields=["active"])
        self.line(quantity=3)
        self.line(product=self.free_product(), description="Codo especial", quantity=4)
        self.assertEqual(self.rows(search=str(self.product.pk))[0]["quantity"], 3)
        self.assertEqual(self.rows(search="Codo especial")[0]["quantity"], 4)

    def test_product_picker_filters_exact_id_and_preserves_selection(self):
        self.line(quantity=3)
        second = Product.objects.create(company=self.company, sku="RPT-2", name="Producto reporte adicional", unit=self.unit)
        self.line(product=second, quantity=9)
        response = self.client.get(self.url, {"search": str(self.product.pk)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["rows"]), 1)
        self.assertEqual(response.context["rows"][0]["quantity"], 3)
        self.assertContains(response, 'id="id_search"')
        self.assertContains(response, 'product-picker.js')
        self.assertContains(response, f'{self.product.sku} | {self.product.name}')
        self.assertContains(response, 'css/components/alerts.css')
        self.assertContains(response, '<details class="alert alert-info">')
        _, exported = self.priced_export(search=str(self.product.pk))
        self.assertEqual(len(exported), 1)
        self.assertEqual(exported[0]["Cantidad neta"], 3)

    def test_product_picker_rejects_foreign_or_technical_product(self):
        foreign = Product.objects.create(company=self.foreign_company, sku="PICKER-PRIVATE", name="Privado", unit=self.unit)
        for product in (foreign, self.free_product()):
            response = self.client.get(self.url, {"search": str(product.pk), "export": "xlsx"})
            self.assertEqual(response.status_code, 400)
            self.assertIn("search", response.context["form"].errors)
            self.assertNotContains(response, "PICKER-PRIVATE", status_code=400)

    def test_product_picker_accepts_inactive_historical_product_and_free_text(self):
        self.product.active = False
        self.product.save(update_fields=["active"])
        self.line(quantity=3)
        self.line(product=self.free_product(), description="Codo especial", quantity=4)
        self.assertEqual(self.rows(search=str(self.product.pk))[0]["quantity"], 3)
        self.assertEqual(self.rows(search="Codo especial")[0]["quantity"], 4)

    def test_priced_excel_groups_same_product_price_across_documents(self):
        self.line(quantity=1, unit_price=2, tax_type="20", total=2)
        self.line(quantity=2, unit_price=Decimal("1.50"), tax_type="20", total=3)
        self.line(quantity=1, unit_price=2, tax_type="20", total=2)
        book, rows = self.priced_export()
        self.assertEqual(len(rows), 2)
        by_price = {row["P. Venta (incl. IGV)"]: row for row in rows}
        self.assertEqual(by_price[2]["Cantidad neta"], 2)
        self.assertEqual(by_price[2]["Total vendido"], 4)
        self.assertEqual(by_price[2]["Documentos"], 2)
        self.assertEqual(by_price[1.5]["Cantidad neta"], 2)
        self.assertEqual(by_price[1.5]["Total vendido"], 3)
        self.assertEqual(sum(row["Cantidad en unidad del resumen"] for row in rows), self.rows()[0]["quantity"])
        self.assertEqual(book["Productos vendidos"].freeze_panes, "A2")

    def test_document_detail_separates_prices_and_sums_repeated_price(self):
        document = self.document()
        self.line(document, quantity=1, unit_price=2, tax_type="20", total=2)
        self.line(document, quantity=2, unit_price=Decimal("1.5"), tax_type="20", total=3)
        self.line(document, quantity=1, unit_price=2, tax_type="20", total=2)
        row = self.rows()[0]
        response = self.detail(row)
        detail = list(response.context["page_obj"])
        self.assertEqual(row["document_count"], 1)
        self.assertEqual(len(detail), 2)
        self.assertEqual({item["sale_price"]: item["sale_quantity"] for item in detail}, {Decimal("1.5"): 2, Decimal("2"): 2})
        self.assertEqual(sum(item["quantity"] for item in detail), row["quantity"])
        self.assertEqual(sum(item["sale_total"] for item in detail), 7)
        self.assertContains(response, "P. Venta")

    def test_prices_include_igv_at_document_display_precision(self):
        self.line(quantity=1, unit_price=Decimal("1.694915"), igv_rate=18, total=2)
        self.line(quantity=1, unit_price=Decimal("1.271186"), igv_rate=18, total=Decimal("1.5"))
        self.line(quantity=1, unit_price=Decimal("1.2345"), tax_type="20", igv_rate=18, total=Decimal("1.23"))
        self.line(quantity=1, unit_price=Decimal("1.2346"), tax_type="20", total=Decimal("1.23"))
        _, rows = self.priced_export()
        self.assertEqual({row["P. Venta (incl. IGV)"] for row in rows}, {2, 1.5, 1.2345, 1.2346})

    def test_priced_export_preserves_commercial_units_and_base_reconciliation(self):
        box = Unit.objects.create(code="PBOX", name="Caja")
        self.line(quantity=2, unit_price=1, tax_type="20", total=2, stock_quantity=2)
        self.line(unit=box, quantity=2, conversion_factor=12, stock_quantity=24,
                  unit_price=12, tax_type="20", total=24)
        _, rows = self.priced_export()
        self.assertEqual(len(rows), 2)
        by_unit = {row["Unidad de venta"]: row for row in rows}
        self.assertEqual(by_unit[box.code]["P. Venta (incl. IGV)"], 12)
        self.assertEqual(by_unit[box.code]["Cantidad neta"], 2)
        self.assertEqual(by_unit[box.code]["Cantidad en unidad del resumen"], 24)
        self.assertEqual(sum(row["Cantidad en unidad del resumen"] for row in rows), 26)
        detail = list(self.detail(self.rows()[0]).context["page_obj"])
        self.assertEqual(sum(item["sale_total"] for item in detail), sum(row["Total vendido"] for row in rows))

    def test_priced_export_separates_currencies_and_preserves_discounts(self):
        self.line(quantity=2, unit_price=2, tax_type="20", total=3, discount_amount=1)
        self.line(self.document(currency="USD"), quantity=1, unit_price=2, tax_type="20", total=2)
        _, rows = self.priced_export()
        self.assertEqual(len(rows), 2)
        by_currency = {row["Moneda"]: row for row in rows}
        self.assertEqual(by_currency["PEN"]["P. Venta (incl. IGV)"], 2)
        self.assertEqual(by_currency["PEN"]["Total vendido"], 3)
        self.assertEqual(by_currency["USD"]["Total vendido"], 2)

    def test_priced_export_free_lines_at_end_normalized_by_price_and_safe_text(self):
        free = self.free_product()
        self.line(product=free, description="=1+1", quantity=1, unit_price=2, tax_type="20", total=2)
        self.line(product=free, description=" =1+1 ", quantity=2, unit_price=2, tax_type="20", total=4)
        self.line(product=free, description="=1+1", quantity=1, unit_price=3, tax_type="20", total=3)
        self.line(quantity=1, unit_price=2, tax_type="20", total=2)
        book, rows = self.priced_export()
        self.assertEqual([row["Tipo"] for row in rows], ["Registrado", "Línea libre", "Línea libre"])
        self.assertEqual(rows[1]["Cantidad neta"], 3)
        self.assertEqual(rows[1]["Total vendido"], 6)
        self.assertEqual(rows[2]["P. Venta (incl. IGV)"], 3)
        self.assertEqual(book["Productos vendidos"].cell(3, 3).data_type, "s")

    def test_priced_return_reduces_quantity_and_amount_but_monetary_note_does_not(self):
        original = self.document()
        self.line(original, quantity=4, unit_price=2, tax_type="20", total=8)
        self.line(self.document("07", reference_document=original, note_reason_code="07"),
                  quantity=1, unit_price=2, tax_type="20", total=2)
        self.line(self.document("07", reference_document=original, note_reason_code="04"),
                  quantity=4, unit_price=2, tax_type="20", total=1)
        self.line(self.document(status="VOIDED"), quantity=99, unit_price=2, tax_type="20", total=198)
        _, rows = self.priced_export()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Cantidad neta"], 3)
        self.assertEqual(rows[0]["Total vendido"], 6)
        self.assertEqual(rows[0]["Documentos"], 2)

    def test_priced_export_is_optional_scoped_and_includes_all_price_groups(self):
        document = self.document()
        for price in range(1, 56):
            self.line(document, quantity=1, unit_price=price, tax_type="20", total=price)
        self.line(self.document(store=self.foreign_store), unit_price=999, tax_type="20", total=1998)
        _, rows = self.priced_export(page=2, store=self.store.pk, search=self.product.sku)
        self.assertEqual(len(rows), 55)
        self.assertEqual(sum(row["Total vendido"] for row in rows), sum(range(1, 56)))
        default = load_workbook(BytesIO(self.client.get(self.url, {"export": "xlsx"}).content))["Productos vendidos"]
        self.assertEqual(default.max_row, 2)
        self.assertNotIn("P. Venta (incl. IGV)", [cell.value for cell in default[1]])
        response = self.client.get(self.url, {"include_prices": "on"})
        self.assertEqual(len(response.context["rows"]), 1)
        self.assertContains(response, 'type="checkbox"')
        self.assertEqual(self.client.get(self.url, {"include_prices": "on", "export": "xlsx", "store": self.foreign_store.pk}).status_code, 400)
