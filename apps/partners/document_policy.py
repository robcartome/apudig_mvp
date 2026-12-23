from apps.partners.models import DocumentType, StoreDocumentType


def eligible_document_types(operation):
    types = DocumentType.objects.all()
    if operation == "SALES":
        return types.filter(category__in=("SALES", "BILLING", "INTERNAL"))
    if operation == "PURCHASES":
        return types.filter(category__in=("SALES", "BILLING", "INTERNAL")).exclude(code__in=("COT", "OV"))
    if operation == "INVENTORY":
        return types
    return types.none()


def enabled_document_types(store_id, operation, company_id=None):
    """Resolve the branch allowlist, without a permissive fallback."""
    if not store_id:
        return DocumentType.objects.none()
    settings = StoreDocumentType.objects.filter(
        store_id=store_id, store__active=True, operation=operation,
    )
    if company_id is not None:
        settings = settings.filter(store__company_id=company_id)
    return eligible_document_types(operation).filter(active=True, pk__in=settings.values("document_type_id")).order_by("code")


def require_enabled_document_type(store_id, document_type, operation, company_id=None):
    if not enabled_document_types(store_id, operation, company_id).filter(pk=document_type.pk).exists():
        raise ValueError("El tipo de documento no está habilitado para esta sucursal y operación.")
