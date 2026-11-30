"""Server-owned, persistent company namespaces; legacy objects remain readable."""

import re
from django.conf import settings
from .errors import WebsiteError

CATEGORIES = {"IMAGE": "media", "LOGO": "logo", "FAVICON": "logo", "BANNER": "banners", "PROMOTION": "promotions", "SECTION": "sections"}
WEBSITE_V2_PATTERN = re.compile(r"^(?:[0-9a-f]{32}|emp_[0-9a-f]{32}|emp_[0-9a-f]{12}_[a-z0-9_]+)/website/v2/[0-9a-f]{32}/")
LEGACY_ALIAS_PATTERN = re.compile(r"^emp_([0-9a-f]{12})_[a-z0-9_]+/website/v2/([0-9a-f]{32})/")


def website_storage_prefix(website):
    prefix = website.storage_prefix or f"companies/{website.company_id}"
    if not re.fullmatch(r"[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*", prefix) or len(prefix) > 160:
        raise WebsiteError("El prefijo de almacenamiento requiere conciliación administrativa.", code="MEDIA_UNAVAILABLE", status=503)
    return prefix


def build_website_media_key(website, kind, media_id):
    if kind not in CATEGORIES:
        raise WebsiteError("Categoría de imagen inválida.")
    return f"{website_storage_prefix(website)}/website/{CATEGORIES[kind]}/{media_id}"


def build_new_website_media_key(website, kind, media_id):
    if kind not in CATEGORIES or not website.company_id or not website.pk:
        raise WebsiteError("Categoría o Website inválido.")
    return f"{website.company_id.hex}/website/v2/{website.pk.hex}/{CATEGORIES[kind]}/{media_id}"


def website_media_url(key):
    if WEBSITE_V2_PATTERN.match(key or ""):
        base = settings.WEBSITE_R2_PUBLIC_BASE_URL.rstrip("/")
        return f"{base}/{key}" if base else ""
    from apps.inventory.product_image_storage import build_public_url
    return build_public_url(key)


def owns_media_key(website, key):
    if WEBSITE_V2_PATTERN.match(key):
        if any(key.startswith(f"{prefix}/website/v2/{website.pk.hex}/") for prefix in (
            website.company_id.hex, f"emp_{website.company_id.hex}",
        )):
            return True
        legacy = LEGACY_ALIAS_PATTERN.match(key)
        if not legacy or legacy.group(1) != website.company_id.hex[:12] or legacy.group(2) != website.pk.hex:
            return False
        # A shortened UUID cannot prove ownership: accept only a persisted
        # historical object belonging to this Website.
        from .models import WebsiteMedia
        return WebsiteMedia.objects.filter(website=website, storage_key=key).exists()
    if key.startswith(f"websites/{website.pk}/media/"):
        return True
    return any(key.startswith(f"{website_storage_prefix(website)}/website/{category}/") for category in set(CATEGORIES.values()))
