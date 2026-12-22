from decimal import Decimal
import datetime

import jwt
from django.conf import settings
from django.test import TestCase
from django.test import override_settings

from apps.companies.models import Company, CompanyGroup, Store, UserCompanyAccess, UserCompanyGroupAccess
from apps.inventory.models import (
    Brand,
    Category,
    PriceList,
    Product,
    ProductPrice,
    ProductSupplier,
    StockByWarehouse,
    Unit,
    Warehouse,
)
from apps.partners.models import Supplier
from apps.users.models import User, UserStore


def _make_employee_token(user, company_id, store_id):
    """Issue a valid employee JWT for tests."""
    now = datetime.datetime.now(datetime.timezone.utc)
    payload = {
        "sub": str(user.pk),
        "email": user.email,
        "company_id": str(company_id),
        "store_id": str(store_id),
        "type": "access",
        "iat": now,
        "exp": now + datetime.timedelta(hours=1),
    }
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm="HS256")


@override_settings(R2_PUBLIC_BASE_URL="https://media.apudig.com")
class CatalogApiTest(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name="Catalog Co", ruc="20111111111")
        self.store = Store.objects.create(company=self.company, name="Tienda Central")
        self.unit = Unit.objects.create(code="NIU", name="Unidad")
        self.category = Category.objects.create(company=self.company, code="CAT01", name="Ferreteria")
        self.brand = Brand.objects.create(company=self.company, name="Marca A")
        self.product = Product.objects.create(
            company=self.company,
            name="Taladro",
            sku="TAL-01",
            unit=self.unit,
            category=self.category,
            brand=self.brand,
            price_purchase=Decimal("120.00"),
            price_sale=Decimal("160.00"),
            active=True,
        )
        self.warehouse = Warehouse.objects.create(store=self.store, name="Almacen Principal")
        StockByWarehouse.objects.create(product=self.product, warehouse=self.warehouse, quantity=Decimal("8.500"))

        self.price_list = PriceList.objects.create(company=self.company, name="Mayorista", active=True)
        ProductPrice.objects.create(
            product=self.product,
            price_list=self.price_list,
            amount=Decimal("150.00"),
            currency="PEN",
            active=True,
        )
        self.supplier = Supplier.objects.create(
            company=self.company, name="Proveedor catálogo", document_number="20111111112"
        )
        ProductSupplier.objects.create(
            product=self.product,
            supplier=self.supplier,
            supplier_code="P001",
            supplier_product_name="Taladro proveedor",
        )

        # Employee user linked to company
        self.user = User.objects.create_user(email="emp@test.com", password="pass")
        UserCompanyAccess.objects.create(user=self.user, company=self.company, store=self.store, is_default=True)
        self.assignment = UserStore.objects.create(user=self.user, store=self.store, role="WAREHOUSE")
        self.employee_token = _make_employee_token(self.user, self.company.pk, self.store.pk)
        self.authorization = {"HTTP_AUTHORIZATION": f"Bearer {self.employee_token}"}
        self.publication = self.settings(PUBLIC_CATALOG_COMPANY_IDS=(str(self.company.pk),))
        self.publication.enable()
        self.addCleanup(self.publication.disable)

    def test_catalog_products_returns_paginated_payload(self):
        resp = self.client.get("/api/v1/catalog/products/", {"search": "tala", "limit": 10, "offset": 0})

        self.assertEqual(resp.status_code, 200)
        data = resp.json()

        self.assertEqual(data["total"], 1)
        self.assertEqual(data["limit"], 10)
        self.assertEqual(data["offset"], 0)
        self.assertEqual(len(data["results"]), 1)

        item = data["results"][0]
        self.assertEqual(item["id"], str(self.product.pk))
        self.assertEqual(item["name"], "Taladro")
        self.assertEqual(item["sku"], "TAL-01")
        self.assertEqual(item["unit"], "NIU")
        self.assertEqual(item["brand"], "Marca A")
        self.assertEqual(item["category"], "Ferreteria")
        for field in ("price_sale", "price_purchase", "stock", "supplier_codes"):
            self.assertNotIn(field, item)
        self.assertEqual(item["image"], "")

    def test_v1_public_catalog_returns_product_image_url(self):
        self.product.image_key = f"products/{self.company.pk}/{self.product.pk}/main.webp"
        self.product.secondary_image_key = f"products/{self.company.pk}/{self.product.pk}/secondary.webp"
        self.product.tertiary_image_key = f"products/{self.company.pk}/{self.product.pk}/tertiary.webp"
        self.product.save(update_fields=["image_key", "secondary_image_key", "tertiary_image_key"])
        response = self.client.get("/api/v1/catalog/products/", {"limit": 10})
        self.assertEqual(response.status_code, 200)
        item = response.json()["results"][0]
        self.assertEqual(item["image"], f"https://media.apudig.com/{self.product.image_key}")
        self.assertEqual(item["thumbnail"], f"https://media.apudig.com/{self.product.image_key}")
        self.assertEqual(item["images"], [
            f"https://media.apudig.com/{self.product.image_key}",
            f"https://media.apudig.com/{self.product.secondary_image_key}",
            f"https://media.apudig.com/{self.product.tertiary_image_key}",
        ])
        self.assertEqual(item["thumbnails"], item["images"])

    def test_private_catalog_searches_by_supplier_code_and_returns_codes(self):
        response = self.client.get(
            "/api/v1/catalog/private/products/", {"search": "P001", "limit": 10}, **self.authorization,
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["results"][0]["id"], str(self.product.pk))
        self.assertEqual(data["results"][0]["supplier_codes"], ["P001"])

    def test_v1_catalog_does_not_search_or_return_inactive_supplier_codes(self):
        relation = self.product.supplier_relations.get()
        relation.active = False
        relation.save(update_fields=["active", "updated_at"])
        response = self.client.get(
            "/api/v1/catalog/private/products/", {"search": "P001", "limit": 10}, **self.authorization,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["total"], 0)

    def test_v1_catalog_detail_returns_active_supplier_codes(self):
        response = self.client.get(
            f"/api/v1/catalog/private/products/{self.product.pk}/detail/", **self.authorization,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["supplier_codes"], ["P001"])

    def test_v1_private_catalog_returns_image_and_purchase_price(self):
        self.product.image_key = f"products/{self.company.pk}/{self.product.pk}/main.webp"
        self.product.save(update_fields=["image_key"])
        response = self.client.get(
            "/api/v1/catalog/private/products/",
            {"limit": 10},
            HTTP_AUTHORIZATION=f"Bearer {self.employee_token}",
        )
        self.assertEqual(response.status_code, 200)
        item = response.json()["results"][0]
        self.assertEqual(item["image"], f"https://media.apudig.com/{self.product.image_key}")
        self.assertEqual(item["images"], [f"https://media.apudig.com/{self.product.image_key}"])
        self.assertEqual(item["price_purchase"], "120.00")

    def test_catalog_products_employee_sees_price_purchase(self):
        # ── Employee access: price_purchase IS returned ───────────────────
        resp = self.client.get(
            "/api/v1/catalog/private/products/",
            {"search": "tala", "limit": 10, "offset": 0},
            **self.authorization,
        )

        self.assertEqual(resp.status_code, 200)
        item = resp.json()["results"][0]
        self.assertEqual(item["price_purchase"], "120.00")
        self.assertEqual(item["price_sale"], "160.00")

    def test_catalog_product_detail_returns_expected_shape(self):
        resp = self.client.get(f"/api/v1/catalog/private/products/{self.product.pk}/detail/", **self.authorization)

        self.assertEqual(resp.status_code, 200)
        data = resp.json()

        self.assertEqual(data["id"], str(self.product.pk))
        self.assertEqual(data["name"], "Taladro")
        self.assertEqual(data["unit"], "NIU")
        self.assertEqual(data["brand"], "Marca A")
        self.assertEqual(data["category"], "Ferreteria")
        self.assertEqual(data["price_sale"], "160.00")
        self.assertEqual(data["price_purchase"], "120.00")
        self.assertEqual(data["stock_total"], 8.5)
        self.assertEqual(len(data["price_list"]), 1)
        self.assertEqual(data["price_list"][0]["price_list_name"], "Mayorista")
        self.assertEqual(data["price_list"][0]["amount"], "150.00")
        self.assertEqual(data["price_list"][0]["currency"], "PEN")
        self.assertEqual(len(data["stock_by_warehouse"]), 1)
        self.assertEqual(data["stock_by_warehouse"][0]["warehouse_name"], "Almacen Principal")
        self.assertEqual(data["stock_by_warehouse"][0]["quantity"], 8.5)

    def test_catalog_product_detail_employee_sees_price_purchase(self):
        # ── Employee: price_purchase present ─────────────────────────────
        resp = self.client.get(
            f"/api/v1/catalog/private/products/{self.product.pk}/detail/",
            **self.authorization,
        )

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["price_purchase"], "120.00")

    def test_catalog_product_detail_not_found(self):
        resp = self.client.get("/api/v1/catalog/products/11111111-1111-1111-1111-111111111111/detail/")
        self.assertEqual(resp.status_code, 404)

    def test_public_catalog_requires_publication_and_excludes_unpublished_products(self):
        other = Company.objects.create(name="Kumo", ruc="20999999999")
        product = Product.objects.create(company=other, name="Zapatos", sku="TAL-01", unit=self.unit)
        self.assertEqual(self.client.get(f"/api/v1/catalog/products/{product.pk}/detail/").status_code, 404)
        self.assertEqual(self.client.get("/api/v1/catalog/products/", {"search": "P001"}).json()["total"], 0)
        with self.settings(PUBLIC_CATALOG_COMPANY_IDS=()):
            self.assertEqual(self.client.get("/api/v1/catalog/products/").json()["total"], 0)

    def test_group_grant_never_extends_private_catalog_or_warehouse_scope(self):
        group = CompanyGroup.objects.create(name="Grupo")
        self.company.group = group
        self.company.save(update_fields=["group"])
        UserCompanyGroupAccess.objects.create(user=self.user, group=group)
        sibling = Company.objects.create(name="Otra empresa del grupo", ruc="20999999998", group=group)
        sibling_store = Store.objects.create(company=sibling, name="Sucursal ajena")
        sibling_product = Product.objects.create(company=sibling, name="Otro taladro", sku=self.product.sku, unit=self.unit)
        second_store = Store.objects.create(company=self.company, name="Sucursal reservada")
        second_warehouse = Warehouse.objects.create(store=second_store, name="Otro almacén")
        StockByWarehouse.objects.create(product=self.product, warehouse=second_warehouse, quantity=123)

        response = self.client.get("/api/v1/catalog/private/products/", {"search": self.product.sku}, **self.authorization)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([(item["id"], item["stock"]) for item in response.json()["results"]], [(str(self.product.pk), 8.5)])
        self.assertEqual(self.client.get(f"/api/v1/catalog/private/products/{sibling_product.pk}/detail/", **self.authorization).status_code, 404)
        response = self.client.get(f"/api/v1/products/{self.product.pk}/", **self.authorization)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["stock_by_warehouse"]), 1)
        self.assertEqual(str(response.json()["stock_total"]), "8.5")
        self.assertEqual(self.client.patch(f"/api/v1/warehouses/{self.warehouse.pk}/", {"name": "Sin permiso"}, content_type="application/json", **self.authorization).status_code, 403)

        bad_token = _make_employee_token(self.user, self.company.pk, sibling_store.pk)
        self.assertEqual(self.client.get("/api/v1/warehouses/", HTTP_AUTHORIZATION=f"Bearer {bad_token}").status_code, 403)
        self.assignment.is_active = False
        self.assignment.save(update_fields=["is_active"])
        self.assertEqual(self.client.get("/api/v1/catalog/private/products/", **self.authorization).status_code, 403)
        self.assertEqual(self.client.get("/api/v1/auth/my-companies/", **self.authorization).json(), [])

    def test_warehouse_write_permission_remains_scoped_to_the_active_store(self):
        self.assignment.role = "ADMIN"
        self.assignment.save(update_fields=["role"])
        second_store = Store.objects.create(company=self.company, name="Sucursal reservada")
        second_warehouse = Warehouse.objects.create(store=second_store, name="Almacén ajeno")
        data = {"name": "Nuevo nombre"}
        own_response = self.client.patch(f"/api/v1/warehouses/{self.warehouse.pk}/", data, content_type="application/json", **self.authorization)
        self.assertEqual(own_response.status_code, 200)
        other_response = self.client.patch(f"/api/v1/warehouses/{second_warehouse.pk}/", data, content_type="application/json", **self.authorization)
        self.assertEqual(other_response.status_code, 404)
