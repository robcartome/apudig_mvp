from decimal import Decimal, InvalidOperation
from itertools import combinations

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.utils import timezone

from apps.companies.models import Company, CompanyGroup, Store, UserCompanyAccess, UserCompanyGroupAccess
from apps.core.models import AuditLog
from apps.users.models import RolePermission, User, UserRole, UserStore

from .group_catalog_selectors import (
    MANAGE_EQUIVALENCE, MANAGE_CATALOG, READ_CATALOG, READ_PRODUCTS, MANAGE_LINKS,
    INCORPORATE_PRODUCTS, can_incorporate, can_manage_catalog, can_read_catalog, local_master_products,
    scoped_companies, scoped_products,
)
from .group_matching import compare, evidence, matching_products
from .models import GroupProduct, Product
from .product_codes import lock_product_company


CATALOG_PERMISSIONS = (MANAGE_EQUIVALENCE, MANAGE_CATALOG, READ_CATALOG, READ_PRODUCTS, MANAGE_LINKS)


def _lock_catalog(user, group_id, *, manage=True):
    group = CompanyGroup.objects.select_for_update().filter(pk=group_id, is_active=True).first()
    if not group:
        raise PermissionDenied
    actor = User.objects.select_for_update().get(pk=user.pk)
    grant = UserCompanyGroupAccess.objects.select_for_update().filter(user=actor, group=group, is_active=True).first()
    if not grant or (manage and not grant.can_manage_catalog):
        raise PermissionDenied

    # Serialize revocation of the rows on which the write decision depends.
    for assignments in (
        UserCompanyAccess.objects.filter(user=actor, company__group=group),
        UserRole.objects.filter(user=actor, company__group=group),
        UserStore.objects.filter(user=actor, store__company__group=group),
        RolePermission.objects.filter(permission__code__in=(*CATALOG_PERMISSIONS, INCORPORATE_PRODUCTS, "manage.inventory.products")),
    ):
        list(assignments.order_by("pk").select_for_update(of=("self",)).values_list("pk", flat=True))
    allowed = can_manage_catalog(actor, group.pk) if manage else can_read_catalog(actor, group.pk)
    if not allowed:
        raise PermissionDenied
    return group, actor


class ExistingLocalProduct(ValidationError):
    def __init__(self, master_id):
        self.master_id = master_id
        super().__init__("Ya existe un registro local para este maestro. Revisa su estado antes de continuar.")


def _lock_incorporation(user, company_id, store_id, *, create_master=False):
    lock_product_company(company_id)
    company = Company.objects.get(pk=company_id)
    if not company.is_active or not company.group_id:
        raise PermissionDenied
    if store_id and not Store.objects.select_for_update().filter(pk=store_id, company=company, active=True).first():
        raise PermissionDenied
    group, actor = _lock_catalog(user, company.group_id, manage=create_master)
    if not can_incorporate(actor, company, store_id):
        raise PermissionDenied
    return company, group, actor


def product_version(product):
    return product.updated_at.isoformat()


def _lock_products(user, group_id, versions):
    requested = scoped_products(user, group_id, for_write=True).filter(pk__in=versions)
    companies = set(requested.values_list("company_id", flat=True))
    if requested.count() != len(versions):
        raise PermissionDenied
    for company_id in sorted(companies):
        lock_product_company(company_id)
    group, actor = _lock_catalog(user, group_id)
    rows = list(matching_products(
        scoped_products(actor, group.pk, for_write=True).filter(pk__in=versions),
    ).order_by("pk").select_for_update(of=("self",)))
    if len(rows) != len(versions):
        raise PermissionDenied
    if any(product_version(row) != versions[row.pk] for row in rows):
        raise ValidationError("Algún producto cambió. Vuelve a revisar la selección antes de confirmar.")
    return group, actor, rows


def _record(actor, entity, pk, group, action, **metadata):
    AuditLog.objects.create(
        user=actor, entity=entity, entity_id=str(pk), action=action,
        meta_data={"group": str(group.pk), **metadata},
    )


