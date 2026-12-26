import uuid
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from apps.core.managers import CompanyScopedManager
from apps.core.models import TimeStampedModel


# ── Enums / choices ───────────────────────────────────────────────────────────

SALES_DOCUMENT_STATUS_CHOICES = [
    ("DRAFT", "Borrador"),
    ("ISSUED", "Emitido"),
    ("SUNAT_PENDING", "Pendiente SUNAT"),
    ("SUNAT_ACCEPTED", "Aceptado SUNAT"),
    ("SUNAT_OBSERVED", "Observado SUNAT"),
    ("SUNAT_REJECTED", "Rechazado SUNAT"),
    ("VOIDED", "Anulado"),
    ("CANCELLED", "Cancelado"),
]

QUOTATION_STATUS_CHOICES = [
    ("DRAFT", "Borrador"),
    ("SENT", "Enviado"),
    ("APPROVED", "Aprobado"),
    ("REJECTED", "Rechazado"),
    ("CANCELLED", "Cancelado"),
]

SALE_ORDER_STATUS_CHOICES = [
    ("DRAFT", "Borrador"),
    ("CONFIRMED", "Confirmado"),
    ("INVOICED", "Facturado"),
    ("CANCELLED", "Cancelado"),
]

TAX_TYPE_CHOICES = [
    ("10", "Gravado IGV"),
    ("20", "Exonerado"),
    ("30", "Inafecto"),
    ("40", "Exportación"),
    ("11", "IGV retiro"),
]

DOC_CATEGORY_CHOICES = [
    ("SALES", "Ventas"),
    ("BILLING", "Facturación"),
    ("LOGISTICS", "Logística"),
    ("INTERNAL", "Interno"),
]


# ── Catálogos de documento ────────────────────────────────────────────────────

class PaymentMethod(TimeStampedModel):
    """Formas de pago: Contado, Crédito 30 días, etc."""
    objects = CompanyScopedManager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(
        "companies.Company", on_delete=models.CASCADE, related_name="payment_methods"
    )
    name = models.CharField(max_length=100, verbose_name="Nombre")
    is_cash = models.BooleanField(
        default=False,
        verbose_name="Es pago en efectivo",
        help_text="Marcar si esta condición implica cobro inmediato (no crédito). "
                  "Cuando esté activo, se podrá seleccionar el Medio de Pago.",
    )
    receives_change = models.BooleanField(
        default=False,
        verbose_name="Recibe vuelto",
        help_text="Permite registrar un importe recibido mayor y calcular vuelto.",
    )
    immediate_payment = models.BooleanField(default=True, verbose_name="Pago inmediato")
    is_credit = models.BooleanField(default=False, verbose_name="Es crédito")
    allows_advance = models.BooleanField(default=False, verbose_name="Permite pago adelantado")
    credit_days = models.PositiveIntegerField(default=0, verbose_name="Días de crédito")
    active = models.BooleanField(default=True)

    class Meta:
        db_table = "payment_methods"
        ordering = ["name"]
        unique_together = ("company", "name")

    def __str__(self) -> str:
        return self.name


class MeansOfPayment(TimeStampedModel):
    """Medios de pago: Efectivo, Yape, Plin, etc."""
    class Kind(models.TextChoices):
        CASH = "CASH", "Efectivo"
        CARD = "CARD", "Tarjeta"
        TRANSFER = "TRANSFER", "Transferencia"
        DIGITAL_WALLET = "DIGITAL_WALLET", "Billetera digital"
        OTHER = "OTHER", "Otro"

    objects = CompanyScopedManager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(
        "companies.Company", on_delete=models.CASCADE, related_name="means_of_payments"
    )
    name = models.CharField(max_length=100, verbose_name="Nombre")
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.OTHER)
    requires_reference = models.BooleanField(default=False)
    bank_account = models.ForeignKey(
        "treasury.BankAccount",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="means_of_payments",
        verbose_name="Cuenta bancaria de destino",
    )
    active = models.BooleanField(default=True)

    def clean(self):
        errors = {}
        if self.bank_account_id and self.company_id:
            if str(self.bank_account.company_id) != str(self.company_id):
                errors["bank_account"] = "La cuenta bancaria debe pertenecer a la misma empresa."
            if self.kind == self.Kind.CASH:
                errors["bank_account"] = "El efectivo no debe vincularse a una cuenta bancaria."
        if errors:
            raise ValidationError(errors)

    class Meta:
        db_table = "means_of_payments"
        ordering = ["name"]
        unique_together = ("company", "name")

    def __str__(self) -> str:
        return self.name


