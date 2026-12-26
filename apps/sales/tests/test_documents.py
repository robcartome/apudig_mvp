"""
sales/tests/test_sales_documents.py â€” Tests del mÃ³dulo de comprobantes.
"""
from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.companies.models import (
    Company,
    CompanyOperationalSettings,
    Store,
    UserCompanyAccess,
)
from apps.core.models import AuditLog
from apps.inventory.models import (
    Category,
    Movement,
    MovementOrigin,
    MovementStatus,
    Product,
    ProductUnit,
    StockByWarehouse,
    Unit,
    Warehouse,
)
from apps.inventory.selectors import (
    get_movement_traceability_report,
    get_stock_report_enhanced,
)
from apps.partners.models import Customer, DocumentType
from apps.sales.models import (
    DocumentSeries,
    SaleOrder,
    SalesDocument,
)
from apps.sales.services import (
    cancel_sales_document,
    confirm_order,
    create_credit_note,
    create_sale_order,
    create_sales_document_draft,
    issue_sales_document,
    update_sales_document_draft,
    void_sales_document,
)
from apps.sales.selectors import search_sales_documents
from apps.users.models import Permission, Role, RolePermission, UserRole, UserStore

from django.contrib.auth import get_user_model
User = get_user_model()


# â”€â”€ Fixture helpers â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def _make_product(name="Producto Vch", unit=None):
    if unit is None:
        unit, _ = Unit.objects.get_or_create(name="Unidad Vch", defaults={"code": "UNV"})
    cat, _ = Category.objects.get_or_create(name="General")
    sku = ("VCH_" + name.upper().replace(" ", "_"))[:20]
    return Product.objects.create(
        name=name, sku=sku, category=cat, unit=unit,
        price_sale=Decimal("100.00"), active=True,
    )


def _make_line(product, qty="2", price="100.00"):
    return {
        "product": product,
        "description": "LÃ­nea test sales_document",
        "quantity": Decimal(qty),
        "unit_price": Decimal(price),
        "unit_code": "NIU",
        "discount_amount": Decimal("0"),
        "tax_type": "10",
        "igv_rate": Decimal("18"),
    }


