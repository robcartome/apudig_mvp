"""Product identity and deletion rules shared by every ORM writer."""
import re

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Exists, OuterRef
from django.db.models.deletion import ProtectedError

from apps.companies.models import Company, CompanyGroup

STRUCTURED = re.compile(r"^([A-Z0-9]{2}[0-9]{2})([0-9]{3,})$")
BLOCKED = "No se puede eliminar este producto porque tiene operaciones o existencias. Puede desactivarlo."


def operational_relations():
    from .models import Product
    return [r for r in Product._meta.related_objects if r.on_delete in (models.PROTECT, models.RESTRICT)]


def has_product_operations(product):
    return any(r.related_model._default_manager.filter(**{r.field.name: product}).exists() for r in operational_relations())


def with_product_usage(queryset):
    from .models import StockByWarehouse
    annotations = {"has_stock_usage": Exists(StockByWarehouse.objects.filter(product_id=OuterRef("pk")).exclude(quantity=0))}
    for index, relation in enumerate(operational_relations()):
        annotations[f"has_operation_{index}"] = Exists(relation.related_model._default_manager.filter(**{relation.field.attname: OuterRef("pk")}))
    return queryset.annotate(**annotations)


def can_delete_product(product):
    if product.group_product_id:
        return False, "Desvincula el producto del catálogo maestro antes de eliminarlo."
    allowed = not has_product_operations(product) and not product.stocks.exclude(quantity=0).exists()
    return allowed, "" if allowed else BLOCKED


def lock_product_company(company_id):
    from .models import Category
    if company_id:
        Company.objects.select_for_update().get(pk=company_id)
        # Same lock order for free/manual/automatic writes and physical deletions.
        list(Category.objects.select_for_update().filter(company_id=company_id, sequence_number__isnull=False).order_by("pk"))


def product_code_suggestion(category):
    from .models import Product
    if not category.numbering_prefix:
        raise ValidationError("La categoría no tiene numeración configurada.")
    prefix = category.numbering_prefix
    highest = 0
    highest_code = ""
    for sku in Product.objects.filter(company_id=category.company_id, sku__istartswith=prefix).values_list("sku", flat=True):
        match = STRUCTURED.fullmatch(sku.upper())
        if match and match[1] == prefix and sku.upper() == f"{prefix}{int(match[2]):03d}" and int(match[2]) > highest:
            highest, highest_code = int(match[2]), sku
    return {"highest_number": highest, "highest_code": highest_code, "suggested_code": f"{prefix}{highest + 1:03d}", "limit": category.product_code_limit, "enabled": bool(category.product_codes_enabled and category.active and category.family.active), "exhausted": highest >= category.product_code_limit, "capacity_warning": highest >= category.product_code_limit * .9}


def validate_product_identity(product, old=None):
    from .models import Category, Product
    if old and (old.sku != product.sku or str(old.company_id) != str(product.company_id)) and has_product_operations(old):
        raise ValidationError("El SKU y la empresa de un producto utilizado en operaciones deben conservarse.")
    if old and old.sku == product.sku and str(old.company_id) == str(product.company_id):
        return
    if not product.sku:
        raise ValidationError("Introduce un SKU o selecciona generación automática.")
    if len(product.sku) > Product._meta.get_field("sku").max_length:
        raise ValidationError("El SKU no puede superar 100 caracteres.")
    existing = Product.objects.filter(company_id=product.company_id, sku=product.sku).exclude(pk=product.pk).first()
    if existing:
        raise ValidationError({"sku": ValidationError("Este SKU ya está registrado para el producto: %(name)s.", code="duplicate_sku", params={"name": existing.name})})
    # Normalize only registered structured prefixes; free/legacy SKU keep their spelling.
    match = STRUCTURED.fullmatch(product.sku.upper())
    if match and product.company_id:
        categories = Category.objects.filter(company_id=product.company_id, sequence_number__isnull=False).select_related("family")
        owner = next((c for c in categories if c.numbering_prefix == match[1]), None)
        if owner:
            product.sku = product.sku.upper()
            existing = Product.objects.filter(company_id=product.company_id, sku__iexact=product.sku).exclude(pk=product.pk).first()
            if existing:
                raise ValidationError({"sku": ValidationError("Este SKU ya está registrado para el producto: %(name)s.", code="duplicate_sku", params={"name": existing.name})})
            number = int(match[2])
            if str(owner.pk) != str(product.category_id) or not 1 <= number <= owner.product_code_limit or product.sku != f"{match[1]}{number:03d}":
                raise ValidationError("El SKU estructurado debe corresponder a la categoría y capacidad autorizada.")


