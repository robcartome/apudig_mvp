from datetime import date
from decimal import Decimal
from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.templatetags.static import static
from django.test import Client, TestCase
from django.urls import reverse
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.companies.models import Company, CompanyOperationalSettings, Store
from apps.inventory.models import Product, ProductUnit, Unit, Warehouse
from apps.partners.models import DocumentType, Supplier
from apps.purchases.models import PendingPurchaseOriginalDeletion, PurchaseAttachment, PurchaseCategory, PurchaseDocument
from apps.purchases.selectors import search_purchase_documents
from apps.sales.models import PaymentMethod
from apps.users.models import Role, UserRole


class PurchaseDocumentViewTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.company = Company.objects.create(name="Empresa vistas compras", ruc="20611111111")
        self.store = Store.objects.create(company=self.company, name="Principal")
        self.other_store = Store.objects.create(company=self.company, name="Secundaria")
        self.warehouse = Warehouse.objects.create(store=self.store, name="Almacén principal")
        self.other_warehouse = Warehouse.objects.create(store=self.other_store, name="Almacén secundario")
        self.supplier = Supplier.objects.create(company=self.company, name="Proveedor vista", document_number="20622222222")
        self.document_type = DocumentType.objects.create(code="FC-V", name="Factura compra vista", category="BILLING")
        self.unit = Unit.objects.create(code="UCV", name="Unidad compras vista")
        self.product = Product.objects.create(company=self.company, name="Producto vista", sku="PCV-1", unit=self.unit)
        self.user = get_user_model().objects.create_user(email="compras@example.com", password="testpass")
        admin, _ = Role.objects.get_or_create(name="ADMIN")
        UserRole.objects.create(user=self.user, role=admin, company=self.company)
        self.client.login(username="compras@example.com", password="testpass")
        session = self.client.session
        session["active_company_id"] = str(self.company.pk)
        session["active_store_id"] = str(self.store.pk)
        session.save()

    def payload(self):
        return {
            "supplier": str(self.supplier.pk), "document_type": str(self.document_type.pk), "series": "F001", "number": "99", "issue_date": date(2026, 9, 1).isoformat(), "currency": "PEN", "exchange_rate": "1",
            "update_purchase_prices": "on",
            "lines-TOTAL_FORMS": "1", "lines-INITIAL_FORMS": "0", "lines-MIN_NUM_FORMS": "1", "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.product.pk), "lines-0-description": "Producto facturado", "lines-0-unit": str(self.unit.pk), "lines-0-quantity": "2", "lines-0-unit_price": "10", "lines-0-discount_amount": "0", "lines-0-tax_type": "10", "lines-0-igv_rate": "18", "lines-0-update_purchase_price": "on",
        }

    def test_purchase_form_saves_optimized_image_and_private_original(self):
        from PIL import Image

        with TemporaryDirectory() as directory, self.settings(PURCHASE_ORIGINALS_ROOT=directory, PURCHASE_ORIGINALS_R2_BUCKET=""):
            image = BytesIO()
            Image.new("RGB", (32, 24), "white").save(image, format="PNG")
            data = self.payload()
            data["original_image"] = SimpleUploadedFile("factura.png", image.getvalue(), content_type="image/png")
            with patch("apps.purchases.group_registration.original_allowed", return_value=True):
                response = self.client.post(reverse("purchases:document_create"), data)
            self.assertEqual(response.status_code, 302)
            document = PurchaseDocument.objects.get(company=self.company)
            attachment = document.originals.get(kind="IMG")
            self.assertEqual(attachment.content_type, "image/webp")
            self.assertTrue(attachment.storage_key.startswith(str(self.company.pk)))
            from apps.purchases.originals import storage_for_key
            storage, key = storage_for_key(attachment.storage_key)
            with storage.open(key, "rb") as original:
                self.assertEqual(Image.open(original).format, "WEBP")

    def test_purchase_form_rejects_upload_without_permission(self):
        data = self.payload()
        data["original_pdf"] = SimpleUploadedFile("factura.pdf", b"%PDF-1.4\n%%EOF")
        with patch("apps.purchases.group_registration.original_allowed", return_value=False):
            response = self.client.post(reverse("purchases:document_create"), data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No tienes permiso para subir originales")
        self.assertFalse(PurchaseDocument.objects.filter(company=self.company).exists())

    def test_admin_can_attach_to_existing_draft_and_delete_r2_original(self):
        with self.settings(
            PURCHASE_ORIGINALS_R2_BUCKET="private-purchases", R2_BUCKET_NAME="public-products",
            R2_ACCOUNT_ID="1" * 32, R2_ACCESS_KEY_ID="test", R2_SECRET_ACCESS_KEY="test",
        ), patch("boto3.client") as factory:
            new_url = reverse("purchases:document_create")
            self.assertContains(self.client.get(new_url), 'name="original_pdf"')
            self.assertEqual(self.client.post(new_url, self.payload()).status_code, 302)
            document = PurchaseDocument.objects.get(company=self.company)
            edit_url = reverse("purchases:document_edit", args=[document.pk])
            self.assertContains(self.client.get(edit_url), 'name="original_pdf"')
            data = self.payload()
            data["lines-INITIAL_FORMS"] = "1"
            data["original_pdf"] = SimpleUploadedFile("factura.pdf", b"%PDF-1.4\n%%EOF")
            self.assertEqual(self.client.post(edit_url, data).status_code, 302)
            stored = document.originals.get()
            delete_url = reverse("purchases:document_delete", args=[document.pk])
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self.client.post(delete_url).status_code, 302)
                factory.return_value.delete_object.assert_not_called()
            factory.return_value.delete_object.assert_called_once_with(
                Bucket="private-purchases", Key=stored.storage_key.removeprefix("r2-private/"),
            )
            self.assertFalse(PurchaseDocument.objects.filter(pk=document.pk).exists())
            self.assertFalse(PendingPurchaseOriginalDeletion.objects.exists())

    def test_purchase_original_uses_private_bucket_and_company_path(self):
        with self.settings(
            PURCHASE_ORIGINALS_R2_BUCKET="private-purchases", R2_BUCKET_NAME="public-products",
            R2_ACCOUNT_ID="1" * 32, R2_ACCESS_KEY_ID="test", R2_SECRET_ACCESS_KEY="test",
        ):
            data = self.payload()
            data["original_pdf"] = SimpleUploadedFile("factura.pdf", b"%PDF-1.4\n%%EOF")
            with patch("apps.purchases.group_registration.original_allowed", return_value=True), patch("boto3.client") as factory:
                response = self.client.post(reverse("purchases:document_create"), data)
            self.assertEqual(response.status_code, 302)
            attachment = PurchaseDocument.objects.get(company=self.company).originals.get(kind="PDF")
            self.assertTrue(attachment.storage_key.startswith(f"r2-private/purchases/{self.company.pk}/"))
            args, _ = factory.return_value.upload_fileobj.call_args
            self.assertEqual(args[1], "private-purchases")
            self.assertTrue(args[2].startswith(f"purchases/{self.company.pk}/"))

    def test_create_detail_register_cycle_without_inventory(self):
        response = self.client.post(reverse("purchases:document_create"), self.payload())
        if response.status_code == 200:
            self.fail((response.context["form"].errors, response.context["formset"].errors))
        document = PurchaseDocument.objects.get()
        self.assertRedirects(response, reverse("purchases:document_list"), fetch_redirect_response=False)
        self.assertFalse(document.register_inventory_movement)
        response = self.client.post(reverse("purchases:document_register", args=[document.pk]))
        self.assertRedirects(response, reverse("purchases:document_list"), fetch_redirect_response=False)
        document.refresh_from_db()
        self.assertEqual(document.document_status, "REGISTERED")
        response = self.client.get(
            reverse("purchases:document_detail", args=[document.pk])
        )
        self.assertContains(response, "Anular compra")
        self.assertContains(response, "¿Anular toda la compra?")
        response = self.client.get(
            reverse("purchases:document_list"), {"show_all_dates": "1"}
        )
        self.assertContains(response, 'title="Anular compra"', html=False)

    def test_edit_populates_dates_and_product_code(self):
        self.client.post(reverse("purchases:document_create"), self.payload())
        document = PurchaseDocument.objects.get()

        response = self.client.get(reverse("purchases:document_edit", args=[document.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            (
                f'<a href="{reverse("purchases:document_list")}" '
                'class="btn btn-outline-secondary">'
                '<i class="ti ti-x me-1"></i>Cancelar</a>'
            ),
            html=True,
        )
        self.assertContains(response, 'value="2026-09-01"', html=False)
        self.assertContains(response, f"{self.product.sku} | {self.product.name}")

    def test_cash_condition_sets_same_day_due_date_without_marking_unregistered_payment_as_paid(self):
        cash = PaymentMethod.objects.create(company=self.company, name="Contado", is_cash=True)
        payload = self.payload()
        payload.update({"number": "102", "payment_method": str(cash.pk), "due_date": "2026-09-20"})

        response = self.client.post(reverse("purchases:document_create"), payload)

        self.assertRedirects(response, reverse("purchases:document_list"), fetch_redirect_response=False)
        document = PurchaseDocument.objects.get(number="102")
        self.assertEqual(document.due_date, document.issue_date)
        self.assertEqual(document.payment_status, "UNPAID")

    def test_credit_condition_requires_due_date_and_preserves_foreign_currency_rate(self):
        credit = PaymentMethod.objects.create(
            company=self.company, name="Credito 30 dias", is_credit=True, immediate_payment=False,
        )
        payload = self.payload()
        payload.update({
            "number": "103", "payment_method": str(credit.pk), "due_date": "",
            "currency": "USD", "exchange_rate": "3.75",
        })
        response = self.client.post(reverse("purchases:document_create"), payload)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "fecha de vencimiento")

        payload["due_date"] = "2026-10-01"
        response = self.client.post(reverse("purchases:document_create"), payload)
        self.assertRedirects(response, reverse("purchases:document_list"), fetch_redirect_response=False)
        document = PurchaseDocument.objects.get(number="103")
        self.assertEqual(document.currency, "USD")
        self.assertEqual(document.exchange_rate, Decimal("3.750000"))

    def test_due_date_without_condition_is_rejected_for_purchases_and_expenses(self):
        for route in ("document_create", "expense_create"):
            with self.subTest(route=route):
                payload = self.payload()
                payload["due_date"] = "2026-10-01"
                response = self.client.post(reverse(f"purchases:{route}"), payload)
                self.assertEqual(response.status_code, 200)
                self.assertIn("payment_method", response.context["form"].errors)
        self.assertFalse(PurchaseDocument.objects.exists())

    def test_expense_credit_requires_due_date_and_cash_remains_unpaid(self):
        category = PurchaseCategory.objects.create(company=self.company, code="SERV", name="Servicios")
        credit = PaymentMethod.objects.create(
            company=self.company, name="Pago diferido", is_credit=True, immediate_payment=False,
        )
        cash = PaymentMethod.objects.create(company=self.company, name="Contado", is_cash=True)
        payload = self.payload()
        payload.update({
            "lines-0-product": "", "lines-0-unit": "",
            "lines-0-purchase_category": str(category.pk),
            "payment_method": str(credit.pk),
        })
        response = self.client.post(reverse("purchases:expense_create"), payload)
        self.assertIn("due_date", response.context["form"].errors)
        payload["due_date"] = "2026-08-31"
        response = self.client.post(reverse("purchases:expense_create"), payload)
        self.assertIn("due_date", response.context["form"].errors)
        payload["due_date"] = "2026-10-01"
        response = self.client.post(reverse("purchases:expense_create"), payload)
        self.assertEqual(response.status_code, 302)
        document = PurchaseDocument.objects.get()
        self.assertEqual(document.due_date.isoformat(), "2026-10-01")
        self.assertEqual(document.payment_status, "UNPAID")
        payload.update(payment_method=str(cash.pk), number="100")
        response = self.client.post(reverse("purchases:expense_create"), payload)
        self.assertEqual(response.status_code, 302)
        document = PurchaseDocument.objects.get(number="100")
        self.assertEqual(document.due_date, document.issue_date)
        self.assertEqual(document.payment_status, "UNPAID")

    def test_expense_form_shares_scoped_payment_term_controls(self):
        local = PaymentMethod.objects.create(company=self.company, name="Condición local", is_credit=True)
        other_company = Company.objects.create(name="Otra empresa", ruc="20611111999")
        other = PaymentMethod.objects.create(company=other_company, name="Condición ajena", is_credit=True)
        response = self.client.get(reverse("purchases:expense_create"))
        self.assertContains(response, 'id="due-date-field"')
        self.assertContains(response, static("js/purchases/payment-terms.js"))
        self.assertEqual(response.context["payment_methods"], [{"id": str(local.pk), "requires_due_date": True}])
        self.assertNotContains(response, str(other.pk))

    def test_detail_is_isolated_by_active_store(self):
        response = self.client.post(reverse("purchases:document_create"), self.payload())
        if response.status_code == 200:
            self.fail((response.context["form"].errors, response.context["formset"].errors))
        document = PurchaseDocument.objects.get()
        session = self.client.session
        session["active_store_id"] = str(self.other_store.pk)
        session.save()
        self.assertEqual(self.client.get(reverse("purchases:document_detail", args=[document.pk])).status_code, 404)

    def test_detail_labels_draft_cancellation_as_discarding_the_draft(self):
        self.client.post(reverse("purchases:document_create"), self.payload())
        document = PurchaseDocument.objects.get()

        response = self.client.get(
            reverse("purchases:document_detail", args=[document.pk])
        )

        self.assertContains(response, "Descartar borrador")
        self.assertContains(response, "La operación quedará cancelada")

    def test_list_and_preview_include_purchase_document_details(self):
        self.client.post(reverse("purchases:document_create"), self.payload())
        document = PurchaseDocument.objects.get()

        response = self.client.get(reverse("purchases:document_list"))
        today = timezone.localdate()
        self.assertEqual(
            response.context["date_from"], today.replace(day=1).isoformat()
        )
        self.assertEqual(response.context["date_to"][:7], today.strftime("%Y-%m"))
        # The fixture bill has a fixed issue date, outside the default month.
        response = self.client.get(reverse("purchases:document_list"), {"show_all_dates": "1"})
        self.assertContains(response, "Fecha de creación")
        self.assertContains(response, "Fecha de emisión")
        self.assertContains(response, "Fecha de vencimiento")
        self.assertContains(response, "Estado de pago")
        self.assertContains(response, "Recepci")
        self.assertContains(response, "ACCIONES")
        self.assertContains(response, reverse("purchases:document_preview", args=[document.pk]))
        self.assertContains(response, reverse("purchases:document_edit", args=[document.pk]))
        self.assertContains(response, reverse("purchases:document_register", args=[document.pk]))
        self.assertContains(response, reverse("purchases:document_delete", args=[document.pk]))
        self.assertContains(response, "se actualizará el precio de compra")
        self.assertNotContains(response, reverse("purchases:payment_create", args=[document.pk]))
        self.assertNotContains(response, reverse("purchases:document_cancel", args=[document.pk]))

        response = self.client.get(reverse("purchases:document_preview", args=[document.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.supplier.name)
        self.assertContains(response, self.product.name)

    def test_detail_and_preview_show_only_active_originals_to_readers(self):
        self.client.post(reverse("purchases:document_create"), self.payload())
        document = PurchaseDocument.objects.get()
        active = PurchaseAttachment.objects.create(
            document=document, kind="PDF", original_name="factura-visible.pdf", storage_key="visible.pdf",
            content_type="application/pdf", size=10, sha256="a" * 64,
        )
        PurchaseAttachment.objects.create(
            document=document, kind="XML", original_name="original-retirado.xml", storage_key="retirado.xml",
            content_type="application/xml", size=10, sha256="b" * 64, removed_at=timezone.now(),
        )
        download = reverse("purchases:original_download", args=[document.pk, active.pk])
        for name in ("purchases:document_detail", "purchases:document_preview"):
            url = reverse(name, args=[document.pk])
            response = self.client.get(url)
            self.assertContains(response, "factura-visible.pdf")
            self.assertContains(response, download)
            self.assertContains(response, "Sin adjuntar")
            self.assertNotContains(response, "original-retirado.xml")
            with patch("apps.purchases.group_registration.original_allowed", side_effect=lambda user, store, action: action == "create"):
                restricted = self.client.get(url)
            self.assertContains(restricted, "Adjuntar archivos")
            self.assertNotContains(restricted, "factura-visible.pdf")
            self.assertNotContains(restricted, download)

    def test_list_can_remove_default_date_filter(self):
        response = self.client.get(
            reverse("purchases:document_list"), {"show_all_dates": "1"}
        )

        self.assertEqual(response.context["date_from"], "")
        self.assertEqual(response.context["date_to"], "")
        self.assertEqual(response.context["list_filters"]["date_from"], "")
        self.assertEqual(response.context["list_filters"]["date_to"], "")

    def test_list_applies_document_filters_uses_80_rows_and_totals(self):
        self.client.post(reverse("purchases:document_create"), self.payload())
        document = PurchaseDocument.objects.get()
        created_date = timezone.localtime(document.created_at).date().isoformat()

        response = self.client.get(reverse("purchases:document_list"), {
            "date_from": "2026-09-01",
            "date_to": "2026-09-30",
            "series": "F001",
            "number": "99",
            "supplier": "20622222222",
            "created_from": created_date,
            "created_to": created_date,
            "payment_status": "UNPAID",
            "total_min": "1",
            "total_max": "999",
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page_obj"].paginator.per_page, 80)
        self.assertEqual(response.context["page_obj"].paginator.count, 1)
        self.assertTrue(response.context["advanced_filters_active"])
        self.assertEqual(
            response.context["filtered_totals"],
            [{"currency": "PEN", "amount": document.total}],
        )
        self.assertContains(response, "Total filtrado (no incluye cancelados)")
        self.assertContains(response, "js-table-scroll-top")
        self.assertContains(response, 'id="purchaseAdvancedFilters"', html=False)

    def test_search_purchase_documents_filters_by_selected_supplier_id(self):
        other_supplier = Supplier.objects.create(
            company=self.company,
            name="Proveedor vista alterno",
            document_number="20633333333",
        )
        expected = PurchaseDocument.objects.create(
            company=self.company, store=self.store, supplier=self.supplier,
            document_type=self.document_type,
            supplier_document_number=self.supplier.document_number,
            supplier_name=self.supplier.name, series="F001", number="99",
            issue_date=date(2026, 9, 1),
        )
        PurchaseDocument.objects.create(
            company=self.company, store=self.store, supplier=other_supplier,
            document_type=self.document_type,
            supplier_document_number=other_supplier.document_number,
            supplier_name=other_supplier.name, series="F001", number="100",
            issue_date=date(2026, 9, 1),
        )

        results = search_purchase_documents(
            self.company.pk, self.store.pk, supplier_id=self.supplier.pk
        )

        self.assertEqual(list(results), [expected])

    def test_anonymous_list_redirects_to_login(self):
        self.client.logout()
        response = self.client.get(reverse("purchases:document_list"))
        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)

    def test_purchase_form_includes_invoice_type_catalogued_as_sales(self):
        invoice = DocumentType.objects.create(
            code="01-PV", name="Factura comercial", category="SALES"
        )
        response = self.client.get(reverse("purchases:document_create"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'value="{invoice.pk}"')
        self.assertContains(response, invoice.name)
        self.assertContains(response, 'class="partner-select w-100"')
        self.assertContains(response, 'class="product-select w-100"')
        self.assertContains(response, 'name="lines-0-description"', html=False)
        self.assertContains(response, 'type="hidden" name="lines-0-description"', html=False)
        self.assertContains(response, "Bien o Servicio")
        self.assertContains(response, "Valor Unit.")
        self.assertContains(response, "Precio Unit.")
        self.assertNotContains(response, 'name="lines-0-purchase_category"', html=False)
        self.assertContains(response, 'class="form-control form-control-sm text-end quantity-input"', html=False)
        self.assertContains(response, 'inputmode="decimal"', html=False)
        self.assertContains(response, 'id="summary-total"', html=False)
        self.assertContains(response, 'name="global_discount_amount"', html=False)
        self.assertContains(response, 'name="global_discount_before_tax"', html=False)
        self.assertContains(response, "Descuento general")

    def test_purchase_form_uses_company_price_decimals_and_default_igv(self):
        CompanyOperationalSettings.objects.update_or_create(
            company=self.company,
            defaults={"price_decimal_places": 3, "default_igv_rate": Decimal("15.50")},
        )

        response = self.client.get(reverse("purchases:document_create"))

        self.assertContains(response, 'data-price-decimals="3"', html=False)
        self.assertContains(response, 'data-igv-rate="15.50"', html=False)
        self.assertContains(response, 'class="form-control form-control-sm text-end value-unit-display"', html=False)
        self.assertEqual(response.context["formset"].forms[0].fields["igv_rate"].initial, Decimal("15.50"))

    def test_purchase_form_updates_purchase_prices_by_default(self):
        response = self.client.get(reverse("purchases:document_create"))

        self.assertContains(response, 'id="id_update_purchase_prices"', html=False)
        self.assertContains(response, "Actualizar precios de compra al registrar")
        self.assertTrue(response.context["form"]["update_purchase_prices"].value())

    def test_purchase_form_can_disable_purchase_price_update_for_all_lines(self):
        payload = self.payload()
        payload.pop("update_purchase_prices")

        response = self.client.post(reverse("purchases:document_create"), payload)

        self.assertRedirects(
            response,
            reverse("purchases:document_list"),
            fetch_redirect_response=False,
        )
        document = PurchaseDocument.objects.get()
        self.assertFalse(document.lines.get().update_purchase_price)
        edit_response = self.client.get(
            reverse("purchases:document_edit", args=[document.pk])
        )
        self.assertFalse(edit_response.context["form"]["update_purchase_prices"].value())

        self.client.post(reverse("purchases:document_register", args=[document.pk]))
        self.product.refresh_from_db()
        self.assertEqual(self.product.price_purchase, Decimal("0"))

    def test_purchase_value_unit_editability_uses_company_setting(self):
        settings, _ = CompanyOperationalSettings.objects.update_or_create(
            company=self.company,
            defaults={"purchases_value_unit_editable": False},
        )
        response = self.client.get(reverse("purchases:document_create"))
        self.assertContains(response, 'data-edit-value="false"', html=False)
        self.assertContains(response, 'readonly tabindex="-1"', html=False)

        settings.purchases_value_unit_editable = True
        settings.save(update_fields=["purchases_value_unit_editable"])
        response = self.client.get(reverse("purchases:document_create"))
        self.assertContains(response, 'data-edit-value="true"', html=False)

    def test_purchase_form_only_lists_active_store_warehouses_and_saves_selected_one(self):
        response = self.client.get(reverse("purchases:document_create"))
        self.assertContains(response, self.warehouse.name)
        self.assertNotContains(response, self.other_warehouse.name)

        payload = self.payload()
        payload.update({
            "number": "101",
            "register_inventory_movement": "on",
            "warehouse": str(self.warehouse.pk),
            "inventory_receipt_date": "2026-09-01",
        })
        response = self.client.post(reverse("purchases:document_create"), payload)
        if response.status_code == 200:
            self.fail((response.context["form"].errors, response.context["formset"].errors))
        self.assertEqual(PurchaseDocument.objects.get(number="101").warehouse, self.warehouse)

    def test_invalid_purchase_displays_line_errors_instead_of_template_code(self):
        payload = self.payload()
        payload["lines-0-quantity"] = ""
        response = self.client.post(reverse("purchases:document_create"), payload)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Revisa la informaci")
        self.assertContains(response, "Cantidad")
        self.assertNotContains(response, '{% include "components/form_errors_alert.html"')

    def test_product_search_returns_principal_unit_first(self):
        bag = Unit.objects.create(code="BGV", name="Bolsa vista")
        ProductUnit.objects.create(
            product=self.product, unit=bag, conversion_factor=10,
            purchase_price=100,
        )
        response = self.client.get(reverse("inventory:api_product_search"), {"q": "Producto vista"})
        self.assertEqual(response.status_code, 200)
        product = response.json()["products"][0]
        self.assertEqual(product["unit_id"], str(self.unit.pk))
        self.assertEqual(product["units"][0]["id"], str(self.unit.pk))

    def test_price_history_view_is_available(self):
        response = self.client.get(reverse("purchases:price_history"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Histórico de precios de compra")
        self.assertContains(response, 'id="price-history-product"', html=False)
        self.assertContains(response, "Exportar Excel")
        self.assertContains(response, "Exportar PDF")
        self.assertContains(response, "precios unitarios con IGV")
        self.assertContains(response, "No se aplican descuentos globales")
        self.assertContains(response, "Último precio")

    def test_price_history_uses_configured_price_decimals(self):
        CompanyOperationalSettings.objects.update_or_create(
            company=self.company,
            defaults={"price_decimal_places": 3},
        )
        self.client.post(reverse("purchases:document_create"), self.payload())
        document = PurchaseDocument.objects.get()
        self.client.post(reverse("purchases:document_register", args=[document.pk]))

        response = self.client.get(reverse("purchases:price_history"))

        self.assertEqual(response.context["price_decimal_places"], 3)
        self.assertContains(response, "S/. 11,800")

    def test_price_history_exports_xlsx_and_print_view(self):
        excel_response = self.client.get(
            reverse("purchases:price_history"), {"format": "xlsx"}
        )
        self.assertEqual(excel_response.status_code, 200)
        self.assertEqual(
            excel_response["Content-Type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        self.assertTrue(excel_response.content.startswith(b"PK"))

        print_response = self.client.get(
            reverse("purchases:price_history"), {"format": "print"}
        )
        self.assertEqual(print_response.status_code, 200)
        self.assertContains(print_response, "window.print()")

    def test_create_expense_line_with_purchase_category(self):
        category = PurchaseCategory.objects.create(
            company=self.company, code="ALQ", name="Alquileres"
        )
        payload = self.payload()
        payload.update({
            "number": "100",
            "lines-0-product": "",
            "lines-0-purchase_category": str(category.pk),
            "lines-0-unit": "",
            "lines-0-description": "Alquiler del local",
        })
        form_response = self.client.get(reverse("purchases:expense_create"))
        self.assertContains(form_response, 'class="partner-select w-100"', html=False)
        self.assertContains(form_response, category.name)
        self.assertContains(form_response, 'id="expense-summary-total"', html=False)
        response = self.client.post(reverse("purchases:expense_create"), payload)
        if response.status_code == 200:
            self.fail((response.context["form"].errors, response.context["formset"].errors))
        document = PurchaseDocument.objects.get()
        self.assertEqual(document.lines.get().purchase_category, category)
        self.assertFalse(document.register_inventory_movement)
        self.assertRedirects(
            self.client.get(reverse("purchases:document_edit", args=[document.pk])),
            reverse("purchases:expense_edit", args=[document.pk]),
            fetch_redirect_response=False,
        )
