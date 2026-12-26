import uuid
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db.models.deletion import ProtectedError
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from django.conf import settings
from django.db import models, transaction
from django.db.models import Max, Q
from django.db.models.functions import Trim, Upper
from django.utils import timezone

from apps.core.managers import CompanyScopedManager, CompanyScopedQuerySet
from apps.core.models import TimeStampedModel


# ── Maestros ──────────────────────────────────────────────────────────────────

class ProductFamily(TimeStampedModel):
    objects = CompanyScopedManager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey("companies.Company", on_delete=models.PROTECT, related_name="product_families")
    code = models.CharField(max_length=2, validators=[RegexValidator(r"^[A-Z0-9]{2}$", "Usa dos caracteres: letras mayúsculas de A a Z o dígitos de 0 a 9.")])
    name = models.CharField(max_length=255)
    active = models.BooleanField(default=True)
    last_category_number = models.PositiveSmallIntegerField(default=0, editable=False)

    class Meta:
        db_table = "product_families"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=("company", "code"), name="uniq_family_company_code"),
            models.CheckConstraint(condition=Q(last_category_number__lte=99), name="family_counter_range"),
            models.CheckConstraint(condition=Q(code__regex=r"^[A-Z0-9]{2}$"), name="family_code_format"),
        ]

    def __str__(self):
        return f"{self.code} — {self.name}"

    def clean(self):
        super().clean()
        old = type(self).objects.filter(pk=self.pk).first()
        if old and (old.last_category_number or old.categories.exists()):
            if (self.code, self.company_id) != (old.code, old.company_id):
                raise ValidationError("No se puede cambiar el código o empresa de una familia utilizada.")

    def save(self, *args, **kwargs):
        with transaction.atomic(using=kwargs.get("using")):
            old = type(self).objects.select_for_update().filter(pk=self.pk).first()
            if old:
                self.last_category_number = old.last_category_number
            self.full_clean()
            return super().save(*args, **kwargs)


