from django.core.exceptions import PermissionDenied

from apps.companies.models import Company, CompanyGroup, Store, UserCompanyAccess, UserCompanyGroupAccess
from apps.inventory.models import Product, Warehouse
from apps.partners.models import Supplier
from apps.sales.models import PaymentMethod
from apps.users.models import RolePermission, User, UserRole, UserStore
from apps.users.permissions import user_can_access_context, user_has_company_permission

from .fiscal_identity import check_historical_identity, fiscal_key, normalize_ruc
from .group_purchase_selectors import READ_AMOUNTS, READ_GROUP_PURCHASES, READ_LOCAL_PURCHASES, READ_PAYMENTS, _permitted_stores, group_purchase_stores
from .models import PurchaseDocument, PurchaseMode, RecipientVerification
from .originals import add_original, original_write
from .services import create_purchase_document_draft, register_purchase_document

CREATE_PURCHASE = "create.company_groups.purchases"
OPERATIONAL_PURCHASE = "authorize.company_groups.operational_purchases"
MANAGE_RECEIPTS = "manage.company_groups.purchase_receipts"
UPDATE_PRICES = "manage.company_groups.purchase_prices"
MANAGE_LOCAL = "manage.purchases.documents"
AUTHORIZE_LOCAL = "authorize.purchases.documents"
ORIGINAL_PERMISSIONS = {
    action: (f"{action}.company_groups.purchase_attachments", f"{action}.purchases.originals")
    for action in ("create", "read", "manage")
}
GROUP_PURCHASE_WRITE_CODES = (
    CREATE_PURCHASE, OPERATIONAL_PURCHASE, MANAGE_RECEIPTS, UPDATE_PRICES, MANAGE_LOCAL, AUTHORIZE_LOCAL,
    READ_LOCAL_PURCHASES, READ_GROUP_PURCHASES, READ_AMOUNTS, READ_PAYMENTS,
    *(code for pair in ORIGINAL_PERMISSIONS.values() for code in pair),
)


def group_registration_stores(actor, group_id):
    stores = group_purchase_stores(actor, group_id)
    for code in (CREATE_PURCHASE, MANAGE_LOCAL, AUTHORIZE_LOCAL):
        stores = stores.filter(pk__in=_permitted_stores(actor, group_id, code))
    return stores


def group_capability(actor, store, code):
    return _permitted_stores(actor, store.company.group_id, code).filter(pk=store.pk).exists()


def original_allowed(actor, store, action, *, group_id=None):
    group_code, local_code = ORIGINAL_PERMISSIONS[action]
    if group_id is None:
        return user_can_access_context(actor, store.company_id, store.pk) and all(
            user_has_company_permission(actor, store.company_id, code, store.pk)
            for code in (READ_LOCAL_PURCHASES, local_code)
        )
    codes = (group_code, local_code)
    if action == "read":
        codes += (READ_AMOUNTS, READ_PAYMENTS)
    return group_purchase_stores(actor, group_id).filter(pk=store.pk).exists() and all(
        _permitted_stores(actor, group_id, code).filter(pk=store.pk).exists() for code in codes
    )


def lock_group_purchase_scope(actor, company_id, store_id, group_id, *, extra_codes=()):
    # Use the company-first order shared with product incorporation and purchase identity.
    company = Company.objects.select_for_update().filter(pk=company_id, is_active=True).first()
    if not company or (group_id is not None and company.group_id != group_id):
        raise PermissionDenied
    store = Store.objects.select_for_update().filter(pk=store_id, company=company, active=True).first()
    if not store:
        raise PermissionDenied
    if group_id is not None and not CompanyGroup.objects.select_for_update().filter(pk=group_id, is_active=True).first():
        raise PermissionDenied
    actor = User.objects.select_for_update().filter(pk=actor.pk, is_active=True).first()
    if not actor:
        raise PermissionDenied
    if group_id is not None and not UserCompanyGroupAccess.objects.select_for_update().filter(
        group_id=group_id, user=actor, is_active=True,
    ).first():
        raise PermissionDenied
    for assignments in (
        UserCompanyAccess.objects.filter(user=actor, company=company),
        UserRole.objects.filter(user=actor, company=company),
        UserStore.objects.filter(user=actor, store=store),
        RolePermission.objects.filter(permission__code__in=(*GROUP_PURCHASE_WRITE_CODES, *extra_codes)),
    ):
        list(assignments.order_by("pk").select_for_update(of=("self",)).values_list("pk", flat=True))
    return actor, store


