"""B4-D6 evidence: local habitual database, transaction enforced READ ONLY.

Run with the backend virtualenv Python from the backend directory. No secrets,
personal contact values, network probes, fixtures or schema writes are exported.
"""
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()

from django.conf import settings
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client
from apps.websites.models import Website, WebsiteCatalogSettings, WebsiteDomain, WebsiteProduct
from apps.websites.catalog.selectors import catalog_offers, configured_warehouses
from apps.websites.commerce import commerce_schema_ready, commerce_enabled
from apps.websites.registration_mail import provider_ready

if connection.vendor != "postgresql" or connection.settings_dict["HOST"] not in ("localhost", "127.0.0.1"):
    raise SystemExit("Only local PostgreSQL read-only inspection is permitted.")

with transaction.atomic():
    with connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION READ ONLY")
        cursor.execute("SELECT current_database(), current_setting('transaction_read_only'), current_setting('server_version')")
        database, readonly, version = cursor.fetchone()
        cursor.execute("SELECT datname FROM pg_database WHERE datname IN ('test_apudig_catalog_p0_tests', 'test_apudig_b4c_http') ORDER BY datname")
        disposable_databases_present = [row[0] for row in cursor.fetchall()]
    executor = MigrationExecutor(connection)
    executor.loader.check_consistent_history(connection)
    sites = []
    for website in Website.objects.select_related("company", "published_revision__page").order_by("id"):
        configuration = WebsiteCatalogSettings.objects.defer("commerce_enabled").filter(website=website).first()
        offers = catalog_offers(website, configuration=configuration)
        document = (website.published_revision.snapshot.get("document", {}) if website.published_revision else {})
        contact = document.get("contact", {})
        products = WebsiteProduct.objects.filter(website=website, is_published=True)
        sites.append({
            "websiteId": str(website.pk), "websiteName": website.name,
            "companyName": website.company.name, "companyActive": website.company.is_active,
            "status": website.status, "publishedRevision": website.published_revision.version if website.published_revision else None,
            "domains": list(WebsiteDomain.objects.filter(website=website).values("hostname", "status", "verified_at")),
            "currency": website.currency, "defaultPublicPriceList": str(configuration.default_price_list_id) if configuration and configuration.default_price_list_id else None,
            "authorizedActiveWarehouses": configured_warehouses(website, configuration).count(),
            "publishedProducts": products.count(), "featuredProducts": products.filter(is_featured=True).count(),
            "publicOffers": offers.count(), "offersWithPrice": offers.filter(offer_price__isnull=False).count(),
            "offersWithoutPrice": offers.filter(offer_price__isnull=True).count(),
            "priceOverrides": products.filter(price_list__isnull=False).count(),
            "offersWithUnit": offers.filter(offer_unit_id__isnull=False).count(),
            "taxAffectations": list(products.order_by().values_list("product__tax_affectation", flat=True).distinct()),
            "publishedContactFieldsPresent": {key: bool(value) for key, value in contact.items()},
            "commercePersisted": WebsiteCatalogSettings.objects.filter(website=website).values_list("commerce_enabled", flat=True).first() if commerce_schema_ready() else "COLUMN_NOT_APPLIED",
            "commerceEffective": commerce_enabled(website.pk),
        })
    preflight = Client().options(
        "/api/v1/storefront/sites/demo.localhost/account/order-requests/",
        HTTP_HOST="localhost", HTTP_ORIGIN="http://localhost:3000",
        HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
        HTTP_ACCESS_CONTROL_REQUEST_HEADERS="authorization,content-type,idempotency-key",
    )
    report = {
        "dateLima": "2026-11-29", "database": database, "postgresqlVersion": version,
        "transactionReadOnly": readonly, "writes": False,
        "disposableDatabasesPresentAtInspection": disposable_databases_present,
        "pendingMigrations": [f"{migration.app_label}.{migration.name}" for migration, _ in executor.migration_plan(executor.loader.graph.leaf_nodes())],
        "websites": sites,
        "commercialTablePresence": {table: table in connection.introspection.table_names() for table in (
            "website_commercial_sessions", "website_commercial_order_requests", "website_privacy_notices",
            "website_registration_policies", "website_commercial_consents", "website_registration_quotas")},
        "smtpConfigurationValid": provider_ready(), "smtpDeliveryTested": False,
        "registrationFlag": settings.WEBSITE_REGISTRATION_ENABLED,
        "r2Presence": {key: bool(getattr(settings, key, "")) for key in ("R2_ACCOUNT_ID", "R2_ENDPOINT_URL", "R2_BUCKET_NAME", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_PUBLIC_BASE_URL")},
        "r2NetworkTested": False,
        "security": {"debug": settings.DEBUG, "corsAllowedOrigins": settings.CORS_ALLOWED_ORIGINS,
            "trustedProxyCidrsConfigured": bool(settings.WEBSITE_TRUSTED_PROXY_CIDRS),
            "registrationLimits": {key: getattr(settings, key) for key in ("WEBSITE_REGISTRATION_IP_LIMIT", "WEBSITE_REGISTRATION_EMAIL_LIMIT", "WEBSITE_REGISTRATION_DOMAIN_LIMIT", "WEBSITE_REGISTRATION_GLOBAL_LIMIT")}},
        "corsOrderPreflight": {"status": preflight.status_code, "allowOrigin": preflight.get("Access-Control-Allow-Origin"),
            "allowHeaders": preflight.get("Access-Control-Allow-Headers"), "requestedHeaders": "authorization,content-type,idempotency-key"},
    }
print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
