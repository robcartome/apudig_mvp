from decimal import Decimal

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.companies.models import Company, Store, UserCompanyAccess, UserCompanyGroupAccess
from apps.inventory.group_movement_selectors import READ_GROUP_MOVEMENTS, group_movements, group_movement_stores
from apps.inventory.models import Movement, MovementType, Warehouse
from apps.inventory.tests.test_group_catalog import catalog_fixture
from apps.partners.models import DocumentType
from apps.sales.group_selectors import READ_GROUP_SALES, READ_GROUP_SALES_AMOUNTS, group_sales_stores
from apps.sales.models import SalesDocument
from apps.users.models import Permission, Role, RolePermission, UserStore


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class GroupNavigationTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        catalog_fixture(cls)
        cls.main = Store.objects.create(company=cls.mega, name="Principal MFT")
        cls.branch = Store.objects.create(company=cls.ferretol, name="Principal FT")
        cls.reserved = Store.objects.create(company=cls.ft, name="Sucursal reservada")
        cls.independent = Store.objects.create(company=cls.kumo, name="Independiente")
        cls.foreign = Store.objects.create(company=cls.other, name="Grupo exterior")
        cls.access = UserCompanyAccess.objects.create(user=cls.user, company=cls.mega, store=cls.main)
        UserStore.objects.create(user=cls.user, store=cls.main, role=cls.role.name)
        cls.document_type = DocumentType.objects.create(code="NAV", name="Comprobante", category="SALES")

    def setUp(self):
        self.client.force_login(self.user)

    def allow(self, *codes):
        for code in codes:
            permission, _ = Permission.objects.get_or_create(code=code)
            RolePermission.objects.get_or_create(role=self.role, permission=permission)

    def choose_group(self, destination=None):
        return self.client.post(reverse("select_company_group", args=[self.group.pk]),
                                {"destination": destination} if destination else {})

    def sale(self, store, number="00000001", **fields):
        return SalesDocument.objects.create(store=store, document_type=self.document_type, issue_date=timezone.now(),
                                            customer_document_type="1", customer_document_number="12345678",
                                            customer_legal_name="Cliente " + store.name, number=number, series_code="F001", **fields)

    def movement(self, store, **fields):
        return Movement.objects.create(store=store, type=MovementType.ENTRY, date=timezone.now(), **fields)

    def test_group_pages_share_sidebar_and_show_context(self):
        self.choose_group()
        for name in ("company_group_workspace", "inventory:group_catalog", "inventory:group_unlinked_products"):
            response = self.client.get(reverse(name))
            self.assertContains(response, 'id="sidebar"')
            self.assertContains(response, "Vista grupal")
            self.assertContains(response, "Cambiar contexto de trabajo")
            self.assertNotContains(response, 'href="' + reverse("sales:document_list") + '"')

    def test_company_sidebar_links_switch_context_with_post(self):
        self.client.post(reverse("select_company"), {"access_id": self.access.pk})
        response = self.client.get(reverse("inventory:product_list"))
        self.assertContains(response, 'name="destination" value="catalog"')
        self.assertContains(response, "Productos maestros")
        self.assertContains(response, reverse("inventory:product_list"))
        result = self.choose_group("catalog")
        self.assertRedirects(result, reverse("inventory:group_catalog"), fetch_redirect_response=False)
        self.assertNotIn("active_company_id", self.client.session)

    def test_group_switch_rejects_get_and_does_not_accept_external_destination(self):
        self.assertEqual(self.client.get(reverse("select_company_group", args=[self.group.pk])).status_code, 405)
        response = self.choose_group("https://example.com")
        self.assertRedirects(response, reverse("company_group_workspace"), fetch_redirect_response=False)

    def test_group_to_company_switch_clears_group_and_starts_company_dashboard(self):
        self.choose_group()
        response = self.client.post(reverse("select_company"), {"access_id": self.access.pk})
        self.assertRedirects(response, reverse("dashboard"), fetch_redirect_response=False)
        self.assertNotIn("active_group_id", self.client.session)
        self.assertEqual(self.client.session["active_company_id"], str(self.mega.pk))

    def test_group_permissions_are_required_for_both_menu_and_direct_url(self):
        self.choose_group()
        response = self.client.get(reverse("company_group_workspace"))
        for name in ("sales:group_document_list", "inventory:group_movement_list"):
            self.assertNotContains(response, reverse(name))
            self.assertEqual(self.client.get(reverse(name)).status_code, 404)

    def test_sales_require_local_read_permission_in_addition_to_group_permission(self):
        self.allow(READ_GROUP_SALES)
        self.assertFalse(group_sales_stores(self.user, self.group.pk).exists())
        self.allow("read.sales.documents")
        self.assertEqual(set(group_sales_stores(self.user, self.group.pk)), {self.main, self.branch})

    def test_sales_list_excludes_unauthorized_other_group_and_independent_records(self):
        self.allow(READ_GROUP_SALES, "read.sales.documents")
        for store in (self.main, self.branch, self.reserved, self.independent, self.foreign):
            self.sale(store)
        self.choose_group()
        response = self.client.get(reverse("sales:group_document_list"))
        self.assertEqual(response.context["page_obj"].paginator.count, 2)
        for store in (self.reserved, self.independent, self.foreign):
            self.assertNotContains(response, "Cliente " + store.name)

    def test_sales_amounts_are_hidden_until_explicitly_granted(self):
        self.allow(READ_GROUP_SALES, "read.sales.documents")
        self.sale(self.main, total=Decimal("98765.43"))
        self.choose_group()
        url = reverse("sales:group_document_list")
        response = self.client.get(url)
        self.assertFalse(response.context["show_amounts"])
        self.assertNotContains(response, "98765")
        self.allow(READ_GROUP_SALES_AMOUNTS)
        response = self.client.get(url)
        self.assertTrue(response.context["show_amounts"])
        self.assertContains(response, "98765")

    def test_sales_amount_permission_does_not_cross_store_boundaries(self):
        self.allow(READ_GROUP_SALES, "read.sales.documents")
        amount_role = Role.objects.create(name="AMOUNTS_NAV")
        RolePermission.objects.create(role=amount_role, permission=Permission.objects.get(code=READ_GROUP_SALES_AMOUNTS))
        UserStore.objects.filter(user=self.user, store=self.main).update(role=amount_role.name)
        self.sale(self.main, total=Decimal("12345.67"))
        self.sale(self.branch, total=Decimal("76543.21"))
        self.choose_group()
        response = self.client.get(reverse("sales:group_document_list"))
        self.assertContains(response, "12345")
        self.assertNotContains(response, "76543")
        self.assertContains(response, "Restringido")

    def test_permission_migrations_do_not_assign_roles_automatically(self):
        for code in (READ_GROUP_SALES, READ_GROUP_SALES_AMOUNTS, READ_GROUP_MOVEMENTS):
            permission = Permission.objects.get(code=code)
            self.assertFalse(RolePermission.objects.filter(permission=permission).exists())

    def test_list_filters_reject_unauthorized_company_store_and_invalid_dates(self):
        self.allow(READ_GROUP_SALES, "read.sales.documents", READ_GROUP_MOVEMENTS)
        self.choose_group()
        for name in ("sales:group_document_list", "inventory:group_movement_list"):
            for filters in ({"company": self.ft.pk}, {"store": self.reserved.pk},
                            {"company": self.mega.pk, "store": self.branch.pk},
                            {"date_from": "2026-12-20", "date_to": "2026-12-01"}, {"date_from": "bad"}):
                response = self.client.get(reverse(name), filters)
                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.context["form"].errors)

    def test_sales_filters_and_pagination(self):
        self.allow(READ_GROUP_SALES, "read.sales.documents")
        for number in range(26):
            self.sale(self.main, number=f"{number:08d}")
        self.sale(self.branch)
        self.choose_group()
        url = reverse("sales:group_document_list")
        response = self.client.get(url, {"company": self.mega.pk})
        self.assertEqual(response.context["page_obj"].paginator.count, 26)
        self.assertEqual(len(response.context["page_obj"]), 25)
        self.assertContains(response, "page=2")
        response = self.client.get(url, {"q": "00000025"})
        self.assertEqual(response.context["page_obj"].paginator.count, 1)

    def test_movements_exclude_other_stores_and_external_warehouse_references(self):
        self.allow(READ_GROUP_MOVEMENTS)
        visible = self.movement(self.main, reason="Movimiento autorizado")
        for store in (self.reserved, self.independent, self.foreign):
            self.movement(store)
        external = Warehouse.objects.create(store=self.reserved, name="Almacén ajeno")
        self.movement(self.main, warehouse_dest=external)
        stores = group_movement_stores(self.user, self.group.pk)
        self.assertEqual(list(group_movements(stores).values_list("pk", flat=True)), [visible.pk])
        self.choose_group()
        response = self.client.get(reverse("inventory:group_movement_list"))
        self.assertContains(response, "Movimiento autorizado")
        self.assertNotContains(response, external.name)

    def test_group_grant_revocation_removes_all_navigation_and_queries(self):
        self.allow(READ_GROUP_MOVEMENTS, READ_GROUP_SALES, "read.sales.documents")
        self.choose_group()
        UserCompanyGroupAccess.objects.filter(pk=self.grant.pk).update(is_active=False)
        for name in ("company_group_workspace", "sales:group_document_list", "inventory:group_movement_list"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 404)

    def test_new_lists_are_read_only(self):
        self.allow(READ_GROUP_MOVEMENTS, READ_GROUP_SALES, "read.sales.documents")
        self.choose_group()
        for name in ("sales:group_document_list", "inventory:group_movement_list"):
            self.assertEqual(self.client.post(reverse(name), {}).status_code, 405)

    def test_independent_company_has_no_group_menus(self):
        from apps.users.models import UserRole
        UserRole.objects.create(user=self.user, company=self.kumo, role=self.role)
        access = UserCompanyAccess.objects.create(user=self.user, company=self.kumo, store=self.independent)
        UserStore.objects.create(user=self.user, store=self.independent, role=self.role.name)
        self.client.post(reverse("select_company"), {"access_id": access.pk})
        response = self.client.get(reverse("inventory:product_list"))
        self.assertNotContains(response, 'name="destination"')
        self.assertContains(response, "Cambiar contexto de trabajo")