def _current_purchase_inputs(store, header, lines):
    header = header.copy()
    supplier = Supplier.objects.select_for_update().filter(
        pk=header["supplier"].pk, company_id=store.company_id, active=True,
    ).first()
    if not supplier:
        raise ValueError("El proveedor no pertenece a la empresa compradora o está inactivo.")
    header["supplier"] = supplier
    if (warehouse := header.get("warehouse")) and not Warehouse.objects.filter(
        pk=warehouse.pk, active=True, store=store,
    ).exists():
        raise ValueError("El almacén no pertenece a la sucursal o está inactivo.")
    if (method := header.get("payment_method")) and not PaymentMethod.objects.filter(
        pk=method.pk, company_id=store.company_id, active=True,
    ).exists():
        raise ValueError("La condición de pago no pertenece a la empresa o está inactiva.")
    local_ids = {line["product"].pk for line in lines if line["product"]}
    current = Product.objects.filter(company_id=store.company_id, active=True).in_bulk(local_ids)
    if current.keys() != local_ids:
        raise ValueError("Un producto no pertenece a la empresa compradora o está inactivo.")
    return header, [
        {**line, "product": current[line["product"].pk]} if line["product"] else line for line in lines
    ]


def register_group_purchase(actor, group_id, destination, submission_id, *, mode, recipient, header, lines, originals):
    lines = [{**line, "update_purchase_price": bool(line.get("update_purchase_price", False))} for line in lines]
    with original_write() as stored:
        actor, store = lock_group_purchase_scope(actor, destination.company_id, destination.pk, group_id)
        if not group_registration_stores(actor, group_id).filter(pk=store.pk).exists():
            raise PermissionDenied
        if mode not in PurchaseMode.values:
            raise ValueError("Selecciona una modalidad válida.")
        if mode == PurchaseMode.OPERATIONAL and not group_capability(actor, store, OPERATIONAL_PURCHASE):
            raise PermissionDenied
        if (header.get("register_inventory_movement") or header.get("receipt_movements")) and (
            mode != PurchaseMode.OPERATIONAL or not group_capability(actor, store, MANAGE_RECEIPTS)
        ):
            raise PermissionDenied
        if header.get("register_inventory_movement") and header.get("receipt_movements"):
            raise ValueError("Selecciona una recepción previa o una nueva entrada.")
        if originals and not original_allowed(actor, store, "create", group_id=group_id):
            raise PermissionDenied
        if any(line.get("update_purchase_price") for line in lines) and (
            mode != PurchaseMode.OPERATIONAL or not group_capability(actor, store, UPDATE_PRICES)
        ):
            raise PermissionDenied
        documents = PurchaseDocument.objects.filter(company_id=store.company_id)
        replay = documents.filter(group_submission_id=submission_id, store=store, created_by=actor).first()
        if replay:
            return replay
        receiver = normalize_ruc(recipient)
        if not receiver or receiver != normalize_ruc(store.company.ruc):
            raise ValueError("El RUC receptor ingresado debe corresponder a la empresa seleccionada.")
        header, lines = _current_purchase_inputs(store, header, lines)
        key = fiscal_key(header["supplier"].document_number, header["document_type"], header["series"], header["number"])
        if not key:
            raise ValueError("Se requiere RUC de proveedor, tipo, serie y número válidos para registrar el comprobante.")
        if documents.filter(fiscal_key=key).exists():
            raise ValueError("Ya existe un comprobante con esos datos fiscales en la empresa compradora.")
        check_historical_identity(documents, key, header["document_type"])
        draft = create_purchase_document_draft(
            company_id=store.company_id, store=store, mode=mode, created_by=actor,
            group_submission_id=submission_id, fiscal_key=key, recipient_ruc=receiver,
            recipient_verification=RecipientVerification.MANUAL, lines=lines, **header,
        )
        document = register_purchase_document(draft.pk, company_id=store.company_id, registered_by=actor, robust_notifications=True)
        for kind, upload in originals:
            add_original(document, kind, upload, actor, stored)
        return document