# ── Catálogos de documento ────────────────────────────────────────────────────

class DocumentSeries(TimeStampedModel):
    objects = CompanyScopedManager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey("companies.Company", on_delete=models.CASCADE, related_name="document_series")
    store = models.ForeignKey(
        "companies.Store", on_delete=models.SET_NULL, null=True, blank=True, related_name="document_series"
    )
    document_type = models.ForeignKey(
        "partners.DocumentType", on_delete=models.PROTECT, related_name="document_series"
    )
    series = models.CharField(max_length=4)
    current_number = models.IntegerField(default=0)
    active = models.BooleanField(default=True)

    class Meta:
        db_table = "document_series"
        unique_together = ("company", "store", "document_type", "series")

    def __str__(self) -> str:
        return f"{self.series} ({self.document_type.code})"

    def next_number(self) -> int:
        self.current_number += 1
        self.save(update_fields=["current_number"])
        return self.current_number


# ── Líneas base (mixin abstracto) ─────────────────────────────────────────────

class SaleLineBase(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    product = models.ForeignKey("inventory.Product", on_delete=models.PROTECT)
    description = models.CharField(max_length=500)
    quantity = models.DecimalField(max_digits=14, decimal_places=4)
    unit_price = models.DecimalField(max_digits=14, decimal_places=6)
    unit_code = models.CharField(max_length=10, default="NIU")
    unit = models.ForeignKey("inventory.Unit", on_delete=models.PROTECT, related_name="+")
    conversion_factor = models.DecimalField(max_digits=18, decimal_places=6, default=1)
    stock_quantity = models.DecimalField(max_digits=18, decimal_places=6, default=0)
    discount_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    tax_type = models.CharField(max_length=5, choices=TAX_TYPE_CHOICES, default="10")
    igv_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    sunat_product_code = models.CharField(max_length=30, blank=True)
    product_code = models.CharField(max_length=50, blank=True)
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    igv_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    class Meta:
        abstract = True

    @property
    def price_unit(self):
        """Precio comercial unitario, incluido IGV para líneas gravadas."""
        if self.tax_type != "10":
            return self.unit_price
        return self.unit_price * (Decimal("1") + self.igv_rate / Decimal("100"))

    @property
    def is_free_line(self):
        """Identifica conceptos libres sin exponer el producto técnico interno."""
        return bool(getattr(self, "is_manual", False)) or self.product.sku in {
            "VARIOS-COT",
            "VARIOS-POS",
        }

    @property
    def printable_description(self):
        return self.description.strip() if self.is_free_line else self.product.name

    @property
    def printable_secondary_description(self):
        if self.is_free_line:
            return ""
        description = (self.description or "").strip()
        product_name = (self.product.name or "").strip()
        normalize = lambda value: " ".join(value.split()).casefold()
        return "" if normalize(description) == normalize(product_name) else description

    @property
    def printable_code(self):
        code = (self.product_code or "").strip()
        if self.is_free_line:
            return "" if code.upper() in {"VARIOS-COT", "VARIOS-POS", "SIN CODIGO"} else code
        return code or self.product.sku


# ── Cotizaciones ──────────────────────────────────────────────────────────────

class SalesQuotation(TimeStampedModel):
    objects = CompanyScopedManager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey(
        "companies.Store", on_delete=models.SET_NULL, null=True, blank=True, related_name="quotations"
    )
    customer = models.ForeignKey(
        "partners.Customer", on_delete=models.PROTECT, related_name="quotations"
    )
    customer_document_type = models.CharField(max_length=2)
    customer_document_number = models.CharField(max_length=15)
    customer_legal_name = models.CharField(max_length=300)
    customer_address = models.CharField(max_length=500, blank=True)
    customer_ubigeo = models.CharField(max_length=6, blank=True)
    issue_date = models.DateField()
    valid_until = models.DateField(null=True, blank=True)
    currency = models.CharField(max_length=3, default="PEN")
    exchange_rate = models.DecimalField(max_digits=10, decimal_places=6, default=1)
    price_list = models.ForeignKey(
        "inventory.PriceList", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="quotations",
    )
    status = models.CharField(max_length=20, choices=QUOTATION_STATUS_CHOICES, default="DRAFT")
    source_quotation = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="revisions"
    )
    version_number = models.IntegerField(default=1)
    series = models.ForeignKey(
        DocumentSeries, on_delete=models.SET_NULL, null=True, blank=True, related_name="quotations"
    )
    series_code = models.CharField(max_length=10, blank=True)
    number = models.IntegerField(null=True, blank=True)
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    igv_total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    total_discount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    notes = models.TextField(blank=True)
    internal_reference = models.CharField(max_length=100, blank=True)
    seller_name = models.CharField(max_length=200, blank=True)
    payment_method = models.ForeignKey(
        "PaymentMethod", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="quotations", verbose_name="Forma de pago"
    )
    means_of_payment = models.ForeignKey(
        "MeansOfPayment", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="quotations", verbose_name="Medio de pago"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="quotations"
    )

    class Meta:
        db_table = "sales_quotations"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=("series", "number"),
                condition=models.Q(number__isnull=False),
                name="uniq_sales_quotation_series_number",
            )
        ]

    def __str__(self) -> str:
        return f"COT {self.series_code}-{self.number or ''} ({self.status})"


