from uuid import uuid4

from django.test import TestCase, override_settings
from django.urls import reverse

from apps.companies.models import Store, UserCompanyAccess
from apps.inventory.models import GroupProduct, Movement
from apps.inventory.tests.test_group_catalog import catalog_fixture
from apps.users.models import UserStore


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class WorkContextNoticeTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        catalog_fixture(cls)
        cls.store = Store.objects.create(company=cls.mega, name="Principal")
        cls.access = UserCompanyAccess.objects.create(user=cls.user, company=cls.mega, store=cls.store)
        UserStore.objects.create(user=cls.user, store=cls.store, role=cls.role.name)

    def setUp(self):
        self.client.force_login(self.user)

    def company_context(self):
        self.client.post(reverse("select_company"), {"access_id": self.access.pk})

    def group_context(self):
        self.client.post(reverse("select_company_group", args=[self.group.pk]))

    def test_company_to_group_pages_explain_how_to_change_context(self):
        self.company_context()
        for name in ("company_group_workspace", "inventory:group_stock", "inventory:group_catalog",
                     "inventory:group_unlinked_products", "inventory:group_movement_list",
                     "purchases:group_purchase_list", "purchases:group_price_history", "sales:group_document_list"):
            response = self.client.get(reverse(name))
            self.assertContains(response, "Esta página pertenece a un grupo empresarial")
            self.assertContains(response, "Seleccionar grupo empresarial")
            self.assertEqual(response.context["required_context"], "group")
            self.assertIn("no-store", response.headers["Cache-Control"])
            self.assertEqual(self.client.session["active_company_id"], str(self.mega.pk))
            self.assertNotIn("active_group_id", self.client.session)

    def test_group_to_company_pages_explain_how_to_choose_company_and_store(self):
        self.group_context()
        for name in ("inventory:product_list", "inventory:movement_list", "purchases:document_list",
                     "sales:document_list", "sales:quotation_list", "dashboard"):
            response = self.client.get(reverse(name))
            self.assertContains(response, "Esta página requiere una empresa activa")
            self.assertContains(response, "Seleccionar empresa o sucursal")
            self.assertEqual(response.context["required_context"], "company")
            self.assertEqual(self.client.session["active_group_id"], str(self.group.pk))
            self.assertNotIn("active_company_id", self.client.session)

    def test_form_in_wrong_context_is_not_submitted_or_replayed(self):
        self.company_context()
        response = self.client.post(reverse("inventory:group_master_create"), {"name": "No publicar"})
        self.assertContains(response, "La solicitud no se procesó", status_code=409)
        self.assertFalse(GroupProduct.objects.exists())
        self.group_context()
        response = self.client.post(reverse("inventory:entry_create"), {})
        self.assertContains(response, "La solicitud no se procesó", status_code=409)
        self.assertFalse(Movement.objects.exists())

    def test_missing_record_in_correct_group_still_returns_404(self):
        self.group_context()
        self.assertEqual(self.client.get(reverse("inventory:group_master_detail", args=[uuid4()])).status_code, 404)

    def test_missing_permission_in_correct_group_still_returns_404(self):
        self.group_context()
        self.assertEqual(self.client.get(reverse("inventory:group_stock")).status_code, 404)

    def test_revoked_group_does_not_get_a_context_notice_or_restore_company(self):
        self.group_context()
        self.grant.is_active = False
        self.grant.save()
        self.assertEqual(self.client.get(reverse("inventory:group_stock")).status_code, 404)
        self.assertNotIn("active_group_id", self.client.session)
        self.assertNotIn("active_company_id", self.client.session)

    def test_anonymous_user_still_uses_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("inventory:group_stock")).status_code, 302)

    def test_api_and_ajax_contracts_are_preserved(self):
        self.group_context()
        self.assertEqual(self.client.get(reverse("api_v1_warehouses_list")).status_code, 403)
        response = self.client.get(reverse("inventory:product_list"), HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 302)

    def test_no_available_group_explains_which_access_to_request(self):
        self.company_context()
        self.grant.is_active = False
        self.grant.save()
        response = self.client.get(reverse("inventory:group_stock"))
        self.assertContains(response, "Tu usuario no tiene grupos disponibles")
        self.assertNotContains(response, self.foreign_group.name)

    def test_unknown_url_remains_a_404(self):
        self.company_context()
        self.assertEqual(self.client.get("/inventory/grupo/no-existe/otra-ruta/").status_code, 404)
