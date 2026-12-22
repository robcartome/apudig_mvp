from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import logging
from pathlib import Path, PurePath
import re
from uuid import uuid4
from xml.etree.ElementTree import TreeBuilder
from xml.parsers import expat

from django.conf import settings
from django.core.files.base import ContentFile, File
from django.core.files.storage import FileSystemStorage
from django.db import transaction
from django.utils import timezone

from apps.core.models import AuditLog

from .fiscal_identity import fiscal_key, identifier_part, normalize_ruc
from .models import (
    PendingPurchaseOriginalDeletion, PurchaseAttachment, PurchaseAttachmentKind, PurchaseDocumentStatus,
    RecipientVerification,
)

UBL = "urn:oasis:names:specification:ubl:schema:xsd:"
CBC = f"{{{UBL}CommonBasicComponents-2}}"
CAC = f"{{{UBL}CommonAggregateComponents-2}}"
DOCUMENT_ROOTS = {f"{{{UBL}{name}-2}}{name}": name for name in ("Invoice", "CreditNote", "DebitNote", "ApplicationResponse")}
logger = logging.getLogger(__name__)


def _xml_tree(payload):
    builder = TreeBuilder()
    depth = count = 0

    def forbidden(*args):
        raise ValueError("El XML contiene una declaración externa o no permitida.")

    def expanded(name):
        return "{" + name if "}" in name else name

    def start(name, attributes):
        nonlocal depth, count
        depth += 1
        count += 1
        if depth > 48 or count > 50_000:
            raise ValueError("El XML supera el límite de estructura admitido.")
        builder.start(expanded(name), {expanded(key): value for key, value in attributes.items()})

    def end(name):
        nonlocal depth
        builder.end(expanded(name))
        depth -= 1

    parser = expat.ParserCreate(namespace_separator="}")
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = builder.data
    parser.StartDoctypeDeclHandler = forbidden
    parser.ExternalEntityRefHandler = forbidden
    parser.ProcessingInstructionHandler = forbidden
    try:
        parser.Parse(payload, True)
    except (expat.ExpatError, LookupError):
        raise ValueError("El archivo XML está mal formado o usa una codificación incompatible.") from None
    return builder.close()


def _party_ruc(root, party):
    paths = (
        f"{CAC}{party}/{CAC}Party/{CAC}PartyIdentification/{CBC}ID",
        f"{CAC}{party}/{CAC}Party/{CAC}PartyTaxScheme/{CBC}CompanyID",
        f"{CAC}{party}/{CBC}CustomerAssignedAccountID",
    )
    identifiers = {ruc for path in paths for node in root.findall(path) if (ruc := normalize_ruc(node.text))}
    if len(identifiers) != 1:
        raise ValueError("El XML debe identificar un único RUC por cada parte de la factura.")
    return identifiers.pop()


def _verify_supplier_xml(root, kind, document):
    ubl_type = DOCUMENT_ROOTS.get(root.tag)
    if kind == PurchaseAttachmentKind.CDR:
        path = f"{CAC}DocumentResponse/{CAC}DocumentReference/{CBC}ID"
        reference = (root.findtext(path) or "").strip()
        if ubl_type != "ApplicationResponse" or not _same_reference(reference, document):
            raise ValueError("El CDR XML debe referenciar el comprobante seleccionado.")
        return
    if ubl_type not in {"Invoice", "CreditNote", "DebitNote"}:
        raise ValueError("El XML debe ser un comprobante UBL admitido.")
    supplier = _party_ruc(root, "AccountingSupplierParty")
    recipient = _party_ruc(root, "AccountingCustomerParty")
    if recipient != (document.recipient_ruc or normalize_ruc(document.company.ruc)):
        raise ValueError("El RUC receptor del XML no coincide con la empresa compradora.")
    expected = fiscal_key(document.supplier_document_number, document.document_type, document.series, document.number)
    type_code = {"CreditNote": "07", "DebitNote": "08"}.get(ubl_type) or (root.findtext(f"{CBC}InvoiceTypeCode") or "")
    if (
        not expected or supplier != normalize_ruc(document.supplier_document_number)
        or not _same_reference(root.findtext(f"{CBC}ID") or "", document)
        or identifier_part(type_code) != expected.split("|")[1]
        or (root.findtext(f"{CBC}IssueDate") or "") != document.issue_date.isoformat()
        or (root.findtext(f"{CBC}DocumentCurrencyCode") or "").strip() != document.currency
    ):
        raise ValueError("El emisor, tipo, número, fecha y moneda del XML deben coincidir con el registro.")
    amount = root.findtext(f"{CAC}LegalMonetaryTotal/{CBC}PayableAmount")
    if amount:
        try:
            matches = Decimal(amount) == document.total
        except InvalidOperation:
            matches = False
        if not matches:
            raise ValueError("El total del XML no coincide con el total ingresado.")


