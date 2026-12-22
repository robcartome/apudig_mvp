from django.db.models import Q

from apps.companies.models import Company, UserCompanyGroupAccess
from apps.companies.selectors import group_company_contexts, group_stores

from .models import GroupProduct, Product


READ_CATALOG = "read.company_groups.catalog"
MANAGE_CATALOG = "manage.company_groups.catalog"
READ_PRODUCTS = "read.company_groups.local_products"
MANAGE_LINKS = "manage.company_groups.product_links"
MANAGE_EQUIVALENCE = "manage.company_groups.equivalences"
INCORPORATE_PRODUCTS = "create.company_groups.local_products"


def scoped_companies(user, group_id, permission):
    companies = group_company_contexts(user, group_id, permission, explicit=True)
    stores = group_stores(user, group_id, permission, explicit=True)
    return Company.objects.filter(Q(pk__in=companies) | Q(pk__in=stores.values("company_id")))


def can_read_catalog(user, group_id):
    return scoped_companies(user, group_id, READ_CATALOG).exists()


def can_manage_catalog(user, group_id):
    return (
        can_read_catalog(user, group_id)
        and scoped_companies(user, group_id, MANAGE_CATALOG).exists()
        and UserCompanyGroupAccess.objects.filter(user=user, group_id=group_id, is_active=True, can_manage_catalog=True).exists()
    )


def can_incorporate(user, company, store_id=None):
    from apps.users.permissions import user_has_company_permission

    if not company.group_id or not can_read_catalog(user, company.group_id):
        return False
    if store_id:
        destinations = group_stores(user, company.group_id, INCORPORATE_PRODUCTS, explicit=True)
        local_access = destinations.filter(pk=store_id, company_id=company.pk).exists()
    else:
        destinations = group_company_contexts(user, company.group_id, INCORPORATE_PRODUCTS, explicit=True)
        local_access = destinations.filter(pk=company.pk).exists()
    return local_access and user_has_company_permission(user, company.pk, "manage.inventory.products", store_id)


def local_master_products(company, master):
    return Product.objects.filter(company=company, group_product=master).order_by("-active", "sku", "pk")


def scoped_products(user, group_id, *, for_write=False):
    companies = scoped_companies(user, group_id, READ_PRODUCTS)
    if for_write:
        companies = companies.filter(pk__in=scoped_companies(user, group_id, MANAGE_LINKS))
    return Product.objects.filter(company_id__in=companies)


def search_masters(group_id, query=""):
    masters = GroupProduct.objects.filter(group_id=group_id).select_related("unit")
    if query:
        masters = masters.filter(
            Q(name__icontains=query) | Q(sku__icontains=query) | Q(manufacturer_code__icontains=query)
            | Q(barcode__icontains=query) | Q(model__icontains=query) | Q(brand_name__icontains=query)
        )
    return masters
