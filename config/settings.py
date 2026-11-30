import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_env_file(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_env_file(BASE_DIR / ".env")

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "change-this-in-production")
DEBUG = os.getenv("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = os.getenv("DJANGO_ALLOWED_HOSTS", "*").split(",")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "drf_spectacular",
    "apps.core.apps.CoreConfig",
    "apps.companies.apps.CompaniesConfig",
    "apps.users.apps.UsersConfig",
    "apps.partners.apps.PartnersConfig",
    "apps.inventory.apps.InventoryConfig",
    "apps.purchases.apps.PurchasesConfig",
    "apps.sales.apps.SalesConfig",
    "apps.pos.apps.PosConfig",
    "apps.treasury.apps.TreasuryConfig",
    "apps.billing.apps.BillingConfig",
    "apps.notifications.apps.NotificationsConfig",
    "apps.web.apps.WebConfig",
    "apps.websites.apps.WebsitesConfig",
]

AUTH_USER_MODEL = "users.User"

# Domain registry policy only; B1 never verifies DNS or activates a domain.
WEBSITE_PLATFORM_DOMAIN = os.getenv("WEBSITE_PLATFORM_DOMAIN", "apudig.com")
WEBSITE_RESERVED_SUBDOMAINS = tuple(
    label.strip().lower()
    for label in os.getenv("WEBSITE_RESERVED_SUBDOMAINS", "www,web,admin,api,media,status").split(",")
    if label.strip()
)

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "apps.companies.middleware.ActiveCompanyMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "builtins": ["apps.core.templatetags.formatters"],
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.companies.context_processors.active_company_context",
                "apps.core.context_processors.global_notifications_context",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

