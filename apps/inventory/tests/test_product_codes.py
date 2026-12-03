from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.companies.models import Company, Store
from apps.inventory.models import Category, ProductFamily, Product, Unit, Warehouse, StockByWarehouse, ProductUnit, Movement, MovementDetail, ProductPrice, PriceList, ProductSupplier, StoreProductConfig
from apps.inventory.product_codes import save_product, product_code_suggestion, can_delete_product, delete_product, with_product_usage
from apps.inventory.services import save_category
from apps.partners.models import Supplier, Customer, DocumentType
from apps.users.models import User


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ProductCodeTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name="A", ruc="20100000001")
        self.store = Store.objects.create(company=self.company, name="Main")
        self.unit = Unit.objects.create(code="NIU", name="Unit")
        self.warehouse = Warehouse.objects.create(store=self.store, name="Main")
        self.family = ProductFamily.objects.create(company=self.company, code="HE", name="Tools")
        self.category = save_category(Category(family=self.family, name="Tools"), company=self.company, automatic=True)
        self.category.product_codes_enabled = True
        self.category.save()

    def product(self, sku="free", automatic=False, category=None, **kwargs):
        product = Product(company=self.company, unit=self.unit, category=category or self.category, sku=sku, name="Tool", **kwargs)
        save_product(product, automatic=automatic)
        return product

    def movement(self, product):
        movement = Movement.objects.create(type="ENTRY", status="CANCELLED", store=self.store, warehouse=self.warehouse, date=timezone.now())
        return MovementDetail.objects.create(movement=movement, product=product, unit=self.unit, quantity=1)

    def test_automatic_manual_holes_and_recalculation(self):
        first = self.product(automatic=True)
        self.assertEqual(first.sku, "HE01001")
        highest = self.product("HE01050")
        lower = self.product("HE01010")
        self.assertEqual(product_code_suggestion(self.category)["highest_number"], 50)
        delete_product(self.company, highest)
        self.assertEqual(self.product(automatic=True).sku, "HE01011")
        first.sku = "HE01005"
        first.save()
        self.assertEqual(product_code_suggestion(self.category)["highest_number"], 11)

    def test_inactive_and_reclassified_products_still_count(self):
        product = self.product("HE01050")
        product.active = False
        product.category = None
        product.save()
        self.assertEqual(self.product(automatic=True).sku, "HE01051")

    def test_capacity_999_to_1000_needs_authorization(self):
        self.product("HE01999")
        with self.assertRaises(ValidationError):
            self.product(automatic=True)
        self.category.product_code_limit = 9999
        self.category.save()
        self.assertEqual(self.product(automatic=True).sku, "HE011000")

    def test_pending_category_and_rollback(self):
        self.category.product_codes_enabled = False
        self.category.save()
        with self.assertRaises(ValidationError):
            self.product(automatic=True)
        self.category.product_codes_enabled = True
        self.category.save()
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                self.product(automatic=True)
                raise RuntimeError("rollback")
        self.assertEqual(self.product(automatic=True).sku, "HE01001")

    def test_numeric_family_and_other_category_prefix(self):
        family = ProductFamily.objects.create(company=self.company, code="20", name="Numeric")
        category = save_category(Category(family=family, name="Other"), company=self.company, automatic=True)
        category.product_codes_enabled = True
        category.save()
        self.assertEqual(self.product(category=category, automatic=True).sku, "2001001")
        with self.assertRaises(ValidationError):
            self.product("2001002")
        self.assertEqual(self.product("prod-free").sku, "prod-free")
        self.assertEqual(self.product("ZZ99001").sku, "ZZ99001")
        legacy = self.product("zz01050")
        legacy_family = ProductFamily.objects.create(company=self.company, code="ZZ", name="Legacy")
        legacy_category = save_category(Category(family=legacy_family, name="Legacy"), company=self.company, automatic=True)
        self.assertEqual(product_code_suggestion(legacy_category)["highest_number"], 50)
        legacy.refresh_from_db()
        self.assertEqual(legacy.sku, "zz01050")
        self.assertEqual(self.product("he01001").sku, "HE01001")

    def test_preview_no_writes_and_isolation(self):
        self.product("HE01009")
        before = Product.objects.count()
        self.assertEqual(product_code_suggestion(self.category)["suggested_code"], "HE01010")
        self.assertEqual(Product.objects.count(), before)
        other = Company.objects.create(name="B", ruc="20100000002")
        family = ProductFamily.objects.create(company=other, code="HE", name="Tools")
        category = save_category(Category(family=family, name="Tools"), company=other, automatic=True)
        self.assertEqual(product_code_suggestion(category)["highest_number"], 0)

    def test_configuration_and_zero_stock_do_not_block_deletion(self):
        product = self.product()
        ProductUnit.objects.create(product=product, unit=self.unit, conversion_factor=1)
        ProductPrice.objects.create(product=product, price_list=PriceList.objects.create(company=self.company, name="Retail"), amount=1)
        ProductSupplier.objects.create(product=product, supplier=Supplier.objects.create(company=self.company, name="Vendor"))
        StoreProductConfig.objects.create(product=product, store=self.store)
        product.image_key = "products/test/nonexistent.webp"
        product.save()
        StockByWarehouse.objects.create(product=product, warehouse=self.warehouse, quantity=0)
        self.assertTrue(can_delete_product(product)[0])
        delete_product(self.company, product)
        self.assertFalse(Product.objects.exists())

    def test_nonzero_stock_and_cancelled_movement_block_orm_deletion(self):
        product = self.product()
        stock = StockByWarehouse.objects.create(product=product, warehouse=self.warehouse, quantity=-1)
        with self.assertRaises(ProtectedError), transaction.atomic():
            Product.objects.filter(pk=product.pk).delete()
        stock.quantity = 0
        stock.save()
        self.movement(product)
        self.assertFalse(can_delete_product(product)[0])
        with self.assertRaises(ProtectedError), transaction.atomic():
            product.delete()
        product.active = False
        product.save()
        product.sku = "changed"
        with self.assertRaises(ValidationError):
            product.save()
        with self.assertRaises(ValidationError):
            Product.objects.filter(pk=product.pk).update(sku="bypass")
        self.assertTrue(with_product_usage(Product.objects.all()).get().deletion_blocked)

    def test_purchase_and_sale_relations_block_even_when_cancelled(self):
        from apps.purchases.models import PurchaseOrder, PurchaseOrderLine, PurchaseDocument, PurchaseDocumentLine
        from apps.sales.models import SalesQuotation, SalesQuotationLine, SaleOrder, SaleOrderLine, SalesDocument, SalesDocumentLine
        supplier = Supplier.objects.create(company=self.company, name="Supplier")
        customer = Customer.objects.create(company=self.company, legal_name="Customer")
        doc_type = DocumentType.objects.create(code="01", name="Factura")
        parents = [
            (PurchaseOrder, PurchaseOrderLine, "purchase_order", dict(company=self.company, store=self.store, supplier=supplier, order_number="1", order_date=timezone.now().date())),
            (PurchaseDocument, PurchaseDocumentLine, "purchase_document", dict(company=self.company, store=self.store, supplier=supplier, document_type=doc_type, issue_date=timezone.now().date())),
            (SalesQuotation, SalesQuotationLine, "quotation", dict(customer=customer, issue_date=timezone.now().date())),
            (SaleOrder, SaleOrderLine, "sale_order", dict(customer=customer, document_type=doc_type, issue_date=timezone.now().date())),
            (SalesDocument, SalesDocumentLine, "sales_document", dict(document_type=doc_type, issue_date=timezone.now())),
        ]
        for index, (parent_model, line_model, field, values) in enumerate(parents):
            product = self.product(f"free-{index}")
            parent = parent_model.objects.create(**values)
            line_values = {field: parent, "product": product, "quantity": 1, "unit_price": 1, "description": "Tool"}
            if line_model._meta.app_label == "sales":
                line_values["unit"] = self.unit
            else:
                line_values.update(position=1, unit_code="NIU")
            line_model.objects.create(**line_values)
            self.assertFalse(can_delete_product(product)[0])
            with self.assertRaises(ProtectedError), transaction.atomic():
                delete_product(self.company, product)

    def test_http_preview_and_automatic_form(self):
        user = User.objects.create_superuser(email="admin@example.com", password="pass")
        self.client.force_login(user)
        session = self.client.session
        session["active_company_id"] = str(self.company.pk)
        session["active_store_id"] = str(self.store.pk)
        session.save()
        url = reverse("inventory:api_product_code_preview")
        self.assertEqual(self.client.get(url, {"category": self.category.pk}).json()["suggested_code"], "HE01001")
        self.assertFalse(Product.objects.exists())
        from apps.inventory.forms import ProductForm
        form = ProductForm({"code_mode": "automatic", "name": "Auto", "category": self.category.pk, "family": self.family.pk, "unit": self.unit.pk, "price_purchase": 0, "price_sale": 0, "tax_affectation": "10"}, company=self.company)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().sku, "HE01001")

    def test_admin_and_http_protect_used_product(self):
        from django.contrib.admin.sites import AdminSite
        from django.test import RequestFactory
        from apps.inventory.admin import ProductAdmin
        product = self.product()
        self.movement(product)
        user = User.objects.create_superuser(email="delete@example.com", password="pass")
        request = RequestFactory().get("/admin/")
        request.user = user
        admin = ProductAdmin(Product, AdminSite())
        self.assertFalse(admin.has_delete_permission(request, product))
        self.assertIn("sku", admin.get_readonly_fields(request, product))
        self.client.force_login(user)
        session = self.client.session
        session["active_company_id"] = str(self.company.pk)
        session["active_store_id"] = str(self.store.pk)
        session.save()
        response = self.client.post(reverse("inventory:product_delete", args=[product.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Product.objects.filter(pk=product.pk).exists())
        response = self.client.post(reverse("inventory:api_product_create"), data={"name": "Bad", "sku": "HE01000", "category_id": str(self.category.pk), "unit_id": str(self.unit.pk)}, content_type="application/json")
        self.assertEqual(response.status_code, 400)

    def test_bulk_writers_use_the_same_rules(self):
        Product.objects.bulk_create([Product(company=self.company, category=self.category, unit=self.unit, name="Bulk", sku="HE01050")])
        self.assertEqual(self.product(automatic=True).sku, "HE01051")
        with self.assertRaises(ValidationError), transaction.atomic():
            Product.objects.bulk_create([Product(company=self.company, category=self.category, unit=self.unit, name="Bad", sku="HE011000")])

    def test_duplicate_sku_is_a_concise_field_error_for_create_and_edit(self):
        from apps.inventory.forms import ProductForm
        self.product("EXISTING")
        editable = self.product("OTHER")
        data = {"code_mode": "manual", "sku": "EXISTING", "name": "Tool", "category": self.category.pk, "family": self.family.pk, "unit": self.unit.pk, "price_purchase": 0, "price_sale": 0, "tax_affectation": "10"}
        for instance in (None, editable):
            form = ProductForm(data, company=self.company, instance=instance)
            self.assertFalse(form.is_valid())
            self.assertEqual(form.errors["sku"], ["Este SKU ya está registrado para el producto: Tool."])
            self.assertTrue(form.only_duplicate_sku_error)

    def test_manual_product_without_classification_can_be_classified_later(self):
        from apps.inventory.forms import ProductForm
        data = {"code_mode": "manual", "sku": "MANUAL-1", "name": "Tool", "unit": self.unit.pk, "price_purchase": 0, "price_sale": 0, "tax_affectation": "10"}
        form = ProductForm(data, company=self.company)
        self.assertTrue(form.is_valid(), form.errors)
        product = form.save()
        self.assertIsNone(product.category_id)
        data.update(category=self.category.pk, family=self.family.pk)
        form = ProductForm(data, company=self.company, instance=product)
        self.assertTrue(form.is_valid(), form.errors)
        product = form.save()
        self.assertEqual(product.sku, "MANUAL-1")
        self.assertEqual(product.category_id, self.category.pk)

    def test_automatic_without_classification_requires_manual_code(self):
        from apps.inventory.forms import ProductForm
        data = {"code_mode": "automatic", "name": "Tool", "unit": self.unit.pk, "price_purchase": 0, "price_sale": 0, "tax_affectation": "10"}
        form = ProductForm(data, company=self.company)
        self.assertFalse(form.is_valid())
        self.assertIn("requiere una familia y categoría", str(form.errors["category"]))

    def test_manual_product_can_use_legacy_category_without_family(self):
        from apps.inventory.forms import ProductForm
        legacy = Category.objects.create(company=self.company, code="LEG", name="Legacy")
        data = {"code_mode": "manual", "sku": "MANUAL-2", "name": "Tool", "category": legacy.pk, "unit": self.unit.pk, "price_purchase": 0, "price_sale": 0, "tax_affectation": "10"}
        form = ProductForm(data, company=self.company)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().category_id, legacy.pk)

    def test_form_warns_when_no_families_or_categories_exist(self):
        from django.template.loader import render_to_string
        from apps.inventory.forms import ProductForm
        other = Company.objects.create(name="Empty", ruc="20100000099")
        form = ProductForm(company=other)
        from django.contrib.auth.models import AnonymousUser
        from django.test import RequestFactory
        request = RequestFactory().get("/")
        request.user = User.objects.create_user(email="render@example.com")
        html = render_to_string("inventory/product_form.html", {"form": form, "cancel_url": "inventory:product_list"}, request=request)
        self.assertIn("No hay familias disponibles", html)
        self.assertIn("No hay categorías disponibles", html)
        self.assertIn("SKU manual", html)

    def test_edit_unclassified_product_assigns_automatic_sku(self):
        from apps.inventory.forms import ProductForm
        product = Product.objects.create(company=self.company, unit=self.unit, sku="MANUAL-OLD", name="Tool")
        self.product("HE01005")
        data = {"code_mode": "automatic", "sku": "", "name": "Tool", "family": self.family.pk, "category": self.category.pk, "unit": self.unit.pk, "price_purchase": 0, "price_sale": 0, "tax_affectation": "10"}
        form = ProductForm(data, company=self.company, instance=product)
        self.assertTrue(form.is_valid(), form.errors)
        updated = form.save()
        self.assertEqual(updated.sku, "HE01006")
        self.assertEqual(updated.category_id, self.category.pk)

    def test_edit_used_product_rejects_automatic_sku(self):
        from apps.inventory.forms import ProductForm
        product = Product.objects.create(company=self.company, unit=self.unit, sku="MANUAL-OLD", name="Tool")
        self.movement(product)
        data = {"code_mode": "automatic", "sku": "", "name": "Tool", "family": self.family.pk, "category": self.category.pk, "unit": self.unit.pk, "price_purchase": 0, "price_sale": 0, "tax_affectation": "10"}
        form = ProductForm(data, company=self.company, instance=product)
        self.assertFalse(form.is_valid())
        self.assertIn("operaciones", str(form.errors["code_mode"]))
        product.refresh_from_db()
        self.assertEqual(product.sku, "MANUAL-OLD")
        product.category = self.category
        with self.assertRaises(ValidationError):
            save_product(product, automatic=True)
        product.refresh_from_db()
        self.assertEqual(product.sku, "MANUAL-OLD")

    def test_empty_sku_cannot_bypass_identity_validation(self):
        for used in (False, True):
            product = self.product(f"EMPTY-{used}")
            if used:
                self.movement(product)
            original = product.sku
            product.sku = ""
            with self.assertRaises(ValidationError):
                product.save()
            product.refresh_from_db()
            self.assertEqual(product.sku, original)

    def test_direct_activation_checks_historical_conflicts(self):
        self.product("ZZ010001")
        family = ProductFamily.objects.create(company=self.company, code="ZZ", name="Legacy")
        category = save_category(Category(family=family, name="Legacy"), company=self.company, automatic=True)
        category.product_codes_enabled = True
        with self.assertRaises(ValidationError):
            category.save()
        category.refresh_from_db()
        self.assertFalse(category.product_codes_enabled)
        self.assertTrue(Product.objects.filter(sku="ZZ010001").exists())

    def test_creation_form_replay_does_not_allocate_another_sku(self):
        user = User.objects.create_superuser(email="replay@example.com", password="pass")
        self.client.force_login(user)
        session = self.client.session
        session.update({"active_company_id": str(self.company.pk), "active_store_id": str(self.store.pk)})
        session.save()
        url = reverse("inventory:product_create")
        token = self.client.get(url).context["form"]["creation_token"].value()
        data = {"creation_token": token, "code_mode": "automatic", "name": "Auto", "category": self.category.pk, "family": self.family.pk, "unit": self.unit.pk, "price_purchase": 0, "price_sale": 0, "tax_affectation": "10", "units-TOTAL_FORMS": 0, "units-INITIAL_FORMS": 0}
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertContains(self.client.post(url, data), "Este formulario ya creó un producto")
        self.assertEqual(list(Product.objects.values_list("sku", flat=True)), ["HE01001"])
        self.assertEqual(product_code_suggestion(self.category)["suggested_code"], "HE01002")
        data["creation_token"] = token + "tampered"
        self.assertEqual(self.client.post(url, data).status_code, 200)
        self.assertEqual(Product.objects.count(), 1)

    def test_creation_token_is_scoped_to_company_and_expires(self):
        from django.core import signing
        from unittest.mock import patch
        from apps.inventory.forms import ProductForm
        data = {"code_mode": "manual", "sku": "NEW", "name": "Tool", "unit": self.unit.pk, "price_purchase": 0, "price_sale": 0, "tax_affectation": "10"}
        token = ProductForm(company=self.company, protect_creation=True)["creation_token"].value()
        other = Company.objects.create(name="Other", ruc="20100000009")
        form = ProductForm({**data, "creation_token": token}, company=other, protect_creation=True)
        self.assertFalse(form.is_valid())
        self.assertIn("creation_token", form.errors)
        with patch("django.core.signing.time.time", return_value=0):
            expired = signing.dumps({"product": str(self.category.pk), "company": str(self.company.pk)}, salt="inventory.product.create")
        form = ProductForm({**data, "creation_token": expired}, company=self.company, protect_creation=True)
        self.assertFalse(form.is_valid())
        self.assertIn("creation_token", form.errors)

    def test_capacity_warning_at_ninety_percent(self):
        self.product("HE01899")
        self.assertFalse(product_code_suggestion(self.category)["capacity_warning"])
        self.product("HE01900")
        self.assertTrue(product_code_suggestion(self.category)["capacity_warning"])
