"""
companies/services.py — Lógica de negocio de empresas y sucursales.

Reglas:
- Toda operación que modifique datos o cruce más de un modelo va aquí.
- Las vistas solo coordinan HTTP; nunca ponen lógica de negocio.
"""
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from apps.core.models import AuditLog

from .models import Company, CompanyGroup, UserCompanyGroupAccess


@dataclass
class CompanyAccessOption:
    """
    DTO inmutable que representa una opción empresa/sucursal
    disponible para un usuario en la pantalla de selección.
    Desacopla la vista del modelo subyacente (UserStore o UserCompanyAccess).
    """
    id: str              # UUID como string (clave del <option> en el formulario)
    company_id: str
    company_name: str
    store_id: str | None
    store_name: str | None
    is_default: bool = False


def get_user_accessible_companies(user) -> list[CompanyAccessOption]:
    """
    Devuelve las opciones empresa/sucursal accesibles para el usuario.

    Prioridad:
    1. UserStore — modelo de autorización real derivado de roles por sucursal.
    2. UserCompanyAccess — tabla auxiliar transitoria (fallback).
    """
    from apps.users.models import UserStore
    from .models import UserCompanyAccess

    options: list[CompanyAccessOption] = []

    # 1. Acceso real desde UserStore
    user_stores = (
        UserStore.objects
        .select_related("store", "store__company")
        .filter(user=user, is_active=True)
        .order_by("store__company__name", "store__name")
    )
    for us in user_stores:
        options.append(CompanyAccessOption(
            id=str(us.id),
            company_id=str(us.store.company_id),
            company_name=us.store.company.name,
            store_id=str(us.store_id),
            store_name=us.store.name,
        ))

    # 2. Fallback: UserCompanyAccess (tabla transitoria)
    if not options:
        for uca in (
            UserCompanyAccess.objects
            .select_related("company", "store")
            .filter(user=user)
            .order_by("-is_default", "company__name")
        ):
            options.append(CompanyAccessOption(
                id=str(uca.id),
                company_id=str(uca.company_id),
                company_name=uca.company.name,
                store_id=str(uca.store_id) if uca.store_id else None,
                store_name=uca.store.name if uca.store else None,
                is_default=uca.is_default,
            ))

    return options


def set_active_session(request, access: CompanyAccessOption) -> None:
    """Persiste empresa y sucursal activa en la sesión del request."""
    request.session.pop("active_group_id", None)
    request.session["work_context"] = "company"
    request.session["active_company_id"] = str(access.company_id)
    request.session["active_store_id"] = str(access.store_id) if access.store_id else None


def set_active_group_session(request, group):
    request.session.pop("active_company_id", None)
    request.session.pop("active_store_id", None)
    request.session["work_context"] = "group"
    request.session["active_group_id"] = str(group.pk)


def _require_platform_admin(actor):
    if not actor.is_authenticated or not actor.is_active or not actor.is_superuser:
        raise PermissionDenied


@transaction.atomic
def save_group_configuration(actor, obj):
    """Persist group settings or a grant with the same audit trail in both panels."""
    _require_platform_admin(actor)
    fields = ("name", "is_active") if isinstance(obj, CompanyGroup) else (
        "user_id", "group_id", "is_active", "can_manage_catalog",
    )

    def snapshot(instance):
        if instance is None:
            return None
        return {
            field: str(value) if field.endswith("_id") else value
            for field in fields if (value := getattr(instance, field)) is not None
        }

    previous = type(obj).objects.select_for_update().filter(pk=obj.pk).first()
    before, after = snapshot(previous), snapshot(obj)
    if before != after:
        obj.save()
        AuditLog.objects.create(
            user=actor, action="UPDATE" if previous else "CREATE", entity=type(obj).__name__,
            entity_id=str(obj.pk), meta_data={"before": before, "after": after},
        )
    return obj


@transaction.atomic
def set_user_group_access(actor, user, group, *, active, manage_catalog, create_only=False):
    _require_platform_admin(actor)
    group = CompanyGroup.objects.select_for_update().get(pk=group.pk)
    grant = UserCompanyGroupAccess.objects.select_for_update().filter(user=user, group=group).first()
    if create_only and grant is not None:
        raise ValidationError("El usuario ya tiene una asignación para este grupo. Edítala en la lista.")
    if active and not group.is_active and (grant is None or not grant.is_active):
        raise ValidationError("Activa el grupo antes de habilitar un acceso.")
    grant = grant or UserCompanyGroupAccess(user=user, group=group)
    grant.is_active = active
    grant.can_manage_catalog = manage_catalog
    return save_group_configuration(actor, grant)


def audit_company_group_change(actor, company, previous_group):
    if previous_group != company.group_id:
        AuditLog.objects.create(
            user=actor, action="SET_COMPANY_GROUP", entity="Company", entity_id=str(company.pk),
            meta_data={
                "before": str(previous_group) if previous_group else None,
                "after": str(company.group_id) if company.group_id else None,
            },
        )


@transaction.atomic
def set_company_group(actor, company_id, group, *, remove=False):
    _require_platform_admin(actor)
    company = Company.objects.select_for_update().get(pk=company_id)
    group = CompanyGroup.objects.select_for_update().get(pk=group.pk)
    previous = company.group_id
    if remove:
        if previous != group.pk:
            raise ValidationError("La empresa ya no pertenece a este grupo.")
        company.group = None
    else:
        if previous and previous != group.pk:
            raise ValidationError("Retira primero la empresa de su grupo actual.")
        if not company.is_active or not group.is_active:
            raise ValidationError("La empresa y el grupo deben estar activos para asignar la membresía.")
        company.group = group
    if previous != company.group_id:
        company.save(update_fields=["group", "updated_at"])
        audit_company_group_change(actor, company, previous)
    return company