class SalesDocumentServiceTest(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name="Empresa Vch", ruc="20333333333")
        self.store = Store.objects.create(company=self.company, name="Tienda Vch")
        self.customer = Customer.objects.create(
            company=self.company,
            document_type="6",
            document_number="20444444444",
            legal_name="Cliente Vch SAC",
        )
        self.fac_series = DocumentSeries.objects.create(
            company=self.company, store=self.store, document_type=DocumentType.objects.get_or_create(code="01", defaults={"name": "01", "category": "INTERNAL"})[0], series="F001",
        )
        self.cn_series = DocumentSeries.objects.create(
            company=self.company, store=self.store, document_type=DocumentType.objects.get_or_create(code="07", defaults={"name": "07", "category": "INTERNAL"})[0], series="FC01",
        )
        self.product = _make_product()
        self.warehouse = Warehouse.objects.create(
            store=self.store, name="AlmacÃ©n ventas", is_default=True
        )

    def _create_draft(self, series=None, lines=None, **overrides):
        values = {
            "store_id": str(self.store.id),
            "customer": self.customer,
            "document_type": DocumentType.objects.get_or_create(code="01", defaults={"name": "01", "category": "INTERNAL"})[0],
            "series": series or self.fac_series,
            "lines": lines or [_make_line(self.product)],
            "created_by": None,
            "issue_date": timezone.now().date(),
            "currency": "PEN",
            "register_inventory_movement": False,
        }
        values.update(overrides)
        return create_sales_document_draft(**values)

    def test_create_draft_calculates_totals(self):
        v = self._create_draft()
        # qty=2 * price=100 = 200; igv=36; total=236
        self.assertEqual(v.subtotal, Decimal("200.00"))
        self.assertEqual(v.igv_total, Decimal("36.00"))
        self.assertEqual(v.total, Decimal("236.00"))
        self.assertEqual(v.status, "DRAFT")

    def test_global_discount_can_be_applied_after_tax(self):
        document = self._create_draft(global_discount_amount=Decimal("10"))

        self.assertEqual(document.taxable_amount, Decimal("200.00"))
        self.assertEqual(document.igv_total, Decimal("36.00"))
        self.assertEqual(document.total_discount, Decimal("10.00"))
        self.assertEqual(document.total, Decimal("226.00"))

    def test_global_discount_can_be_applied_before_tax(self):
        document = self._create_draft(
            global_discount_amount=Decimal("10"),
            global_discount_before_tax=True,
        )

        self.assertEqual(document.taxable_amount, Decimal("190.00"))
        self.assertEqual(document.igv_total, Decimal("34.20"))
        self.assertEqual(document.total, Decimal("224.20"))

    def test_global_discount_cannot_exceed_document_total(self):
        with self.assertRaisesRegex(ValueError, "descuento general"):
            self._create_draft(global_discount_amount=Decimal("999"))

    def test_sale_line_exposes_price_unit_including_igv(self):
        document = self._create_draft()

        self.assertEqual(document.lines.get().price_unit, Decimal("118.00"))

    def test_draft_reserves_number(self):
        v = self._create_draft()
        self.assertEqual(v.number, "00000001")

    def test_line_memo_is_persisted_on_create_and_update(self):
        line = _make_line(self.product)
        line["memo"] = "Presentación especial para el cliente"
        document = self._create_draft(lines=[line])
        self.assertEqual(document.lines.get().memo, line["memo"])

        updated_line = _make_line(self.product)
        updated_line["memo"] = "Información actualizada"
        update_sales_document_draft(
            document.pk,
            customer=self.customer,
            series=self.fac_series,
            lines=[updated_line],
            store_id=str(self.store.pk),
            document_type=self.fac_series.document_type,
            issue_date=timezone.now().date(),
        )
        self.assertEqual(document.lines.get().memo, updated_line["memo"])

    def test_inventory_integration_can_be_disabled(self):
        document = self._create_draft()
        self.assertFalse(document.register_inventory_movement)
        self.assertIsNone(document.warehouse)
        self.assertIsNone(document.inventory_movement)

    def test_sale_note_uses_existing_nv_code(self):
        series = DocumentSeries.objects.create(
            company=self.company,
            store=self.store,
            document_type=DocumentType.objects.get_or_create(code="NV", defaults={"name": "NV", "category": "INTERNAL"})[0],
            series="NV01",
        )
        document = create_sales_document_draft(
            store_id=str(self.store.id),
            customer=self.customer,
            document_type=DocumentType.objects.get_or_create(code="NV", defaults={"name": "NV", "category": "INTERNAL"})[0],
            series=series,
            lines=[_make_line(self.product)],
            issue_date=timezone.now().date(),
        )
        self.assertEqual(document.document_type.code, "NV")
        self.assertEqual(document.document_type.name, "NV")

    def test_server_separates_export_and_free_totals(self):
        export_line = _make_line(self.product, qty="1", price="50")
        export_line["tax_type"] = "40"
        free_line = _make_line(self.product, qty="1", price="30")
        free_line["tax_type"] = "11"
        document = self._create_draft(lines=[export_line, free_line])
        self.assertEqual(document.export_amount, Decimal("50.00"))
        self.assertEqual(document.free_amount, Decimal("30.00"))
        self.assertEqual(document.total, Decimal("50.00"))

    def test_update_is_limited_to_drafts_and_recalculates(self):
        document = self._create_draft()
        updated = update_sales_document_draft(
            document.pk,
            customer=self.customer,
            series=self.fac_series,
            lines=[_make_line(self.product, qty="3", price="10")],
            store_id=str(self.store.pk),
            document_type=DocumentType.objects.get_or_create(code="01", defaults={"name": "01", "category": "INTERNAL"})[0],
            issue_date=timezone.now().date(),
        )
        self.assertEqual(updated.subtotal, Decimal("30.00"))
        issue_sales_document(updated.pk)
        with self.assertRaises(ValueError):
            update_sales_document_draft(
                updated.pk,
                customer=self.customer,
                series=self.fac_series,
                lines=[_make_line(self.product)],
            )

    def test_issue_assigns_number(self):
        v = self._create_draft()
        self.assertEqual(v.number, "00000001")
        issued = issue_sales_document(v.pk)
        self.assertEqual(issued.status, "ISSUED")
        self.assertEqual(issued.number, "00000001")
        self.assertEqual(issued.series_code, "F001")
        self.assertTrue(
            AuditLog.objects.filter(
                entity="SalesDocument", entity_id=str(v.pk), action="ISSUE"
            ).exists()
        )

    def test_issue_respects_manual_number_and_advances_series(self):
        document = create_sales_document_draft(
            store_id=str(self.store.id),
            customer=self.customer,
            document_type=self.fac_series.document_type,
            series=self.fac_series,
            lines=[_make_line(self.product)],
            issue_date=timezone.now().date(),
            number="00000025",
            register_inventory_movement=False,
        )
        issued = issue_sales_document(document.pk)
        self.fac_series.refresh_from_db()
        self.assertEqual(issued.number, "00000025")
        self.assertEqual(self.fac_series.current_number, 25)

    def test_issue_creates_confirmed_stock_exit(self):
        StockByWarehouse.objects.create(
            product=self.product, warehouse=self.warehouse, quantity=Decimal("10")
        )
        document = create_sales_document_draft(
            store_id=str(self.store.pk),
            customer=self.customer,
            document_type=DocumentType.objects.get_or_create(code="01", defaults={"name": "01", "category": "INTERNAL"})[0],
            series=self.fac_series,
            lines=[_make_line(self.product, qty="2")],
            issue_date=timezone.now().date(),
            warehouse=self.warehouse,
            register_inventory_movement=True,
        )
        issued = issue_sales_document(document.pk)
        stock = StockByWarehouse.objects.get(
            product=self.product, warehouse=self.warehouse
        )
        self.assertEqual(stock.quantity, Decimal("8"))
        self.assertIsNotNone(issued.inventory_movement_id)
        self.assertEqual(issued.inventory_movement.origin, MovementOrigin.SALE)
        self.assertEqual(issued.inventory_movement.status, MovementStatus.CONFIRMED)
        self.assertEqual(issued.inventory_movement.reference_doc, str(document.pk))
        self.assertEqual(issued.inventory_movement.sales_document_id, document.pk)
        self.assertEqual(
            issued.inventory_movement.document_type_id, document.document_type_id
        )
        self.assertEqual(issued.inventory_movement.date, issued.issue_date)
        report = get_movement_traceability_report(str(self.store.pk))
        entry = report["products"][0]["entries"][0]
        self.assertEqual(entry["origin"], MovementOrigin.SALE)
        self.assertEqual(entry["sales_document_id"], str(document.pk))

    def test_draft_demand_is_separate_from_firm_commitments(self):
        from apps.partners.models import StoreDocumentType
        for operation in ("SALES", "INVENTORY"):
            StoreDocumentType.objects.get_or_create(store=self.store, document_type=self.fac_series.document_type, operation=operation)
        category = self.product.category
        category.company = self.company
        category.save()
        self.product.company = self.company
        self.product.save(update_fields=["company"])
        StockByWarehouse.objects.create(
            product=self.product, warehouse=self.warehouse, quantity=Decimal("10")
        )
        document = self._create_draft(
            lines=[_make_line(self.product, qty="2")],
            warehouse=self.warehouse,
            register_inventory_movement=True,
        )

        row = get_stock_report_enhanced(
            str(self.store.pk), str(self.warehouse.pk)
        )[0]
        self.assertEqual(row["quantity"], Decimal("10"))
        self.assertEqual(row["committed"], Decimal("0"))
        self.assertEqual(row["draft_demand"], Decimal("2"))
        self.assertEqual(row["available"], Decimal("10"))

        issue_sales_document(document.pk)
        row = get_stock_report_enhanced(
            str(self.store.pk), str(self.warehouse.pk)
        )[0]
        self.assertEqual(row["quantity"], Decimal("8"))
        self.assertEqual(row["committed"], Decimal("0"))
        self.assertEqual(row["available"], Decimal("8"))

    def test_alternate_unit_keeps_commercial_quantity_and_moves_base_stock(self):
        box = Unit.objects.create(code="BX", name="Caja")
        ProductUnit.objects.create(
            product=self.product, unit=self.product.unit, conversion_factor=1,
        )
        ProductUnit.objects.create(
            product=self.product, unit=box, conversion_factor=Decimal("20"),
            sale_price=Decimal("1800"),
        )
        StockByWarehouse.objects.create(
            product=self.product, warehouse=self.warehouse, quantity=Decimal("100")
        )
        line = _make_line(self.product, qty="2", price="1800")
        line["unit"] = box
        document = create_sales_document_draft(
            store_id=str(self.store.pk), customer=self.customer,
            document_type=self.fac_series.document_type, series=self.fac_series,
            lines=[line], issue_date=timezone.now().date(), warehouse=self.warehouse,
            register_inventory_movement=True,
        )

        saved_line = document.lines.get()
        self.assertEqual(saved_line.quantity, Decimal("2"))
        self.assertEqual(saved_line.unit_code, "BX")
        self.assertEqual(saved_line.stock_quantity, Decimal("40"))
        issue_sales_document(document.pk)
        stock = StockByWarehouse.objects.get(product=self.product, warehouse=self.warehouse)
        self.assertEqual(stock.quantity, Decimal("60"))

    def test_issue_with_insufficient_stock_rolls_back_number(self):
        StockByWarehouse.objects.create(
            product=self.product, warehouse=self.warehouse, quantity=Decimal("1")
        )
        document = create_sales_document_draft(
            store_id=str(self.store.pk), customer=self.customer, document_type=DocumentType.objects.get_or_create(code="01", defaults={"name": "01", "category": "INTERNAL"})[0],
            series=self.fac_series, lines=[_make_line(self.product, qty="2")],
            issue_date=timezone.now().date(), warehouse=self.warehouse,
            register_inventory_movement=True,
        )
        with self.assertRaisesRegex(ValueError, "Stock insuficiente"):
            issue_sales_document(document.pk)
        document.refresh_from_db()
        self.fac_series.refresh_from_db()
        self.assertEqual(document.status, "DRAFT")
        self.assertEqual(document.number, "00000001")
        self.assertEqual(self.fac_series.current_number, 1)
        self.assertFalse(Movement.objects.exists())

    def test_issue_requires_warehouse_when_stock_control_is_enabled(self):
        document = create_sales_document_draft(
            store_id=str(self.store.pk), customer=self.customer, document_type=DocumentType.objects.get_or_create(code="01", defaults={"name": "01", "category": "INTERNAL"})[0],
            series=self.fac_series, lines=[_make_line(self.product)],
            issue_date=timezone.now().date(), register_inventory_movement=True,
        )
        with self.assertRaisesRegex(ValueError, "seleccionar un almacÃ©n"):
            issue_sales_document(document.pk)

    def test_issue_allows_negative_stock_only_when_warehouse_enables_it(self):
        self.warehouse.allow_negative_stock = True
        self.warehouse.save(update_fields=["allow_negative_stock"])
        document = create_sales_document_draft(
            store_id=str(self.store.pk), customer=self.customer, document_type=DocumentType.objects.get_or_create(code="01", defaults={"name": "01", "category": "INTERNAL"})[0],
            series=self.fac_series, lines=[_make_line(self.product, qty="2")],
            issue_date=timezone.now().date(), warehouse=self.warehouse,
            register_inventory_movement=True,
        )
        issue_sales_document(document.pk)
        stock = StockByWarehouse.objects.get(
            product=self.product, warehouse=self.warehouse
        )
        self.assertEqual(stock.quantity, Decimal("-2"))

    def test_issue_allows_negative_stock_when_company_enables_it(self):
        CompanyOperationalSettings.objects.create(
            company=self.company,
            inventory_allow_negative_stock=True,
        )
        document = create_sales_document_draft(
            store_id=str(self.store.pk), customer=self.customer,
            document_type=DocumentType.objects.get_or_create(
                code="01", defaults={"name": "01", "category": "INTERNAL"}
            )[0],
            series=self.fac_series, lines=[_make_line(self.product, qty="2")],
            issue_date=timezone.now().date(), warehouse=self.warehouse,
            register_inventory_movement=True,
        )

        issue_sales_document(document.pk)

        stock = StockByWarehouse.objects.get(
            product=self.product, warehouse=self.warehouse
        )
        self.assertEqual(stock.quantity, Decimal("-2"))

    def test_non_inventory_product_does_not_create_movement(self):
        self.product.tracks_inventory = False
        self.product.save(update_fields=["tracks_inventory"])
        document = create_sales_document_draft(
            store_id=str(self.store.pk), customer=self.customer, document_type=DocumentType.objects.get_or_create(code="01", defaults={"name": "01", "category": "INTERNAL"})[0],
            series=self.fac_series, lines=[_make_line(self.product)],
            issue_date=timezone.now().date(), warehouse=self.warehouse,
            register_inventory_movement=True,
        )
        issued = issue_sales_document(document.pk)
        self.assertIsNone(issued.inventory_movement)
        self.assertFalse(Movement.objects.exists())

    def test_void_reverses_inventory_exit(self):
        StockByWarehouse.objects.create(
            product=self.product, warehouse=self.warehouse, quantity=Decimal("5")
        )
        document = create_sales_document_draft(
            store_id=str(self.store.pk), customer=self.customer, document_type=DocumentType.objects.get_or_create(code="01", defaults={"name": "01", "category": "INTERNAL"})[0],
            series=self.fac_series, lines=[_make_line(self.product, qty="2")],
            issue_date=timezone.now().date(), warehouse=self.warehouse,
            register_inventory_movement=True,
        )
        issued = issue_sales_document(document.pk)
        self.product.active = False
        self.product.save(update_fields=["active"])
        void_sales_document(issued.pk, reason="Prueba", physical_return_confirmed=True)
        stock = StockByWarehouse.objects.get(
            product=self.product, warehouse=self.warehouse
        )
        self.assertEqual(stock.quantity, Decimal("5"))
        reversal = issued.inventory_movement.reversal
        self.assertEqual(reversal.origin, MovementOrigin.SALE_REVERSAL)
        self.assertEqual(reversal.status, MovementStatus.CONFIRMED)
        self.assertEqual(reversal.sales_document_id, document.pk)
        self.assertEqual(reversal.document_type_id, document.document_type_id)
        audit = AuditLog.objects.get(
            entity="SalesDocument", entity_id=str(document.pk), action="VOID"
        )
        self.assertEqual(audit.meta_data["inventory_reversal_id"], str(reversal.pk))

    def test_issue_increments_number(self):
        v1 = self._create_draft()
        v2 = self._create_draft()
        issue_sales_document(v1.pk)
        issue_sales_document(v2.pk)
        v1.refresh_from_db()
        v2.refresh_from_db()
        self.assertEqual(v1.number, "00000001")
        self.assertEqual(v2.number, "00000002")

    def test_issue_requires_draft(self):
        v = self._create_draft()
        issue_sales_document(v.pk)
        with self.assertRaises(ValueError):
            issue_sales_document(v.pk)

    def test_issue_rejects_inactive_series_without_consuming_number(self):
        document = self._create_draft()
        self.fac_series.active = False
        self.fac_series.save(update_fields=["active"])
        with self.assertRaisesRegex(ValueError, "serie documental no estÃ¡ activa"):
            issue_sales_document(document.pk)
        self.fac_series.refresh_from_db()
        self.assertEqual(self.fac_series.current_number, 1)

    def test_issue_marks_order_invoiced(self):
        doc_type, _ = DocumentType.objects.get_or_create(
            code="OV_V", defaults={"name": "Orden Venta Vch", "category": "SALES"}
        )
        ov_series = DocumentSeries.objects.create(
            company=self.company, store=self.store, document_type=DocumentType.objects.get_or_create(code="OV", defaults={"name": "OV", "category": "INTERNAL"})[0], series="OV0V",
        )
        order = create_sale_order(
            store_id=str(self.store.id),
            customer=self.customer,
            document_type=doc_type,
            series=ov_series,
            lines=[_make_line(self.product)],
            issue_date=timezone.now().date(),
        )
        confirm_order(order.pk)
        v = create_sales_document_draft(
            store_id=str(self.store.id),
            customer=self.customer,
            document_type=DocumentType.objects.get_or_create(code="01", defaults={"name": "01", "category": "INTERNAL"})[0],
            series=self.fac_series,
            lines=[_make_line(self.product)],
            sale_order=order,
            created_by=None,
            issue_date=timezone.now().date(),
            currency="PEN",
            register_inventory_movement=False,
        )
        issue_sales_document(v.pk)
        order.refresh_from_db()
        self.assertEqual(order.status, "INVOICED")

    def test_void_issued(self):
        v = self._create_draft()
        issue_sales_document(v.pk)
        voided = void_sales_document(v.pk, reason="Error en datos")
        self.assertEqual(voided.status, "VOIDED")

    def test_void_requires_issued(self):
        v = self._create_draft()
        with self.assertRaises(ValueError):
            void_sales_document(v.pk)

    def test_cancel_draft(self):
        v = self._create_draft()
        cancelled = cancel_sales_document(v.pk)
        self.assertEqual(cancelled.status, "CANCELLED")

    def test_cancel_issued_raises(self):
        v = self._create_draft()
        issue_sales_document(v.pk)
        with self.assertRaises(ValueError):
            cancel_sales_document(v.pk)

    def test_credit_note_links_original(self):
        v = self._create_draft()
        issue_sales_document(v.pk)
        note = create_credit_note(
            sales_document_id=v.pk,
            reason_code="01",
            reason_description="AnulaciÃ³n",
            series=self.cn_series,
        )
        self.assertEqual(note.document_type.code, "07")
        self.assertEqual(note.reference_document_id, v.pk)
        self.assertEqual(note.note_reason_code, "01")
        self.assertEqual(note.lines.count(), v.lines.count())
        self.assertFalse(note.register_inventory_movement)
        self.assertTrue(
            AuditLog.objects.filter(
                entity_id=str(note.pk), action="CREATE_CREDIT_NOTE"
            ).exists()
        )

    def test_credit_note_requires_issued(self):
        v = self._create_draft()  # still DRAFT
        with self.assertRaises(ValueError):
            create_credit_note(
                sales_document_id=v.pk,
                reason_code="01",
                reason_description="Test",
                series=self.cn_series,
            )

    def test_credit_note_rejects_series_from_another_store(self):
        document = self._create_draft()
        issue_sales_document(document.pk)
        other_store = Store.objects.create(company=self.company, name="Sucursal alterna")
        other_series = DocumentSeries.objects.create(
            company=self.company, store=other_store, document_type=DocumentType.objects.get_or_create(code="07", defaults={"name": "07", "category": "INTERNAL"})[0], series="FC99"
        )
        with self.assertRaisesRegex(ValueError, "no corresponde"):
            create_credit_note(
                sales_document_id=document.pk,
                reason_code="01",
                reason_description="Prueba",
                series=other_series,
            )


class SalesDocumentViewsTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.company = Company.objects.create(name="Empresa Views Vch", ruc="20555555555")
        self.store = Store.objects.create(company=self.company, name="Tienda Views Vch")
        self.customer = Customer.objects.create(
            company=self.company,
            document_type="6",
            document_number="20666666666",
            legal_name="Cliente Views Vch SAC",
        )
        self.fac_series = DocumentSeries.objects.create(
            company=self.company, store=self.store, document_type=DocumentType.objects.get_or_create(code="01", defaults={"name": "01", "category": "INTERNAL"})[0], series="F002",
        )
        self.product = _make_product("Prod Views Vch")
        self.warehouse = Warehouse.objects.create(
            store=self.store, name="AlmacÃ©n principal", is_default=True
        )
        self.user = User.objects.create_user(email="vch@demo.com", password="pass1234")
        session = self.client.session
        session["active_company_id"] = str(self.company.pk)
        session["active_store_id"] = str(self.store.pk)
        session.save()

    def _login(self):
        self.client.login(username="vch@demo.com", password="pass1234")

    def _grant_permission(self, action):
        permission = Permission.objects.create(
            code=f"{action}.sales.documents",
            action_name=action,
            module="sales.documents",
        )
        role, _ = Role.objects.get_or_create(name="TEST_SALES")
        RolePermission.objects.create(role=role, permission=permission)
        UserRole.objects.get_or_create(
            user=self.user, role=role, company=self.company
        )
        return permission

    def _create_draft(self):
        return create_sales_document_draft(
            store_id=str(self.store.id),
            customer=self.customer,
            document_type=DocumentType.objects.get_or_create(code="01", defaults={"name": "01", "category": "INTERNAL"})[0],
            series=self.fac_series,
            lines=[_make_line(self.product)],
            created_by=self.user,
            issue_date=timezone.now().date(),
            currency="PEN",
            register_inventory_movement=False,
        )

    def test_list_anonymous_redirect(self):
        resp = self.client.get(reverse("sales:document_list"))
        self.assertRedirects(resp, reverse("login"), fetch_redirect_response=False)

    def test_list_ok(self):
        self._login()
        resp = self.client.get(reverse("sales:document_list"))
        self.assertEqual(resp.status_code, 200)
        today = timezone.localdate()
        self.assertEqual(
            resp.context["date_from"], today.replace(day=1).isoformat()
        )
        self.assertEqual(resp.context["date_to"][:7], today.strftime("%Y-%m"))

    def test_list_can_remove_default_date_filter(self):
        self._login()

        response = self.client.get(
            reverse("sales:document_list"), {"show_all_dates": "1"}
        )

        self.assertEqual(response.context["date_from"], "")
        self.assertEqual(response.context["date_to"], "")
        self.assertEqual(response.context["list_filters"]["date_from"], "")
        self.assertEqual(response.context["list_filters"]["date_to"], "")

    def test_list_applies_document_filters_uses_80_rows_and_totals(self):
        self._login()
        document = self._create_draft()
        issue_date = document.issue_date.isoformat()
        created_date = timezone.localtime(document.created_at).date().isoformat()

        response = self.client.get(reverse("sales:document_list"), {
            "date_from": issue_date,
            "date_to": issue_date,
            "series": "F002",
            "customer": "20666666666",
            "created_from": created_date,
            "created_to": created_date,
            "total_min": "1",
            "total_max": "999",
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page_obj"].paginator.per_page, 80)
        self.assertEqual(response.context["page_obj"].paginator.count, 1)
        self.assertTrue(response.context["advanced_filters_active"])
        self.assertEqual(
            response.context["filtered_totals"],
            [{"currency": "PEN", "amount": document.total}],
        )
        self.assertContains(
            response,
            "Total filtrado (no incluye anulados, cancelados ni rechazados)",
        )
        self.assertContains(response, "js-table-scroll-top")
        self.assertContains(response, 'id="salesAdvancedFilters"', html=False)

    def test_search_sales_documents_filters_by_selected_customer_id(self):
        expected = self._create_draft()
        other_customer = Customer.objects.create(
            company=self.company,
            document_type="6",
            document_number="20777777777",
            legal_name="Cliente alterno SAC",
        )
        create_sales_document_draft(
            store_id=str(self.store.id),
            customer=other_customer,
            document_type=self.fac_series.document_type,
            series=self.fac_series,
            lines=[_make_line(self.product)],
            created_by=self.user,
            issue_date=timezone.now().date(),
            currency="PEN",
            register_inventory_movement=False,
        )

        results = search_sales_documents(
            self.store.pk, customer_id=self.customer.pk
        )

        self.assertEqual(list(results), [expected])

    def test_list_shows_document_operations(self):
        self._login()
        self._grant_permission("manage")
        self._grant_permission("authorize")
        document = self._create_draft()

        response = self.client.get(reverse("sales:document_list"))

        self.assertContains(response, "Operaciones")
        self.assertContains(
            response, reverse("sales:document_preview", kwargs={"pk": document.pk})
        )
        self.assertContains(
            response, reverse("sales:document_copy", kwargs={"pk": document.pk})
        )
        self.assertContains(
            response, reverse("sales:document_delete", kwargs={"pk": document.pk})
        )
        self.assertContains(
            response, reverse("sales:document_issue", kwargs={"pk": document.pk})
        )
        self.assertContains(
            response, reverse("sales:document_pdf", kwargs={"pk": document.pk})
        )

    def test_preview_contains_full_detail_link(self):
        self._login()
        document = self._create_draft()

        response = self.client.get(
            reverse("sales:document_preview", kwargs={"pk": document.pk})
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, document.customer_legal_name)
        self.assertContains(response, "Documento de venta")
        self.assertContains(response, "Forma de pago")
        self.assertContains(response, "Inventario")
        self.assertContains(response, "Ítems del documento")
        self.assertContains(
            response, reverse("sales:document_detail", kwargs={"pk": document.pk})
        )

    def test_inventory_list_links_sale_document_with_type_series_and_number(self):
        self._login()
        self.fac_series.document_type.name = "Factura Electrónica"
        self.fac_series.document_type.save(update_fields=["name"])
        StockByWarehouse.objects.create(
            product=self.product, warehouse=self.warehouse, quantity=Decimal("5")
        )
        document = create_sales_document_draft(
            store_id=str(self.store.pk),
            customer=self.customer,
            document_type=self.fac_series.document_type,
            series=self.fac_series,
            lines=[_make_line(self.product, qty="1")],
            created_by=self.user,
            issue_date=timezone.now(),
            currency="PEN",
            register_inventory_movement=True,
            warehouse=self.warehouse,
        )
        issue_sales_document(document.pk, issued_by=self.user)

        response = self.client.get(reverse("inventory:movement_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, reverse("sales:document_detail", kwargs={"pk": document.pk})
        )
        self.assertContains(response, "Factura Electrónica")
        self.assertContains(response, f"{document.series_code}-{document.number}")

    def test_copy_creates_independent_draft_with_new_number(self):
        self._login()
        self._grant_permission("manage")
        source = self._create_draft()
        source.lines.update(memo="Memo que debe copiarse")
        source.number = "00000042"
        source.save(update_fields=["number"])

        response = self.client.post(
            reverse("sales:document_copy", kwargs={"pk": source.pk})
        )

        copied = SalesDocument.objects.exclude(pk=source.pk).get()
        self.assertRedirects(
            response,
            reverse("sales:document_edit", kwargs={"pk": copied.pk}),
            fetch_redirect_response=False,
        )
        self.assertEqual(copied.status, "DRAFT")
        self.assertEqual(copied.number, "00000002")
        self.assertEqual(copied.lines.count(), source.lines.count())
        self.assertEqual(copied.lines.get().memo, "Memo que debe copiarse")
        self.assertIsNone(copied.source_quotation_id)
        self.assertIsNone(copied.sale_order_id)

    def test_delete_only_allows_drafts(self):
        self._login()
        self._grant_permission("manage")
        draft = self._create_draft()
        response = self.client.post(
            reverse("sales:document_delete", kwargs={"pk": draft.pk})
        )
        self.assertRedirects(
            response, reverse("sales:document_list"), fetch_redirect_response=False
        )
        self.assertFalse(SalesDocument.objects.filter(pk=draft.pk).exists())

        issued = self._create_draft()
        issued.status = "ISSUED"
        issued.save(update_fields=["status"])
        self.client.post(
            reverse("sales:document_delete", kwargs={"pk": issued.pk})
        )
        self.assertTrue(SalesDocument.objects.filter(pk=issued.pk).exists())

    def test_create_get(self):
        self._login()
        resp = self.client.get(reverse("sales:document_create"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Documentos de venta")
        self.assertContains(resp, 'name="price_list"')
        self.assertContains(resp, 'name="payment_method"')
        self.assertContains(resp, 'name="means_of_payment"')
        self.assertContains(resp, 'name="seller"')
        self.assertContains(resp, 'name="register_inventory_movement"')
        self.assertContains(resp, 'name="warehouse"')
        self.assertContains(resp, 'name="number"')
        self.assertContains(resp, 'name="issue_date"')
        self.assertContains(resp, 'name="global_discount_amount"')
        self.assertContains(resp, 'name="global_discount_before_tax"')
        self.assertContains(resp, "Descuento general")
        self.assertContains(resp, 'type="datetime-local"')
        self.assertContains(resp, 'id="edit-number-btn"')
        self.assertContains(resp, 'data-series-options-url=')
        self.assertContains(resp, 'id="memoModal"')
        quantity_widget = resp.context["line_formset"].form.base_fields["quantity"].widget
        self.assertEqual(quantity_widget.input_type, "text")
        self.assertEqual(quantity_widget.attrs["inputmode"], "decimal")
        today = timezone.localdate().isoformat()
        self.assertTrue(
            resp.context["header_form"].initial["issue_date"].startswith(today)
        )

    def test_create_uses_company_price_decimals_and_default_igv(self):
        self._login()
        CompanyOperationalSettings.objects.update_or_create(
            company=self.company,
            defaults={
                "price_decimal_places": 4,
                "default_igv_rate": Decimal("15.50"),
                "sales_value_unit_editable": True,
            },
        )

        response = self.client.get(reverse("sales:document_create"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-price-decimals="4"', html=False)
        self.assertContains(response, 'data-igv-rate="15.50"', html=False)
        self.assertContains(response, 'data-edit-value="true"', html=False)
        self.assertEqual(
            response.context["line_formset"].forms[0].fields["igv_rate"].initial,
            Decimal("15.50"),
        )

    def test_create_shows_line_formset_errors(self):
        self._login()
        data = {
            "store": str(self.store.pk),
            "customer": str(self.customer.pk),
            "document_type": str(self.fac_series.document_type_id),
            "series": str(self.fac_series.pk),
            "issue_date": timezone.localdate().isoformat(),
            "currency": "PEN",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "1",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.product.pk),
            "lines-0-quantity": "0",
            "lines-0-unit_price": "100",
            "lines-0-tax_type": "10",
            "lines-0-igv_rate": "18",
        }
        response = self.client.post(reverse("sales:document_create"), data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Revisa la información:")
        self.assertContains(response, "Cantidad:")
        self.assertContains(response, self.product.name)
        line_form = response.context["line_formset"].forms[0]
        self.assertEqual(line_form.initial["product_name"], self.product.name)
        self.assertEqual(line_form.initial["product"], str(self.product.pk))

    def test_series_options_are_filtered_by_document_type(self):
        self._login()
        boleta_type = DocumentType.objects.create(
            code="03", name="Boleta de Venta", category="SALES"
        )
        boleta_series = DocumentSeries.objects.create(
            company=self.company,
            store=self.store,
            document_type=boleta_type,
            series="B001",
        )
        response = self.client.get(
            reverse("sales:api_series_options"),
            {"document_type": str(boleta_type.pk)},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"][0]["id"], str(boleta_series.pk))
        self.assertNotContains(response, self.fac_series.series)

    def test_configured_permissions_deny_user_without_role(self):
        self._login()
        Permission.objects.create(
            code="read.sales.documents",
            action_name="read",
            module="sales.documents",
        )
        response = self.client.get(reverse("sales:document_list"))
        self.assertEqual(response.status_code, 403)

    def test_read_permission_does_not_allow_document_creation(self):
        self._login()
        self._grant_permission("read")
        Permission.objects.create(
            code="manage.sales.documents",
            action_name="manage",
            module="sales.documents",
        )
        self.assertEqual(
            self.client.get(reverse("sales:document_list")).status_code, 200
        )
        self.assertEqual(
            self.client.get(reverse("sales:document_create")).status_code, 403
        )

    def test_permission_from_another_company_does_not_grant_access(self):
        self._login()
        permission = Permission.objects.create(
            code="read.sales.documents", action_name="read", module="sales.documents"
        )
        role = Role.objects.create(name="OTHER_COMPANY_READER")
        RolePermission.objects.create(role=role, permission=permission)
        other_company = Company.objects.create(
            name="Empresa sin alcance", ruc="20999999991"
        )
        UserRole.objects.create(user=self.user, role=role, company=other_company)
        self.assertEqual(
            self.client.get(reverse("sales:document_list")).status_code, 403
        )

    def test_create_post_ok(self):
        self._login()
        data = {
            "store": str(self.store.pk),
            "customer": str(self.customer.pk),
            "document_type": str(self.fac_series.document_type_id),
            "series": str(self.fac_series.pk),
            "issue_date": timezone.now().date().isoformat(),
            "currency": "PEN",
            "notes": "",
            # formset
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "1",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.product.pk),
            "lines-0-description": "desc",
            "lines-0-quantity": "2",
            # 10.00 con IGV se convierte en 8.474576 internamente.
            "lines-0-unit_price": "8.474576",
            "lines-0-discount_amount": "0",
            "lines-0-tax_type": "10",
            "lines-0-igv_rate": "18",
        }
        resp = self.client.post(reverse("sales:document_create"), data)
        diagnostics = (
            resp.context["header_form"].errors,
            resp.context["line_formset"].errors,
            [str(message) for message in resp.context["messages"]],
        ) if resp.status_code == 200 else None
        self.assertEqual(
            SalesDocument.objects.filter(store=self.store).count(), 1, diagnostics
        )
        self.assertRedirects(
            resp, reverse("sales:document_list"), fetch_redirect_response=False
        )

    def test_http_cycle_create_issue_and_void_restores_stock_and_audits_actor(self):
        self._login()
        StockByWarehouse.objects.create(
            product=self.product, warehouse=self.warehouse, quantity=Decimal("5")
        )
        data = {
            "store": str(self.store.pk),
            "customer": str(self.customer.pk),
            "document_type": str(self.fac_series.document_type_id),
            "series": str(self.fac_series.pk),
            "issue_date": timezone.now().date().isoformat(),
            "currency": "PEN",
            "register_inventory_movement": "on",
            "warehouse": str(self.warehouse.pk),
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "1",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.product.pk),
            "lines-0-description": "Ciclo integral",
            "lines-0-quantity": "2",
            "lines-0-unit_price": "10",
            "lines-0-discount_amount": "0",
            "lines-0-tax_type": "10",
            "lines-0-igv_rate": "18",
        }
        create_response = self.client.post(reverse("sales:document_create"), data)
        document = SalesDocument.objects.get(store=self.store)
        self.assertEqual(create_response.status_code, 302)

        issue_response = self.client.post(
            reverse("sales:document_issue", kwargs={"pk": document.pk})
        )
        self.assertRedirects(
            issue_response,
            reverse("sales:document_list"),
            fetch_redirect_response=False,
        )
        document.refresh_from_db()
        self.assertEqual(document.status, "ISSUED")
        self.assertEqual(
            StockByWarehouse.objects.get(
                product=self.product, warehouse=self.warehouse
            ).quantity,
            Decimal("3"),
        )

        void_response = self.client.post(
            reverse("sales:document_void", kwargs={"pk": document.pk}),
            {"reason": "Error integral", "physical_return_confirmed": "1"},
        )
        self.assertEqual(void_response.status_code, 302)
        document.refresh_from_db()
        self.assertEqual(document.status, "VOIDED")
        self.assertEqual(
            StockByWarehouse.objects.get(
                product=self.product, warehouse=self.warehouse
            ).quantity,
            Decimal("5"),
        )
        self.assertEqual(
            set(
                AuditLog.objects.filter(entity_id=str(document.pk)).values_list(
                    "action", flat=True
                )
            ),
            {"CREATE", "ISSUE", "VOID"},
        )
        self.assertFalse(
            AuditLog.objects.filter(entity_id=str(document.pk), user__isnull=True).exists()
        )

    def test_create_requires_warehouse_when_inventory_is_enabled(self):
        self._login()
        data = {
            "store": str(self.store.pk),
            "customer": str(self.customer.pk),
            "document_type": str(self.fac_series.document_type_id),
            "series": str(self.fac_series.pk),
            "issue_date": timezone.now().date().isoformat(),
            "currency": "PEN",
            "register_inventory_movement": "on",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "1",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.product.pk),
            "lines-0-quantity": "1",
            "lines-0-unit_price": "10",
            "lines-0-tax_type": "10",
            "lines-0-igv_rate": "18",
        }
        response = self.client.post(reverse("sales:document_create"), data)
        self.assertEqual(response.status_code, 200)
        self.assertIn("warehouse", response.context["header_form"].errors)
        self.assertFalse(SalesDocument.objects.exists())

    def test_create_clears_warehouse_when_inventory_is_disabled(self):
        self._login()
        self.fac_series.document_type.category = "BILLING"
        self.fac_series.document_type.save(update_fields=["category"])
        data = {
            "store": str(self.store.pk),
            "customer": str(self.customer.pk),
            "document_type": str(self.fac_series.document_type_id),
            "series": str(self.fac_series.pk),
            "issue_date": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
            "currency": "PEN",
            "warehouse": str(self.warehouse.pk),
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "1",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.product.pk),
            "lines-0-quantity": "1",
            "lines-0-unit_price": "10",
            "lines-0-tax_type": "10",
            "lines-0-igv_rate": "18",
        }
        response = self.client.post(reverse("sales:document_create"), data)
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(SalesDocument.objects.get().warehouse_id)

    def test_detail_ok(self):
        self._login()
        v = self._create_draft()
        resp = self.client.get(reverse("sales:document_detail", kwargs={"pk": v.pk}))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(
            resp, reverse("sales:document_edit", kwargs={"pk": v.pk})
        )
        self.assertContains(resp, "Documento de venta")
        self.assertContains(resp, "BitÃ¡cora de auditorÃ­a")
        self.assertContains(resp, "Descartar borrador")
        self.assertContains(resp, "La operación quedará cancelada")

    def test_detail_is_isolated_by_active_store(self):
        self._login()
        document = self._create_draft()
        other_store = Store.objects.create(company=self.company, name="Otra sucursal")
        session = self.client.session
        session["active_store_id"] = str(other_store.pk)
        session.save()
        response = self.client.get(
            reverse("sales:document_detail", kwargs={"pk": document.pk})
        )
        self.assertEqual(response.status_code, 404)

    def test_edit_draft_updates_lines(self):
        self._login()
        document = self._create_draft()
        data = {
            "store": str(self.store.pk),
            "customer": str(self.customer.pk),
            "document_type": str(self.fac_series.document_type_id),
            "series": str(self.fac_series.pk),
            "issue_date": timezone.now().date().isoformat(),
            "currency": "PEN",
            "lines-TOTAL_FORMS": "1",
            "lines-INITIAL_FORMS": "0",
            "lines-MIN_NUM_FORMS": "1",
            "lines-MAX_NUM_FORMS": "1000",
            "lines-0-product": str(self.product.pk),
            "lines-0-quantity": "4",
            "lines-0-unit_price": "10",
            "lines-0-tax_type": "10",
            "lines-0-igv_rate": "18",
        }
        response = self.client.post(
            reverse("sales:document_edit", kwargs={"pk": document.pk}), data
        )
        if response.status_code == 200:
            self.fail((
                response.context["header_form"].errors,
                response.context["line_formset"].errors,
                [str(message) for message in response.context["messages"]],
            ))
        self.assertRedirects(
            response,
            reverse("sales:document_detail", kwargs={"pk": document.pk}),
            fetch_redirect_response=False,
        )
        document.refresh_from_db()
        self.assertEqual(document.subtotal, Decimal("40.00"))

    def test_edit_draft_uses_sku_and_name_once_in_product_picker(self):
        self._login()
        UserCompanyAccess.objects.create(
            user=self.user,
            company=self.company,
            store=self.store,
            is_default=True,
        )
        UserStore.objects.create(user=self.user, store=self.store, role="SELLER")
        self._grant_permission("manage")
        document = self._create_draft()
        line = document.lines.get()
        line.description = self.product.name
        line.save(update_fields=["description"])

        response = self.client.get(
            reverse("sales:document_edit", kwargs={"pk": document.pk})
        )

        self.assertEqual(response.status_code, 200)
        line_form = response.context["line_formset"].forms[0]
        self.assertEqual(line_form.initial["product_sku"], self.product.sku)
        self.assertEqual(line_form.initial["product_name"], self.product.name)
        self.assertEqual(line_form.initial["description"], "")
        self.assertContains(
            response,
            f'data-sku="{self.product.sku}"',
            html=False,
        )
        self.assertContains(
            response,
            f"{self.product.sku} | {self.product.name}",
            count=1,
        )

    def test_issue_view(self):
        self._login()
        v = self._create_draft()
        resp = self.client.post(reverse("sales:document_issue", kwargs={"pk": v.pk}))
        self.assertRedirects(
            resp,
            reverse("sales:document_detail", kwargs={"pk": v.pk}),
            fetch_redirect_response=False,
        )
        v.refresh_from_db()
        self.assertEqual(v.status, "ISSUED")
        resp = self.client.get(reverse("sales:document_detail", kwargs={"pk": v.pk}))
        self.assertContains(resp, "Anular venta")

    def test_pdf_ok(self):
        UserCompanyAccess.objects.create(
            user=self.user, company=self.company, store=self.store, is_default=True
        )
        UserStore.objects.create(user=self.user, store=self.store, role="SELLER")
        self._login()
        self._grant_permission("read")
        v = self._create_draft()
        resp = self.client.get(reverse("sales:document_pdf", kwargs={"pk": v.pk}))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "application/pdf")
        self.assertTrue(resp.content.startswith(b"%PDF-"))

        printable = self.client.get(
            reverse("sales:document_print", kwargs={"pk": v.pk}),
            {"format": "A4"},
        )
        self.assertEqual(printable.status_code, 200)
        self.assertContains(printable, "Total descuentos")
        self.assertContains(printable, reverse("sales:document_pdf", args=[v.pk]))

    def test_cancel_view(self):
        self._login()
        v = self._create_draft()
        resp = self.client.post(reverse("sales:document_cancel", kwargs={"pk": v.pk}))
        self.assertRedirects(
            resp,
            reverse("sales:document_detail", kwargs={"pk": v.pk}),
            fetch_redirect_response=False,
        )
        v.refresh_from_db()
        self.assertEqual(v.status, "CANCELLED")


