from uuid import UUID, uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from apps.companies.models import CompanyOperationalSettings
from apps.inventory.group_catalog_selectors import can_incorporate, search_masters
from apps.inventory.group_catalog_services import incorporate_local_product
from apps.inventory.models import Product
from apps.inventory.pricing import tax_rate_for_company
from apps.partners.forms import SupplierForm
from apps.users.permissions import accessible_stores

from .group_purchase_selectors import group_purchase_documents, group_purchase_stores
from .group_registration import (
    MANAGE_RECEIPTS, OPERATIONAL_PURCHASE, UPDATE_PRICES, group_capability, group_registration_stores,
    lock_group_purchase_scope, original_allowed, register_group_purchase,
)
from .models import PurchaseAttachmentKind, PurchaseDocument, PurchaseDocumentStatus, PurchaseMode
from .originals import add_original, original_write, remove_original, storage_for_key
from .registration_forms import GroupRegistrationForm, GroupRegistrationLineSet, OriginalUploadForm, PurchaseDestinationForm
from .views import _document_or_404, _lines, _require_permission

TOKEN_SALT = "purchases.group.registration"
CREATE_SUPPLIER = "create.company_groups.purchase_suppliers"
MANAGE_LOCAL_SUPPLIERS = "manage.partners.suppliers"


def _group(request):
    if request.active_company_group is None:
        raise Http404
    return request.active_company_group


def _destination(request, store_id, mode):
    group = _group(request)
    if mode not in PurchaseMode.values:
        raise Http404
    store = get_object_or_404(group_registration_stores(request.user, group.pk).select_related("company"), pk=store_id)
    if mode == PurchaseMode.OPERATIONAL and not group_capability(request.user, store, OPERATIONAL_PURCHASE):
        raise PermissionDenied
    return group, store


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def purchase_destination(request):
    group = _group(request)
    stores = group_registration_stores(request.user, group.pk)
    if not stores.exists():
        raise Http404
    form = PurchaseDestinationForm(request.POST or None, stores=stores)
    if request.method == "POST" and form.is_valid():
        store, mode = form.cleaned_data["store"], form.cleaned_data["mode"]
        if mode != PurchaseMode.OPERATIONAL or group_capability(request.user, store, OPERATIONAL_PURCHASE):
            return redirect("purchases:group_register", store_id=store.pk, mode=mode)
        form.add_error("mode", "No tienes permiso de compra operativa para ese destino.")
    return render(request, "purchases/group_destination.html", {"group": group, "form": form})


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def group_register(request, store_id, mode):
    group, store = _destination(request, store_id, mode)
    binding = [str(request.user.pk), str(group.pk), str(store.pk), mode]
    settings = CompanyOperationalSettings.objects.filter(company=store.company).first()
    initial = {
        "issue_date": timezone.localdate(), "register_inventory_movement": False,
        "token": signing.dumps([*binding, str(uuid4())], salt=TOKEN_SALT), "exchange_rate": 1,
    }
    if settings:
        initial.update(supplier=settings.default_supplier_id, document_type=settings.default_purchase_document_type_id)
        if mode == PurchaseMode.OPERATIONAL:
            initial["payment_method"] = settings.default_purchase_payment_method_id
    can_upload = original_allowed(request.user, store, "create", group_id=group.pk)
    form = GroupRegistrationForm(
        request.POST or None, request.FILES or None, company_id=store.company_id, store_id=store.pk,
        initial=initial, mode=mode, allow_receipts=group_capability(request.user, store, MANAGE_RECEIPTS),
        allow_prices=group_capability(request.user, store, UPDATE_PRICES), allow_uploads=can_upload,
    )
    line_set = GroupRegistrationLineSet(
        request.POST or None, prefix="lines", form_kwargs={
            "company_id": store.company_id, "documentary": mode == PurchaseMode.DOCUMENTARY,
            "default_igv_rate": tax_rate_for_company(store.company_id),
        },
    )
    if request.method == "POST" and form.is_valid() and line_set.is_valid():
        if request.FILES and not can_upload:
            raise PermissionDenied
        try:
            *signed_binding, nonce = signing.loads(form.cleaned_data["token"], salt=TOKEN_SALT, max_age=86400)
            submission = UUID(nonce)
            if signed_binding != binding:
                raise ValueError
        except (signing.BadSignature, ValueError, TypeError):
            form.add_error(None, "El formulario venció o pertenece a otro destino. Abre un formulario nuevo.")
        else:
            try:
                document = register_group_purchase(
                    request.user, group.pk, store, submission, mode=mode, recipient=form.cleaned_data["recipient"],
                    header=form.purchase_header(), lines=_lines(
                        line_set, update_purchase_prices=form.cleaned_data.get("update_purchase_prices", False),
                    ), originals=[
                        (kind, form.cleaned_data[kind.lower()]) for kind in PurchaseAttachmentKind
                        if form.cleaned_data.get(kind.lower())
                    ],
                )
            except (ValueError, ValidationError) as exc:
                form.add_error(None, exc)
            except IntegrityError:
                form.add_error(None, "No se pudo registrar el comprobante. Revisa si ya existe la misma identidad fiscal.")
            else:
                messages.success(request, "Comprobante registrado en la empresa compradora.")
                return redirect("purchases:group_purchase_detail", pk=document.pk)
    return render(request, "purchases/group_registration.html", {
        "group": group, "store": store, "mode": mode, "form": form, "line_set": line_set,
        "can_add_product": can_incorporate(request.user, store.company, store.pk),
        "can_add_supplier": _can_create_supplier(request.user, store),
    })


