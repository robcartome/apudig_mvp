from django.db.models import F, Q

from apps.users.models import Permission, UserRole
from apps.users.permissions import accessible_company_contexts, accessible_stores

from .models import Company, CompanyGroup, Store, UserCompanyAccess


READ_GROUP_MEMBERS = "read.company_groups.members"


def selectable_company_groups(user):
    """Explicit group grants with at least one active local context."""
    if not user or not user.is_authenticated or not user.is_active:
        return CompanyGroup.objects.none()
    store_groups = accessible_stores(user).order_by().values("company__group_id")
    company_groups = accessible_company_contexts(user).order_by().values("group_id")
    return CompanyGroup.objects.filter(
        Q(pk__in=store_groups) | Q(pk__in=company_groups),
        is_active=True, user_accesses__user=user, user_accesses__is_active=True,
    )


def group_stores(user, group_id, permission_code, *, explicit=False):
    """Store scope for one group action. An unknown permission grants no scope."""
    if not permission_code or not Permission.objects.filter(code=permission_code).exists():
        return Store.objects.none()
    return accessible_stores(user, permission_code, explicit=explicit).filter(
        company__group_id=group_id, company__group__in=selectable_company_groups(user),
    )


def group_company_contexts(user, group_id, permission_code, *, explicit=False):
    if not permission_code or not Permission.objects.filter(code=permission_code).exists():
        return Company.objects.none()
    return accessible_company_contexts(user, permission_code, explicit=explicit).filter(
        group_id=group_id, group__in=selectable_company_groups(user),
    )


def permitted_group_stores(user, group_id, permission_code):
    """Explicit permission at store or company level, always within the grant."""
    companies = group_company_contexts(user, group_id, permission_code, explicit=True)
    stores = group_stores(user, group_id, permission_code, explicit=True)
    return Store.objects.filter(
        Q(pk__in=stores) | Q(company_id__in=companies), active=True,
        company__is_active=True, company__group_id=group_id,
    ).order_by()


def get_active_companies():
    return Company.objects.filter(is_active=True).order_by("name")


def get_stores_for_company(company_id: str):
    return Store.objects.for_company(company_id).filter(active=True).order_by("name")


def get_authorized_company_accesses(user):
    if not user or not user.is_authenticated or not user.is_active:
        return UserCompanyAccess.objects.none()
    return UserCompanyAccess.objects.filter(user=user).filter(
        Q(store__isnull=True, company_id__in=accessible_company_contexts(user))
        | Q(store_id__in=accessible_stores(user), company_id=F("store__company_id")),
    ).select_related("company", "store")


def get_user_selectable_accesses(user):
    """Return only active company/store contexts authorized for ``user``.

    ``UserCompanyAccess`` supplies the stable option id used by the forms, while
    ``UserRole`` and ``UserStore`` are the authorization sources.
    """
    accesses = get_authorized_company_accesses(user)
    if not user or not user.is_authenticated:
        return accesses

    if not user.is_superuser:
        administered_company_ids = UserRole.objects.filter(
            user=user,
            role__name__iexact="ADMIN",
        ).values_list("company_id", flat=True)
        companies_without_active_stores = Company.objects.filter(
            is_active=True,
        ).exclude(
            stores__active=True,
        ).values_list("pk", flat=True)

        accesses = accesses.filter(
            Q(company_id__in=administered_company_ids)
            | Q(store__isnull=False)
            | Q(
                store__isnull=True,
                company_id__in=companies_without_active_stores,
            )
        )

    return (
        accesses.select_related("company", "store")
        .selectable()
        .order_by("-is_default", "company__name", "store__name")
    )
