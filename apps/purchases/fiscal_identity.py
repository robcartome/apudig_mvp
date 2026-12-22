import re
import unicodedata

from django.db.models import Q


def normalize_ruc(value):
    value = re.sub(r"[\s.-]", "", unicodedata.normalize("NFKC", value or ""))
    return value if re.fullmatch(r"[0-9]{11}", value) else ""


def identifier_part(value):
    return re.sub(r"[\s.-]", "", unicodedata.normalize("NFKC", value or "")).upper()


def fiscal_key(ruc, document_type, series, number):
    parts = (identifier_part(document_type.sunat_code or document_type.code), identifier_part(series), identifier_part(number))
    if not (ruc := normalize_ruc(ruc)) or not all(re.fullmatch(r"[A-Z0-9]+", part) for part in parts):
        return None
    kind, series, number = parts
    if number.isdigit():
        number = number.lstrip("0") or "0"
    return "|".join((ruc, kind, series, number))


def check_historical_identity(documents, key, document_type):
    """Compare historical snapshots in the buyer without rewriting their fiscal identity."""
    code = document_type.sunat_code or document_type.code
    candidates = documents.filter(
        Q(document_type__sunat_code__iexact=code) | Q(document_type__code__iexact=code),
    ).exclude(number="").order_by().select_related("document_type").only(
        "supplier_document_number", "series", "number", "document_type__code", "document_type__sunat_code",
    )
    for candidate in candidates.iterator(chunk_size=500):
        if fiscal_key(candidate.supplier_document_number, candidate.document_type, candidate.series, candidate.number) == key:
            raise ValueError("Ya existe un comprobante con esos datos fiscales en la empresa compradora.")