MASTER_FIELDS = ("name", "description", "brand_name", "model", "specification", "manufacturer_code", "barcode", "sku", "unit", "active")


def master_fields_from_product(product):
    return {
        "name": product.name, "description": product.description, "sku": product.sku, "model": product.model,
        "barcode": product.barcode, "unit": product.unit, "active": True,
        "brand_name": product.brand.name if product.brand_id and product.brand.company_id == product.company_id else "",
    }


def _master_values(master):
    return {
        field: str(master.unit_id) if field == "unit" else getattr(master, field)
        for field in MASTER_FIELDS
    }


def _save_master(actor, group, data, master=None):
    before = _master_values(master) if master else None
    master = master or GroupProduct(group=group)
    for field in MASTER_FIELDS:
        if field in data:
            setattr(master, field, data[field])
    master.save()
    after = _master_values(master)
    if before != after:
        _record(actor, "GroupProduct", master.pk, group, "EDIT_MASTER" if before else "CREATE_MASTER", before=before, after=after)
    return master


@transaction.atomic
def save_master(user, group_id, data, *, master_id=None, version=None):
    group, actor = _lock_catalog(user, group_id)
    master = None
    if master_id is not None:
        master = GroupProduct.objects.filter(group=group, pk=master_id).first()
        if not master:
            raise PermissionDenied
        if product_version(master) != version:
            raise ValidationError("El maestro cambió. Abre su versión actual antes de editar.")
    return _save_master(actor, group, data, master)


def _link_values(product):
    return {
        "master": str(product.group_product_id) if product.group_product_id else None,
        "master_name": product.group_product.name if product.group_product_id else None,
        "factor": str(product.group_factor) if product.group_factor is not None else None,
        "evidence": product.group_factor_evidence,
        "base_unit": str(product.unit_id),
        "canonical_unit": str(product.group_product.unit_id) if product.group_product_id else None,
    }


def _verify_equivalence(actor, group, product, factor, justification):
    justification = (justification or "").strip()
    if factor is None and not justification:
        return None, ""
    if not scoped_companies(actor, group.pk, MANAGE_EQUIVALENCE).filter(pk=product.company_id).exists():
        raise PermissionDenied
    try:
        factor = Decimal(factor)
    except (TypeError, InvalidOperation, ValueError):
        raise ValidationError("Indica una equivalencia positiva y su evidencia.") from None
    if not factor.is_finite() or factor <= 0 or not justification or len(justification) > 500:
        raise ValidationError("Indica una equivalencia positiva y su evidencia.")
    Product._meta.get_field("group_factor").run_validators(factor)
    return factor, justification


def _verify_identity(first, second):
    left, right = evidence(first), evidence(second)
    classification, _ = compare(left, right)
    if classification in {"Conflicto de SKU", "Medidas diferentes"} or (
        left["measures"] and right["measures"] and left["measures"] != right["measures"]
    ):
        raise ValidationError(f"{classification if classification != 'Sin coincidencias' else 'Medidas diferentes'}. Revisa las especificaciones antes de vincular.")


def _write_link(actor, group, product, master, factor, justification, reason):
    before = _link_values(product)
    if master:
        if not master.active or master.group_id != group.pk or not product.active:
            raise ValidationError("El maestro y el producto local deben estar activos y pertenecer al grupo.")
        if product.group_product_id != master.pk:
            _verify_identity(product, master)
        if Product.objects.filter(company_id=product.company_id, group_product=master, active=True).exclude(pk=product.pk).exists():
            raise ValidationError("La empresa ya tiene un producto activo vinculado a ese maestro.")
        # A link can be replaced without inheriting the prior equivalence.
        factor, justification = _verify_equivalence(actor, group, product, factor, justification)
    elif not product.group_product_id:
        return product
    if product.group_product_id and product.group_factor is not None and (master and master.pk == product.group_product_id and factor is None):
        if not scoped_companies(actor, group.pk, MANAGE_EQUIVALENCE).filter(pk=product.company_id).exists():
            raise PermissionDenied
    product.group_product = master
    product.group_factor = factor if master else None
    product.group_factor_evidence = justification if master else ""
    after = _link_values(product)
    if before == after:
        return product
    product.updated_at = timezone.now()
    models.Model.save(product, update_fields=("group_product", "group_factor", "group_factor_evidence", "updated_at"))
    action = "UNLINK_PRODUCT" if not master else ("CHANGE_PRODUCT_LINK" if before["master"] else "LINK_PRODUCT")
    _record(actor, "GroupProductLink", product.pk, group, action, company=str(product.company_id), before=before, after=after, reason=reason)
    return product