def _can_create_supplier(actor, store):
    return group_capability(actor, store, CREATE_SUPPLIER) and accessible_stores(
        actor, MANAGE_LOCAL_SUPPLIERS, explicit=True,
    ).filter(pk=store.pk).exists()


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def group_add_supplier(request, store_id, mode):
    group, store = _destination(request, store_id, mode)
    if not _can_create_supplier(request.user, store):
        raise PermissionDenied
    form = SupplierForm(request.POST or None, company=store.company, initial={"active": True})
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                actor, store = lock_group_purchase_scope(
                    request.user, store.company_id, store.pk, group.pk,
                    extra_codes=(CREATE_SUPPLIER, MANAGE_LOCAL_SUPPLIERS),
                )
                if not group_registration_stores(actor, group.pk).filter(pk=store.pk).exists() or not _can_create_supplier(actor, store):
                    raise PermissionDenied
                form.save()
        except IntegrityError:
            form.add_error("document_number", "Ya existe un proveedor con ese documento.")
        else:
            return redirect("purchases:group_register", store_id=store.pk, mode=mode)
    return render(request, "purchases/group_purchase_setup.html", {
        "store": store, "mode": mode, "form": form, "title": "Nuevo proveedor local",
    })


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def group_add_product(request, store_id, mode):
    group, store = _destination(request, store_id, mode)
    if not can_incorporate(request.user, store.company, store.pk):
        raise PermissionDenied
    form = forms.Form(request.POST or None)
    form.fields["master"] = forms.ModelChoiceField(label="Producto maestro", queryset=search_masters(group.pk).filter(active=True))
    form.fields["sku"] = forms.CharField(label="SKU local (opcional)", required=False, max_length=50)
    if request.method == "POST" and form.is_valid():
        master = form.cleaned_data["master"]
        product = Product(
            company=store.company,
            name=master.name, description=master.description, barcode=master.barcode, model=master.model,
            unit=master.unit, sku=form.cleaned_data["sku"],
        )
        product._automatic_code = not product.sku
        try:
            with transaction.atomic():
                actor, store = lock_group_purchase_scope(request.user, store.company_id, store.pk, group.pk)
                if not group_registration_stores(actor, group.pk).filter(pk=store.pk).exists():
                    raise PermissionDenied
                incorporate_local_product(actor, store.company_id, store.pk, product, master_id=master.pk)
        except (ValidationError, ValueError) as exc:
            form.add_error(None, exc)
        except IntegrityError:
            form.add_error(None, "El SKU ya existe en la empresa compradora.")
        else:
            return redirect("purchases:group_register", store_id=store.pk, mode=mode)
    return render(request, "purchases/group_purchase_setup.html", {
        "store": store, "mode": mode, "form": form, "title": "Incorporar desde el catálogo maestro",
    })


