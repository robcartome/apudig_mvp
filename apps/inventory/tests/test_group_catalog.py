import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from io import StringIO
from threading import Barrier, Event
from unittest.mock import patch
from unittest import skipUnless

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import IntegrityError, close_old_connections, connection, connections, models, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.companies.models import Company, CompanyGroup, Store, UserCompanyAccess, UserCompanyGroupAccess
from apps.core.models import AuditLog
from apps.inventory.group_catalog_selectors import MANAGE_EQUIVALENCE, READ_PRODUCTS
from apps.inventory import group_catalog_services
from apps.inventory.group_catalog_services import CATALOG_PERMISSIONS, change_link, create_master_with_products, product_version, save_master
from apps.inventory.group_matching import compare, evidence, matching_products
from apps.inventory.models import Brand, Category, GroupProduct, MovementDetail, Product, ProductFamily, ProductSupplier, StockByWarehouse, Unit, Warehouse
from apps.inventory.product_codes import save_product
from apps.inventory.services import confirm_movement, register_entry, save_category, set_product_active
from apps.partners.models import Supplier
from apps.users.models import Permission, Role, RolePermission, User, UserRole


def catalog_fixture(target):
    target.group = CompanyGroup.objects.create(name="Grupo Tolentino")
    target.foreign_group = CompanyGroup.objects.create(name="Grupo excluido")
    target.mega = Company.objects.create(name="Mega Ferretero", ruc="20111111111", group=target.group)
    target.ferretol = Company.objects.create(name="Ferretol", ruc="20222222222", group=target.group)
    target.ft = Company.objects.create(name="FT reservado", ruc="20333333333", group=target.group)
    target.kumo = Company.objects.create(name="Kumo", ruc="20444444444")
    target.other = Company.objects.create(name="Otra empresa", ruc="20555555555", group=target.foreign_group)
    target.user = User.objects.create_user(email="catalog@example.com", password="test-password")
    target.grant = UserCompanyGroupAccess.objects.create(user=target.user, group=target.group, can_manage_catalog=True)
    target.role = Role.objects.create(name="CATALOG_TEST")
    for code in CATALOG_PERMISSIONS:
        permission, _ = Permission.objects.get_or_create(code=code)
        RolePermission.objects.create(role=target.role, permission=permission)
    for company in (target.mega, target.ferretol):
        UserCompanyAccess.objects.create(user=target.user, company=company)
        UserRole.objects.create(user=target.user, role=target.role, company=company)
    target.unit = Unit.objects.create(code="NIU", name="Unidad")
    target.box = Unit.objects.create(code="BX", name="Caja")


