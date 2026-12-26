"""Private mutation boundary for application-level reservation writers."""
from contextlib import contextmanager
from contextvars import ContextVar
from django.core.exceptions import ValidationError

_reservation_write = ContextVar("reservation_write", default=False)


def require_reservation_write():
    if not _reservation_write.get():
        raise ValidationError("Las reservas solo pueden modificarse mediante sus servicios.")


@contextmanager
def _writing_reservations():
    token = _reservation_write.set(True)
    try:
        yield
    finally:
        _reservation_write.reset(token)
