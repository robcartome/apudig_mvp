from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.companies.models import Company, CompanyGroup, Store, UserCompanyAccess, UserCompanyGroupAccess
from apps.companies.selectors import READ_GROUP_MEMBERS, group_stores
from apps.core.models import AuditLog
from apps.inventory.models import Product, StockByWarehouse, Unit, Warehouse
from apps.users.models import Permission, Role, RolePermission, User, UserRole, UserStore


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class CompanyGroupTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.group = CompanyGroup.objects.create(name="Grupo Tolentino")
        cls.other_group = CompanyGroup.objects.create(name="Otro grupo")
        cls.mega = Company.objects.create(name="Mega", ruc="20111111111", group=cls.group)
        cls.ferretol = Company.objects.create(name="Ferretol", ruc="20222222222", group=cls.group)
        cls.ft = Company.objects.create(name="Ferretería Tolentino", ruc="20333333333", group=cls.other_group)
        cls.kumo = Company.objects.create(name="Kumo", ruc="20444444444")
        cls.main = Store.objects.create(name="Almacén principal", company=cls.mega)
        cls.secondary = Store.objects.create(name="Sucursal reservada", company=cls.mega)
        cls.la_soledad = Store.objects.create(name="La Soledad", company=cls.ferretol)
        cls.remote = Store.objects.create(name="Sucursal exterior", company=cls.ft)
        cls.shoe_store = Store.objects.create(name="Zapatería", company=cls.kumo)
        cls.user = User.objects.create_user(email="worker@example.com", password="secret")
        cls.platform = User.objects.create_superuser(email="platform@example.com", password="secret")
        cls.group_access = UserCompanyGroupAccess.objects.create(user=cls.user, group=cls.group)
        cls.main_access = UserCompanyAccess.objects.create(user=cls.user, company=cls.mega, store=cls.main)
        cls.assignment = UserStore.objects.create(user=cls.user, store=cls.main, role="WAREHOUSE")
        cls.role = Role.objects.create(name="WAREHOUSE")
        cls.read = Permission.objects.get(code=READ_GROUP_MEMBERS)

    def setUp(self):
        self.client.force_login(self.user)
        self.workspace = reverse("company_group_workspace")

    def select_group(self, group=None):
        return self.client.post(reverse("select_company_group", args=[(group or self.group).pk]))

    def test_group_switch_clears_operation_and_only_lists_authorized_stores(self):
        RolePermission.objects.create(role=self.role, permission=self.read)
        unit = Unit.objects.create(code="NIU", name="Unidad")
        product = Product.objects.create(company=self.mega, name="Stock de Mega", sku="LOCAL-1", unit=unit)
        warehouse = Warehouse.objects.create(store=self.main, name="Stock operativo")
        StockByWarehouse.objects.create(product=product, warehouse=warehouse, quantity=5)
        self.client.post(reverse("select_company"), {"access_id": self.main_access.pk})
        self.assertContains(self.client.get(reverse("select_company")), self.group.name)
        self.assertRedirects(self.select_group(), self.workspace)
        self.assertNotIn("active_company_id", self.client.session)
        self.assertNotIn("active_store_id", self.client.session)
        response = self.client.get(self.workspace)
        self.assertContains(response, self.main.name)
        self.assertContains(response, self.mega.name)
        for excluded in (self.secondary.name, self.ferretol.name, self.ft.name, self.kumo.name):
            self.assertNotContains(response, excluded)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(self.client.get(reverse("api_v1_warehouses_list")).status_code, 403)
        export = self.client.get(reverse("inventory:stock_report_detail"), {"format": "excel", "run": "1"})
        self.assertContains(export, "Esta página requiere una empresa activa")
        self.assertNotContains(export, product.name)

    def test_group_and_local_permission_are_independent(self):
        self.assertRedirects(self.select_group(), self.workspace)
        # The header lists selectable contexts; membership data uses its own scope.
        self.assertNotIn(self.main, self.client.get(self.workspace).context["group_stores"])
        self.assertFalse(group_stores(self.user, self.group.pk, "read.unconfigured").exists())
        RolePermission.objects.create(role=self.role, permission=self.read)
        self.assertContains(self.client.get(self.workspace), self.main.name)
        RolePermission.objects.filter(role=self.role, permission=self.read).delete()
        self.assertNotIn(self.main, self.client.get(self.workspace).context["group_stores"])

    def test_group_uuid_requires_explicit_grant_and_an_active_local_context(self):
        self.assertEqual(self.select_group(self.other_group).status_code, 404)
        UserCompanyGroupAccess.objects.create(user=self.user, group=self.other_group, can_manage_catalog=True)
        self.assertEqual(self.select_group(self.other_group).status_code, 404)
        UserStore.objects.create(user=self.user, store=self.remote, role="ADMIN")
        self.assertRedirects(self.select_group(self.other_group), self.workspace)
        self.assertContains(self.client.get(self.workspace), self.remote.name)
        self.assertNotIn(self.main, self.client.get(self.workspace).context["group_stores"])

    def test_company_admin_does_not_inherit_group_permission(self):
        admin = Role.objects.create(name="ADMIN")
        UserRole.objects.create(user=self.user, company=self.ft, role=admin)
        self.assertEqual(self.select_group(self.other_group).status_code, 404)
        self.client.force_login(self.platform)
        self.assertEqual(self.select_group(self.group).status_code, 404)

    def test_revocation_disables_the_active_context_and_has_no_company_fallback(self):
        self.select_group()
        self.group_access.is_active = False
        self.group_access.save(update_fields=["is_active"])
        stale = self.client.session
        stale["active_company_id"] = str(self.kumo.pk)
        stale["active_store_id"] = str(self.shoe_store.pk)
        stale.save()
        self.assertEqual(self.client.get(self.workspace).status_code, 404)
        self.assertNotIn("active_group_id", self.client.session)
        self.assertNotIn("active_company_id", self.client.session)

    def test_group_company_store_and_assignment_deactivation_remove_access(self):
        for record, field in ((self.group, "is_active"), (self.mega, "is_active"), (self.main, "active"), (self.assignment, "is_active")):
            with self.subTest(record=record):
                self.select_group()
                setattr(record, field, False)
                record.save(update_fields=[field])
                self.assertEqual(self.client.get(self.workspace).status_code, 404)
                setattr(record, field, True)
                record.save(update_fields=[field])

    def test_detach_and_select_independent_company(self):
        self.select_group()
        self.mega.group = None
        self.mega.save(update_fields=["group"])
        self.assertEqual(self.client.get(self.workspace).status_code, 404)
        access = UserCompanyAccess.objects.create(user=self.user, company=self.kumo, store=self.shoe_store)
        UserStore.objects.create(user=self.user, store=self.shoe_store)
        response = self.client.get(reverse("select_company"))
        self.assertNotContains(response, "Grupos empresariales")
        self.assertRedirects(self.client.post(reverse("select_company"), {"access_id": access.pk}), reverse("dashboard"), fetch_redirect_response=False)
        self.assertEqual(self.client.session["active_company_id"], str(self.kumo.pk))

    def test_group_access_is_unique(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            UserCompanyGroupAccess.objects.create(user=self.user, group=self.group)

    def test_admin_audits_membership_and_permission_changes(self):
        self.client.force_login(self.platform)
        response = self.client.post(reverse("admin:companies_company_change", args=[self.kumo.pk]), {
            "name": self.kumo.name, "ruc": self.kumo.ruc, "is_active": "on", "group": self.group.pk,
        })
        self.assertEqual(response.status_code, 302)
        self.kumo.refresh_from_db()
        self.assertEqual(self.kumo.group, self.group)
        record = AuditLog.objects.get(action="SET_COMPANY_GROUP", entity_id=str(self.kumo.pk))
        self.assertEqual(record.user, self.platform)
        self.assertEqual(record.meta_data, {"before": None, "after": str(self.group.pk)})

        url = reverse("admin:companies_usercompanygroupaccess_change", args=[self.group_access.pk])
        response = self.client.post(url, {"can_manage_catalog": "on"})
        self.assertEqual(response.status_code, 302)
        record = AuditLog.objects.get(entity="UserCompanyGroupAccess", entity_id=str(self.group_access.pk))
        self.assertTrue(record.meta_data["before"]["is_active"])
        self.assertFalse(record.meta_data["after"]["is_active"])
        self.assertTrue(record.meta_data["after"]["can_manage_catalog"])

    def test_staff_cannot_manage_groups(self):
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.assertEqual(self.client.get(reverse("admin:companies_companygroup_add")).status_code, 403)
        self.assertEqual(self.client.get(reverse("admin:companies_usercompanygroupaccess_add")).status_code, 403)