class SalesQuotationLine(SaleLineBase):
    quotation = models.ForeignKey(SalesQuotation, on_delete=models.CASCADE, related_name="lines")
    is_manual = models.BooleanField(default=False)
    memo = models.CharField(max_length=1000, blank=True)

    class Meta:
        db_table = "sales_quotation_lines"


# ── Órdenes de venta ──────────────────────────────────────────────────────────

class SaleOrder(TimeStampedModel):
    objects = CompanyScopedManager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey(
        "companies.Store", on_delete=models.SET_NULL, null=True, blank=True, related_name="sale_orders"
    )
    customer = models.ForeignKey("partners.Customer", on_delete=models.PROTECT, related_name="sale_orders")
    customer_document_type = models.CharField(max_length=2)
    customer_document_number = models.CharField(max_length=15)
    customer_legal_name = models.CharField(max_length=300)
    customer_address = models.CharField(max_length=500, blank=True)
    customer_ubigeo = models.CharField(max_length=6, blank=True)
    document_type = models.ForeignKey(
        "partners.DocumentType", on_delete=models.PROTECT, related_name="sale_orders"
    )
    status = models.CharField(max_length=20, choices=SALE_ORDER_STATUS_CHOICES, default="DRAFT")
    currency = models.CharField(max_length=3, default="PEN")
    exchange_rate = models.DecimalField(max_digits=10, decimal_places=6, default=1)
    payment_term_days = models.IntegerField(default=0)
    issue_date = models.DateField()
    due_date = models.DateField(null=True, blank=True)
    series = models.ForeignKey(
        DocumentSeries, on_delete=models.SET_NULL, null=True, blank=True, related_name="sale_orders"
    )
    series_code = models.CharField(max_length=4, blank=True)
    number = models.CharField(max_length=8, blank=True)
    quotation = models.ForeignKey(
        SalesQuotation, on_delete=models.SET_NULL, null=True, blank=True, related_name="sale_orders"
    )
    price_list = models.ForeignKey(
        "inventory.PriceList", on_delete=models.SET_NULL, null=True, blank=True, related_name="sale_orders"
    )
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    igv_total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    total_discount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    notes = models.TextField(blank=True)
    internal_reference = models.CharField(max_length=100, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="sale_orders"
    )

    class Meta:
        db_table = "sale_orders"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"OV {self.series_code}-{self.number} ({self.status})"