class Category(TimeStampedModel):
    objects = CompanyScopedManager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(
        "companies.Company", on_delete=models.CASCADE,
        related_name="categories", null=True, blank=True,
    )
    family = models.ForeignKey(ProductFamily, on_delete=models.PROTECT, related_name="categories", null=True, blank=True)
    sequence_number = models.PositiveSmallIntegerField(null=True, blank=True)
    product_codes_enabled = models.BooleanField(default=False, help_text="Confirmar conciliación antes de habilitar códigos automáticos.")
    product_code_limit = models.PositiveSmallIntegerField(default=999, choices=((999, "999"), (9999, "9999")))
    code = models.CharField(max_length=50)
    name = models.CharField(max_length=255)
    active = models.BooleanField(default=True)

    class Meta:
        db_table = "categories"
        ordering = ["name"]
        unique_together = (("company", "code"),)
        constraints = [
            models.CheckConstraint(condition=Q(product_code_limit__in=(999, 9999)), name="category_product_code_limit"),
            models.UniqueConstraint(fields=("family", "sequence_number"), name="uniq_family_category_number"),
            models.CheckConstraint(condition=Q(sequence_number__isnull=True) | Q(family__isnull=False, sequence_number__gte=1, sequence_number__lte=99), name="category_number_range"),
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def numbering_prefix(self):
        return f"{self.family.code}{self.sequence_number:02d}" if self.family_id and self.sequence_number else ""

    def clean(self):
        super().clean()
        if self.family_id and (not self.company_id or self.family.company_id != self.company_id):
            raise ValidationError({"family": "La familia debe pertenecer a la misma empresa."})
        if self.product_codes_enabled and (not self.family_id or self.sequence_number is None):
            raise ValidationError("Configura la numeración de categoría antes de habilitar SKU automáticos.")
        old = type(self).objects.filter(pk=self.pk).first()
        if old and old.sequence_number is not None:
            if (self.company_id, self.family_id, self.sequence_number, self.code) != (old.company_id, old.family_id, old.sequence_number, old.code):
                raise ValidationError("La numeración consolidada no se puede modificar; desactiva la categoría.")
        from .product_codes import validate_category_activation
        validate_category_activation(self, old)

    def save(self, *args, **kwargs):
        if self.company_id and self.family_id and not getattr(self, "_number_reserved", False):
            from .services import save_category
            return save_category(self, company=self.company, sequence_number=self.sequence_number)
        self.clean()
        return super().save(*args, **kwargs)


@receiver(pre_delete, sender=ProductFamily)
def protect_used_family(sender, instance, using, **kwargs):
    family = ProductFamily.objects.using(using).select_for_update().get(pk=instance.pk)
    if family.last_category_number or family.categories.exists():
        raise ProtectedError("Desactiva la familia: conserva relaciones o numeración.", [instance])


@receiver(pre_delete, sender=Category)
def protect_numbered_category(sender, instance, using, **kwargs):
    category = Category.objects.using(using).select_for_update().get(pk=instance.pk)
    if category.sequence_number is not None or category.products.exists():
        raise ProtectedError("Desactiva la categoría: conserva productos o numeración.", [instance])


class Brand(TimeStampedModel):
    objects = CompanyScopedManager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(
        "companies.Company", on_delete=models.CASCADE,
        related_name="brands", null=True, blank=True,
    )
    name = models.CharField(max_length=255)
    active = models.BooleanField(default=True)

    class Meta:
        db_table = "brands"
        ordering = ["name"]
        unique_together = (("company", "name"),)

    def __str__(self) -> str:
        return self.name


class Unit(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(max_length=10, unique=True)
    name = models.CharField(max_length=100)

    class Meta:
        db_table = "units"
        ordering = ["code"]

    def __str__(self) -> str:
        return f"{self.code} - {self.name}"


class PriceList(TimeStampedModel):
    objects = CompanyScopedManager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(
        "companies.Company", on_delete=models.CASCADE,
        related_name="price_lists", null=True, blank=True,
    )
    name = models.CharField(max_length=255)
    description = models.CharField(max_length=500, blank=True)
    active = models.BooleanField(default=True)
    is_default = models.BooleanField(default=False, verbose_name="Lista por defecto")
    prices_include_tax = models.BooleanField(
        default=True,
        help_text="Los importes de esta lista son precios comerciales finales.",
    )

    class Meta:
        db_table = "price_lists"
        ordering = ["-is_default", "name"]
        constraints = [
            models.UniqueConstraint(fields=("company", "name"), name="uniq_company_price_list_name"),
            models.UniqueConstraint(
                fields=("company",),
                condition=models.Q(is_default=True),
                name="uniq_default_price_list_per_company",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class ProductQuerySet(CompanyScopedQuerySet):
    def update(self, **kwargs):
        if {"sku", "company", "company_id", "group_product", "group_product_id", "group_factor", "group_factor_evidence"}.intersection(kwargs):
            raise ValidationError("Para cambiar la identidad usa product.save() y sus validaciones.")
        if {"active", "unit", "unit_id"}.intersection(kwargs):
            raise ValidationError("Cambia el estado o la unidad de un producto vinculado mediante su formulario.")
        return super().update(**kwargs)

    def bulk_create(self, objs, **kwargs):
        if any(kwargs.get(option) for option in ("ignore_conflicts", "update_conflicts")):
            raise ValidationError("Las altas de productos no pueden omitir conflictos de identidad.")
        objs = list(objs)
        with transaction.atomic(using=self.db):
            for obj in sorted(objs, key=lambda item: (str(item.company_id), str(item.pk))):
                obj.save(force_insert=True, using=self.db)
        return objs


class ProductManager(CompanyScopedManager):
    def get_queryset(self):
        return ProductQuerySet(self.model, using=self._db)


class GroupProductQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("Edita el maestro mediante el servicio de catálogo.")

    def bulk_create(self, objs, **kwargs):
        raise ValidationError("Crea los maestros mediante el servicio de catálogo.")


class GroupProduct(TimeStampedModel):
    objects = GroupProductQuerySet.as_manager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    group = models.ForeignKey("companies.CompanyGroup", on_delete=models.PROTECT, related_name="master_products", editable=False)
    name = models.CharField("nombre", max_length=500)
    description = models.CharField("descripción", max_length=1000, blank=True)
    brand_name = models.CharField("marca canónica", max_length=255, blank=True)
    model = models.CharField("modelo", max_length=200, blank=True)
    specification = models.CharField("características y medidas", max_length=500, blank=True)
    manufacturer_code = models.CharField("código de fabricante", max_length=100, blank=True)
    barcode = models.CharField("código de barras", max_length=100, blank=True)
    sku = models.CharField("SKU maestro", max_length=100, blank=True)
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name="group_products", verbose_name="unidad canónica")
    active = models.BooleanField("activo", default=True)
    identity_signature = models.CharField(max_length=64, editable=False)

    class Meta:
        db_table = "inventory_group_products"
        ordering = ("name", "pk")
        constraints = [
            models.UniqueConstraint("group", Upper(Trim("sku")), condition=~Q(sku=""), name="uniq_group_product_sku"),
            models.UniqueConstraint(fields=("group", "identity_signature"), name="uniq_group_product_identity"),
        ]

    def __str__(self):
        return f"{self.sku} · {self.name}" if self.sku else self.name

    def clean(self):
        super().clean()
        from .group_matching import master_signature, normalize_sku

        self.sku = normalize_sku(self.sku)
        self.identity_signature = master_signature(self)
        old = type(self).objects.filter(pk=self.pk).first()
        if old and old.group_id != self.group_id:
            raise ValidationError("El grupo de un producto maestro es fijo.")
        if old and (old.unit_id != self.unit_id or (old.active and not self.active)) and old.local_products.exists():
            raise ValidationError("Desvincula los productos locales antes de cambiar la unidad o desactivar el maestro.")

    @transaction.atomic
    def save(self, *args, **kwargs):
        from apps.companies.models import CompanyGroup
        from .group_matching import master_signature, normalize_sku

        group = CompanyGroup.objects.select_for_update().get(pk=self.group_id)
        if not group.is_active:
            raise ValidationError("El grupo empresarial está inactivo.")
        if kwargs.get("update_fields") is not None:
            raise ValidationError("Guarda la ficha maestra completa para conservar su identidad.")
        self.sku = normalize_sku(self.sku)
        self.identity_signature = master_signature(self)
        self.full_clean()
        return super().save(*args, **kwargs)


@receiver(pre_delete, sender=GroupProduct)
def protect_group_product(sender, instance, **kwargs):
    raise ProtectedError("Desactiva el producto maestro para conservar su historial.", [instance])


class Product(TimeStampedModel):
    objects = ProductManager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(
        "companies.Company", on_delete=models.CASCADE,
        related_name="products", null=True, blank=True,
    )
    name = models.CharField(max_length=500)
    sku = models.CharField(max_length=100)
    barcode = models.CharField(max_length=100, blank=True)
    description = models.CharField(max_length=1000, blank=True)
    model = models.CharField(max_length=200, blank=True)
    image_key = models.CharField(max_length=500, blank=True)
    secondary_image_key = models.CharField(max_length=500, blank=True)
    tertiary_image_key = models.CharField(max_length=500, blank=True)
    image_thumbnail_key = models.CharField(max_length=500, blank=True)
    secondary_image_thumbnail_key = models.CharField(max_length=500, blank=True)
    tertiary_image_thumbnail_key = models.CharField(max_length=500, blank=True)
    price_purchase = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    price_sale = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    tax_affectation = models.CharField(
        max_length=5,
        choices=[
            ("10", "Gravado IGV"),
            ("20", "Exonerado"),
            ("30", "Inafecto"),
            ("40", "Exportacion"),
            ("11", "Operacion gratuita"),
        ],
        default="10",
    )
    last_purchase_unit_value = models.DecimalField(max_digits=14, decimal_places=6, default=0)
    inventory_unit_cost = models.DecimalField(max_digits=14, decimal_places=6, default=0)
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True, blank=True, related_name="products")
    brand = models.ForeignKey(Brand, on_delete=models.SET_NULL, null=True, blank=True, related_name="products")
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name="products")
    group_product = models.ForeignKey(
        GroupProduct, on_delete=models.PROTECT, related_name="local_products", null=True, blank=True, editable=False,
    )
    group_factor = models.DecimalField(max_digits=18, decimal_places=6, null=True, blank=True, editable=False)
    group_factor_evidence = models.CharField(max_length=500, blank=True, default="", editable=False)
    active = models.BooleanField(default=True)
    tracks_inventory = models.BooleanField(
        default=True,
        help_text="Desmarcar para servicios u otros conceptos que no modifican stock.",
    )

    class Meta:
        db_table = "products"
        ordering = ["name"]
        unique_together = (("company", "sku"),)
        constraints = [
            models.UniqueConstraint(fields=("company", "group_product"), condition=Q(active=True, group_product__isnull=False), name="uniq_active_company_group_product"),
            models.CheckConstraint(condition=Q(group_product__isnull=True) | Q(company__isnull=False), name="group_product_requires_company"),
            models.CheckConstraint(
                condition=(Q(group_factor__isnull=True, group_factor_evidence="") | (
                    Q(group_product__isnull=False, group_factor__isnull=False, group_factor__gt=0) & ~Q(group_factor_evidence="")
                )), name="group_product_valid_equivalence",
            ),
        ]
        indexes = [
            models.Index(
                fields=("company", "barcode"),
                condition=~Q(barcode=""),
                name="idx_product_company_barcode",
            ),
        ]

    def clean(self):
        super().clean()
        if self.category_id and str(self.category.company_id) != str(self.company_id):
            raise ValidationError({"category": "La categoría debe pertenecer a la empresa del producto."})
        if self.sku or not getattr(self, "_automatic_code", False):
            from .product_codes import validate_product_identity
            old = type(self).objects.filter(pk=self.pk).first()
            validate_product_identity(self, old)

    def save(self, *args, **kwargs):
        from .product_codes import save_product
        try:
            return save_product(self, automatic=getattr(self, "_automatic_code", False), save_args=args, save_kwargs=kwargs)
        finally:
            self._automatic_code = False

    @property
    def deletion_blocked(self):
        return bool(self.group_product_id) or any(value for name, value in self.__dict__.items() if name.startswith("has_operation_") or name == "has_stock_usage")

    def __str__(self) -> str:
        return f"[{self.sku}] {self.name}"

    @property
    def image(self) -> str:
        from apps.inventory.product_image_storage import build_public_url

        return build_public_url(self.image_key)

    @property
    def secondary_image(self) -> str:
        from apps.inventory.product_image_storage import build_public_url

        return build_public_url(self.secondary_image_key)

    @property
    def tertiary_image(self) -> str:
        from apps.inventory.product_image_storage import build_public_url

        return build_public_url(self.tertiary_image_key)

    @property
    def image_thumbnail(self) -> str:
        from apps.inventory.product_image_storage import build_public_url

        return build_public_url(self.image_thumbnail_key) or self.image

    @property
    def secondary_image_thumbnail(self) -> str:
        from apps.inventory.product_image_storage import build_public_url

        return build_public_url(self.secondary_image_thumbnail_key) or self.secondary_image

    @property
    def tertiary_image_thumbnail(self) -> str:
        from apps.inventory.product_image_storage import build_public_url

        return build_public_url(self.tertiary_image_thumbnail_key) or self.tertiary_image

    @property
    def image_urls(self) -> list[str]:
        from apps.inventory.product_image_storage import build_public_url

        return [
            url
            for url in (
                build_public_url(self.image_key),
                build_public_url(self.secondary_image_key),
                build_public_url(self.tertiary_image_key),
            )
            if url
        ]

    @property
    def thumbnail_urls(self) -> list[str]:
        return [
            url
            for url in (
                self.image_thumbnail,
                self.secondary_image_thumbnail,
                self.tertiary_image_thumbnail,
            )
            if url
        ]


class ProductReferencePrice(models.Model):
    """A published PEN price per canonical unit, with its original calculation."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    group = models.ForeignKey("companies.CompanyGroup", on_delete=models.PROTECT)
    master = models.ForeignKey(GroupProduct, on_delete=models.PROTECT)
    destination = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="group_price_references")
    source_line = models.ForeignKey("purchases.PurchaseDocumentLine", on_delete=models.PROTECT)
    amount = models.DecimalField(max_digits=36, decimal_places=8)
    snapshot = models.JSONField()
    published_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    published_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("destination",), condition=models.Q(closed_at__isnull=True),
                name="uniq_open_group_product_reference",
            ),
        ]
        ordering = ["-published_at", "-pk"]


class ProductSupplier(TimeStampedModel):
    """Commercial identification of a product in a supplier's catalog."""

    objects = CompanyScopedManager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(
        "companies.Company", on_delete=models.CASCADE, related_name="product_suppliers"
    )
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name="supplier_relations"
    )
    supplier = models.ForeignKey(
        "partners.Supplier", on_delete=models.CASCADE, related_name="product_relations"
    )
    supplier_code = models.CharField(max_length=100, blank=True)
    supplier_product_name = models.CharField(max_length=500, blank=True)
    supplier_description = models.TextField(blank=True)
    purchase_price = models.DecimalField(max_digits=14, decimal_places=6, null=True, blank=True)
    is_preferred = models.BooleanField(default=False)
    active = models.BooleanField(default=True)

    class Meta:
        db_table = "product_suppliers"
        ordering = ["-is_preferred", "supplier__name"]
        constraints = [
            models.UniqueConstraint(
                fields=("product", "supplier"), name="uniq_product_supplier"
            ),
            models.UniqueConstraint(
                fields=("company", "supplier", "supplier_code"),
                condition=~Q(supplier_code=""),
                name="uniq_supplier_product_code_nonempty",
            ),
            models.UniqueConstraint(
                fields=("product",),
                condition=Q(is_preferred=True),
                name="uniq_preferred_supplier_per_product",
            ),
            models.CheckConstraint(
                condition=Q(active=True) | Q(is_preferred=False),
                name="product_supplier_preferred_requires_active",
            ),
        ]

    def clean(self):
        from django.core.exceptions import ValidationError

        errors = {}
        if self.product_id and self.company_id != self.product.company_id:
            errors["product"] = "El producto debe pertenecer a la empresa de la relación."
        if self.supplier_id and self.company_id != self.supplier.company_id:
            errors["supplier"] = "El proveedor debe pertenecer a la empresa del producto."
        if self.is_preferred and not self.active:
            errors["is_preferred"] = "Un proveedor preferido debe estar activo."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.product_id:
            self.company_id = self.product.company_id
        self.supplier_code = (self.supplier_code or "").strip()
        self.supplier_product_name = (self.supplier_product_name or "").strip()
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        code = f" [{self.supplier_code}]" if self.supplier_code else ""
        return f"{self.product} / {self.supplier}{code}"


