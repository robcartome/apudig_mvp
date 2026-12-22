from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from apps.companies.models import Company, CompanyGroup, UserCompanyAccess, UserCompanyGroupAccess
from apps.companies.selectors import group_company_contexts
from apps.core.models import AuditLog
from apps.inventory.models import GroupProduct, ProductReferencePrice
from apps.users.models import RolePermission, User, UserRole

from .group_price_selectors import (
    PUBLISH_REFERENCE, READ_PRICE_HISTORY, comparable_line, link_events,
    price_history_lines, price_history_stores, publication_destinations,
)
from .group_registration import lock_group_purchase_scope
from .models import PurchaseDocument


def _audit(reference, actor, action, **metadata):
    AuditLog.objects.create(
        entity="ProductReferencePrice", entity_id=str(reference.pk), user=actor, action=action,
        meta_data={"group": str(reference.group_id), "destination": str(reference.destination_id),
                   "source_line": str(reference.source_line_id), **metadata},
    )


def _close(reference, actor, action):
    reference.closed_at = timezone.now()
    reference.save(update_fields=["closed_at"])
    _audit(reference, actor, action)


@transaction.atomic
def publish_reference(actor, group_id, line_id, destination_id):
    source = price_history_lines(price_history_stores(actor, group_id), group_id).filter(pk=line_id).values(
        "purchase_document__company_id", "purchase_document__store_id", "purchase_document_id", "product__group_product_id",
    ).first()
    if not source:
        raise PermissionDenied
    destination_company_id = publication_destinations(
        actor, group_id, source["product__group_product_id"], source["purchase_document__company_id"],
    ).filter(pk=destination_id).values_list("company_id", flat=True).first()
    if not destination_company_id:
        raise PermissionDenied
    ids = (source["purchase_document__company_id"], destination_company_id)
    companies = list(Company.objects.select_for_update().filter(pk__in=ids).order_by("pk"))
    if len(companies) != 2 or any(not company.is_active or company.group_id != group_id for company in companies):
        raise PermissionDenied
    actor, _ = lock_group_purchase_scope(
        actor, source["purchase_document__company_id"], source["purchase_document__store_id"], group_id,
        extra_codes=(READ_PRICE_HISTORY, PUBLISH_REFERENCE),
    )
    for assignments in (
        UserCompanyAccess.objects.filter(user=actor, company_id=destination_company_id),
        UserRole.objects.filter(user=actor, company_id=destination_company_id),
    ):
        list(assignments.order_by("pk").select_for_update().values_list("pk", flat=True))
    PurchaseDocument.objects.select_for_update().get(pk=source["purchase_document_id"])
    line = price_history_lines(price_history_stores(actor, group_id), group_id).filter(pk=line_id).first()
    if not line:
        raise PermissionDenied
    master_id = line.product.group_product_id
    if not GroupProduct.objects.select_for_update().filter(pk=master_id, group_id=group_id, active=True).first():
        raise PermissionDenied
    destination = publication_destinations(actor, group_id, master_id, line.product.company_id).filter(pk=destination_id).first()
    if not destination:
        raise PermissionDenied
    events = link_events(group_id, (line.product_id, destination.pk))
    comparison = comparable_line(line, events[str(line.product_id)])
    if comparison["amount"] is None:
        raise ValidationError(comparison["reason"])
    snapshot = comparison["snapshot"]
    snapshot["source_link"] = latest_link_id(events[str(line.product_id)])
    snapshot["destination_link"] = latest_link_id(events[str(destination.pk)])
    current = ProductReferencePrice.objects.select_for_update().filter(destination=destination, closed_at__isnull=True).first()
    if current:
        if current.group_id == group_id and current.source_line_id == line.pk and current.snapshot == snapshot:
            return current
        _close(current, actor, "SUPERSEDE")
    reference = ProductReferencePrice.objects.create(
        group_id=group_id, master_id=master_id, destination=destination, source_line=line,
        amount=comparison["amount"], snapshot=snapshot, published_by=actor,
    )
    _audit(reference, actor, "PUBLISH", amount=str(reference.amount))
    return reference


def latest_link_id(events):
    return str(events[0].pk) if events else None


@transaction.atomic
def revoke_reference(actor, group_id, ref_id):
    company_id = ProductReferencePrice.objects.filter(
        pk=ref_id, group_id=group_id,
    ).values_list("destination__company_id", flat=True).first()
    if not company_id:
        raise PermissionDenied
    if not Company.objects.select_for_update().filter(pk=company_id, group_id=group_id, is_active=True).first():
        raise PermissionDenied
    if not CompanyGroup.objects.select_for_update().filter(pk=group_id, is_active=True).first():
        raise PermissionDenied
    actor = User.objects.select_for_update().filter(pk=actor.pk, is_active=True).first()
    if not actor or not UserCompanyGroupAccess.objects.select_for_update().filter(user=actor, group_id=group_id, is_active=True).first():
        raise PermissionDenied
    for assignments in (
        UserCompanyAccess.objects.filter(user=actor, company_id=company_id),
        UserRole.objects.filter(user=actor, company_id=company_id),
        RolePermission.objects.filter(permission__code=PUBLISH_REFERENCE),
    ):
        list(assignments.order_by("pk").select_for_update().values_list("pk", flat=True))
    if not group_company_contexts(actor, group_id, PUBLISH_REFERENCE, explicit=True).filter(pk=company_id).exists():
        raise PermissionDenied
    reference = ProductReferencePrice.objects.select_for_update().get(pk=ref_id, group_id=group_id)
    if reference.closed_at is None:
        _close(reference, actor, "REVOKE")
    return reference
