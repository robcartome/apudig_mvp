from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless

from django.core.exceptions import ValidationError
from django.db import connection, connections, close_old_connections
from django.test import TransactionTestCase

from apps.companies.models import Company
from apps.inventory.models import Category, ProductFamily
from apps.inventory.services import save_category


@skipUnless(connection.vendor == "postgresql", "Requires real PostgreSQL row locks")
class CategoryConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.company = Company.objects.create(name="A", ruc="20100000001")
        self.family = ProductFamily.objects.create(company=self.company, code="HE", name="Tools")

    def race(self, numbers):
        barrier = Barrier(2)
        def create(number):
            close_old_connections()
            try:
                company = Company.objects.get(pk=self.company.pk)
                family = ProductFamily.objects.get(pk=self.family.pk)
                barrier.wait(timeout=10)
                try:
                    cat = save_category(Category(family=family, name="X"), company=company, automatic=number is None, sequence_number=number)
                    return cat.code
                except ValidationError:
                    return "rejected"
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as executor:
            return list(executor.map(create, numbers))

    def test_two_automatic_creates_reserve_distinct_numbers(self):
        self.assertEqual(set(self.race([None, None])), {"HE01", "HE02"})
        self.family.refresh_from_db()
        self.assertEqual(self.family.last_category_number, 2)

    def test_two_manual_creates_reject_consumed_number(self):
        self.assertEqual(sorted(self.race([5, 5])), ["HE05", "rejected"])
        self.family.refresh_from_db()
        self.assertEqual(self.family.last_category_number, 5)

    def test_manual_and_automatic_share_the_same_counter(self):
        result = self.race([5, None])
        self.assertEqual(result[0], "HE05")
        self.assertIn(result[1], ("HE01", "HE06"))
        self.family.refresh_from_db()
        self.assertEqual(self.family.last_category_number, 6 if result[1] == "HE06" else 5)