def validate_category_activation(category, old=None):
    from .models import Product
    if not category.product_codes_enabled or (old and old.product_codes_enabled):
        return
    prefix = category.numbering_prefix
    seen = set()
    for sku in Product.objects.filter(company_id=category.company_id, sku__istartswith=prefix).values_list("sku", flat=True):
        match = STRUCTURED.fullmatch(sku.upper())
        if match and match[1] == prefix:
            number = int(match[2])
            if number < 1 or number > category.product_code_limit or sku.upper() != f"{prefix}{number:03d}" or number in seen:
                raise ValidationError("Existen SKU con este prefijo que requieren revisión antes de activar la generación automática.")
            seen.add(number)


@transaction.atomic
def save_product(product, *, automatic=False, save_args=(), save_kwargs=None):
    from .models import Category, Product
    lock_product_company(product.company_id)
    old = Product.objects.select_for_update().filter(pk=product.pk).first()
    if old and product._state.adding:
        raise ValidationError("Este formulario ya creó un producto. Abre un formulario nuevo para otra alta.")
    _validate_group_fields(product, old, (save_kwargs or {}).get("update_fields"))
    if automatic:
        if not product.company_id:
            raise ValidationError("Selecciona una empresa activa para generar el código.")
        if old and has_product_operations(old):
            raise ValidationError({"sku": "El SKU de un producto con operaciones no puede cambiarse."})
        category = Category.objects.select_related("family").filter(pk=product.category_id, company_id=product.company_id).first()
        if not category or not category.active or not category.family_id or not category.family.active or not category.product_codes_enabled:
            raise ValidationError("La numeración debe estar conciliada y habilitada para esta categoría.")
        suggestion = product_code_suggestion(category)
        if suggestion["exhausted"]:
            raise ValidationError("Capacidad agotada. Solicita ampliación administrativa.")
        product.sku = suggestion["suggested_code"]
    product.clean()
    return models.Model.save(product, *save_args, **(save_kwargs or {}))


def _validate_group_fields(product, old, update_fields):
    from .models import Product

    for field, default in (("group_product_id", None), ("group_factor", None), ("group_factor_evidence", "")):
        if update_fields is not None and field not in update_fields and field.removesuffix("_id") not in update_fields:
            continue
        if getattr(product, field) != (getattr(old, field) if old else default):
            raise ValidationError("Modifica el vínculo desde el catálogo maestro del grupo.")
    if not old or not old.group_product_id:
        return
    if any(
        (update_fields is None or field in update_fields or f"{field}_id" in update_fields)
        and str(getattr(product, f"{field}_id")) != str(getattr(old, f"{field}_id"))
        for field in ("company", "unit")
    ):
        raise ValidationError("Desvincula el producto antes de cambiar su empresa o unidad base.")
    if product.active and not old.active and (update_fields is None or "active" in update_fields):
        master = old.group_product
        company = old.company
        group = CompanyGroup.objects.select_for_update().get(pk=master.group_id)
        if not company.is_active or company.group_id != master.group_id or not group.is_active or not master.active:
            raise ValidationError("El vínculo debe corresponder a una empresa, grupo y maestro activos para reactivar el producto.")
        if Product.objects.filter(company=company, group_product=master, active=True).exclude(pk=product.pk).exists():
            raise ValidationError("La empresa ya tiene un producto activo vinculado a ese maestro.")


@transaction.atomic
def delete_product(company, product):
    from .models import Product
    if company is None or str(product.company_id) != str(company.pk):
        raise ValidationError("El producto no pertenece a la empresa activa.")
    lock_product_company(company.pk)
    obj = Product.objects.select_for_update().get(pk=product.pk, company=company)
    return obj.delete()


def protect_product_deletion(sender, instance, using, **kwargs):
    lock_product_company(instance.company_id)
    sender.objects.using(using).select_for_update().get(pk=instance.pk)
    list(instance.stocks.select_for_update())
    allowed, reason = can_delete_product(instance)
    if not allowed:
        raise ProtectedError(reason, [instance])
