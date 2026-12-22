from django.db import models
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.companies.models import Company, CompanyGroup, Store, UserCompanyAccess, UserCompanyGroupAccess
from apps.companies.selectors import selectable_company_groups
from apps.core.models import AuditLog
from apps.inventory.models import GroupProduct, Product, Unit
from apps.users.models import Role, User, UserRole, UserStore


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class GroupAdministrationTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.platform = User.objects.create_superuser(email="platform@apudig.test", password="test-password")
        cls.target = User.objects.create_user(email="ana@apudig.test", name="Ana", password="test-password")
        cls.other_user = User.objects.create_user(email="otro@apudig.test", password="test-password")
        cls.group = CompanyGroup.objects.create(name="Grupo Tolentino")
        cls.other_group = CompanyGroup.objects.create(name="Grupo independiente")
        cls.member = Company.objects.create(name="Ferretol", ruc="20112345678", group=cls.group)
        cls.independent = Company.objects.create(name="Kumo", ruc="20212345678")
        cls.other_member = Company.objects.create(name="Empresa externa", ruc="20312345678", group=cls.other_group)
        cls.store = Store.objects.create(company=cls.member, name="La Soledad")
        cls.role = Role.objects.create(name="ADMIN")
        UserRole.objects.create(user=cls.other_user, company=cls.member, role=cls.role)
        cls.access_url = reverse("users:user_groups", args=[cls.target.pk])

    def setUp(self):
        self.client.force_login(self.platform)

    def test_list_shows_group_badges_and_filters_by_enabled_assignment(self):
        UserCompanyGroupAccess.objects.create(user=self.target, group=self.group)
        UserCompanyGroupAccess.objects.create(user=self.other_user, group=self.group, is_active=False)
        response = self.client.get(reverse("users:user_list"), {"group": self.group.pk})
        self.assertContains(response, self.target.email)
        self.assertNotContains(response, self.other_user.email)
        self.assertContains(response, self.access_url)
        self.assertContains(response, reverse("users:group_detail", args=[self.group.pk]))

    def test_administration_entry_and_settings_link_to_group_management(self):
        group_url = reverse("users:group_list")
        home = self.client.get(reverse("users:admin_panel"))
        self.assertContains(home, "Panel de administración")
        self.assertContains(home, reverse("users:company_list"))
        self.assertContains(home, reverse("users:configuracion"))
        self.assertContains(home, group_url)
        settings = self.client.get(reverse("users:configuracion"))
        self.assertContains(settings, "Organización y accesos")
        self.assertContains(settings, group_url)

    def test_companies_can_filter_group_and_assign_from_company_form(self):
        list_url = reverse("users:company_list")
        response = self.client.get(list_url, {"group": self.group.pk})
        self.assertContains(response, self.member.name)
        self.assertNotContains(response, self.independent.name)
        self.assertNotContains(response, self.other_member.name)
        response = self.client.get(list_url, {"group": "independent"})
        self.assertContains(response, self.independent.name)
        self.assertNotContains(response, self.member.name)

        edit_url = reverse("users:company_edit", args=[self.independent.pk])
        self.assertContains(self.client.get(edit_url), "Asignar grupo")
        response = self.client.post(edit_url, {"action": "assign_company_group", "group": self.group.pk})
        self.assertRedirects(response, edit_url)
        self.independent.refresh_from_db()
        self.assertEqual(self.independent.group_id, self.group.pk)
        self.assertContains(self.client.get(edit_url), reverse("users:group_detail", args=[self.group.pk]))
        self.assertTrue(AuditLog.objects.filter(action="SET_COMPANY_GROUP", entity_id=str(self.independent.pk)).exists())
        reassignment = self.client.post(edit_url, {"action": "assign_company_group", "group": self.other_group.pk})
        self.assertContains(reassignment, "Retira primero la empresa de su grupo actual.")
        self.independent.refresh_from_db()
        self.assertEqual(self.independent.group_id, self.group.pk)

    def test_create_change_group_and_add_and_remove_independent_company(self):
        response = self.client.post(reverse("users:group_create"), {"name": "Grupo nuevo", "is_active": "on"})
        group = CompanyGroup.objects.get(name="Grupo nuevo")
        detail_url = reverse("users:group_detail", args=[group.pk])
        self.assertRedirects(response, detail_url)
        self.assertContains(self.client.get(detail_url), "Empresas del grupo")
        self.assertContains(self.client.get(detail_url), self.independent.name)

        response = self.client.post(detail_url, {"action": "add_company", "company": self.independent.pk})
        self.assertRedirects(response, detail_url)
        self.independent.refresh_from_db()
        self.assertEqual(self.independent.group, group)
        response = self.client.post(detail_url, {"action": "add_company", "company": self.other_member.pk})
        self.assertEqual(response.status_code, 200)
        self.other_member.refresh_from_db()
        self.assertEqual(self.other_member.group, self.other_group)

        response = self.client.post(detail_url, {"action": "settings", "name": "Grupo actualizado"})
        self.assertRedirects(response, detail_url)
        group.refresh_from_db()
        self.assertFalse(group.is_active)
        self.assertEqual(group.name, "Grupo actualizado")

        remove_url = reverse("users:group_remove_company", args=[group.pk, self.independent.pk])
        self.assertEqual(self.client.get(remove_url).status_code, 405)
        self.assertRedirects(self.client.post(remove_url), detail_url)
        self.independent.refresh_from_db()
        self.assertIsNone(self.independent.group_id)
        changes = AuditLog.objects.filter(action="SET_COMPANY_GROUP", entity_id=str(self.independent.pk)).order_by("created_at")
        self.assertEqual(list(changes.values_list("meta_data", flat=True)), [
            {"before": None, "after": str(group.pk)}, {"before": str(group.pk), "after": None},
        ])

    def test_group_membership_removal_respects_existing_product_links(self):
        unit = Unit.objects.create(code="NIU", name="Unidad")
        master = GroupProduct.objects.create(group=self.group, name="Artículo", unit=unit)
        local = Product.objects.create(company=self.member, unit=unit, name="Artículo", sku="LOCAL-01")
        local.group_product = master
        models.Model.save(local, update_fields=["group_product"])

        response = self.client.post(reverse("users:group_remove_company", args=[self.group.pk, self.member.pk]), follow=True)
        self.assertContains(response, "Desvincula todos los productos")
        self.member.refresh_from_db()
        self.assertEqual(self.member.group_id, self.group.pk)
        self.assertFalse(AuditLog.objects.filter(action="SET_COMPANY_GROUP", entity_id=str(self.member.pk)).exists())

    def test_assign_and_revoke_without_changing_local_permissions(self):
        self.assertRedirects(self.client.post(self.access_url, {"group": self.group.pk, "can_manage_catalog": "on"}), self.access_url)
        access = UserCompanyGroupAccess.objects.get(user=self.target, group=self.group)
        self.assertTrue(access.can_manage_catalog)
        self.assertFalse(UserCompanyAccess.objects.filter(user=self.target).exists())
        self.assertContains(self.client.get(self.access_url), "Falta acceso operativo")
        self.assertFalse(selectable_company_groups(self.target).exists())

        UserStore.objects.create(user=self.target, store=self.store)
        self.assertContains(self.client.get(self.access_url), "Puede entrar")
        duplicate = self.client.post(self.access_url, {"group": self.group.pk})
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(UserCompanyGroupAccess.objects.filter(user=self.target, group=self.group).count(), 1)

        update_url = reverse("users:user_group_update", args=[self.target.pk, self.group.pk])
        self.assertEqual(self.client.get(update_url).status_code, 405)
        self.assertRedirects(self.client.post(update_url), self.access_url)
        access.refresh_from_db()
        self.assertFalse(access.is_active)
        self.assertFalse(selectable_company_groups(self.target).exists())
        self.assertTrue(UserStore.objects.filter(user=self.target, store=self.store).exists())
        self.assertEqual(list(AuditLog.objects.filter(entity_id=str(access.pk)).order_by("created_at").values_list("action", flat=True)), ["CREATE", "UPDATE"])

    def test_company_admin_neither_sees_nor_changes_group_configuration(self):
        self.client.force_login(self.other_user)
        session = self.client.session
        session["active_company_id"] = str(self.member.pk)
        session["active_store_id"] = str(self.store.pk)
        session.save()
        UserCompanyAccess.objects.create(user=self.target, company=self.member, store=self.store)
        UserCompanyGroupAccess.objects.create(user=self.target, group=self.group)
        response = self.client.get(reverse("users:user_list"), {"group": self.other_group.pk})
        self.assertContains(response, self.target.email)
        self.assertNotContains(response, self.group.name)
        self.assertNotContains(response, self.access_url)
        self.assertNotContains(self.client.get(reverse("users:admin_panel")), reverse("users:group_list"))
        self.assertNotContains(self.client.get(reverse("users:configuracion")), reverse("users:group_list"))
        self.assertNotContains(self.client.get(reverse("users:company_list")), self.group.name)
        self.assertEqual(self.client.post(reverse("users:company_edit", args=[self.member.pk]), {
            "action": "assign_company_group", "group": self.other_group.pk,
        }).status_code, 403)
        self.assertEqual(self.client.get(reverse("users:group_list")).status_code, 403)
        self.assertEqual(self.client.post(self.access_url, {"group": self.other_group.pk}).status_code, 403)
        self.assertEqual(self.client.post(reverse("users:group_remove_company", args=[self.group.pk, self.member.pk])).status_code, 403)

    def test_platform_can_set_branch_access_without_active_context(self):
        url = reverse("users:user_detail", args=[self.target.pk]) + "?tab=accesos"
        response = self.client.post(url, {
            "save_accesos": "", "access": f"{self.member.pk}|{self.store.pk}", f"store_role_{self.store.pk}": "WAREHOUSE",
        })
        self.assertRedirects(response, url)
        self.assertTrue(UserStore.objects.filter(user=self.target, store=self.store, role="WAREHOUSE").exists())
