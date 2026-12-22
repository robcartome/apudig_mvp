from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from unittest import skipUnless

from django.core.exceptions import ValidationError
from django.db import close_old_connections, connection, connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from apps.companies.models import Store, UserCompanyAccess
from apps.core.models import AuditLog
from apps.inventory.group_catalog_selectors import INCORPORATE_PRODUCTS
from apps.inventory.group_catalog_services import ExistingLocalProduct, incorporate_local_product, product_version
from apps.inventory.models import Category, GroupProduct, Product, ProductFamily, ProductUnit, StockByWarehouse
from apps.inventory.services import save_category, set_product_active
from apps.inventory.tests.test_group_catalog import CatalogOperations, catalog_fixture
from apps.users.models import Permission, Role, RolePermission, UserRole, UserStore


def grant_incorporation(role):
    for code in (INCORPORATE_PRODUCTS, "manage.inventory.products"):
        action, module = code.split(".", 1)
        permission, _ = Permission.objects.get_or_create(code=code, defaults={"action_name": action, "module": module})
        RolePermission.objects.create(role=role, permission=permission)


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class GroupIncorporationTest(CatalogOperations, TestCase):
    @classmethod
    def setUpTestData(cls):
        catalog_fixture(cls)
        grant_incorporation(cls.role)

    def setUp(self):
        self.client.force_login(self.user)
        self.select_company(self.mega)

    def select_company(self, company, store=None):
        session = self.client.session
        session["active_company_id"] = str(company.pk)
        session["active_store_id"] = str(store.pk) if store else None
        session.save()

    def form_data(self, url, **kwargs):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return {
            "creation_token": response.context["form"]["creation_token"].value(),
            "name": 'Unión PVC 1/2"', "sku": "M3-LOCAL", "unit": str(self.unit.pk),
            "active": "on", "tracks_inventory": "on", "price_purchase": "7", "price_sale": "13",
            "tax_affectation": "10", "units-TOTAL_FORMS": "0", "units-INITIAL_FORMS": "0", **kwargs,
        }

    def test_catalog_picker_is_scoped_and_prefills_descriptions_only(self):
        self.master(sku="CANON-LOCAL")
        foreign = GroupProduct.objects.create(group=self.foreign_group, name="Otro catálogo", unit=self.unit, sku="AJENO")
        response = self.client.get(reverse("inventory:product_master_picker"), {"q": "canon"})
        self.assertContains(response, "CANON-LOCAL")
        self.assertNotContains(response, "AJENO")
        master = GroupProduct.objects.get(group=self.group)
        response = self.client.get(reverse("inventory:product_from_master", args=[master.pk]))
        form = response.context["form"]
        self.assertEqual(form["name"].value(), master.name)
        self.assertFalse(form["sku"].value())
        self.assertEqual(form["price_sale"].value(), Decimal("0"))
        self.assertEqual(self.client.get(reverse("inventory:product_from_master", args=[foreign.pk])).status_code, 404)

    def test_existing_master_is_incorporated_only_in_destination_and_replay_reuses_it(self):
        master = self.master()
        other = self.product(self.ferretol, sku="FER-1", price_purchase=101, price_sale=200, inventory_unit_cost=99)
        self.link(other, master)
        url = reverse("inventory:product_from_master", args=[master.pk])
        params = self.form_data(url)
        self.assertRedirects(self.client.post(url, params), reverse("inventory:product_list"), fetch_redirect_response=False)
        local = Product.objects.get(company=self.mega)
        self.assertEqual((local.sku, local.group_product_id, local.price_purchase, local.price_sale), ("M3-LOCAL", master.pk, 7, 13))
        self.assertEqual(local.inventory_unit_cost, 0)
        self.assertIsNone(local.group_factor)
        self.assertFalse(StockByWarehouse.objects.filter(product=local).exists())
        self.assertTrue(ProductUnit.objects.get(product=local, unit=self.unit).is_default_sale)
        self.assertContains(self.client.post(url, params), reverse("inventory:product_update", args=[local.pk]))
        self.assertEqual(Product.objects.filter(company=self.mega).count(), 1)

    def test_new_master_and_product_are_created_together_and_exclusive_is_unchanged(self):
        invalid = Product(company=self.mega, unit=self.unit, name="Alta inválida", sku="")
        with self.assertRaises(ValidationError):
            incorporate_local_product(self.user, self.mega.pk, None, invalid)
        self.assertFalse(GroupProduct.objects.exists())
        self.assertFalse(AuditLog.objects.filter(action="CREATE_MASTER").exists())
        url = reverse("inventory:product_create")
        params = self.form_data(url, create_group_master="on")
        self.assertEqual(self.client.post(url, params).status_code, 302)
        local = Product.objects.get(company=self.mega)
        master = GroupProduct.objects.get(group=self.group)
        self.assertEqual(local.group_product_id, master.pk)
        self.assertFalse(master.sku)
        self.assertRedirects(self.client.post(url, params), reverse("inventory:product_from_master", args=[master.pk]), fetch_redirect_response=False)
        self.assertEqual(GroupProduct.objects.count(), 1)
        self.assertEqual(self.client.post(url, self.form_data(url, sku="EXCLUSIVE", name="Exclusivo")).status_code, 302)
        self.assertIsNone(Product.objects.get(sku="EXCLUSIVE").group_product_id)

    def test_inactive_product_is_reactivated_explicitly_and_retains_local_values(self):
        master = self.master()
        local = self.link(self.product(self.mega, sku="ORIGINAL", price_sale=99), master)
        set_product_active(local, active=False)
        url = reverse("inventory:product_from_master", args=[master.pk])
        self.assertContains(self.client.get(url), "Reactivar")
        local.refresh_from_db()
        self.assertFalse(local.active)
        activate = reverse("inventory:product_master_reactivate", args=[master.pk, local.pk])
        self.assertEqual(self.client.get(activate).status_code, 405)
        self.assertRedirects(self.client.post(activate, {"version": product_version(local)}),
                             reverse("inventory:product_update", args=[local.pk]), fetch_redirect_response=False)
        local.refresh_from_db()
        self.assertEqual((local.active, local.sku, local.price_sale), (True, "ORIGINAL", 99))
        self.assertTrue(AuditLog.objects.filter(action="REACTIVATE_LOCAL_PRODUCT", entity_id=str(local.pk)).exists())

    def test_automatic_sku_uses_destination_family(self):
        family = ProductFamily.objects.create(company=self.mega, code="GA", name="Gasfitería")
        category = save_category(Category(family=family, name="PVC"), company=self.mega, automatic=True)
        category.product_codes_enabled = True
        category.save()
        master = self.master(sku="MAESTRO-1")
        url = reverse("inventory:product_from_master", args=[master.pk])
        form = self.form_data(url, sku="", code_mode="automatic", category=str(category.pk), family=str(family.pk))
        self.assertEqual(self.client.post(url, form).status_code, 302)
        self.assertEqual(Product.objects.get(company=self.mega).sku, "GA01001")

    def test_permission_is_required_in_the_active_branch(self):
        master = self.master()
        allowed = Store.objects.create(company=self.mega, name="La Soledad")
        denied = Store.objects.create(company=self.mega, name="Otra sucursal")
        UserStore.objects.create(user=self.user, store=allowed, role="SELLER")
        UserStore.objects.create(user=self.user, store=denied, role="CASHIER")
        # A company grant would also apply to both branch assignments.
        self.user.user_roles.filter(company=self.mega).delete()
        seller = Role.objects.create(name="SELLER")
        grant_incorporation(seller)
        UserCompanyAccess.objects.get_or_create(user=self.user, company=self.mega, store=allowed)
        url = reverse("inventory:product_from_master", args=[master.pk])
        self.select_company(self.mega, allowed)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.select_company(self.mega, denied)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_revocation_rejects_a_prepared_post(self):
        master = self.master()
        url = reverse("inventory:product_from_master", args=[master.pk])
        params = self.form_data(url)
        self.grant.is_active = False
        self.grant.save(update_fields=["is_active"])
        self.assertEqual(self.client.post(url, params).status_code, 403)
        self.assertFalse(Product.objects.exists())

    def test_active_local_from_different_company_cannot_be_reactivated(self):
        master = self.master()
        other = self.link(self.product(self.ferretol), master)
        url = reverse("inventory:product_master_reactivate", args=[master.pk, other.pk])
        self.assertEqual(self.client.post(url, {"version": product_version(other)}).status_code, 403)

    def test_independent_company_keeps_normal_flow(self):
        UserCompanyAccess.objects.create(user=self.user, company=self.kumo)
        UserRole.objects.create(user=self.user, company=self.kumo, role=self.role)
        self.select_company(self.kumo)
        url = reverse("inventory:product_create")
        self.assertNotContains(self.client.get(url), "Buscar en el catálogo del grupo")
        self.assertEqual(self.client.post(url, self.form_data(url)).status_code, 302)
        self.assertIsNone(Product.objects.get(company=self.kumo).group_product_id)

    def test_group_entry_only_accepts_an_authorized_destination(self):
        master = self.master()
        allowed = UserCompanyAccess.objects.get(user=self.user, company=self.mega)
        outsider = UserCompanyAccess.objects.create(user=self.user, company=self.kumo)
        self.client.post(reverse("select_company_group", args=[self.group.pk]))
        picker = reverse("inventory:group_incorporation_destination", args=[master.pk])
        response = self.client.get(picker)
        self.assertContains(response, self.mega.name)
        # A selectable company in the header is not necessarily an incorporation destination.
        self.assertNotIn(outsider.pk, [access.pk for access in response.context["accesses"]])
        self.assertEqual(self.client.post(picker, {"access_id": outsider.pk}).status_code, 403)
        self.assertRedirects(self.client.post(picker, {"access_id": allowed.pk}),
                             reverse("inventory:product_from_master", args=[master.pk]), fetch_redirect_response=False)
        self.assertEqual(self.client.session["active_company_id"], str(self.mega.pk))


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL row locks")
class GroupIncorporationConcurrencyTest(CatalogOperations, TransactionTestCase):
    def setUp(self):
        catalog_fixture(self)
        grant_incorporation(self.role)

    def test_concurrent_confirmations_leave_one_local_product_and_one_audit(self):
        master = self.master()
        barrier = Barrier(2)

        def create(sku):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                product = Product(company=self.mega, name=master.name, unit=self.unit, sku=sku)
                return incorporate_local_product(self.user, self.mega.pk, None, product, master_id=master.pk).pk
            except ExistingLocalProduct as exc:
                return exc.master_id
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = set(pool.map(create, ("REQ-01", "REQ-02")))
        product = Product.objects.get(company=self.mega, group_product=master)
        self.assertEqual(results, {product.pk, master.pk})
        self.assertEqual(AuditLog.objects.filter(entity_id=str(product.pk), action="LINK_PRODUCT").count(), 1)