def _same_reference(reference, document):
    series, separator, number = reference.strip().partition("-")
    key = fiscal_key(
        document.supplier_document_number, document.document_type, series, number,
    )
    return bool(separator and key) and key == fiscal_key(
        document.supplier_document_number, document.document_type, document.series, document.number,
    )


def original_storage():
    root = Path(settings.PURCHASE_ORIGINALS_ROOT).resolve()
    public_roots = (settings.MEDIA_ROOT, settings.STATIC_ROOT, *settings.STATICFILES_DIRS)
    if any(public and root.is_relative_to(Path(public).resolve()) for public in public_roots):
        raise ValueError("El directorio de comprobantes debe quedar fuera de los directorios públicos.")
    return FileSystemStorage(location=root, file_permissions_mode=0o600, directory_permissions_mode=0o700)


class PrivateR2Storage:
    """Private bucket reserved for purchase originals."""

    def __init__(self):
        import boto3
        from botocore.config import Config
        if not settings.PURCHASE_ORIGINALS_R2_BUCKET or settings.PURCHASE_ORIGINALS_R2_BUCKET == settings.R2_BUCKET_NAME:
            raise ValueError("Configura un bucket R2 privado distinto del bucket público de imágenes.")
        if not re.fullmatch(r"[0-9a-fA-F]{32}", settings.R2_ACCOUNT_ID.strip()) or not all(
            (settings.R2_ACCESS_KEY_ID, settings.R2_SECRET_ACCESS_KEY)
        ):
            raise ValueError("Configura el identificador y las credenciales de Cloudflare R2.")
        self.client = boto3.client(
            "s3", endpoint_url=f"https://{settings.R2_ACCOUNT_ID.strip()}.r2.cloudflarestorage.com",
            aws_access_key_id=settings.R2_ACCESS_KEY_ID, aws_secret_access_key=settings.R2_SECRET_ACCESS_KEY,
            region_name="auto", config=Config(connect_timeout=5, read_timeout=15, retries={"max_attempts": 2}, signature_version="s3v4"),
        )
        self.bucket = settings.PURCHASE_ORIGINALS_R2_BUCKET

    def save(self, key, content):
        self.client.upload_fileobj(content, self.bucket, key, ExtraArgs={"CacheControl": "private, no-store"})
        return key

    def open(self, key, mode="rb"):
        from tempfile import SpooledTemporaryFile
        stream = SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
        try:
            self.client.download_fileobj(self.bucket, key, stream)
            stream.seek(0)
            return File(stream, name=key)
        except BaseException:
            stream.close()
            raise

    def delete(self, key):
        self.client.delete_object(Bucket=self.bucket, Key=key)


def storage_for_key(key):
    if key.startswith("r2-private/"):
        return PrivateR2Storage(), key[len("r2-private/"):]
    return original_storage(), key


def delete_pending_original(key):
    try:
        storage, object_key = storage_for_key(key)
        storage.delete(object_key)
    except Exception:
        logger.exception("Could not delete purchase original %s", key)
        return False
    PendingPurchaseOriginalDeletion.objects.filter(pk=key).delete()
    return True


@contextmanager
def original_write():
    """Own the database commit so a failed commit also cleans new private files."""
    stored = []
    committed = False

    def record_commit():
        nonlocal committed
        committed = True

    try:
        with transaction.atomic(durable=True):
            transaction.on_commit(record_commit)
            yield stored
    except BaseException:
        if not committed:
            for storage, key in stored:
                try:
                    storage.delete(key)
                except Exception:
                    logger.exception("Could not clean staged purchase original %s", key)
        raise


def _audit(attachment, actor, action):
    AuditLog.objects.create(
        user=actor, entity="PurchaseAttachment", entity_id=str(attachment.pk), action=action,
        meta_data={"document": str(attachment.document_id), "kind": attachment.kind, "sha256": attachment.sha256},
    )