class CatalogOperations:
    def product(self, company, sku="GA00001", *, name='Unión PVC 1/2"', unit=None, **fields):
        brand = Brand.objects.get_or_create(company=company, name="NICOLL")[0] if company else None
        return Product.objects.create(company=company, sku=sku, name=name, unit=unit or self.unit, brand=brand, **fields)

    def master(self, **fields):
        data = {"name": 'Unión PVC 1/2"', "brand_name": "NICOLL", "unit": self.unit, **fields}
        return save_master(self.user, self.group.pk, data)

    def link(self, product, master, **fields):
        return change_link(self.user, self.group.pk, product.pk, product_version(product), master_id=master.pk if master else None, **fields)


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class GroupCatalogTest(CatalogOperations, TestCase):
    @classmethod
    def setUpTestData(cls):
        catalog_fixture(cls)

    def test_optional_normalized_master_sku_and_group_uniqueness(self):
        master = self.master(sku=" ga-01 ")
        self.assertEqual(master.sku, "GA-01")
        with self.assertRaises(ValidationError):
            self.master(name="Otro artículo", sku="Ga-01")
        self.assertEqual(self.master(name="Artículo sin SKU").sku, "")
        self.assertEqual(GroupProduct.objects.create(group=self.foreign_group, name=master.name, unit=self.unit, sku="GA-01").sku, "GA-01")

    def test_same_and_different_local_skus_keep_their_identity(self):
        mega = self.product(self.mega)
        ferretol = self.product(self.ferretol)
        master = create_master_with_products(
            self.user, self.group.pk, {"name": mega.name, "unit": self.unit, "brand_name": "NICOLL"},
            {p.pk: product_version(p) for p in (mega, ferretol)},
        )
        UserCompanyAccess.objects.create(user=self.user, company=self.ft)
        UserRole.objects.create(user=self.user, role=self.role, company=self.ft)
        ft = self.product(self.ft, "UNI00015")
        self.link(ft, master)
        self.assertEqual(set(master.local_products.values_list("pk", "sku")), {(mega.pk, "GA00001"), (ferretol.pk, "GA00001"), (ft.pk, "UNI00015")})

    def test_conflict_and_different_measures_roll_back_the_entire_selection(self):
        mega = self.product(self.mega)
        for name in ("Martillo de acero", 'Unión PVC 3/4"'):
            local = self.product(self.ferretol, name=name)
            with self.assertRaises(ValidationError):
                create_master_with_products(
                    self.user, self.group.pk, {"name": mega.name, "unit": self.unit},
                    {p.pk: product_version(p) for p in (mega, local)},
                )
            self.assertFalse(GroupProduct.objects.exists())
            self.assertFalse(Product.objects.filter(group_product__isnull=False).exists())
            local.delete()

    def test_matching_uses_supplier_identity_and_explains_presentation(self):
        products = [self.product(self.mega), self.product(self.ferretol, "OTRO", unit=self.box)]
        for product in products:
            supplier = Supplier.objects.create(company=product.company, document_number="20666666666", name="Proveedor")
            ProductSupplier.objects.create(product=product, supplier=supplier, supplier_code="PR-1")
        left, right = [evidence(p) for p in matching_products(Product.objects.filter(pk__in=[p.pk for p in products]))]
        classification, signals = compare(left, right)
        self.assertEqual(classification, "Presentación diferente")
        self.assertIn("código igual para el mismo RUC proveedor", signals)
        ProductSupplier.objects.filter(product=products[-1]).update(supplier_code="PR-2")
        left, right = [evidence(p) for p in matching_products(Product.objects.filter(pk__in=[p.pk for p in products]))]
        self.assertNotIn("código igual para el mismo RUC proveedor", compare(left, right)[1])

    def test_equivalence_pending_verified_and_invalid(self):
        product = self.product(self.ferretol, unit=self.box)
        master = self.master()
        for factor, source in [(0, "empaque"), (-10, "empaque"), (10, "")]:
            with self.assertRaises(ValidationError):
                self.link(product, master, factor=factor, justification=source)
        pending = self.link(product, master)
        self.assertIsNone(pending.group_factor)
        verified = self.link(pending, master, factor=Decimal("10"), justification="Ficha del fabricante: caja de 10", reason="Verificación de empaque")
        verified.refresh_from_db()
        self.assertEqual(verified.group_factor, Decimal("10"))
        self.assertEqual(verified.unit, self.box)
        self.assertEqual(AuditLog.objects.filter(entity="GroupProductLink", entity_id=str(product.pk)).count(), 2)

    def test_groups_and_partial_permissions_are_enforced_on_write(self):
        master = self.master()
        for company in (None, self.kumo, self.other, self.ft):
            product = self.product(company)
            with self.assertRaises(PermissionDenied):
                self.link(product, master)
        product = self.product(self.mega)
        foreign = GroupProduct.objects.create(group=self.foreign_group, name="Ajeno", unit=self.unit)
        with self.assertRaises(PermissionDenied):
            self.link(product, foreign)
        RolePermission.objects.filter(role=self.role, permission__code=MANAGE_EQUIVALENCE).delete()
        with self.assertRaises(PermissionDenied):
            self.link(product, master, factor=1, justification="Verificado")
        self.grant.is_active = False
        self.grant.save(update_fields=["is_active"])
        with self.assertRaises(PermissionDenied):
            self.link(product, master)

    def test_explicit_permissions_are_required_even_for_admin(self):
        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])
        RolePermission.objects.filter(role=self.role, permission__code="manage.company_groups.catalog").delete()
        with self.assertRaises(PermissionDenied):
            self.master()

    def test_active_uniqueness_reactivation_and_membership_protection(self):
        master = self.master()
        original = self.link(self.product(self.mega), master)
        replacement = self.product(self.mega, "OTRO")
        with self.assertRaises(ValidationError):
            self.link(replacement, master)
        set_product_active(original, active=False)
        with self.assertRaises(ValidationError):
            self.link(original, master, reason="Producto inactivo")
        self.link(replacement, master)
        with self.assertRaises(ValidationError):
            set_product_active(original, active=True)
        self.mega.group = self.foreign_group
        with self.assertRaises(ValidationError):
            self.mega.save(update_fields=["group"])
        with self.assertRaises(ValidationError):
            Company.objects.filter(pk=self.mega.pk).update(group=None)
        with self.assertRaises(ValidationError):
            save_master(self.user, self.group.pk, {"active": False}, master_id=master.pk, version=product_version(master))
        with self.assertRaises(ValidationError):
            save_master(self.user, self.group.pk, {"unit": self.box}, master_id=master.pk, version=product_version(master))

    def test_collection_and_record_writes_cannot_bypass_links(self):
        master = self.master()
        product = self.product(self.mega)
        with self.assertRaises(ValidationError):
            Product.objects.filter(pk=product.pk).update(group_product=master)
        product.group_product = master
        with self.assertRaises(ValidationError):
            product.save()
        product.refresh_from_db()
        linked = self.link(product, master)
        linked.unit = self.box
        with self.assertRaises(ValidationError):
            linked.save(update_fields=["unit"])
        with self.assertRaises(ValidationError):
            GroupProduct.objects.filter(pk=master.pk).update(active=False)
        # The database remains a backstop for the partial active uniqueness constraint.
        duplicate = self.product(self.mega, "GA00002")
        duplicate.group_product = master
        with self.assertRaises(IntegrityError), transaction.atomic():
            models.Model.save(duplicate, update_fields=["group_product"])

    def test_correction_preserves_sku_cost_stock_and_history(self):
        product = self.product(self.mega, price_purchase=12, price_sale=21, inventory_unit_cost=Decimal("10.25"))
        company_store = Store.objects.create(company=self.mega, name="Principal")
        warehouse = Warehouse.objects.create(store=company_store, name="Stock")
        movement = register_entry(company_store.pk, warehouse.pk, timezone.now(), [{"product_id": product.pk, "quantity": 5}])
        confirm_movement(movement)
        detail = MovementDetail.objects.get(movement=movement)
        first = self.master()
        second = self.master(name="Unión PVC estándar")
        linked = self.link(product, first, factor=1, justification="Empaque verificado")
        corrected = self.link(linked, second, reason="Identidad corregida")
        with self.assertRaises(ValidationError):
            self.link(linked, first, reason="Formulario obsoleto")
        self.link(corrected, None, reason="Producto exclusivo")
        product.refresh_from_db()
        self.assertEqual((product.sku, product.price_purchase, product.price_sale, product.inventory_unit_cost), ("GA00001", 12, 21, Decimal("10.25")))
        self.assertIsNone(product.group_factor)
        self.assertEqual(StockByWarehouse.objects.get(product=product).quantity, 5)
        self.assertEqual(MovementDetail.objects.get(pk=detail.pk).product_id, product.pk)
        events = AuditLog.objects.filter(entity="GroupProductLink", entity_id=str(product.pk)).order_by("created_at")
        self.assertEqual(list(events.values_list("action", flat=True)), ["LINK_PRODUCT", "CHANGE_PRODUCT_LINK", "UNLINK_PRODUCT"])
        self.assertEqual(events[1].meta_data["before"]["master"], str(first.pk))

    def test_automatic_sku_after_linking_and_independent_creation(self):
        independent = self.product(self.kumo)
        self.assertIsNone(independent.group_product_id)
        family = ProductFamily.objects.create(company=self.mega, code="GA", name="Gasfitería")
        category = save_category(Category(family=family, name="PVC"), company=self.mega, automatic=True)
        category.product_codes_enabled = True
        category.save()
        local = Product(company=self.mega, category=category, unit=self.unit, name='Unión PVC 1/2"')
        save_product(local, automatic=True)
        original_sku = local.sku
        self.link(local, self.master())
        new = Product(company=self.mega, category=category, unit=self.unit, name="Otro producto")
        save_product(new, automatic=True)
        local.refresh_from_db()
        self.assertEqual(local.sku, original_sku)
        self.assertEqual(int(new.sku[-3:]), int(original_sku[-3:]) + 1)

    def test_deactivated_company_disappears_and_controlled_detach_can_change_group(self):
        master = self.master()
        product = self.link(self.product(self.mega), master)
        self.mega.is_active = False
        self.mega.save(update_fields=["is_active"])
        with self.assertRaises(PermissionDenied):
            self.link(product, None, reason="Empresa inactiva")
        self.mega.is_active = True
        self.mega.save(update_fields=["is_active"])
        self.link(product, None, reason="Salida del grupo autorizada")
        self.mega.group = self.foreign_group
        self.mega.save(update_fields=["group"])
        self.assertIsNone(Product.objects.get(pk=product.pk).group_product_id)
        self.assertTrue(AuditLog.objects.filter(entity="GroupProductLink", entity_id=str(product.pk), meta_data__group=str(self.group.pk)).exists())

    def test_mvt_routes_scope_lookups_and_support_review_and_confirmation(self):
        left, right = self.product(self.mega), self.product(self.ferretol, "UNI00015")
        excluded = self.product(self.ft, "SECRETO-FT")
        self.client.force_login(self.user)
        self.client.post(reverse("select_company_group", args=[self.group.pk]))
        self.assertContains(self.client.get(reverse("company_group_workspace")), "Catálogo maestro")
        self.assertNotContains(self.client.get(reverse("inventory:group_unlinked_products")), excluded.sku)
        self.assertEqual(self.client.get(reverse("inventory:group_product_link", args=[excluded.pk])).status_code, 404)
        response = self.client.get(reverse("inventory:group_product_candidates", args=[left.pk]))
        self.assertContains(response, right.sku)
        self.assertNotContains(response, excluded.sku)
        tokens = [response.context["source_token"], response.context["rows"][0]["token"]]
        form_url = reverse("inventory:group_master_create")
        self.assertContains(self.client.post(form_url, {"action": "review", "selection": tokens}), "Confirma los productos locales")
        response = self.client.post(form_url, {"name": left.name, "brand_name": "NICOLL", "unit": self.unit.pk, "active": "on", "selection": tokens})
        self.assertEqual(response.status_code, 302)
        left.refresh_from_db()
        self.assertEqual(left.group_product.local_products.count(), 2)
        url = reverse("inventory:group_product_link", args=[left.pk])
        self.assertEqual(self.client.post(url, {"action": "unlink", "version": product_version(left), "reason": "Corrección"}).status_code, 302)
        foreign = GroupProduct.objects.create(group=self.foreign_group, name="Ajeno", unit=self.unit)
        self.assertEqual(self.client.get(reverse("inventory:group_master_detail", args=[foreign.pk])).status_code, 404)
        RolePermission.objects.filter(role=self.role, permission__code=READ_PRODUCTS).delete()
        self.assertNotContains(self.client.get(reverse("inventory:group_master_detail", args=[left.group_product_id])), right.sku)

    def test_diagnostic_is_read_only_and_scoped(self):
        a = self.product(self.mega, active=False)
        self.product(self.ferretol, name="Martillo")
        self.product(self.kumo, "KUMO-ONLY")
        orphan = self.product(None, "SIN-EMPRESA")
        store = Store.objects.create(company=self.mega, name="Principal")
        warehouse = Warehouse.objects.create(store=store, name="Stock")
        StockByWarehouse.objects.create(product=orphan, warehouse=warehouse, quantity=1)
        StockByWarehouse.objects.create(product=a, warehouse=warehouse, quantity=1)
        buffer = StringIO()
        call_command("audit_group_catalog", self.group.pk, stdout=buffer)
        report = json.loads(buffer.getvalue())
        self.assertEqual(report["sin_propietario_con_origen_en_grupo"]["total"], 1)
        self.assertEqual(report["inactivos_con_stock"]["uuid"], [str(a.pk)])
        self.assertEqual(report["coincidencias"]["conteos_comparados"]["Conflicto de SKU"], 1)
        self.assertNotIn("Kumo", buffer.getvalue())
        self.assertFalse(Product.objects.filter(group_product__isnull=False).exists())
        self.assertFalse(AuditLog.objects.exists())


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL row locks")
class GroupCatalogConcurrencyTest(CatalogOperations, TransactionTestCase):
    def setUp(self):
        catalog_fixture(self)

    def race(self, actions):
        barrier = Barrier(2)

        def run(action):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                action()
                return "ok"
            except (ValidationError, IntegrityError):
                return "conflict"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            return sorted(executor.map(run, actions))

    def test_concurrent_links_to_same_product_cannot_overwrite_confirmation(self):
        local = self.product(self.mega)
        left, right = self.master(), self.master(name="Variante")
        self.assertEqual(self.race([lambda: self.link(local, left), lambda: self.link(local, right)]), ["conflict", "ok"])
        self.assertEqual(AuditLog.objects.filter(entity="GroupProductLink").count(), 1)

    def test_concurrent_active_duplicates_and_equivalent_masters(self):
        self.assertEqual(self.race([self.master, self.master]), ["conflict", "ok"])
        master = GroupProduct.objects.get()
        left, right = self.product(self.mega), self.product(self.mega, "GA00002")
        self.assertEqual(self.race([lambda: self.link(left, master), lambda: self.link(right, master)]), ["conflict", "ok"])
        self.assertEqual(master.local_products.count(), 1)

    def test_revocation_committed_before_confirmation_is_enforced(self):
        local, master = self.product(self.mega), self.master()
        ready = Event()
        lock_catalog = group_catalog_services._lock_catalog

        def notify_then_lock(*args):
            ready.set()
            return lock_catalog(*args)

        def confirm():
            close_old_connections()
            try:
                self.link(local, master)
            finally:
                connections.close_all()

        with patch.object(group_catalog_services, "_lock_catalog", side_effect=notify_then_lock):
            with ThreadPoolExecutor(max_workers=1) as executor:
                with transaction.atomic():
                    UserCompanyGroupAccess.objects.filter(pk=self.grant.pk).update(is_active=False)
                    future = executor.submit(confirm)
                    self.assertTrue(ready.wait(timeout=10))
                with self.assertRaises(PermissionDenied):
                    future.result(timeout=10)
        self.assertFalse(Product.objects.filter(pk=local.pk, group_product__isnull=False).exists())
