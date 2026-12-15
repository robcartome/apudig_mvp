import json
from io import StringIO

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase
from django.urls import reverse

from apps.companies.models import Company, Store, UserCompanyAccess
from apps.inventory.forms import CategoryForm, ProductFamilyForm, ProductForm
from apps.inventory.models import Category, ProductFamily, Product, Unit
from apps.inventory.services import save_category
from apps.users.models import User, UserStore, Permission


class ProductFamilyTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name="A", ruc="20100000001")
        self.other = Company.objects.create(name="B", ruc="20100000002")
        self.family = ProductFamily.objects.create(company=self.company, code="HE", name="Herramientas")

    def category(self, **kwargs):
        return save_category(Category(family=self.family, name="Escaleras"), company=self.company, **kwargs)

    def test_product_form_displays_category_code_and_name(self):
        category = self.category(automatic=True)
        legacy = Category.objects.create(company=self.company, code="LEGACY", name="Anterior")
        form = ProductForm(company=self.company)
        labels = dict(form.fields["category"].choices)
        self.assertEqual(labels[category.pk], f"{category.code} — Escaleras")
        self.assertEqual(labels[legacy.pk], "LEGACY — Anterior")

    def test_family_validation_and_tenant_uniqueness(self):
        for code in ("H", "he", "H-", "ÁB"):
            with self.assertRaises(ValidationError):
                ProductFamily(company=self.company, code=code, name="Invalid").full_clean()
        duplicate = ProductFamilyForm({"code": "HE", "name": "Duplicate", "active": True}, company=self.company)
        self.assertFalse(duplicate.is_valid())
        ProductFamily.objects.create(company=self.other, code="HE", name="Other")
        for code in ("10", "A1"):
            ProductFamily.objects.create(company=self.company, code=code, name="Valid")
        self.assertNotIn("last_category_number", ProductFamilyForm().fields)

    def test_automatic_and_manual_numbers_do_not_reuse_gaps(self):
        self.assertEqual(self.category(automatic=True).code, "HE01")
        self.assertEqual(self.category(sequence_number=10).code, "HE10")
        self.assertEqual(self.category(automatic=True).code, "HE11")
        with self.assertRaises(ValidationError):
            self.category(sequence_number=4)
        self.family.refresh_from_db()
        self.assertEqual(self.family.last_category_number, 11)

    def test_numeric_family_generates_category_codes(self):
        family = ProductFamily.objects.create(company=self.company, code="20", name="Herramientas")
        category = save_category(Category(family=family, name="Eléctricas"), company=self.company, automatic=True)
        self.assertEqual(category.code, "2001")
        self.assertEqual(category.numbering_prefix, "2001")

    def test_limit_and_inactive_family(self):
        self.assertEqual(self.category(sequence_number=99).code, "HE99")
        with self.assertRaises(ValidationError):
            self.category(automatic=True)
        self.family.refresh_from_db()
        self.family.active = False
        self.family.save()
        with self.assertRaises(ValidationError):
            self.category(sequence_number=100)

    def test_company_mismatch_and_missing_context(self):
        with self.assertRaises(ValidationError):
            save_category(Category(family=self.family, name="X"), company=self.other, automatic=True)
        with self.assertRaises(ValidationError):
            save_category(Category(name="X"), company=None, automatic=True)

    def test_numbering_and_family_code_are_frozen(self):
        cat = self.category(automatic=True)
        for attr, value in (("code", "OTHER"), ("sequence_number", 2), ("family", None)):
            cat.refresh_from_db()
            setattr(cat, attr, value)
            with self.assertRaises(ValidationError):
                cat.save()
        self.family.code = "OT"
        with self.assertRaises(ValidationError):
            self.family.save()

    def test_stale_family_edit_cannot_reset_counter(self):
        self.category(sequence_number=8)
        self.family.name = "New name"
        self.family.save()
        self.family.refresh_from_db()
        self.assertEqual(self.family.last_category_number, 8)

    def test_deletion_protects_used_and_numbered_masters(self):
        cat = self.category(automatic=True)
        with self.assertRaises(ProtectedError), transaction.atomic():
            Category.objects.filter(pk=cat.pk).delete()
        with self.assertRaises(ProtectedError), transaction.atomic():
            self.family.delete()
        legacy = Category.objects.create(company=self.company, code="OLD", name="Legacy")
        unit = Unit.objects.create(code="UND", name="Unidad")
        Product.objects.create(company=self.company, category=legacy, unit=unit, name="X", sku="free-sku")
        with self.assertRaises(ProtectedError), transaction.atomic():
            legacy.delete()

    def test_legacy_code_and_product_are_preserved_on_configuration(self):
        cat = Category.objects.create(company=self.company, code="ESC", name="Legacy")
        cat.family = self.family
        save_category(cat, company=self.company, sequence_number=7)
        cat.refresh_from_db()
        self.assertEqual(cat.code, "ESC")
        self.assertEqual(cat.numbering_prefix, "HE07")

    def test_counter_rolls_back_if_category_code_collides(self):
        Category.objects.create(company=self.company, code="HE01", name="Old")
        with self.assertRaises(ValidationError):
            self.category(automatic=True)
        self.family.refresh_from_db()
        self.assertEqual(self.family.last_category_number, 0)

    def test_category_form_automatic_and_manual(self):
        self.assertTrue(CategoryForm(company=self.company)["enable_product_codes"].value())
        legacy = Category.objects.create(company=self.company, code="LEG", name="Legacy")
        self.assertFalse(CategoryForm(instance=legacy, company=self.company)["enable_product_codes"].value())
        for mode, number, expected in (("automatic", "", "HE01"), ("manual", 6, "HE06")):
            form = CategoryForm({"family": self.family.pk, "name": "X", "numbering_mode": mode, "sequence_number": number, "active": True}, company=self.company)
            self.assertTrue(form.is_valid(), form.errors)
            self.assertEqual(form.save().code, expected)

    def test_product_selection_and_legacy_inactive_category(self):
        unit = Unit.objects.create(code="UND", name="Unidad")
        cat = self.category(automatic=True)
        data = {"sku": "manual", "name": "X", "unit": unit.pk, "category": cat.pk, "family": self.family.pk, "price_purchase": 0, "price_sale": 0, "tax_affectation": "10"}
        self.assertTrue(ProductForm(data, company=self.company).is_valid())
        data["family"] = ""
        form = ProductForm(data, company=self.company)
        self.assertFalse(form.is_valid())
        self.assertIn("category", form.errors)
        legacy = Category.objects.create(company=self.company, code="OLD", name="Old", active=False)
        product = Product.objects.create(company=self.company, unit=unit, category=legacy, name="Old", sku="unchanged")
        data.update(category=legacy.pk, sku="unchanged")
        form = ProductForm(data, company=self.company, instance=product)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().sku, "unchanged")
        data.update(category=cat.pk, family=self.family.pk)
        self.assertFalse(ProductForm(data, company=self.other).is_valid())

    def test_database_constraints_reject_invalid_number_and_family_code(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Category.objects.bulk_create([Category(company=self.company, family=self.family, code="BAD", name="X", sequence_number=0)])
        with self.assertRaises(IntegrityError), transaction.atomic():
            ProductFamily.objects.filter(pk=self.family.pk).update(code="h1")

    def test_counters_and_deletion_remain_protected_after_deactivation(self):
        category = self.category(automatic=True)
        category.active = False
        category.name = "Updated"
        category.save()
        self.assertEqual(self.category(automatic=True).code, "HE02")
        with self.assertRaises(ProtectedError), transaction.atomic():
            category.delete()
        self.assertEqual(category.code, "HE01")

    def test_admin_protects_counter_and_tenant_maintenance(self):
        from django.contrib.admin.sites import AdminSite
        from django.test import RequestFactory
        from apps.inventory.admin import ProductFamilyAdmin, CategoryAdmin
        family_admin = ProductFamilyAdmin(ProductFamily, AdminSite())
        category_admin = CategoryAdmin(Category, AdminSite())
        user = User.objects.create_user(email="staff@example.com", is_staff=True)
        request = RequestFactory().get("/admin/")
        request.user = user
        self.assertFalse(family_admin.has_view_permission(request))
        self.assertFalse(category_admin.has_change_permission(request))
        self.assertIn("last_category_number", family_admin.get_readonly_fields(request))
        self.assertIn("sequence_number", category_admin.get_readonly_fields(request))

    def test_product_model_validation_rejects_foreign_category_in_admin(self):
        unit = Unit.objects.create(code="UND", name="Unidad")
        category = self.category(automatic=True)
        product = Product(company=self.other, unit=unit, category=category, name="X", sku="manual")
        with self.assertRaises(ValidationError):
            product.full_clean()

    def test_read_only_diagnostic(self):
        Category.objects.create(code="HE02", name="Legacy")
        unit = Unit.objects.create(code="AUD", name="Audit")
        Product.objects.create(company=self.company, unit=unit, name="Legacy", sku="zz011000")
        out = StringIO()
        call_command("audit_product_classification", stdout=out)
        report = json.loads(out.getvalue())
        self.assertEqual(report["categories_without_company"], 1)
        self.assertEqual(report["structured_category_candidates"], 1)
        self.assertEqual(report["products_without_category"], 1)
        self.assertEqual(report["structured_product_candidates"], 1)
        self.assertEqual(report["categories_pending_enablement"], 1)
        self.assertEqual(report["existing_prefix_maxima"], [{"company": str(self.company.pk), "prefix": "ZZ01", "highest_number": 1000, "known": False}])
        self.assertEqual(ProductFamily.objects.get(pk=self.family.pk).last_category_number, 0)

    def test_diagnostic_refuses_pending_inventory_migrations(self):
        from unittest.mock import patch, Mock
        from django.core.management.base import CommandError
        with patch("apps.inventory.management.commands.audit_product_classification.MigrationExecutor") as executor:
            executor.return_value.migration_plan.return_value = [(Mock(app_label="inventory"), False)]
            with self.assertRaisesMessage(CommandError, "migraciones de inventario pendientes"):
                call_command("audit_product_classification", stdout=StringIO())


class ClassificationViewsTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name="A", ruc="20100000001")
        self.other = Company.objects.create(name="B", ruc="20100000002")
        self.user = User.objects.create_user(email="family@example.com", password="testpass")
        self.store = Store.objects.create(company=self.company, name="Principal")
        UserCompanyAccess.objects.create(user=self.user, company=self.company, store=self.store, is_default=True)
        self.assignment = UserStore.objects.create(user=self.user, store=self.store, role="ADMIN")
        self.client.force_login(self.user)
        session = self.client.session
        session.update({"active_company_id": str(self.company.pk), "active_store_id": str(self.store.pk)})
        session.save()

    def test_family_crud_search_and_protected_delete(self):
        response = self.client.post(reverse("inventory:family_create"), {"code": "HE", "name": "Tools", "active": True})
        self.assertEqual(response.status_code, 302)
        family = ProductFamily.objects.get(company=self.company)
        self.assertContains(self.client.get(reverse("inventory:family_list") + "?q=Tools"), "Tools")
        self.assertNotContains(self.client.get(reverse("inventory:family_list") + "?q=Missing"), "Tools")
        response = self.client.post(reverse("inventory:family_update", args=[family.pk]), {"code": "HE", "name": "Updated"})
        self.assertEqual(response.status_code, 302)
        family.refresh_from_db()
        self.assertFalse(family.active)
        self.client.post(reverse("inventory:family_delete", args=[family.pk]))
        self.assertFalse(ProductFamily.objects.exists())

    def test_permissions_and_foreign_url(self):
        foreign = ProductFamily.objects.create(company=self.other, code="HE", name="Foreign")
        self.assertEqual(self.client.get(reverse("inventory:family_update", args=[foreign.pk])).status_code, 404)
        self.assignment.role = "SELLER"
        self.assignment.save()
        Permission.objects.create(code="manage.inventory.products", module="inventory.products", action_name="manage", description="Manage")
        for route in ("family_list", "family_create", "category_create"):
            self.assertEqual(self.client.get(reverse("inventory:" + route)).status_code, 403)

    def test_without_context_redirects(self):
        self.client.session.flush()
        self.client.force_login(self.user)
        # Middleware may select the default access; remove that access first.
        UserCompanyAccess.objects.all().delete()
        self.assertEqual(self.client.get(reverse("inventory:family_create")).status_code, 302)

    def test_category_creation_and_search_family_filter(self):
        family = ProductFamily.objects.create(company=self.company, code="HE", name="Tools")
        response = self.client.post(reverse("inventory:category_create"), {"family": family.pk, "name": "Ladders", "numbering_mode": "automatic", "active": True})
        self.assertEqual(response.status_code, 302)
        cat = Category.objects.get(company=self.company)
        self.assertEqual(cat.code, "HE01")
        self.assertContains(self.client.get(reverse("inventory:api_category_search") + "?family=" + str(family.pk)), "Ladders")
        self.assertJSONEqual(self.client.get(reverse("inventory:api_category_search") + "?family=").content, {"results": []})

    def test_category_number_conflict_preserves_form_and_protected_delete(self):
        family = ProductFamily.objects.create(company=self.company, code="HE", name="Tools")
        cat = save_category(Category(family=family, name="First"), company=self.company, sequence_number=5)
        response = self.client.post(reverse("inventory:category_create"), {"family": family.pk, "name": "Second", "numbering_mode": "manual", "sequence_number": 3, "active": True})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "consumido")
        response = self.client.post(reverse("inventory:category_delete", args=[cat.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Category.objects.filter(pk=cat.pk).exists())

    def test_category_can_enable_product_codes_from_maintenance(self):
        family = ProductFamily.objects.create(company=self.company, code="ZZ", name="Family")
        response = self.client.post(reverse("inventory:category_create"), {"family": family.pk, "name": "Category", "numbering_mode": "automatic", "enable_product_codes": "on", "active": "on"})
        self.assertEqual(response.status_code, 302)
        category = Category.objects.get(company=self.company)
        self.assertTrue(category.product_codes_enabled)
        response = self.client.post(reverse("inventory:category_update", args=[category.pk]), {"name": "Category", "active": "on", "enable_product_codes": "on"})
        self.assertEqual(response.status_code, 302)
        category.refresh_from_db()
        self.assertTrue(category.product_codes_enabled)

    def test_unconfigured_category_cannot_enable_product_codes(self):
        response = self.client.post(reverse("inventory:category_create"), {"code": "OLD", "name": "Legacy", "numbering_mode": "legacy", "enable_product_codes": "on", "active": "on"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "asigna una familia y numeración")
        self.assertFalse(Category.objects.exists())
