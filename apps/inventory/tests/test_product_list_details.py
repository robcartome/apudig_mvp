from decimal import Decimal

from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils.formats import number_format

from apps.companies.models import Company, Store
from apps.inventory.models import Brand, Category, PriceList, Product, ProductPrice, ProductSupplier, Unit
from apps.inventory.selectors import get_product_detail_queryset
from apps.partners.models import Supplier
from apps.users.models import Permission, Role, RolePermission, User, UserRole, UserStore


@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
    R2_PUBLIC_BASE_URL="https://media.apudig.com",
)
class ProductListDetailsTest(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name="Productos UI", ruc="20123456780")
        self.other_company = Company.objects.create(name="Otra empresa", ruc="20123456781")
        self.store = Store.objects.create(company=self.company, name="Principal")
        self.user = User.objects.create_user(email="products@example.test", password="test")
        UserStore.objects.create(user=self.user, store=self.store, role="SELLER")
        self.client.force_login(self.user)
        session = self.client.session
        session["active_company_id"] = str(self.company.pk)
        session["active_store_id"] = str(self.store.pk)
        session.save()
        self.unit = Unit.objects.create(code="NIU", name="Unidad")
        self.product = Product.objects.create(
            company=self.company, unit=self.unit, name="Acople de prueba", sku="RA05001",
            barcode="7751234567890", model="PVC 3/4", description="Acople para riego",
            brand=Brand.objects.create(company=self.company, name="GreenPlains"),
            category=Category.objects.create(company=self.company, code="RIEGO", name="Riego"),
            price_purchase=Decimal("6.29"), price_sale=Decimal("12.00"), image_key="products/test.webp",
        )
        self.price_list = PriceList.objects.create(company=self.company, name="Mayorista")
        ProductPrice.objects.create(product=self.product, price_list=self.price_list, amount="10.00")
        self.supplier = Supplier.objects.create(company=self.company, name="Proveedor", document_number="20123456782")
        ProductSupplier.objects.create(product=self.product, supplier=self.supplier, supplier_code="SUP-05001")
        self.detail_url = reverse("inventory:product_detail", args=[self.product.pk])
        self.status_url = reverse("inventory:product_set_active", args=[self.product.pk])

    def ajax_detail(self):
        return self.client.get(self.detail_url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")

    def set_state(self, value):
        return self.client.post(self.status_url, {"active": value}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")

    def restrict_to_read(self):
        read = Permission.objects.create(action_name="read", module="inventory.products")
        Permission.objects.create(action_name="manage", module="inventory.products")
        role = Role.objects.create(name="PRODUCT_READER")
        RolePermission.objects.create(role=role, permission=read)
        UserRole.objects.create(user=self.user, company=self.company, role=role)

    def test_list_shows_purchase_price_state_switch_and_details_link(self):
        response = self.client.get(reverse("inventory:product_list"))
        self.assertContains(response, "P. Compra")
        self.assertContains(response, number_format(self.product.price_purchase, decimal_pos=2))
        self.assertContains(response, 'role="switch"')
        self.assertContains(response, 'aria-checked="true"')
        self.assertNotContains(response, 'data-status-text')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertContains(response, f'data-product-detail-url="{self.detail_url}"')
        self.assertContains(response, 'ti-eye')

    def test_detail_contains_images_codes_metadata_and_prices(self):
        response = self.ajax_detail()
        for text in (
            self.product.name, self.product.sku, self.product.barcode, self.product.model,
            self.product.description, "GreenPlains", "Riego", "NIU", "SUP-05001",
            "Mayorista", number_format(Decimal("6.29"), decimal_pos=2),
            number_format(Decimal("12.00"), decimal_pos=2), number_format(Decimal("10.00"), decimal_pos=2),
            "PEN", "https://media.apudig.com/products/test.webp",
        ):
            self.assertContains(response, text)
        self.assertNotContains(response, "<!doctype html>")

    def test_detail_has_full_page_fallback_and_handles_empty_optional_fields(self):
        self.product.image_key = ""
        self.product.barcode = ""
        self.product.save()
        self.price_list.active = False
        self.price_list.save()
        response = self.client.get(self.detail_url)
        self.assertContains(response, "<!doctype html>")
        self.assertContains(response, "Sin imagen")
        self.assertContains(response, "No tiene listas de precios activas asignadas.")

    def test_inactive_product_details_remain_available(self):
        self.set_state("false")
        response = self.ajax_detail()
        self.assertContains(response, "Inactivo")
        self.assertContains(response, self.product.name)

    def test_detail_escapes_product_text(self):
        self.product.description = '<script>alert("test")</script>'
        self.product.save()
        response = self.ajax_detail()
        self.assertContains(response, "&lt;script&gt;")
        self.assertNotContains(response, '<script>alert(')

    def test_detail_omits_inactive_prices_and_supplier_codes(self):
        self.price_list.active = False
        self.price_list.save()
        self.product.supplier_relations.update(active=False)
        response = self.ajax_detail()
        self.assertNotContains(response, "Mayorista")
        self.assertNotContains(response, "SUP-05001")

    def test_setting_state_is_explicit_idempotent_and_preserves_other_fields(self):
        for value in ("false", "false", "true", "true"):
            response = self.set_state(value)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"active": value == "true"})
            self.product.refresh_from_db()
            self.assertEqual(self.product.active, value == "true")
            self.assertEqual(self.product.price_purchase, Decimal("6.29"))
            self.assertEqual(self.product.sku, "RA05001")

    def test_state_requires_post_and_valid_boolean(self):
        self.assertEqual(self.client.get(self.status_url).status_code, 405)
        for value in ("on", "1", "", None):
            response = self.set_state(value) if value is not None else self.client.post(self.status_url)
            self.assertEqual(response.status_code, 400)
        self.product.refresh_from_db()
        self.assertTrue(self.product.active)

    def test_state_requires_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post(self.status_url, {"active": "false"})
        self.assertEqual(response.status_code, 403)

    def test_rendered_switch_submits_with_a_valid_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        session = client.session
        session["active_company_id"] = str(self.company.pk)
        session["active_store_id"] = str(self.store.pk)
        session.save()
        client.get(reverse("inventory:product_list"))
        response = client.post(
            self.status_url, {"active": "false", "csrfmiddlewaretoken": client.cookies["csrftoken"].value},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["active"])

    def test_form_submission_preserves_safe_filters_and_rejects_external_redirect(self):
        response = self.client.post(self.status_url, {"active": "false", "next": "/inventory/products/?q=acople&page=2"})
        self.assertRedirects(response, "/inventory/products/?q=acople&page=2", fetch_redirect_response=False)
        response = self.client.post(self.status_url, {"active": "true", "next": "https://outside.example/"})
        self.assertRedirects(response, reverse("inventory:product_list"), fetch_redirect_response=False)

    def test_foreign_company_product_cannot_be_read_or_changed(self):
        foreign = Product.objects.create(company=self.other_company, unit=self.unit, name="Ajeno", sku="OTHER")
        self.assertEqual(self.client.get(reverse("inventory:product_detail", args=[foreign.pk])).status_code, 404)
        response = self.client.post(reverse("inventory:product_set_active", args=[foreign.pk]), {"active": "false"})
        self.assertEqual(response.status_code, 404)
        foreign.refresh_from_db()
        self.assertTrue(foreign.active)

    def test_read_permission_does_not_allow_state_changes(self):
        self.restrict_to_read()
        self.assertEqual(self.ajax_detail().status_code, 200)
        self.assertEqual(self.set_state("false").status_code, 403)
        response = self.client.get(reverse("inventory:product_list"))
        self.assertContains(response, 'data-status-label="Acople de prueba" disabled')
        self.product.refresh_from_db()
        self.assertTrue(self.product.active)

    def test_missing_read_permission_hides_details_and_denies_endpoint(self):
        Permission.objects.create(action_name="read", module="inventory.products")
        self.assertEqual(self.ajax_detail().status_code, 403)
        response = self.client.get(reverse("inventory:product_list"))
        self.assertNotContains(response, 'data-product-detail-url=')

    def test_anonymous_and_missing_company_cannot_change_or_view_products(self):
        self.client.logout()
        self.assertRedirects(self.client.get(self.detail_url), reverse("login"), fetch_redirect_response=False)
        self.assertRedirects(self.set_state("false"), reverse("login"), fetch_redirect_response=False)
        self.client.force_login(self.user)
        self.assertRedirects(self.client.get(self.detail_url), reverse("select_company"), fetch_redirect_response=False)
        self.assertRedirects(self.set_state("false"), reverse("select_company"), fetch_redirect_response=False)

    def test_shared_selector_prefetches_details_without_extra_queries(self):
        product = get_product_detail_queryset(self.company.pk).get(pk=self.product.pk)
        with self.assertNumQueries(0):
            self.assertEqual(product.unit.code, "NIU")
            self.assertEqual(product.category.name, "Riego")
            self.assertEqual(product.brand.name, "GreenPlains")
            self.assertEqual(product.active_prices[0].price_list.name, "Mayorista")
            self.assertEqual(product.active_supplier_code_relations[0].supplier_code, "SUP-05001")

    def test_private_catalog_reuses_detail_data_and_keeps_inactive_products_hidden(self):
        url = f"/api/v1/catalog/private/products/{self.product.pk}/detail/"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["price_purchase"], "6.29")
        self.assertEqual(response.json()["supplier_codes"], ["SUP-05001"])
        self.assertEqual(response.json()["price_list"][0]["price_list_name"], "Mayorista")
        self.set_state("false")
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_public_catalog_keeps_commercial_and_warehouse_fields_private(self):
        self.client.logout()
        with self.settings(PUBLIC_CATALOG_COMPANY_IDS=[self.company.pk]):
            response = self.client.get(f"/api/v1/catalog/products/{self.product.pk}/detail/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], str(self.product.pk))
        for field in ("price_purchase", "price_list", "stock_by_warehouse", "supplier_codes"):
            self.assertNotIn(field, response.json())