class ProductUnit(models.Model):
    """Unidad/presentación habilitada para un producto y su equivalencia en stock."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="unit_conversions")
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name="product_conversions")
    conversion_factor = models.DecimalField(max_digits=18, decimal_places=6, default=1)
    sale_price = models.DecimalField(max_digits=14, decimal_places=6, null=True, blank=True)
    purchase_price = models.DecimalField(max_digits=14, decimal_places=6, null=True, blank=True)
    is_default_sale = models.BooleanField(default=False)
    is_default_purchase = models.BooleanField(default=False)
    active = models.BooleanField(default=True)

    class Meta:
        db_table = "product_units"
        ordering = ["unit__code"]
        constraints = [
            models.UniqueConstraint(fields=("product", "unit"), name="uniq_product_unit"),
            models.CheckConstraint(
                condition=models.Q(conversion_factor__gt=0), name="product_unit_factor_gt_zero"
            ),
            models.UniqueConstraint(
                condition=models.Q(is_default_sale=True),
                fields=("product",),
                name="uniq_product_default_sale_unit",
            ),
            models.UniqueConstraint(
                condition=models.Q(is_default_purchase=True),
                fields=("product",),
                name="uniq_product_default_purchase_unit",
            ),
        ]

    def __str__(self):
        return f"{self.product} / {self.unit.code} × {self.conversion_factor}"


class ProductPrice(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="prices")
    price_list = models.ForeignKey(PriceList, on_delete=models.CASCADE, related_name="product_prices")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=3, default="PEN")
    active = models.BooleanField(default=True)

    class Meta:
        db_table = "product_prices"
        unique_together = ("product", "price_list")

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.product_id and self.price_list_id and self.product.company_id != self.price_list.company_id:
            raise ValidationError("El producto y la lista de precios deben pertenecer a la misma empresa.")


# ── Operativo ─────────────────────────────────────────────────────────────────

class Warehouse(TimeStampedModel):
    objects = CompanyScopedManager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey("companies.Store", on_delete=models.CASCADE, related_name="warehouses")
    name = models.CharField(max_length=255)
    description = models.CharField(max_length=500, blank=True)
    active = models.BooleanField(default=True)
    is_default = models.BooleanField(default=False)
    allow_negative_stock = models.BooleanField(default=False)

    class Meta:
        db_table = "warehouses"
        ordering = ["store_id", "name"]

    def __str__(self) -> str:
        return f"{self.store} / {self.name}"

    def clean(self):
        if self.pk and Warehouse.objects.filter(pk=self.pk).exclude(store_id=self.store_id).exists() and StockReservation.objects.filter(warehouse_id=self.pk).exists():
            raise ValidationError("Un almacén con historial de reservas no puede cambiar de sucursal.")


class WarehouseLocation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    warehouse = models.ForeignKey(Warehouse, on_delete=models.CASCADE, related_name="locations")
    code = models.CharField(max_length=50)
    name = models.CharField(max_length=255)
    description = models.CharField(max_length=500, blank=True)
    active = models.BooleanField(default=True)

    class Meta:
        db_table = "warehouse_locations"
        ordering = ["warehouse", "code"]
        unique_together = ("warehouse", "code")

    def __str__(self) -> str:
        return f"{self.warehouse.name} / {self.code} - {self.name}"


class StockByWarehouse(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="stocks")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.CASCADE, related_name="stocks")
    quantity = models.DecimalField(max_digits=14, decimal_places=3, default=0)
    location = models.CharField(max_length=100, blank=True)

    class Meta:
        db_table = "stock_by_warehouse"
        unique_together = ("product", "warehouse")

    def __str__(self) -> str:
        return f"{self.product.sku} @ {self.warehouse}: {self.quantity}"


class ReservationQuerySet(models.QuerySet):
    def update(self, **kwargs):
        from .reservation_access import require_reservation_write
        require_reservation_write()
        return super().update(**kwargs)

    def bulk_create(self, objs, **kwargs):
        from .reservation_access import require_reservation_write
        require_reservation_write()
        return super().bulk_create(objs, **kwargs)

    def bulk_update(self, objs, fields, **kwargs):
        from .reservation_access import require_reservation_write
        require_reservation_write()
        return super().bulk_update(objs, fields, **kwargs)

    def delete(self):
        from .reservation_access import require_reservation_write
        require_reservation_write()
        return super().delete()


class StockReservation(TimeStampedModel):
    objects = ReservationQuerySet.as_manager()
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sales_document_line = models.ForeignKey("sales.SalesDocumentLine", on_delete=models.PROTECT, related_name="reservations")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="reservations")
    allocated_quantity = models.DecimalField(max_digits=18, decimal_places=6)
    consumed_quantity = models.DecimalField(max_digits=18, decimal_places=6, default=0)
    released_quantity = models.DecimalField(max_digits=18, decimal_places=6, default=0)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)

    @property
    def active_quantity(self):
        return self.allocated_quantity - self.consumed_quantity - self.released_quantity

    @property
    def status(self):
        if self.active_quantity:
            return "ACTIVE"
        return "CONSUMED" if self.consumed_quantity == self.allocated_quantity else "RELEASED" if self.released_quantity == self.allocated_quantity else "CLOSED"

    def clean(self):
        from django.core.exceptions import ValidationError
        line, warehouse = self.sales_document_line, self.warehouse
        if (self._state.adding and not line.product.tracks_inventory) or line.sales_document.store_id != warehouse.store_id or line.product.company_id != warehouse.store.company_id or line.sales_document.warehouse_id != warehouse.pk:
            raise ValidationError("Producto, línea y almacén no pertenecen al mismo contexto inventariable.")
        if self.allocated_quantity > line.stock_quantity:
            raise ValidationError("La asignación supera la cantidad comercial base.")

    def save(self, *args, **kwargs):
        from .reservation_access import require_reservation_write
        require_reservation_write()
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        from .reservation_access import require_reservation_write
        require_reservation_write()
        return super().delete(*args, **kwargs)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["sales_document_line", "warehouse"], name="unique_stock_reservation_line_warehouse"),
            models.CheckConstraint(condition=models.Q(allocated_quantity__gt=0, consumed_quantity__gte=0, released_quantity__gte=0) & models.Q(allocated_quantity__gte=models.F("consumed_quantity") + models.F("released_quantity")), name="stock_reservation_valid_quantities"),
        ]


class StoreProductConfig(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey("companies.Store", on_delete=models.CASCADE, related_name="product_configs")
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="store_configs")
    min_stock = models.IntegerField(default=0)
    max_stock = models.IntegerField(default=0)

    class Meta:
        db_table = "store_product_configs"
        unique_together = ("store", "product")


class MovementType(models.TextChoices):
    ENTRY = "ENTRY", "Entrada"
    EXIT = "EXIT", "Salida"
    TRANSFER = "TRANSFER", "Transferencia"
    ADJUSTMENT = "ADJUSTMENT", "Ajuste"


class MovementStatus(models.TextChoices):
    DRAFT = "DRAFT", "Borrador"
    CONFIRMED = "CONFIRMED", "Aplicado"
    REVERSED = "REVERSED", "Revertido"


class MovementOrigin(models.TextChoices):
    MANUAL = "MANUAL", "Manual"
    SALE = "SALE", "Venta"
    SALE_REVERSAL = "SALE_REVERSAL", "Reversión de venta"
    PURCHASE = "PURCHASE", "Compra"
    PURCHASE_REVERSAL = "PURCHASE_REVERSAL", "Reversión de compra"


class Movement(TimeStampedModel):
    objects = CompanyScopedManager()
    MOVEMENT_TYPES = MovementType.choices
    STATUS_CHOICES = MovementStatus.choices
    ORIGIN_CHOICES = MovementOrigin.choices

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operation_year = models.PositiveSmallIntegerField(editable=False)
    operation_number = models.PositiveBigIntegerField(null=True, blank=True, editable=False)
    type = models.CharField(max_length=20, choices=MOVEMENT_TYPES)
    origin = models.CharField(
        max_length=30,
        choices=ORIGIN_CHOICES,
        default=MovementOrigin.MANUAL,
    )
    store = models.ForeignKey(
        "companies.Store", on_delete=models.SET_NULL, null=True, blank=True, related_name="movements"
    )
    warehouse = models.ForeignKey(
        Warehouse, on_delete=models.SET_NULL, null=True, blank=True, related_name="movements"
    )
    warehouse_origin = models.ForeignKey(
        Warehouse, on_delete=models.SET_NULL, null=True, blank=True, related_name="transfers_out"
    )
    warehouse_dest = models.ForeignKey(
        Warehouse, on_delete=models.SET_NULL, null=True, blank=True, related_name="transfers_in"
    )
    date = models.DateTimeField()
    reason = models.CharField(max_length=500, blank=True)
    description = models.TextField(blank=True)
    series = models.CharField(max_length=10, blank=True)
    number = models.CharField(max_length=20, blank=True)
    reference_doc = models.CharField(max_length=100, blank=True)
    reversal_of = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="reversal",
    )
    supplier = models.ForeignKey(
        "partners.Supplier", on_delete=models.SET_NULL, null=True, blank=True, related_name="movements"
    )
    customer = models.ForeignKey(
        "partners.Customer", on_delete=models.SET_NULL, null=True, blank=True, related_name="movements"
    )
    carrier = models.ForeignKey(
        "partners.Carrier", on_delete=models.SET_NULL, null=True, blank=True, related_name="movements"
    )
    document_type = models.ForeignKey(
        "partners.DocumentType", on_delete=models.SET_NULL, null=True, blank=True, related_name="movements"
    )
    purchase_document = models.ForeignKey(
        "purchases.PurchaseDocument",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="inventory_movements",
    )
    purchase_receipt = models.ForeignKey(
        "purchases.PurchaseReceipt",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="inventory_movements",
    )
    sales_document = models.ForeignKey(
        "sales.SalesDocument",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="inventory_movements",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="movements"
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=MovementStatus.DRAFT)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="confirmed_movements",
    )
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="closed_movements",
    )

    class Meta:
        db_table = "movements"
        ordering = ["-date"]
        constraints = [
            models.UniqueConstraint(
                fields=("store", "operation_year", "operation_number"),
                name="uniq_store_year_movement_operation_number",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.operation_code} - {self.get_type_display()} ({self.date:%Y-%m-%d})"

    def save(self, *args, **kwargs):
        """Assign an immutable annual operation sequence inside each store."""
        if self.operation_year is None:
            self.operation_year = self.date.year if self.date else timezone.localdate().year

        if self.operation_number is None and self.store_id:
            from apps.companies.models import Store

            database = kwargs.get("using") or "default"
            with transaction.atomic(using=database):
                Store._base_manager.using(database).select_for_update().get(pk=self.store_id)
                last_number = (
                    Movement._base_manager.using(database)
                    .filter(store_id=self.store_id, operation_year=self.operation_year)
                    .aggregate(value=Max("operation_number"))["value"]
                    or 0
                )
                self.operation_number = last_number + 1
                return super().save(*args, **kwargs)
        return super().save(*args, **kwargs)

    @property
    def operation_code(self) -> str:
        if self.operation_year is None or self.operation_number is None:
            return f"MOV-{str(self.pk).split('-')[0].upper()}"
        return f"MOV{self.operation_year:04d}{self.operation_number:05d}"

    @property
    def source_document_number(self) -> str:
        """External document identifier attached to the stock movement."""
        return "-".join(part for part in (self.series, self.number) if part)

    @property
    def source_document_label(self) -> str:
        """Supplier document label, kept separate from the internal MOV code."""
        document_name = ""
        if self.document_type_id:
            document_name = self.document_type.name or self.document_type.code
        elif self.source_document_number:
            document_name = "Documento de entrada"
        if document_name and self.source_document_number:
            return f"{document_name} {self.source_document_number}"
        return document_name or self.source_document_number or "Sin documento externo"

    @property
    def related_purchase_documents(self):
        """Facturas vinculadas directamente o conciliadas con esta recepción."""
        documents = {}
        if self.purchase_document_id:
            documents[self.purchase_document_id] = self.purchase_document
        for detail in self.details.all():
            for match in detail.purchase_receipt_matches.all():
                document = match.purchase_document_line.purchase_document
                documents[document.pk] = document
        return list(documents.values())

    @property
    def lock_mode_enabled(self) -> bool:
        if not self.store_id:
            return True
        if hasattr(self, "store") and self.store:
            return bool(getattr(self.store, "lock_movement_edits", True))
        return True

    @property
    def has_posterior_related_movements(self) -> bool:
        """Return whether a later applied movement affects the same stock."""
        if hasattr(self, "_has_posterior_related_movements_cache"):
            return self._has_posterior_related_movements_cache

        product_ids = list(self.details.values_list("product_id", flat=True))
        if not product_ids:
            self._has_posterior_related_movements_cache = False
            return self._has_posterior_related_movements_cache

        warehouse_ids = {
            self.warehouse_id,
            self.warehouse_origin_id,
            self.warehouse_dest_id,
        }
        warehouse_ids.discard(None)
        if not warehouse_ids:
            self._has_posterior_related_movements_cache = False
            return self._has_posterior_related_movements_cache

        date_q = Q(date__gt=self.date)
        if self.created_at:
            date_q |= Q(date=self.date, created_at__gt=self.created_at)

        self._has_posterior_related_movements_cache = (
            Movement.objects
            .exclude(pk=self.pk)
            .filter(store_id=self.store_id)
            .filter(status__in=(MovementStatus.CONFIRMED, MovementStatus.REVERSED))
            .filter(details__product_id__in=product_ids)
            .filter(date_q)
            .filter(
                Q(warehouse_id__in=warehouse_ids)
                | Q(warehouse_origin_id__in=warehouse_ids)
                | Q(warehouse_dest_id__in=warehouse_ids)
            )
            .distinct()
            .exists()
        )
        return self._has_posterior_related_movements_cache

    @property
    def lock_reason(self) -> str:
        if self.status == MovementStatus.CONFIRMED:
            return "Movimiento aplicado. Para cambiarlo debe registrar un movimiento correctivo."
        if self.status == MovementStatus.REVERSED:
            return "Movimiento revertido. Se conserva como parte de la trazabilidad."
        return ""

    @property
    def is_locked_for_changes(self) -> bool:
        return self.status != MovementStatus.DRAFT

    @property
    def can_confirm(self) -> bool:
        if self.status != MovementStatus.DRAFT:
            return False
        return not (self.lock_mode_enabled and self.has_posterior_related_movements)

    @property
    def confirmation_block_reason(self) -> str:
        if self.status != MovementStatus.DRAFT:
            return self.lock_reason
        if self.lock_mode_enabled and self.has_posterior_related_movements:
            return (
                "No se puede aplicar con esta fecha porque existen movimientos aplicados "
                "posteriores para el mismo producto y almacén."
            )
        return ""


class MovementDetail(models.Model):
    class CostSource(models.TextChoices):
        LEGACY = "LEGACY", "Historico sin clasificar"
        MANUAL = "MANUAL", "Manual"
        PURCHASE = "PURCHASE", "Compra"
        AVERAGE = "AVERAGE", "Costo promedio"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    movement = models.ForeignKey(Movement, on_delete=models.CASCADE, related_name="details")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="movement_details")
    quantity = models.DecimalField(max_digits=10, decimal_places=3)
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name="movement_details")
    unit_code = models.CharField(max_length=10, default="NIU")
    conversion_factor = models.DecimalField(max_digits=18, decimal_places=6, default=1)
    stock_quantity = models.DecimalField(max_digits=18, decimal_places=6, default=0)
    unit_price = models.DecimalField(
        max_digits=14,
        decimal_places=6,
        default=0,
        help_text="Costo unitario de inventario en moneda base; nunca precio de venta.",
    )
    cost_source = models.CharField(
        max_length=10, choices=CostSource.choices, default=CostSource.MANUAL,
    )
    physical_quantity = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    location = models.ForeignKey(
        WarehouseLocation, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="movement_details"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "movement_details"

    def __str__(self) -> str:
        return f"{self.product.sku} x{self.quantity}"

    @property
    def system_quantity(self):
        """Cantidad del sistema justo antes del ajuste (solo para ADJUSTMENT)."""
        if self.physical_quantity is None:
            return None
        return Decimal(str(self.physical_quantity)) - Decimal(str(self.quantity))


class ManualMovementSubmission(models.Model):
    id = models.UUIDField(primary_key=True, editable=False)
    movement = models.OneToOneField(Movement, null=True, on_delete=models.SET_NULL, related_name="manual_submission")
    created_at = models.DateTimeField(auto_now_add=True)


class MovementAuditLog(models.Model):
    class ActionType(models.TextChoices):
        CREATE = "CREATE", "Creación"
        UPDATE = "UPDATE", "Actualización"
        CONFIRM = "CONFIRM", "Confirmación"
        CLOSE = "CLOSE", "Cierre legado"
        REVERSE = "REVERSE", "Reversión"
        DELETE = "DELETE", "Eliminación"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    movement = models.ForeignKey(Movement, on_delete=models.CASCADE, related_name="audit_logs")
    action = models.CharField(max_length=20, choices=ActionType.choices)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="movement_audit_logs",
    )
    changed_at = models.DateTimeField(auto_now_add=True)
    before_data = models.JSONField(null=True, blank=True)
    after_data = models.JSONField(null=True, blank=True)
    message = models.CharField(max_length=300, blank=True)

    class Meta:
        db_table = "movement_audit_logs"
        ordering = ["-changed_at"]


from .product_codes import protect_product_deletion
pre_delete.connect(protect_product_deletion, sender=Product)
