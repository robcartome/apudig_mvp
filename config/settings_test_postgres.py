"""Explicitly opt in to a disposable local PostgreSQL test cluster.

Never inherit application database credentials from .env.
"""
import os
from .settings_test import *  # noqa: F403

DATABASES = {"default": {
    "ENGINE": "django.db.backends.postgresql",
    "NAME": "postgres",
    "USER": os.environ.get("APUDIG_TEST_PG_USER", "postgres"),
    "PASSWORD": os.environ.get("APUDIG_TEST_PG_PASSWORD", ""),
    "HOST": "127.0.0.1",
    "PORT": os.environ.get("APUDIG_TEST_PG_PORT", "55439"),
    "TEST": {"NAME": "test_apudig_classification"},
}}
