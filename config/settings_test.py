"""Fast, isolated settings used by the automated test suite."""

from .settings import *  # noqa: F403

# Tests use temporary local directories or mocked R2.
PURCHASE_ORIGINALS_R2_BUCKET = ""


DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}
