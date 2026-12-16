"""Persist website orders from live, confirmed offers."""
import hashlib
import json
import re
import secrets
from uuid import UUID

from django.db import transaction
from django.utils import timezone
from apps.core.models import AuditLog

from apps.websites.accounts import resolve_commercial_account
from apps.websites.catalog.quotation import recalculate_commercial_cart, validate_cart_items
from apps.websites.errors import WebsiteError
from apps.websites.models import CommercialConsent, CommercialOrderRequest, Website
from apps.websites.registration import policy_for
from apps.websites.public_content import published_content


def requests_enabled(hostname):
    # Same effective persistent opt-in as the public Website and profile.
    return published_content(hostname)["commerceEnabled"] is True


def effective_status(request):
    if request.status == CommercialOrderRequest.Status.PREPARED and request.expires_at and request.expires_at <= timezone.now():
        return "EXPIRED"
    return request.status


def request_data(request):
    return {
        "id": str(request.pk),
        "reference": "AP-" + request.pk.hex,
        "status": effective_status(request),
        "createdAt": request.created_at,
        "expiresAt": request.expires_at,
        "offer": request.offer,
        "note": request.note,
        "whatsappUrl": None,  # Response compatibility with earlier clients.
    }


@transaction.atomic
def place_order(*, user, hostname, items, offer_fingerprint, note, idempotency_key):
    website, _ = resolve_commercial_account(user, hostname)
    Website.objects.select_for_update().get(pk=website.pk)
    website, account = resolve_commercial_account(user, hostname)
    validated = validate_cart_items(items)
    try:
        key = UUID(str(idempotency_key))
    except (ValueError, TypeError, AttributeError) as exc:
        raise WebsiteError("Idempotency-Key debe ser una referencia válida.") from exc
    if not isinstance(note, str) or len(note) > 500:
        raise WebsiteError("La observación admite hasta 500 caracteres.")
    canonical = {"items": [[str(product), str(unit), quantity] for product, unit, quantity in validated], "note": note, "offerFingerprint": offer_fingerprint}
    digest = hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    existing = CommercialOrderRequest.objects.filter(website=website, account=account, idempotency_key=key).first()
    if existing:
        if existing.status == CommercialOrderRequest.Status.PREPARED:
            raise WebsiteError("Vuelve a confirmar el carrito para registrar el pedido.", code="LEGACY_REQUEST", status=409)
        if existing.body_digest != digest or existing.customer_id != account.customer_id:
            raise WebsiteError("La referencia de reintento corresponde a otro pedido.", code="IDEMPOTENCY_CONFLICT", status=409)
        return existing

    if not requests_enabled(hostname):
        raise WebsiteError("Los pedidos aún no están habilitados.", code="COMMERCE_DISABLED", status=403)

    policy = policy_for(website)
    if policy is None:
        raise WebsiteError("El aviso de privacidad no está configurado.", code="PRIVACY_UNAVAILABLE", status=503)
    if not CommercialConsent.objects.filter(user=user, notice=policy.notice).exists():
        raise WebsiteError("Revisa y acepta el aviso vigente antes de registrar el pedido.", code="CONSENT_REQUIRED", status=409)
    current = recalculate_commercial_cart(user, hostname, items)
    if not isinstance(offer_fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", offer_fingerprint) or not secrets.compare_digest(current["offerFingerprint"], offer_fingerprint):
        raise WebsiteError("La oferta cambió. Revisa el resumen antes de registrar el pedido.", code="OFFER_CHANGED", status=409)
    revision = website.published_revision
    row = CommercialOrderRequest.objects.create(
        website=website, account=account, customer_id=account.customer_id,
        privacy_notice=policy.notice, idempotency_key=key, body_digest=digest,
        offer=current, note=note, editorial_revision=revision.editorial_revision or revision.version,
    )
    AuditLog.objects.create(
        user=user, action="COMMERCIAL_ORDER_PLACED", entity="CommercialOrderRequest",
        entity_id=str(row.pk), meta_data={"websiteId": str(website.pk), "noticeVersion": policy.notice.version},
    )
    return row


def owned_requests(user, hostname):
    website, account = resolve_commercial_account(user, hostname)
    return CommercialOrderRequest.objects.filter(website=website, account=account, customer_id=account.customer_id)