def add_original(document, kind, upload, actor, stored, *, replace=False):
    if document.document_status not in (PurchaseDocumentStatus.REGISTERED, PurchaseDocumentStatus.DRAFT):
        raise ValueError("Selecciona un comprobante en borrador o registrado.")
    limit = settings.PURCHASE_ORIGINALS_MAX_SIZE
    if not upload or not 0 < upload.size <= limit:
        raise ValueError("El archivo supera el tamaño permitido o está vacío.")
    payload = upload.read(limit + 1)
    if not payload or len(payload) > limit:
        raise ValueError("El archivo supera el tamaño permitido o está vacío.")
    name = PurePath(upload.name.replace("\\", "/")).name[:255]
    if kind == PurchaseAttachmentKind.PDF:
        if Path(name).suffix.lower() != ".pdf" or not payload.startswith(b"%PDF-") or not payload.rstrip().endswith(b"%%EOF"):
            raise ValueError("Selecciona un archivo PDF válido.")
        names = re.sub(rb"#([0-9a-fA-F]{2})", lambda token: bytes.fromhex(token[1].decode()), payload)
        if re.search(rb"/(?:JavaScript|JS|Launch|EmbeddedFile|RichMedia|XFA|Encrypt)\b", names):
            raise ValueError("El PDF contiene acciones activas, archivos incrustados o cifrado.")
        mime, extension = "application/pdf", "pdf"
    elif kind in (PurchaseAttachmentKind.XML, PurchaseAttachmentKind.CDR):
        if Path(name).suffix.lower() != ".xml":
            raise ValueError("Selecciona un archivo con extensión XML.")
        _verify_supplier_xml(_xml_tree(payload), kind, document)
        mime, extension = "application/xml", "xml"
    elif kind == PurchaseAttachmentKind.IMG:
        from apps.inventory.product_image_storage import ProductImageStorageError, inspect_product_image, optimize_product_image
        if Path(name).suffix.lower() not in (".jpg", ".jpeg", ".png"):
            raise ValueError("Selecciona una imagen JPG o PNG.")
        try:
            upload.seek(0)
            if inspect_product_image(upload)[2] not in {"JPEG", "PNG"}:
                raise ValueError("Selecciona una imagen JPG o PNG válida.")
            payload = optimize_product_image(upload, max_dimension=2400, quality=85)
        except ProductImageStorageError as exc:
            raise ValueError(str(exc)) from exc
        mime, extension = "image/webp", "webp"
        name = f"{Path(name).stem}.webp"
    else:
        raise ValueError("Selecciona un tipo de original admitido.")
    digest = sha256(payload).hexdigest()
    existing = document.originals.filter(sha256=digest).first()
    if existing:
        if existing.kind == kind and existing.removed_at is None:
            return existing
        raise ValueError("El contenido de este archivo ya está registrado para el comprobante.")
    active = document.originals.filter(kind=kind, removed_at__isnull=True).first()
    if active and not replace:
        raise ValueError("Ya existe un original activo de este tipo. Usa Reemplazar si tienes permiso.")
    if active:
        remove_original(active, actor, action="REPLACE_ORIGINAL")
    use_r2 = bool(settings.PURCHASE_ORIGINALS_R2_BUCKET)
    storage = PrivateR2Storage() if use_r2 else original_storage()
    key = f"purchases/{document.company_id}/{document.pk}/{kind.lower()}/{uuid4()}.{extension}" if use_r2 else f"{document.company_id}/{document.pk}/{uuid4()}.{extension}"
    stored.append((storage, key))
    key = storage.save(key, ContentFile(payload))
    stored[-1] = (storage, key)
    attachment = document.originals.create(
        kind=kind, original_name=name, storage_key=f"r2-private/{key}" if use_r2 else key, size=len(payload), sha256=digest,
        content_type=mime, uploaded_by=actor,
    )
    if kind == PurchaseAttachmentKind.XML:
        document.recipient_ruc = document.recipient_ruc or normalize_ruc(document.company.ruc)
        document.recipient_verification = RecipientVerification.XML_MATCH
        document.save(update_fields=["recipient_ruc", "recipient_verification", "updated_at"])
    _audit(attachment, actor, "UPLOAD_ORIGINAL")
    return attachment


def remove_original(attachment, actor, *, action="REMOVE_ORIGINAL"):
    attachment.removed_at = timezone.now()
    attachment.save(update_fields=["removed_at"])
    if attachment.kind == PurchaseAttachmentKind.XML:
        document = attachment.document
        document.recipient_verification = RecipientVerification.MANUAL
        document.save(update_fields=["recipient_verification", "updated_at"])
    _audit(attachment, actor, action)