def _original_context(request, pk, *, group):
    if group:
        group_id = _group(request).pk
        documents = group_purchase_documents(group_purchase_stores(request.user, group_id))
        document = get_object_or_404(documents.select_related("store__company"), pk=pk)
    else:
        group_id = None
        if _require_permission(request, "read"):
            raise Http404
        document = _document_or_404(request, pk)
    return group_id, document


def _original_route(group, action):
    return f"purchases:{'group_' if group else ''}original_{action}"


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def purchase_originals(request, pk, group=False):
    group_id, document = _original_context(request, pk, group=group)
    access = {action: original_allowed(request.user, document.store, action, group_id=group_id)
              for action in ("read", "create", "manage")}
    if not any(access.values()):
        raise Http404
    form = OriginalUploadForm(request.POST or None, request.FILES or None)
    if not access["manage"]:
        form.fields.pop("replace")
    if request.method == "POST" and form.is_valid():
        if not access["create"] or (request.POST.get("replace") and not access["manage"]):
            raise PermissionDenied
        try:
            with original_write() as stored:
                actor, store = lock_group_purchase_scope(request.user, document.company_id, document.store_id, group_id)
                replacing = form.cleaned_data.get("replace", False)
                if not original_allowed(actor, store, "create", group_id=group_id) or (
                    replacing and not original_allowed(actor, store, "manage", group_id=group_id)
                ):
                    raise PermissionDenied
                locked = PurchaseDocument.objects.select_for_update().get(pk=pk, company_id=store.company_id, store=store)
                add_original(locked, form.cleaned_data["kind"], form.cleaned_data["file"], actor, stored, replace=replacing)
        except (ValueError, ValidationError) as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, "Original guardado.")
            return redirect(_original_route(group, "list"), pk=pk)
    return render(request, "purchases/purchase_originals.html", {
        "document": document, "access": access, "form": form,
        "attachments": document.originals.filter(removed_at__isnull=True) if access["read"] or access["manage"] else (),
        "download_url": _original_route(group, "download"), "remove_url": _original_route(group, "remove"),
        "detail_url": reverse("purchases:group_purchase_detail" if group else "purchases:document_detail", args=[pk]),
    })


@login_required
@require_safe
@never_cache
def purchase_original_download(request, pk, attachment_id, group=False):
    group_id, document = _original_context(request, pk, group=group)
    if not original_allowed(request.user, document.store, "read", group_id=group_id):
        raise Http404
    attachment = get_object_or_404(document.originals, pk=attachment_id, removed_at__isnull=True)
    try:
        storage, key = storage_for_key(attachment.storage_key)
        stream = storage.open(key, "rb")
    except FileNotFoundError:
        raise Http404 from None
    response = FileResponse(stream, as_attachment=True, filename=attachment.original_name, content_type=attachment.content_type)
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "sandbox; default-src 'none'"
    return response


@login_required
@require_POST
@never_cache
@transaction.atomic
def purchase_original_remove(request, pk, attachment_id, group=False):
    group_id, document = _original_context(request, pk, group=group)
    actor, store = lock_group_purchase_scope(request.user, document.company_id, document.store_id, group_id)
    if not original_allowed(actor, store, "manage", group_id=group_id):
        raise PermissionDenied
    document = get_object_or_404(PurchaseDocument.objects.select_for_update(), pk=pk, store=store, company_id=store.company_id)
    attachment = get_object_or_404(document.originals, pk=attachment_id, removed_at__isnull=True)
    remove_original(attachment, actor)
    messages.success(request, "Original retirado.")
    return redirect(_original_route(group, "list"), pk=pk)
