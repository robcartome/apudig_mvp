from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.core.models import AuditLog
from apps.inventory.group_catalog_batch import confirm_batch, pending_batch_products, review_batch
from apps.inventory.group_catalog_services import create_master_with_products, master_fields_from_product, product_version
from apps.inventory.models import GroupProduct, Product
from apps.inventory.tests.test_group_catalog import CatalogOperations, catalog_fixture


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class GroupCatalogBatchTest(CatalogOperations, TestCase):
    @classmethod
    def setUpTestData(cls):
        catalog_fixture(cls)

    def review(self, *products):
        return review_batch(self.user, self.group.pk, [p.pk for p in products])

    def confirm(self, proposals):
        return confirm_batch(self.user, self.group.pk, [p["snapshot"] for p in proposals])

    def login_group(self):
        self.client.force_login(self.user)
        self.client.post(reverse("select_company_group", args=[self.group.pk]))
        return reverse("inventory:group_catalog_batch")

    def test_single_historical_product_can_create_master_without_recreating_local_product(self):
        product = self.product(self.mega)
        before = Product.objects.values().get(pk=product.pk)
        master = create_master_with_products(self.user, self.group.pk, master_fields_from_product(product), {
            product.pk: product_version(product),
        })
        after = Product.objects.values().get(pk=product.pk)
        for field in before:
            if field not in {"group_product_id", "updated_at", "group_linked_by_id", "group_linked_at"}:
                self.assertEqual(before[field], after[field], field)
        self.assertEqual(after["group_product_id"], master.pk)
        self.assertTrue(AuditLog.objects.filter(entity="GroupProductLink", entity_id=str(product.pk)).exists())

    def test_review_writes_nothing_and_confirm_links_shared_sku_and_unique_product(self):
        left = self.product(self.mega)
        right = self.product(self.ferretol)
        unique = self.product(self.mega, "OTHER", name="Martillo acero")
        proposals = self.review(left, unique)
        self.assertFalse(GroupProduct.objects.exists())
        self.assertFalse(AuditLog.objects.filter(entity="GroupProductLink").exists())
        self.assertEqual(self.confirm(proposals), (2, 3))
        left.refresh_from_db()
        right.refresh_from_db()
        self.assertEqual(left.group_product_id, right.group_product_id)
        self.assertIsNone(left.group_factor)

    def test_same_sku_conflicting_identity_is_blocked(self):
        left = self.product(self.mega)
        self.product(self.ferretol, name="Martillo acero")
        proposals = self.review(left)
        self.assertTrue(proposals[0]["error"])
        with self.assertRaises(ValidationError):
            self.confirm(proposals)
        self.assertFalse(GroupProduct.objects.exists())

    def test_existing_master_and_link_are_reused(self):
        left = self.product(self.mega)
        right = self.product(self.ferretol)
        master = self.master(sku=left.sku)
        self.link(right, master)
        proposals = self.review(left)
        self.assertEqual(proposals[0]["master"], master)
        self.assertEqual(self.confirm(proposals), (0, 1))
        self.assertEqual(GroupProduct.objects.count(), 1)

    def test_other_group_independent_and_unauthorized_company_are_excluded(self):
        source = self.product(self.mega)
        for company in (self.ft, self.kumo, self.other):
            self.product(company)
        proposals = self.review(source)
        self.assertEqual([p.pk for p in proposals[0]["products"]], [source.pk])
        for company in (self.ft, self.kumo, self.other):
            with self.assertRaises(ValidationError):
                self.review(Product.objects.get(company=company))

    def test_revoked_grant_prevents_confirmation(self):
        proposals = self.review(self.product(self.mega))
        self.grant.is_active = False
        self.grant.save()
        with self.assertRaises(PermissionDenied):
            self.confirm(proposals)
        self.assertFalse(GroupProduct.objects.exists())

    def test_changed_product_prevents_confirmation(self):
        product = self.product(self.mega)
        proposals = self.review(product)
        product.description = "Revisado"
        product.save()
        with self.assertRaises(ValidationError):
            self.confirm(proposals)
        self.assertFalse(GroupProduct.objects.exists())

    def test_new_matching_product_requires_new_review(self):
        proposals = self.review(self.product(self.mega))
        self.product(self.ferretol)
        with self.assertRaises(ValidationError):
            self.confirm(proposals)
        self.assertFalse(GroupProduct.objects.exists())

    def test_replay_does_not_duplicate_master_or_links(self):
        proposals = self.review(self.product(self.mega))
        self.confirm(proposals)
        with self.assertRaises(ValidationError):
            self.confirm(proposals)
        self.assertEqual(GroupProduct.objects.count(), 1)

    def test_selected_batch_is_atomic_when_later_write_fails(self):
        products = [self.product(self.mega), self.product(self.mega, "OTHER", name="Martillo")]
        proposals = self.review(*products)
        from apps.inventory.group_catalog_batch import _write_link
        calls = []

        def fail_second(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise ValidationError("Fallo posterior")
            return _write_link(*args, **kwargs)

        with patch("apps.inventory.group_catalog_batch._write_link", side_effect=fail_second):
            with self.assertRaises(ValidationError):
                self.confirm(proposals)
        self.assertFalse(GroupProduct.objects.exists())
        self.assertFalse(Product.objects.filter(group_product__isnull=False).exists())
        self.assertFalse(AuditLog.objects.filter(entity="GroupProductLink").exists())

    def test_shared_filter_requires_another_authorized_company(self):
        shared = self.product(self.mega)
        self.product(self.ferretol)
        self.product(self.mega, "PRIVATE", name="Martillo")
        self.product(self.ft, "PRIVATE", name="Martillo")
        rows = pending_batch_products(self.user, self.group.pk, company=self.mega, shared_only=True)
        self.assertEqual(list(rows.values_list("pk", flat=True)), [shared.pk])

    def test_http_review_requires_explicit_confirmation_and_only_marked_proposals_apply(self):
        url = self.login_group()
        products = [self.product(self.mega), self.product(self.mega, "OTHER", name="Martillo")]
        self.assertContains(self.client.get(url), "Empresa de origen")
        response = self.client.post(url, {"company": self.mega.pk, "action": "review", "products": [p.pk for p in products]})
        self.assertContains(response, "Confirmar propuestas marcadas")
        self.assertFalse(GroupProduct.objects.exists())
        token = response.context["proposals"][0]["token"]
        result = self.client.post(url, {"company": self.mega.pk, "action": "confirm", "proposal": token})
        self.assertEqual(result.status_code, 302)
        self.assertEqual(GroupProduct.objects.count(), 1)
        self.assertEqual(Product.objects.filter(group_product__isnull=False).count(), 1)

    def test_http_tampered_token_and_company_are_rejected(self):
        url = self.login_group()
        product = self.product(self.mega)
        response = self.client.post(url, {"company": self.mega.pk, "products": product.pk})
        token = response.context["proposals"][0]["token"]
        for company, value in ((self.mega, token + "bad"), (self.ferretol, token)):
            response = self.client.post(url, {"company": company.pk, "action": "confirm", "proposal": value})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["form"].non_field_errors())
        self.assertFalse(GroupProduct.objects.exists())

    def test_pending_page_single_product_prefills_master_form(self):
        self.login_group()
        product = self.product(self.mega)
        response = self.client.get(reverse("inventory:group_unlinked_products"))
        token = next(p.catalog_selection_token for p in response.context["page_obj"] if p.pk == product.pk)
        response = self.client.post(reverse("inventory:group_master_create"), {"action": "review", "selection": token})
        self.assertEqual(response.context["form"].initial["sku"], product.sku)
        self.assertEqual(response.context["form"].initial["name"], product.name)
        self.assertFalse(GroupProduct.objects.exists())

    def test_company_selection_is_scoped_and_limit_is_enforced(self):
        url = self.login_group()
        response = self.client.get(url, {"company": self.ft.pk})
        self.assertEqual(response.status_code, 400)
        product = self.product(self.mega)
        with self.assertRaises(ValidationError):
            review_batch(self.user, self.group.pk, [product.pk] * 26)

    def test_presentation_difference_keeps_equivalence_pending(self):
        source = self.product(self.mega)
        other = self.product(self.ferretol, unit=self.box)
        proposals = self.review(source)
        self.assertFalse(proposals[0]["error"])
        self.assertEqual(self.confirm(proposals), (1, 2))
        other.refresh_from_db()
        self.assertIsNone(other.group_factor)

    def test_changed_master_requires_new_review(self):
        source = self.product(self.mega)
        master = self.master(sku=source.sku)
        proposals = self.review(source)
        master.description = "Cambio posterior"
        master.save()
        with self.assertRaises(ValidationError):
            self.confirm(proposals)
        self.assertFalse(Product.objects.filter(group_product__isnull=False).exists())

    def test_existing_company_product_blocks_second_active_link(self):
        source = self.product(self.mega)
        existing = self.product(self.mega, "OTHER")
        master = self.master(sku=source.sku)
        self.link(existing, master)
        self.assertTrue(self.review(source)[0]["error"])
