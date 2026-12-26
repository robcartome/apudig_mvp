from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class FamilyMigrationTests(TransactionTestCase):
    def test_additive_migration_preserves_legacy_identifiers_and_sku(self):
        executor = MigrationExecutor(connection)
        leaves = executor.loader.graph.leaf_nodes()
        old_targets = [target for target in leaves if target[0] not in ("inventory", "sales")] + [
            ("inventory", "0022_product_company_barcode_index"),
            ("sales", "0021_salesdelivery_salesdeliveryline_and_more"),
        ]
        executor.migrate(old_targets)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(leaves))
        old_apps = executor.loader.project_state(old_targets).apps
        Category = old_apps.get_model("inventory", "Category")
        Product = old_apps.get_model("inventory", "Product")
        Unit = old_apps.get_model("inventory", "Unit")
        unit = Unit.objects.create(code="UND", name="Unit")
        category = Category.objects.create(code="LEGACY", name="Legacy", active=False)
        product = Product.objects.create(sku="free-old-sku", name="Legacy", category=category, unit=unit)
        try:
            executor = MigrationExecutor(connection)
            executor.migrate(leaves)
            apps = executor.loader.project_state(leaves).apps
            restored = apps.get_model("inventory", "Category").objects.get(pk=category.pk)
            self.assertEqual(restored.code, "LEGACY")
            self.assertIsNone(restored.company_id)
            self.assertIsNone(restored.family_id)
            self.assertIsNone(restored.sequence_number)
            self.assertFalse(restored.product_codes_enabled)
            restored_product = apps.get_model("inventory", "Product").objects.get(pk=product.pk)
            self.assertEqual(restored_product.sku, "free-old-sku")
            self.assertEqual(restored_product.category_id, category.pk)
            self.assertEqual(apps.get_model("inventory", "ProductFamily").objects.count(), 0)
        finally:
            MigrationExecutor(connection).migrate(leaves)