DATABASES = {
    "default": {
        "ENGINE": os.getenv("DJANGO_DB_ENGINE", "django.db.backends.sqlite3"),
        "NAME": os.getenv("DJANGO_DB_NAME", str(BASE_DIR / "db.sqlite3")),
        "USER": os.getenv("DJANGO_DB_USER", ""),
        "PASSWORD": os.getenv("DJANGO_DB_PASSWORD", ""),
        "HOST": os.getenv("DJANGO_DB_HOST", ""),
        "PORT": os.getenv("DJANGO_DB_PORT", ""),
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "es-pe"
TIME_ZONE = "America/Lima"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
POS_STATIC_VERSION = os.getenv("POS_STATIC_VERSION", "20261126-10")

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

# Session authentication is shared by the browser and the installed POS PWA.
SESSION_COOKIE_AGE = int(os.getenv("DJANGO_SESSION_COOKIE_AGE", "1209600"))
SESSION_EXPIRE_AT_BROWSER_CLOSE = False
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
_secure_cookies_default = "0" if DEBUG else "1"
SESSION_COOKIE_SECURE = os.getenv("DJANGO_SESSION_COOKIE_SECURE", _secure_cookies_default) == "1"
CSRF_COOKIE_SECURE = os.getenv("DJANGO_CSRF_COOKIE_SECURE", _secure_cookies_default) == "1"

# ── CORS ─────────────────────────────────────────────────────────────────────
# Only allow CORS on the catalog and API auth routes (not on admin/HTML views).
CORS_URLS_REGEX = r"^/(catalog|api)/.*$"

_raw_origins = os.getenv("CORS_ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")
CORS_ALLOWED_ORIGINS = [o.strip() for o in _raw_origins.split(",") if o.strip()]

CORS_ALLOW_CREDENTIALS = False   # catalog is stateless (Bearer token)

from corsheaders.defaults import default_headers

CORS_ALLOW_HEADERS = (*default_headers, "if-match", "idempotency-key")
CORS_EXPOSE_HEADERS = ("ETag",)

# ── JWT (internal catalog auth) ───────────────────────────────────────────────
import datetime as _dt

JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY", SECRET_KEY)
JWT_ACCESS_TTL = _dt.timedelta(hours=int(os.getenv("JWT_ACCESS_TTL_HOURS", "8")))
JWT_REFRESH_TTL = _dt.timedelta(days=int(os.getenv("JWT_REFRESH_TTL_DAYS", "30")))

# Cloudflare R2 product images
R2_ACCOUNT_ID = os.getenv("R2_ACCOUNT_ID", "")
R2_ACCESS_KEY_ID = os.getenv("R2_ACCESS_KEY_ID", "")
R2_SECRET_ACCESS_KEY = os.getenv("R2_SECRET_ACCESS_KEY", "")
R2_BUCKET_NAME = os.getenv("R2_BUCKET_NAME", "")
R2_PUBLIC_BASE_URL = os.getenv("R2_PUBLIC_BASE_URL", "https://media.apudig.com")
# Website media has its own bucket and public domain; blank disables new uploads.
WEBSITE_R2_BUCKET_NAME = os.getenv("WEBSITE_R2_BUCKET_NAME", "")
WEBSITE_R2_PUBLIC_BASE_URL = os.getenv("WEBSITE_R2_PUBLIC_BASE_URL", "")
PRODUCT_IMAGE_MAX_SIZE = int(os.getenv("PRODUCT_IMAGE_MAX_SIZE", str(5 * 1024 * 1024)))
PRODUCT_IMAGE_MAX_DIMENSION = int(os.getenv("PRODUCT_IMAGE_MAX_DIMENSION", "1920"))
PRODUCT_IMAGE_MAX_SOURCE_DIMENSION = int(os.getenv("PRODUCT_IMAGE_MAX_SOURCE_DIMENSION", "12000"))
PRODUCT_IMAGE_MAX_PIXELS = int(os.getenv("PRODUCT_IMAGE_MAX_PIXELS", "40000000"))
PRODUCT_IMAGE_WEBP_QUALITY = int(os.getenv("PRODUCT_IMAGE_WEBP_QUALITY", "82"))
PRODUCT_IMAGE_THUMBNAIL_DIMENSION = int(os.getenv("PRODUCT_IMAGE_THUMBNAIL_DIMENSION", "480"))
PRODUCT_IMAGE_THUMBNAIL_QUALITY = int(os.getenv("PRODUCT_IMAGE_THUMBNAIL_QUALITY", "78"))

# Documentos privados de Tesorería. Se sirven únicamente mediante vistas autenticadas.
MEDIA_ROOT = BASE_DIR / "media"
TREASURY_ATTACHMENT_MAX_SIZE = int(os.getenv("TREASURY_ATTACHMENT_MAX_SIZE", str(5 * 1024 * 1024)))


# ── Django REST Framework ────────────────────────────────────────────────────
REST_FRAMEWORK = {
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "apps.api.v1.authentication.JWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticated",
    ),
    "DEFAULT_PAGINATION_CLASS": "apps.api.v1.pagination.DefaultLimitOffsetPagination",
}

# Website registration is independent from commerce activation. No delivery or
# public registration is enabled by merely publishing a privacy notice.
WEBSITE_REGISTRATION_ENABLED = os.getenv("WEBSITE_REGISTRATION_ENABLED", "0") == "1"
WEBSITE_REGISTRATION_IP_LIMIT = int(os.getenv("WEBSITE_REGISTRATION_IP_LIMIT", "20"))
WEBSITE_REGISTRATION_EMAIL_LIMIT = int(os.getenv("WEBSITE_REGISTRATION_EMAIL_LIMIT", "3"))
WEBSITE_REGISTRATION_DOMAIN_LIMIT = int(os.getenv("WEBSITE_REGISTRATION_DOMAIN_LIMIT", "200"))
WEBSITE_REGISTRATION_GLOBAL_LIMIT = int(os.getenv("WEBSITE_REGISTRATION_GLOBAL_LIMIT", "1000"))
WEBSITE_TRUSTED_PROXY_CIDRS = tuple(value.strip() for value in os.getenv("WEBSITE_TRUSTED_PROXY_CIDRS", "").split(",") if value.strip())
WEBSITE_EMAIL_BACKEND = os.getenv("WEBSITE_EMAIL_BACKEND", "disabled")
WEBSITE_EMAIL_FROM = os.getenv("WEBSITE_EMAIL_FROM", "")
WEBSITE_SMTP_HOST = os.getenv("WEBSITE_SMTP_HOST", "")
WEBSITE_SMTP_PORT = int(os.getenv("WEBSITE_SMTP_PORT", "587"))
WEBSITE_SMTP_USER = os.getenv("WEBSITE_SMTP_USER", "")
WEBSITE_SMTP_PASSWORD = os.getenv("WEBSITE_SMTP_PASSWORD", "")
WEBSITE_SMTP_USE_TLS = os.getenv("WEBSITE_SMTP_USE_TLS", "1") == "1"
WEBSITE_SMTP_USE_SSL = os.getenv("WEBSITE_SMTP_USE_SSL", "0") == "1"
WEBSITE_EMAIL_DEV_ORIGIN = os.getenv("WEBSITE_EMAIL_DEV_ORIGIN", "")


# ── OpenAPI / Swagger ────────────────────────────────────────────────────────
SPECTACULAR_SETTINGS = {
    "TITLE": "ApuDig ERP API",
    "DESCRIPTION": "API versionada para ApuDig ERP (SaaS multiempresa).",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "SCHEMA_PATH_PREFIX": r"/api/v[0-9]",
    "APPEND_COMPONENTS": {
        "securitySchemes": {
            "BearerAuth": {
                "type": "http",
                "scheme": "bearer",
                "bearerFormat": "JWT",
            }
        }
    },
}
