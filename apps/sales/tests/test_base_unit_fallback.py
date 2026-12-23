from decimal import Decimal

from django.test import TestCase

from apps.companies.models import Company
from apps.inventory.models import Product, ProductUnit, Unit
from apps.inventory.services import _normalize_uom_lines
from apps.sales.services import _normalize_line_uom


class BaseUnitFallbackTests(TestCase):
    def setUp(self):
        company = Company.objects.create(name="Prueba", ruc="20123456789")
        self.unit = Unit.objects.create(code="NIU", name="Unidad")
        self.product = Product.objects.create(company=company, name="Producto", sku="TEST", unit=self.unit)

    def test_base_unit_works_without_conversion_for_sales_and_movements(self):
        line = _normalize_line_uom({"product": self.product, "unit": self.unit.pk, "quantity": Decimal("2")})
        movement = _normalize_uom_lines([{"product_id": self.product.pk, "unit_id": self.unit.pk, "quantity": Decimal("2")}])[0]
        self.assertEqual((line["unit_code"], line["stock_quantity"]), ("NIU", Decimal("2")))
        self.assertEqual((movement["unit_code"], movement["stock_quantity"]), ("NIU", Decimal("2")))
        self.assertFalse(ProductUnit.objects.filter(product=self.product).exists())

    def test_inactive_base_unit_does_not_cause_duplicate_conversion(self):
        ProductUnit.objects.create(product=self.product, unit=self.unit, active=False)
        self.assertEqual(_normalize_line_uom({"product": self.product, "unit": self.unit.pk, "quantity": 1})["conversion_factor"], 1)
        self.assertEqual(_normalize_uom_lines([{"product_id": self.product.pk, "unit_id": self.unit.pk, "quantity": 1}])[0]["conversion_factor"], 1)

    def test_unregistered_alternative_unit_is_rejected(self):
        other = Unit.objects.create(code="BOX", name="Caja")
        with self.assertRaisesMessage(ValueError, "unidad seleccionada no está habilitada"):
            _normalize_line_uom({"product": self.product, "unit": other.pk, "quantity": 1})
        with self.assertRaisesMessage(ValueError, "unidad seleccionada no está habilitada"):
            _normalize_uom_lines([{"product_id": self.product.pk, "unit_id": other.pk, "quantity": 1}])
