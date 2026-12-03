from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless

from django.core.exceptions import ValidationError
from django.db import connection, connections, close_old_connections
from django.test import TransactionTestCase

from apps.companies.models import Company
from apps.inventory.models import Product, Unit, Category, ProductFamily
from apps.inventory.services import save_category
from apps.inventory.product_codes import save_product, delete_product, product_code_suggestion


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL row locks")
class ProductCodeConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.company = Company.objects.create(name="A", ruc="20100000001")
        self.unit = Unit.objects.create(code="NIU", name="Unit")
        self.family = ProductFamily.objects.create(company=self.company, code="HE", name="Tools")
        self.category = save_category(Category(family=self.family, name="Tools"), company=self.company, automatic=True)
        self.category.product_codes_enabled = True
        self.category.save()

    def race(self, actions):
        barrier = Barrier(2)
        def run(action):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return action()
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as executor:
            return list(executor.map(run, actions))

    def create(self, sku=None):
        product = Product(company_id=self.company.pk, category_id=self.category.pk, unit_id=self.unit.pk, name="Tool", sku=sku or "")
        try:
            save_product(product, automatic=sku is None)
            return product.sku
        except ValidationError:
            return "rejected"

    def test_automatic_vs_automatic(self):
        self.assertEqual(set(self.race([self.create, self.create])), {"HE01001", "HE01002"})

    def test_manual_vs_manual(self):
        self.assertEqual(sorted(self.race([lambda: self.create("HE01050"), lambda: self.create("HE01050")])), ["HE01050", "rejected"])

    def test_same_creation_identity_cannot_create_twice(self):
        from uuid import uuid4
        identity = uuid4()
        def create():
            product = Product(pk=identity, company_id=self.company.pk, category_id=self.category.pk, unit_id=self.unit.pk, name="Replay")
            try:
                save_product(product, automatic=True)
                return product.sku
            except ValidationError:
                return "rejected"
        self.assertEqual(sorted(self.race([create, create])), ["HE01001", "rejected"])
        self.assertEqual(Product.objects.count(), 1)

    def test_manual_vs_automatic(self):
        result = self.race([lambda: self.create("HE01050"), self.create])
        self.assertEqual(result[0], "HE01050")
        self.assertIn(result[1], ("HE01001", "HE01051"))
        self.assertEqual(Product.objects.count(), 2)

    def test_deletion_of_maximum_vs_automatic(self):
        self.create("HE01010")
        self.create("HE01050")
        product = Product.objects.get(sku="HE01050")
        result = self.race([lambda: (delete_product(self.company, product), "deleted")[1], self.create])
        self.assertEqual(result[0], "deleted")
        self.assertIn(result[1], ("HE01011", "HE01051"))
        self.assertEqual(product_code_suggestion(self.category)["highest_number"], int(result[1][4:]))

    def test_independent_companies_can_use_the_same_code(self):
        other = Company.objects.create(name="B", ruc="20100000002")
        family = ProductFamily.objects.create(company=other, code="HE", name="Tools")
        category = save_category(Category(family=family, name="Tools"), company=other, automatic=True)
        category.product_codes_enabled = True
        category.save()
        def create_other():
            product = Product(company_id=other.pk, category_id=category.pk, unit_id=self.unit.pk, name="Other")
            save_product(product, automatic=True)
            return product.sku
        self.assertEqual(self.race([self.create, create_other]), ["HE01001", "HE01001"])

    def test_operation_creation_vs_deletion_preserves_referential_integrity(self):
        from django.db import transaction, IntegrityError
        from django.db.models.deletion import ProtectedError
        from django.utils import timezone
        from apps.companies.models import Store
        from apps.inventory.models import Warehouse, Movement, MovementDetail
        self.create("free")
        product = Product.objects.get(sku="free")
        store = Store.objects.create(company=self.company, name="Main")
        warehouse = Warehouse.objects.create(store=store, name="Main")
        movement = Movement.objects.create(store=store, warehouse=warehouse, type="ENTRY", date=timezone.now())
        def operation():
            try:
                with transaction.atomic():
                    MovementDetail.objects.create(product_id=product.pk, movement=movement, unit=self.unit, quantity=1)
                return "created"
            except IntegrityError:
                return "rejected"
        def deletion():
            try:
                delete_product(self.company, product)
                return "deleted"
            except (IntegrityError, ProtectedError):
                return "protected"
        result = self.race([operation, deletion])
        if result[0] == "created":
            self.assertEqual(result[1], "protected")
            self.assertTrue(Product.objects.filter(pk=product.pk).exists())
        else:
            self.assertEqual(result[1], "deleted")
            self.assertFalse(MovementDetail.objects.exists())
