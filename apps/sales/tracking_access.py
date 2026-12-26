"""Restrict tracking writes to the dispatch and transition services."""
from contextlib import contextmanager
from contextvars import ContextVar

from django.core.exceptions import ValidationError


_tracking_write = ContextVar("tracking_write", default=False)


@contextmanager
def writing_tracking():
    token = _tracking_write.set(True)
    try:
        yield
    finally:
        _tracking_write.reset(token)


def require_tracking_write():
    if not _tracking_write.get():
        raise ValidationError("Use el servicio de seguimiento para registrar esta operación.")