class SaleOrderLine(SaleLineBase):
    sale_order = models.ForeignKey(SaleOrder, on_delete=models.CASCADE, related_name="lines")

    class Meta:
        db_table = "sale_order_lines"


# ── Documentos de venta ──────────────────────────────────────────────────────

class FulfillmentMethod(models.TextChoices):
    PICKUP = "PICKUP", "Recojo en tienda"
    OWN_DELIVERY = "OWN_DELIVERY", "Reparto propio"
    THIRD_PARTY = "THIRD_PARTY", "Transporte externo"


class SalesDocument(TimeStampedModel):
    fulfillment_method = models.CharField(max_length=16, choices=FulfillmentMethod.choices,
                                          default=FulfillmentMethod.PICKUP)
    delivery_address = models.CharField(max_length=500, blank=True)
    delivery_mode = models.CharField(max_length=10, default="IMMEDIATE", choices=[
        ("IMMEDIATE", "Entrega inmediata"), ("DEFERRED", "Entrega pendiente"),
    ])
    logistics_managed = models.BooleanField(default=False, editable=False)
    expected_delivery_date = models.DateField(null=True, blank=True)
    delivery_notes = models.TextField(blank=True)
    objects = CompanyScopedManager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey(
        "companies.Store", on_delete=models.SET_NULL, null=True, blank=True, related_name="sales_documents"
    )
    document_type = models.ForeignKey(
        "partners.DocumentType", on_delete=models.PROTECT, related_name="sales_documents"
    )
    status = models.CharField(max_length=20, choices=SALES_DOCUMENT_STATUS_CHOICES, default="DRAFT")
    customer = models.ForeignKey(
        "partners.Customer", on_delete=models.SET_NULL, null=True, blank=True, related_name="sales_documents"
    )
    customer_document_type = models.CharField(max_length=2)
    customer_document_number = models.CharField(max_length=15)
    customer_legal_name = models.CharField(max_length=300)
    customer_address = models.CharField(max_length=500, blank=True)
    customer_ubigeo = models.CharField(max_length=6, blank=True)
    issue_date = models.DateTimeField()
    due_date = models.DateField(null=True, blank=True)
    currency = models.CharField(max_length=3, default="PEN")
    exchange_rate = models.DecimalField(max_digits=10, decimal_places=6, default=1)
    payment_method = models.ForeignKey(
        PaymentMethod,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sales_documents",
    )
    means_of_payment = models.ForeignKey(
        MeansOfPayment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sales_documents",
    )
    seller = models.ForeignKey(
        "users.Employee",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sales_documents",
    )
    price_list = models.ForeignKey(
        "inventory.PriceList",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sales_documents",
    )
    series = models.ForeignKey(
        DocumentSeries, on_delete=models.SET_NULL, null=True, blank=True, related_name="sales_documents"
    )
    series_code = models.CharField(max_length=4, blank=True)
    number = models.CharField(max_length=8, blank=True)
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    taxable_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    exempt_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    unaffected_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    export_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    free_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    other_charges = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    igv_total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    total_discount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    global_discount_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    global_discount_before_tax = models.BooleanField(default=False)
    total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    reference_document = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="credit_notes"
    )
    reference_series = models.CharField(max_length=4, blank=True)
    reference_number = models.CharField(max_length=8, blank=True)
    note_reason_code = models.CharField(max_length=5, blank=True)
    note_reason_description = models.CharField(max_length=200, blank=True)
    sale_order = models.ForeignKey(
        SaleOrder, on_delete=models.SET_NULL, null=True, blank=True, related_name="sales_documents"
    )
    source_quotation = models.OneToOneField(
        SalesQuotation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sales_document",
    )
    register_inventory_movement = models.BooleanField(default=True)
    warehouse = models.ForeignKey(
        "inventory.Warehouse",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sales_documents",
    )
    sunat_ticket = models.CharField(max_length=100, blank=True)
    sunat_cdr_status = models.CharField(max_length=20, blank=True)
    sunat_response_code = models.CharField(max_length=10, blank=True)
    sunat_response_message = models.TextField(blank=True)
    sunat_xml_path = models.CharField(max_length=500, blank=True)
    sunat_cdr_path = models.CharField(max_length=500, blank=True)
    sunat_pdf_path = models.CharField(max_length=500, blank=True)
    sunat_hash = models.CharField(max_length=200, blank=True)
    notes = models.TextField(blank=True)
    internal_reference = models.CharField(max_length=100, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="sales_documents"
    )

    class Meta:
        db_table = "sales_documents"
        ordering = ["-issue_date", "-created_at"]
        constraints = [
            models.CheckConstraint(condition=models.Q(fulfillment_method__in=FulfillmentMethod.values),
                                   name="sales_fulfillment_method_valid"),
            models.CheckConstraint(condition=models.Q(delivery_mode__in=["IMMEDIATE", "DEFERRED"]), name="sales_delivery_mode_valid"),
            models.UniqueConstraint(
                fields=("series", "number"),
                condition=~models.Q(number=""),
                name="uniq_issued_sales_document_number",
            ),
            models.CheckConstraint(
                condition=models.Q(global_discount_amount__gte=0),
                name="sales_document_global_discount_gte_zero",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.document_type.code} {self.series_code}-{self.number}"

    @property
    def inventory_movement(self):
        """Compatibilidad: salida original generada por este comprobante."""
        return self.inventory_movements.filter(
            origin="SALE", reversal_of__isnull=True
        ).first()

    @property
    def inventory_movement_id(self):
        movement = self.inventory_movement
        return movement.pk if movement else None


class SalesDocumentLine(SaleLineBase):
    requires_delivery = models.BooleanField(null=True, default=None, editable=False)
    sales_document = models.ForeignKey(SalesDocument, on_delete=models.CASCADE, related_name="lines")
    memo = models.CharField(max_length=500, blank=True)
    global_discount_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    sale_order_line = models.ForeignKey(
        SaleOrderLine, on_delete=models.SET_NULL, null=True, blank=True, related_name="sales_document_lines"
    )

    class Meta:
        db_table = "sales_document_lines"


class SalesDelivery(TimeStampedModel):
    """An immutable confirmed physical operation; not a fiscal document."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sales_document = models.ForeignKey(SalesDocument, on_delete=models.PROTECT, related_name="deliveries")
    warehouse = models.ForeignKey("inventory.Warehouse", on_delete=models.PROTECT)
    movement = models.OneToOneField("inventory.Movement", on_delete=models.PROTECT, related_name="sales_delivery")
    status = models.CharField(max_length=12, default="CONFIRMED", choices=[("CONFIRMED", "Confirmada")], editable=False)
    delivered_at = models.DateTimeField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    idempotency_key = models.UUIDField()
    method = models.CharField(max_length=16, choices=FulfillmentMethod.choices, blank=True, default="")
    destination = models.CharField(max_length=500, blank=True)
    carrier = models.CharField(max_length=160, blank=True)
    provider = models.CharField(max_length=160, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    tracking_code = models.CharField(max_length=100, blank=True)
    expected_receipt = models.DateField(null=True, blank=True)

    @property
    def tracking_state(self):
        events = list(self.events.all())
        return events[-1].state if events else "REVIEW_REQUIRED"

    @property
    def tracking_label(self):
        return dict(DeliveryEvent.State.choices).get(self.tracking_state, "Por revisar")

    class Meta:
        ordering = ["delivered_at", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["sales_document", "idempotency_key"], name="unique_sales_delivery_request"),
            models.CheckConstraint(condition=models.Q(status="CONFIRMED"), name="sales_delivery_confirmed_only"),
            models.CheckConstraint(condition=models.Q(method__in=["", *FulfillmentMethod.values]),
                                   name="sales_delivery_method_valid"),
            models.CheckConstraint(condition=models.Q(method__in=["", "PICKUP"]) |
                                   (~models.Q(destination="") & ~models.Q(carrier="")),
                                   name="sales_delivery_transport_details"),
        ]


class SalesDeliveryLine(models.Model):
    delivery = models.ForeignKey(SalesDelivery, on_delete=models.PROTECT, related_name="lines")
    sales_document_line = models.ForeignKey(SalesDocumentLine, on_delete=models.PROTECT, related_name="delivery_lines")
    movement_detail = models.ForeignKey("inventory.MovementDetail", on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=18, decimal_places=6)
    stock_quantity = models.DecimalField(max_digits=18, decimal_places=6)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["delivery", "sales_document_line"], name="unique_delivery_sale_line"),
            models.CheckConstraint(condition=models.Q(quantity__gt=0, stock_quantity__gt=0), name="delivery_quantities_positive"),
        ]


class DeliveryEventQuerySet(models.QuerySet):
    def update(self, **kwargs):
        if set(kwargs) == {"actor"} and kwargs["actor"] is None:
            return super().update(**kwargs)
        raise ValidationError("Los eventos de seguimiento son históricos.")

    def delete(self):
        raise ValidationError("Los eventos de seguimiento son históricos.")

    def bulk_create(self, *args, **kwargs):
        raise ValidationError("Registre cada evento mediante el servicio de seguimiento.")


class DeliveryEvent(models.Model):
    objects = DeliveryEventQuerySet.as_manager()
    class State(models.TextChoices):
        IN_TRANSIT = "IN_TRANSIT", "En tránsito"
        FAILED = "FAILED", "Entrega fallida"
        DELIVERED = "DELIVERED", "Recibida"
        RETURN_PENDING = "RETURN_PENDING", "Retorno pendiente"
        RETURNED = "RETURNED", "Retornada"

    delivery = models.ForeignKey(SalesDelivery, on_delete=models.PROTECT, related_name="events")
    state = models.CharField(max_length=16, choices=State.choices)
    occurred_at = models.DateTimeField()
    recorded_at = models.DateTimeField(auto_now_add=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    request_id = models.UUIDField()
    reason = models.CharField(max_length=500)
    receiver = models.CharField(max_length=160, blank=True)
    channel = models.CharField(max_length=40, blank=True)
    reference = models.CharField(max_length=100, blank=True)
    return_movement = models.OneToOneField("inventory.Movement", on_delete=models.PROTECT, null=True, blank=True)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(fields=["delivery", "request_id"], name="delivery_event_request_unique"),
            models.UniqueConstraint(fields=["delivery", "state"], condition=models.Q(state__in=["DELIVERED", "RETURNED"]),
                                    name="delivery_event_once_per_terminal_state"),
            models.CheckConstraint(condition=models.Q(state__in=["IN_TRANSIT", "FAILED", "DELIVERED", "RETURN_PENDING", "RETURNED"]),
                                   name="delivery_event_state_valid"),
            models.CheckConstraint(condition=models.Q(state="RETURNED", return_movement__isnull=False) |
                                   (~models.Q(state="RETURNED") & models.Q(return_movement__isnull=True)),
                                   name="delivery_event_return_evidence"),
        ]

    def save(self, *args, **kwargs):
        from .tracking_access import require_tracking_write
        require_tracking_write()
        if not self._state.adding:
            raise ValidationError("Los eventos de seguimiento son históricos.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Los eventos de seguimiento son históricos.")
