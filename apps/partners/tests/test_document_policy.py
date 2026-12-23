from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from apps.companies.models import Company, Store
from apps.inventory.forms import MovementHeaderForm
from apps.inventory.models import Product, Unit, Warehouse
from apps.inventory.services import register_entry
from apps.partners.document_policy import enabled_document_types, require_enabled_document_type
from apps.partners.models import Customer, DocumentType, StoreDocumentType, Supplier
from apps.purchases.forms import PurchaseDocumentForm
from apps.purchases.services import create_purchase_document_draft
from apps.sales.forms import DocumentTypeForm, SalesDocumentHeaderForm
from apps.sales.models import DocumentSeries, SalesDocument
from apps.sales.services import create_sales_document_draft
from apps.sales.views.catalogs import api_series_options, doctype_create, doctype_list, doctype_update
from apps.users.models import Role, User, UserRole
from apps.users.views.document_settings import store_document_settings


@override_settings(STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"}, "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}, PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class StoreDocumentPolicyTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name="Documentos", ruc="20123456001")
        self.store = Store.objects.create(company=self.company, name="Principal")
        self.other = Store.objects.create(company=self.company, name="Otra")
        self.foreign_company = Company.objects.create(name="Otra empresa", ruc="20123456002")
        self.foreign = Store.objects.create(company=self.foreign_company, name="Ajena")
        self.kind, _ = DocumentType.objects.get_or_create(code="01", defaults={"name": "Factura", "category": "SALES"})
        self.kind.active = True
        self.kind.save()
        self.series = DocumentSeries.objects.create(company=self.company, store=self.store, document_type=self.kind, series="F001")
        self.factory = RequestFactory()
        self.admin = User.objects.create_superuser(password="test", email="admin@example.com")

    def enable(self, operation, store=None):
        return StoreDocumentType.objects.create(store=store or self.store, document_type=self.kind, operation=operation)

    def test_empty_configuration_does_not_allow_any_type(self):
        self.assertFalse(enabled_document_types(self.store.pk, "SALES").exists())
        self.assertFalse(enabled_document_types(None, "SALES").exists())

    def test_operation_branch_company_and_global_state_are_enforced(self):
        self.enable("SALES")
        self.assertTrue(enabled_document_types(self.store.pk, "SALES", self.company.pk).filter(pk=self.kind.pk).exists())
        for store, operation, company in [(self.other, "SALES", self.company), (self.store, "PURCHASES", self.company), (self.store, "SALES", self.foreign_company)]:
            with self.assertRaises(ValueError):
                require_enabled_document_type(store.pk, self.kind, operation, company.pk)
        self.kind.active = False
        self.kind.save()
        self.assertFalse(enabled_document_types(self.store.pk, "SALES").exists())

    def test_operational_form_options_follow_configuration(self):
        self.enable("PURCHASES")
        purchase = PurchaseDocumentForm(company_id=self.company.pk, store_id=self.store.pk)
        sale = SalesDocumentHeaderForm(company_id=self.company.pk, store_id=self.store.pk)
        inventory = MovementHeaderForm(company_id=self.company.pk, store_id=self.store.pk)
        self.assertTrue(purchase.fields["document_type"].queryset.filter(pk=self.kind.pk).exists())
        self.assertFalse(sale.fields["document_type"].queryset.filter(pk=self.kind.pk).exists())
        self.assertFalse(inventory.fields["document_type"].queryset.filter(pk=self.kind.pk).exists())

    def test_services_reject_direct_submissions_for_disabled_types(self):
        customer = SimpleNamespace(company_id=self.company.pk)
        with self.assertRaisesMessage(ValueError, "no está habilitado"):
            create_sales_document_draft(store_id=self.store.pk, customer=customer, document_type=self.kind, series=self.series, lines=[{}])
        with self.assertRaisesMessage(ValueError, "no está habilitado"):
            create_purchase_document_draft(company_id=self.company.pk, store=self.store, supplier=None, document_type=self.kind, lines=[])

    def test_global_catalog_mutations_require_superuser(self):
        user = User.objects.create_user(email="normal@example.com", password="test")
        for view, kwargs in [(doctype_create, {}), (doctype_update, {"pk": self.kind.pk})]:
            request = self.factory.post("/", {"name": "Alterado"})
            request.user = user
            self.assertEqual(view(request, **kwargs).status_code, 403)
        self.kind.refresh_from_db()
        self.assertNotEqual(self.kind.name, "Alterado")

    def test_new_global_type_can_be_created_and_existing_code_is_protected(self):
        form = DocumentTypeForm({"code": "NEW", "name": "Nuevo", "category": "INTERNAL", "active": "on"})
        self.assertTrue(form.is_valid(), form.errors)
        kind = form.save()
        form = DocumentTypeForm({"code": "CHANGED", "name": "Nuevo", "category": "INTERNAL"}, instance=kind)
        self.assertFalse(form.is_valid())
        self.assertIn("code", form.errors)

    def request(self, method="get", store=None, data=None):
        request = getattr(self.factory, method)(f"/?store={(store or self.store).pk}", data or {})
        request.user = self.admin
        request.session = {"active_company_id": str(self.company.pk), "active_store_id": str(self.store.pk)}
        from django.contrib.messages.storage.fallback import FallbackStorage
        request._messages = FallbackStorage(request)
        return request

    def test_configuration_page_renders(self):
        response = store_document_settings(self.request())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Guardar comprobantes habilitados")

    def test_catalog_page_renders_for_admin(self):
        response = doctype_list(self.request())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Nuevo tipo")

    def test_series_endpoint_does_not_offer_disabled_document_type(self):
        request = self.request()
        request.GET = request.GET.copy()
        request.GET["document_type"] = str(self.kind.pk)
        import json
        self.assertEqual(json.loads(api_series_options(request).content)["results"], [])
        self.enable("SALES")
        self.assertEqual(len(json.loads(api_series_options(request).content)["results"]), 1)

    def test_company_admin_can_configure_but_cannot_edit_global_catalog(self):
        user = User.objects.create_user(email="company-admin@example.com", password="test")
        role, _ = Role.objects.get_or_create(name="ADMIN")
        UserRole.objects.create(user=user, company=self.company, role=role)
        request = self.request()
        request.user = user
        self.assertEqual(store_document_settings(request).status_code, 200)
        request = self.request("post")
        request.user = user
        self.assertEqual(doctype_update(request, self.kind.pk).status_code, 403)

    def test_operational_user_cannot_modify_branch_configuration(self):
        request = self.request("post")
        request.user = User.objects.create_user(email="operator@example.com", password="test")
        self.assertEqual(store_document_settings(request).status_code, 403)

    def test_enabled_purchase_accepts_supplier_series_without_own_series(self):
        self.series.delete()
        self.enable("PURCHASES")
        supplier = Supplier.objects.create(company=self.company, name="Proveedor", document_number="20123456003")
        unit = Unit.objects.create(code="TST", name="Unidad prueba")
        product = Product.objects.create(company=self.company, unit=unit, sku="PUR", name="Producto")
        document = create_purchase_document_draft(
            company_id=self.company.pk, store=self.store, supplier=supplier,
            document_type=self.kind, series="F999", number="123", issue_date=timezone.localdate(),
            lines=[{"product": product, "quantity": 1, "unit_price": 10}],
        )
        self.assertEqual(document.series, "F999")
        self.assertFalse(DocumentSeries.objects.filter(store=self.store).exists())

    def test_existing_sales_document_remains_readable_after_disabling_type(self):
        self.enable("SALES")
        customer = Customer.objects.create(company=self.company, document_type="6", document_number="20123456003", legal_name="Cliente")
        unit = Unit.objects.create(code="TST", name="Unidad prueba")
        product = Product.objects.create(company=self.company, unit=unit, sku="SALE", name="Producto")
        document = create_sales_document_draft(
            store_id=self.store.pk, customer=customer, document_type=self.kind, series=self.series,
            lines=[{"product": product, "quantity": 1, "unit_price": 10}], issue_date=timezone.now(),
        )
        StoreDocumentType.objects.filter(store=self.store).delete()
        self.assertEqual(SalesDocument.objects.get(pk=document.pk).series_code, "F001")

    def test_manual_movement_requires_inventory_enablement(self):
        warehouse = Warehouse.objects.create(store=self.store, name="Almacén")
        unit = Unit.objects.create(code="TST", name="Unidad prueba")
        product = Product.objects.create(company=self.company, unit=unit, sku="INV", name="Producto")
        data = dict(store_id=self.store.pk, warehouse_id=warehouse.pk, date=timezone.now(),
                    document_type=self.kind, lines=[{"product_id": product.pk, "quantity": 1}])
        with self.assertRaisesMessage(ValueError, "no está habilitado"):
            register_entry(**data)
        self.enable("INVENTORY")
        self.assertIsNotNone(register_entry(**data).pk)

    def test_configuration_cannot_access_another_company(self):
        from django.http import Http404
        with self.assertRaises(Http404):
            store_document_settings(self.request(store=self.foreign))

    def test_saving_can_enable_and_disable_all_without_changing_other_branches(self):
        self.enable("SALES", self.other)
        response = store_document_settings(self.request("post", data={f"{self.kind.pk}_PURCHASES": "on"}))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(enabled_document_types(self.store.pk, "PURCHASES").exists())
        store_document_settings(self.request("post"))
        self.assertFalse(StoreDocumentType.objects.filter(store=self.store).exists())
        self.assertTrue(StoreDocumentType.objects.filter(store=self.other).exists())

    def test_migration_preserves_existing_series_and_purchase_availability(self):
        migration = import_module("apps.partners.migrations.0007_initialize_store_document_types")
        migration.initialize(apps, SimpleNamespace(connection=SimpleNamespace(alias="default")))
        self.assertTrue(enabled_document_types(self.store.pk, "SALES").filter(pk=self.kind.pk).exists())
        self.assertFalse(enabled_document_types(self.other.pk, "SALES").filter(pk=self.kind.pk).exists())
        self.assertTrue(enabled_document_types(self.other.pk, "PURCHASES").filter(pk=self.kind.pk).exists())