@transaction.atomic
def change_link(user, group_id, product_id, version, *, master_id, factor=None, justification="", reason=""):
    group, actor, (product,) = _lock_products(user, group_id, {product_id: version})
    master = GroupProduct.objects.filter(group=group, pk=master_id).first() if master_id else None
    if master_id and not master:
        raise PermissionDenied
    reason = (reason or "").strip()
    if len(reason) > 500:
        raise ValidationError("El motivo admite hasta 500 caracteres.")
    if product.group_product_id and not reason:
        raise ValidationError("Indica el motivo de la corrección o desvinculación.")
    return _write_link(actor, group, product, master, factor, justification, reason)


@transaction.atomic
def create_master_with_products(user, group_id, data, versions):
    if not 1 <= len(versions) <= 20:
        raise ValidationError("Selecciona entre 1 y 20 productos para revisar juntos.")
    group, actor, products = _lock_products(user, group_id, versions)
    if len({product.company_id for product in products}) != len(products):
        raise ValidationError("Selecciona un solo producto por empresa.")
    if any(product.group_product_id or not product.active for product in products):
        raise ValidationError("Selecciona productos activos y pendientes de vinculación.")
    for left, right in combinations(products, 2):
        _verify_identity(left, right)
    master = _save_master(actor, group, data)
    for product in products:
        _write_link(actor, group, product, master, None, "", "Confirmación individual de la selección")
    return master


@transaction.atomic
def incorporate_local_product(user, company_id, store_id, product, *, master_id=None):
    company, group, actor = _lock_incorporation(user, company_id, store_id, create_master=master_id is None)
    if product.company_id != company.pk or not product._state.adding or not product.active:
        raise ValidationError("La incorporación requiere un producto nuevo y activo de la empresa seleccionada.")
    if master_id is not None:
        master = GroupProduct.objects.filter(pk=master_id, group=group, active=True).first()
        if not master:
            raise PermissionDenied
        if local_master_products(company, master).exists():
            raise ExistingLocalProduct(master.pk)
    else:
        original = Product.objects.filter(pk=product.pk, company=company, group_product__group=group).first()
        if original:
            raise ExistingLocalProduct(original.group_product_id)
        master = _save_master(actor, group, {
            "name": product.name, "description": product.description, "model": product.model,
            "barcode": product.barcode, "brand_name": product.brand.name if product.brand_id else "",
            "unit": product.unit,
        })
    product.save()
    return _write_link(actor, group, product, master, None, "", "Alta local desde el catálogo maestro")


@transaction.atomic
def reactivate_local_product(user, company_id, store_id, master_id, product_id, version):
    company, group, actor = _lock_incorporation(user, company_id, store_id)
    master = GroupProduct.objects.filter(pk=master_id, group=group, active=True).first()
    if not master:
        raise PermissionDenied
    products = local_master_products(company, master).select_for_update()
    product = products.filter(pk=product_id).first()
    if not product:
        raise PermissionDenied
    current = products.filter(active=True).first()
    if current:
        return current
    if product_version(product) != version:
        raise ValidationError("El producto cambió. Revisa su ficha antes de reactivarlo.")
    product.active = True
    product.save(update_fields=("active", "updated_at"))
    _record(actor, "GroupProductLink", product.pk, group, "REACTIVATE_LOCAL_PRODUCT",
            company=str(company.pk), before={**_link_values(product), "active": False},
            after={**_link_values(product), "active": True}, reason="Reactivación desde el catálogo maestro")
    return product
