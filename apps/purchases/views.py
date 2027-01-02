from decimal import Decimal
from botocore.exceptions import BotoCoreError, ClientError

from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError
from django.db.models import Q, Sum
from django.http import Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.cache import never_cache

from apps.companies.models import CompanyOperationalSettings, Store
from apps.core.amount_words import amount_to_spanish_words
from apps.core.models import AuditLog
from apps.core.currency import currency_symbol
from apps.core.list_filters import read_list_filters, sort_queryset
from apps.inventory.models import Category, Movement, MovementStatus, MovementType, Product, Unit
from apps.inventory.pricing import tax_rate_for_company
from apps.partners.models import Supplier
from apps.sales.models import MeansOfPayment
from apps.treasury.models import BankAccount, TreasuryFund
from apps.treasury.services import TreasuryDomainError
from apps.users.permissions import user_has_company_permission

from .forms import (
    PurchaseCategoryForm, PurchaseDocumentForm, PurchaseDocumentReceiptLinkForm, PurchaseDocumentLineFormSet, PurchaseExpenseLineFormSet,
    PurchaseOrderForm, PurchaseOrderLineFormSet, PurchaseReceiptForm, PurchaseReceiptLineFormSet,
    SupplierPaymentEditForm, SupplierPaymentForm, SupplierAdvanceForm, SupplierAdvanceAllocationForm,
    PurchaseInstallmentFormSet,
    PurchaseLandedCostAllocationFormSet, PurchaseLandedCostForm,
)
from .models import (
    PurchaseCategory, PurchaseDocument, PurchaseDocumentLine, PurchaseDocumentStatus,
    PurchaseMode, PurchaseOrder, PurchaseOrderStatus, PurchasePaymentStatus, PurchaseReceipt, SupplierPayment,
    PurchaseAttachmentKind, PurchaseLandedCost,
)
from .order_services import (
    approve_purchase_order, cancel_purchase_order, create_purchase_order, update_purchase_order,
)
from .navigation import document_list_url
from .receipt_services import cancel_purchase_receipt, received_quantities, register_purchase_receipt
from .payment_terms import purchase_payment_terms_config
from .payment_services import (
    cancel_supplier_payment, document_payment_summary, installment_paid_amount, installment_reserved_amount,
    register_supplier_payment, replace_installment_schedule, apply_supplier_advance,
    apply_legacy_voucher, reverse_advance_application,
    update_supplier_payment_details,
)
from .landed_cost_services import (
    allocate_landed_cost, cancel_landed_cost, document_landed_cost_summary,
)
from .selectors import (
    get_purchase_analytics, get_purchase_document, get_purchase_price_comparison,
    get_purchase_price_history,
    search_purchase_documents,
)
from .services import (
    cancel_purchase_document,
    create_purchase_document_draft,
    delete_purchase_document_draft,
    register_purchase_document,
    reconcile_purchase_document_receipts,
    update_purchase_document_draft,
)


PURCHASE_DOCUMENT_SORTS = {
    "created": "created_at",
    "issue_date": ("issue_date", "created_at"),
    "due_date": "due_date",
    "series": ("series", "number"),
    "number": ("number", "series"),
    "supplier": "supplier_name",
    "total": "total",
    "payment_method": "payment_method__name",
    "payment_status": "payment_status",
    "last_payment": "last_payment_date",
    "balance": "payment_balance",
    "status": "document_status",
}

PURCHASE_ORDER_SORTS = {
    "number": "order_number",
    "supplier": "supplier__name",
    "date": ("order_date", "created_at"),
    "expected_date": "expected_date",
    "status": "status",
    "total": "total",
}


def _ids(request):
    company_id = getattr(request, "active_company_id", None) or request.session.get("active_company_id")
    store_id = getattr(request, "active_store_id", None) or request.session.get("active_store_id")
    return company_id, store_id


def _require_permission(request, action):
    if not request.user.is_authenticated:
        return redirect("login")
    company_id, store_id = _ids(request)
    if not user_has_company_permission(
        request.user,
        company_id,
        f"{action}.purchases.documents",
        store_id,
    ):
        return HttpResponseForbidden("No tienes permiso para realizar esta accion sobre compras.")
    return None


def _require_category_settings_permission(request):
    if request.user.is_authenticated and request.user.is_staff:
        return None
    return _require_permission(request, "manage")


def _permission_context(request):
    company_id, store_id = _ids(request)
    return {
        "can_manage_purchase_documents": user_has_company_permission(
            request.user, company_id, "manage.purchases.documents", store_id
        ),
        "can_authorize_purchase_documents": user_has_company_permission(
            request.user, company_id, "authorize.purchases.documents", store_id
        ),
    }


def _active_scope(request):
    company_id, store_id = _ids(request)
    if not company_id or not store_id:
        raise Http404("Debe seleccionar una empresa y sucursal.")
    try:
        store = Store.objects.get(pk=store_id, company_id=company_id, active=True)
    except (Store.DoesNotExist, ValueError):
        raise Http404("La sucursal activa no es valida.")
    return company_id, store


def _document_or_404(request, pk):
    company_id, store = _active_scope(request)
    try:
        return get_purchase_document(company_id, store.pk, pk)
    except (ObjectDoesNotExist, ValueError):
        raise Http404


def _linked_receipt_movements(document):
    return (
        Movement.objects.filter(
            details__purchase_receipt_matches__purchase_document_line__purchase_document=document
        )
        .select_related("warehouse", "supplier", "document_type")
        .annotate(
            reconciled_quantity=Sum(
                "details__purchase_receipt_matches__stock_quantity",
                filter=Q(
                    details__purchase_receipt_matches__purchase_document_line__purchase_document=document
                ),
            )
        )
        .order_by("-date")
    )


def _lines(formset, *, update_purchase_prices=None):
    lines = []
    for form in formset:
        if (
            not form.cleaned_data
            or form.cleaned_data.get("DELETE")
            or not (form.cleaned_data.get("product") or form.cleaned_data.get("purchase_category"))
        ):
            continue
        line = form.cleaned_data.copy()
        if update_purchase_prices is not None and line.get("product"):
            line["update_purchase_price"] = update_purchase_prices
        lines.append(line)
    return lines


def _initial_lines(document):
    return [
        {
            "product": line.product_id,
            "product_name": (
                f"{line.product.sku} | {line.product.name}"
                if line.product_id and line.product.sku
                else (line.product.name if line.product_id else "")
            ),
            "purchase_category": line.purchase_category_id,
            "description": line.description,
            "unit": line.unit_id,
            "quantity": line.quantity,
            "unit_price": line.unit_price,
            "discount_amount": line.discount_amount,
            "tax_type": line.tax_type,
            "igv_rate": line.igv_rate,
            "update_purchase_price": line.update_purchase_price,
            "memo": line.memo,
        }
        for line in document.lines.all()
    ]


def _prepare_line_forms(formset, company_id):
    for line_form in formset.forms:
        product_id = (
            line_form.data.get(line_form.add_prefix("product"))
            if line_form.is_bound else line_form.initial.get("product")
        )
        if not product_id:
            continue
        product = Product.objects.filter(pk=product_id, company_id=company_id).select_related("unit").prefetch_related("unit_conversions__unit").first()
        if not product:
            continue
        conversions = list(product.unit_conversions.filter(active=True))
        if not any(str(conversion.unit_id) == str(product.unit_id) for conversion in conversions):
            conversions.insert(0, {
                "unit_id": product.unit_id,
                "unit": product.unit,
                "conversion_factor": 1,
                "purchase_price": None,
            })
        line_form.initial.update({
            "product_name": (
                f"{product.sku} | {product.name}" if product.sku else product.name
            ),
            "product_unit_id": line_form.data.get(line_form.add_prefix("unit")) if line_form.is_bound else line_form.initial.get("unit") or product.unit_id,
            "product_unit": product.unit.code,
            "base_unit_id": product.unit_id,
            "base_unit_code": product.unit.code,
            "product_units": conversions,
        })


def _form_context(form, formset, company_id, title, document=None):
    _prepare_line_forms(formset, company_id)
    supplier_id = form["supplier"].value()
    selected_supplier = Supplier.objects.filter(pk=supplier_id, company_id=company_id).first() if supplier_id else None
    operational_settings = CompanyOperationalSettings.objects.filter(company_id=company_id).first()
    return {
        "form": form,
        "formset": formset,
        "title": title,
        "purchase_document": document,
        "selected_supplier": selected_supplier,
        "units": Unit.objects.all().order_by("code"),
        "product_categories": Category.objects.filter(
            company_id=company_id, active=True
        ).order_by("name"),
        "operational_settings": operational_settings or CompanyOperationalSettings(company_id=company_id),
        "payment_methods": purchase_payment_terms_config(form),
        "price_decimal_places": operational_settings.price_decimal_places if operational_settings else 2,
        "default_igv_rate": tax_rate_for_company(company_id),
    }


def purchase_document_list(request):
    denied = _require_permission(request, "read")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    common_filters = read_list_filters(request)
    query = common_filters["q"]
    status = common_filters["status"]
    date_from_text = common_filters["date_from"]
    date_to_text = common_filters["date_to"]
    created_from_text = common_filters["created_from"]
    created_to_text = common_filters["created_to"]
    number = common_filters["number"]
    series = common_filters["series"]
    supplier = common_filters["party"]
    payment_status = request.GET.get("payment_status", "")
    total_min_text = common_filters["total_min"]
    total_max_text = common_filters["total_max"]

    qs = search_purchase_documents(
        company_id,
        store.pk,
        query or None,
        status or None,
        date_from=common_filters["date_from_value"],
        date_to=common_filters["date_to_value"],
        created_from=common_filters["created_from_value"],
        created_to=common_filters["created_to_value"],
        number=number or None,
        series=series or None,
        supplier=supplier or None,
        supplier_id=common_filters["supplier_id_value"],
        payment_status=payment_status or None,
        total_min=common_filters["total_min_value"],
        total_max=common_filters["total_max_value"],
    )
    if request.GET.get("pending_receipt") == "1":
        from .selectors import pending_receipt_lines
        qs = qs.filter(
            mode=PurchaseMode.OPERATIONAL, document_status=PurchaseDocumentStatus.REGISTERED,
            pk__in=pending_receipt_lines().values("purchase_document_id"),
        )
    qs, table_sort = sort_queryset(
        request, qs, PURCHASE_DOCUMENT_SORTS, default=("issue_date", "desc")
    )
    filtered_totals = list(
        PurchaseDocument.objects.filter(pk__in=qs.order_by().values("pk"), mode=PurchaseMode.OPERATIONAL)
        .exclude(document_status=PurchaseDocumentStatus.CANCELLED)
        .values("currency")
        .annotate(amount=Sum("total"))
        .order_by("currency")
    )
    page = Paginator(qs, 80).get_page(request.GET.get("page"))
    selected_filter_supplier = Supplier.objects.filter(
        pk=common_filters["supplier_id_value"], company_id=company_id
    ).first() if common_filters["supplier_id_value"] else None
    query_params = request.GET.copy()
    query_params.pop("page", None)
    return render(request, "purchases/document_list.html", {
        "page_obj": page,
        "table_sort": table_sort,
        "q": query,
        "status": status,
        "date_from": date_from_text,
        "date_to": date_to_text,
        "created_from": created_from_text,
        "created_to": created_to_text,
        "number": number,
        "series": series,
        "supplier": supplier,
        "selected_filter_supplier": selected_filter_supplier,
        "payment_status": payment_status,
        "total_min": total_min_text,
        "total_max": total_max_text,
        "filtered_totals": filtered_totals,
        "pagination_query": query_params.urlencode(),
        "status_choices": PurchaseDocumentStatus.choices,
        "payment_status_choices": PurchasePaymentStatus.choices,
        "advanced_filters_active": any((
            created_from_text, created_to_text, number, series, supplier,
            common_filters["supplier_id"],
            payment_status, total_min_text, total_max_text, status,
        )),
        "list_filters": {
            **common_filters,
            "party": supplier,
            "advanced_filters_active": any((
                created_from_text, created_to_text, number, series, supplier,
                common_filters["supplier_id"],
                payment_status, total_min_text, total_max_text, status,
            )),
        },
        "filter_search_placeholder": "Proveedor, RUC, serie o número",
        "filter_date_label": "Fechas de emisión",
        "filter_collapse_id": "purchaseAdvancedFilters",
        "filter_advanced_template": "purchases/partials/document_list_filters.html",
        "filter_reset_url": reverse("purchases:document_list"),
        "payment_means": MeansOfPayment.objects.filter(
            company_id=company_id, active=True
        ).order_by("name"),
        "payment_drawer_form": SupplierPaymentForm(company_id=company_id, store_id=store.pk, allow_drawer=True),
        "payment_funds": TreasuryFund.objects.filter(company_id=company_id, store=store, active=True),
        "payment_bank_accounts": BankAccount.objects.filter(company_id=company_id, active=True, use_for_payments=True),
        "quick_payment_number": f"PAG-{SupplierPayment.objects.filter(company_id=company_id).count() + 1:06d}",
        "quick_payment_date": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
        "quick_payment_sources": (
            ("BANK", "Cuenta bancaria", "building-bank"),
            ("CASH", "Fondo de efectivo", "cash"),
            ("DRAWER", "Gaveta POS", "cash-register"),
            ("DRAWER_EXISTING", "Adelanto", "receipt"),
        ),
        **_permission_context(request),
    })


@require_GET
def purchase_receipt_movements_api(request):
    """Ingresos confirmados disponibles para poblar una factura del proveedor."""
    denied = _require_permission(request, "read")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    supplier_id = request.GET.get("supplier")
    if not supplier_id:
        return JsonResponse({"movements": []})
    linked_movement_ids = []
    document_id = request.GET.get("document")
    if document_id:
        linked_movement_ids = PurchaseDocumentLine.objects.filter(
            purchase_document_id=document_id,
            purchase_document__company_id=company_id,
            purchase_document__store_id=store.pk,
            receipt_matches__isnull=False,
        ).values_list("receipt_matches__movement_detail__movement_id", flat=True)
    movements = (
        Movement.objects.filter(
            store_id=store.pk, supplier_id=supplier_id,
            type=MovementType.ENTRY, status=MovementStatus.CONFIRMED,
            purchase_document__isnull=True,
        )
        .filter(Q(details__purchase_receipt_matches__isnull=True) | Q(pk__in=linked_movement_ids))
        .prefetch_related("details__product__unit_conversions__unit", "details__unit")
        .order_by("-date")
        .distinct()
    )
    payload = []
    for movement in movements:
        details = []
        for detail in movement.details.all():
            product = detail.product
            conversions = list(product.unit_conversions.filter(active=True))
            if not any(conversion.unit_id == product.unit_id for conversion in conversions):
                conversions.insert(0, None)
            units = [
                {
                    "id": str(product.unit_id if conversion is None else conversion.unit_id),
                    "code": product.unit.code if conversion is None else conversion.unit.code,
                    "name": product.unit.name if conversion is None else conversion.unit.name,
                    "factor": 1 if conversion is None else str(conversion.conversion_factor),
                    "purchase_price": None if conversion is None else str(conversion.purchase_price or ""),
                }
                for conversion in conversions
            ]
            details.append({
                "id": str(detail.pk),
                "product": {
                    "id": str(product.pk), "name": product.name, "sku": product.sku,
                    "barcode": product.barcode,
                    "unit_id": str(product.unit_id), "unit": product.unit.code,
                    "price_purchase": str(product.price_purchase), "units": units,
                },
                "quantity": str(detail.quantity), "unit_id": str(detail.unit_id),
                "unit_price": str(detail.unit_price),
            })
        payload.append({
            "id": str(movement.pk), "number": movement.number or "Sin número",
            "reference": movement.reference_doc, "date": movement.date.strftime("%d/%m/%Y %H:%M"),
            "warehouse": str(movement.warehouse), "warehouse_id": str(movement.warehouse_id or ""),
            "details": details,
        })
    return JsonResponse({"movements": payload})


def purchase_category_create(request):
    denied = _require_category_settings_permission(request)
    if denied:
        return denied
    company_id, _ = _active_scope(request)
    form = PurchaseCategoryForm(request.POST or None, company_id=company_id)
    if request.method == "POST" and form.is_valid():
        category = form.save(commit=False)
        category.company_id = company_id
        category.save()
        messages.success(request, "Categoria de gasto creada.")
        return redirect(f"{reverse('users:configuracion')}?item=categorias_gasto")
    return render(request, "purchases/expense_category_form.html", {"form": form, "title": "Nueva categoria de gasto"})


def purchase_category_update(request, pk):
    denied = _require_category_settings_permission(request)
    if denied:
        return denied
    company_id, _ = _active_scope(request)
    category = PurchaseCategory.objects.filter(pk=pk, company_id=company_id).first()
    if not category:
        raise Http404
    form = PurchaseCategoryForm(request.POST or None, instance=category, company_id=company_id)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Categoria de gasto actualizada.")
        return redirect(f"{reverse('users:configuracion')}?item=categorias_gasto")
    return render(request, "purchases/expense_category_form.html", {"form": form, "title": "Editar categoria de gasto"})


@require_POST
def purchase_category_toggle(request, pk):
    denied = _require_category_settings_permission(request)
    if denied:
        return denied
    company_id, _ = _active_scope(request)
    category = PurchaseCategory.objects.filter(pk=pk, company_id=company_id).first()
    if not category:
        raise Http404
    category.active = not category.active
    category.save(update_fields=("active", "updated_at"))
    messages.success(request, f"Categoria {'activada' if category.active else 'desactivada'}.")
    return redirect(f"{reverse('users:configuracion')}?item=categorias_gasto")


def purchase_category_delete(request, pk):
    denied = _require_category_settings_permission(request)
    if denied:
        return denied
    company_id, _ = _active_scope(request)
    category = PurchaseCategory.objects.filter(pk=pk, company_id=company_id).first()
    if not category:
        raise Http404
    if request.method == "POST":
        if category.document_lines.exists() or category.order_lines.exists():
            messages.error(request, "La categoria esta en uso; puede desactivarla, pero no eliminarla.")
        else:
            category.delete()
            messages.success(request, "Categoria de gasto eliminada.")
        return redirect(f"{reverse('users:configuracion')}?item=categorias_gasto")
    return render(request, "purchases/expense_category_confirm_delete.html", {"object": category})


def _purchase_original_uploads(request):
    return [(kind, request.FILES.get(field)) for kind, field in (
        ("PDF", "original_pdf"), ("XML", "original_xml"), ("CDR", "original_cdr"), ("IMG", "original_image"),
    ) if request.FILES.get(field)]


def purchase_document_create(request):
    denied = _require_permission(request, "manage")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    settings = CompanyOperationalSettings.objects.filter(company_id=company_id).first()
    initial = {"issue_date": timezone.localdate()}
    if settings:
        initial.update(
            supplier=settings.default_supplier_id,
            document_type=settings.default_purchase_document_type_id,
            payment_method=settings.default_purchase_payment_method_id,
        )
    form = PurchaseDocumentForm(
        request.POST or None,
        company_id=company_id,
        store_id=store.pk,
        initial=initial,
    )
    default_igv_rate = tax_rate_for_company(company_id)
    formset = PurchaseDocumentLineFormSet(
        request.POST or None, prefix="lines",
        form_kwargs={"company_id": company_id, "default_igv_rate": default_igv_rate},
    )
    from .group_registration import original_allowed
    from .originals import add_original, original_write
    uploads = _purchase_original_uploads(request)
    can_upload_originals = original_allowed(request.user, store, "create")
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        try:
            if uploads and not can_upload_originals:
                raise ValueError("No tienes permiso para subir originales de compra en esta sucursal.")
            with original_write() as stored:
                document = create_purchase_document_draft(
                    company_id=company_id,
                    store=store,
                    supplier=form.cleaned_data["supplier"],
                    purchase_order=form.cleaned_data.get("purchase_order"),
                    document_type=form.cleaned_data["document_type"],
                    lines=_lines(
                        formset,
                        update_purchase_prices=form.cleaned_data.get("update_purchase_prices", True),
                    ),
                    created_by=request.user,
                    series=form.cleaned_data["series"],
                    number=form.cleaned_data["number"],
                    issue_date=form.cleaned_data["issue_date"],
                    due_date=form.cleaned_data.get("due_date"),
                    payment_method=form.cleaned_data.get("payment_method"),
                    currency=form.cleaned_data["currency"],
                    exchange_rate=form.cleaned_data["exchange_rate"],
                    register_inventory_movement=form.cleaned_data.get("register_inventory_movement", False),
                    receipt_movements=form.cleaned_data.get("receipt_movements"),
                    warehouse=form.cleaned_data.get("warehouse"),
                    inventory_receipt_date=form.cleaned_data.get("inventory_receipt_date"),
                    global_discount_amount=form.cleaned_data.get("global_discount_amount") or Decimal("0"),
                    global_discount_before_tax=form.cleaned_data.get("global_discount_before_tax", False),
                    notes=form.cleaned_data.get("notes", ""),
                    internal_reference=form.cleaned_data.get("internal_reference", ""),
                )
                for kind, upload in uploads:
                    add_original(document, kind, upload, request.user, stored)
        except IntegrityError:
            form.add_error(None, "Ya existe un documento con el mismo proveedor, tipo, serie y numero.")
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
        except ValueError as exc:
            form.add_error(None, str(exc))
        except (BotoCoreError, ClientError, OSError):
            form.add_error(None, "No se pudieron guardar los archivos. Verifica el almacenamiento y vuelve a intentarlo.")
        else:
            messages.success(request, "Documento de compra creado correctamente.")
            return redirect(document_list_url(request) or "purchases:document_list")
    context = _form_context(form, formset, company_id, "Nuevo documento de compra")
    context["can_upload_originals"] = can_upload_originals
    return render(request, "purchases/document_form.html", context)


def _expense_initial_lines(document):
    return [{
        "purchase_category": line.purchase_category_id,
        "description": line.description,
        "quantity": line.quantity,
        "unit_price": line.unit_price,
        "discount_amount": line.discount_amount,
        "tax_type": line.tax_type,
        "igv_rate": line.igv_rate,
        "memo": line.memo,
    } for line in document.lines.all()]


def _expense_context(form, formset, company_id, title, document=None):
    supplier_id = form["supplier"].value()
    return {
        "form": form,
        "formset": formset,
        "title": title,
        "purchase_document": document,
        "payment_methods": purchase_payment_terms_config(form),
        "selected_supplier": Supplier.objects.filter(
            pk=supplier_id, company_id=company_id
        ).first() if supplier_id else None,
    }


def purchase_expense_create(request):
    denied = _require_permission(request, "manage")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    settings = CompanyOperationalSettings.objects.filter(company_id=company_id).first()
    initial = {"issue_date": timezone.localdate()}
    if settings:
        initial.update(
            supplier=settings.default_supplier_id,
            document_type=settings.default_purchase_document_type_id,
            payment_method=settings.default_purchase_payment_method_id,
        )
    form = PurchaseDocumentForm(
        request.POST or None, company_id=company_id, store_id=store.pk,
        initial=initial,
    )
    default_igv_rate = tax_rate_for_company(company_id)
    formset = PurchaseExpenseLineFormSet(
        request.POST or None, prefix="lines",
        form_kwargs={"company_id": company_id, "default_igv_rate": default_igv_rate},
    )
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        try:
            document = create_purchase_document_draft(
                company_id=company_id, store=store,
                supplier=form.cleaned_data["supplier"], document_type=form.cleaned_data["document_type"],
                lines=_lines(formset), created_by=request.user,
                series=form.cleaned_data["series"], number=form.cleaned_data["number"],
                issue_date=form.cleaned_data["issue_date"], due_date=form.cleaned_data.get("due_date"),
                payment_method=form.cleaned_data.get("payment_method"),
                currency=form.cleaned_data["currency"], exchange_rate=form.cleaned_data["exchange_rate"],
                purchase_order=None, register_inventory_movement=False, warehouse=None,
                global_discount_amount=form.cleaned_data.get("global_discount_amount") or Decimal("0"),
                global_discount_before_tax=form.cleaned_data.get("global_discount_before_tax", False),
                notes=form.cleaned_data.get("notes", ""),
                internal_reference=form.cleaned_data.get("internal_reference", ""),
            )
        except (ValidationError, ValueError) as exc:
            form.add_error(None, "; ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc))
        except IntegrityError:
            form.add_error(None, "Ya existe un documento con el mismo proveedor, tipo, serie y numero.")
        else:
            messages.success(request, "Gasto creado correctamente.")
            return redirect(document_list_url(request) or reverse("purchases:document_detail", args=[document.pk]))
    return render(request, "purchases/expense_form.html", _expense_context(
        form, formset, company_id, "Nuevo gasto o servicio"
    ))


def purchase_expense_edit(request, pk):
    denied = _require_permission(request, "manage")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    document = _document_or_404(request, pk)
    if document.document_status != PurchaseDocumentStatus.DRAFT or not document.is_expense:
        raise Http404
    form = PurchaseDocumentForm(
        request.POST or None, instance=document, company_id=company_id, store_id=store.pk
    )
    formset = PurchaseExpenseLineFormSet(
        request.POST or None, prefix="lines", form_kwargs={"company_id": company_id},
        initial=None if request.method == "POST" else _expense_initial_lines(document),
    )
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        try:
            document = update_purchase_document_draft(
                document.pk, company_id=company_id, store=store,
                supplier=form.cleaned_data["supplier"], document_type=form.cleaned_data["document_type"],
                lines=_lines(formset), updated_by=request.user,
                series=form.cleaned_data["series"], number=form.cleaned_data["number"],
                issue_date=form.cleaned_data["issue_date"], due_date=form.cleaned_data.get("due_date"),
                payment_method=form.cleaned_data.get("payment_method"),
                currency=form.cleaned_data["currency"], exchange_rate=form.cleaned_data["exchange_rate"],
                purchase_order=None, register_inventory_movement=False, warehouse=None,
                global_discount_amount=form.cleaned_data.get("global_discount_amount") or Decimal("0"),
                global_discount_before_tax=form.cleaned_data.get("global_discount_before_tax", False),
                notes=form.cleaned_data.get("notes", ""),
                internal_reference=form.cleaned_data.get("internal_reference", ""),
            )
        except (ValidationError, ValueError) as exc:
            form.add_error(None, "; ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc))
        except IntegrityError:
            form.add_error(None, "Ya existe un documento con el mismo proveedor, tipo, serie y numero.")
        else:
            messages.success(request, "Gasto actualizado correctamente.")
            return redirect(document_list_url(request) or reverse("purchases:document_detail", args=[document.pk]))
    return render(request, "purchases/expense_form.html", _expense_context(
        form, formset, company_id, "Editar gasto o servicio", document
    ))


def purchase_document_edit(request, pk):
    denied = _require_permission(request, "manage")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    document = _document_or_404(request, pk)
    if document.is_expense:
        return redirect("purchases:expense_edit", pk=document.pk)
    if document.document_status != PurchaseDocumentStatus.DRAFT:
        messages.error(request, "Solo se pueden editar documentos en borrador.")
        return redirect(document_list_url(request) or reverse("purchases:document_detail", args=[document.pk]))
    form = PurchaseDocumentForm(
        request.POST or None,
        instance=document,
        company_id=company_id,
        store_id=store.pk,
    )
    formset = PurchaseDocumentLineFormSet(
        request.POST or None,
        prefix="lines",
        initial=None if request.method == "POST" else _initial_lines(document),
        form_kwargs={
            "company_id": company_id,
            "default_igv_rate": tax_rate_for_company(company_id),
        },
    )
    from .group_registration import original_allowed
    from .originals import add_original, original_write

    uploads = _purchase_original_uploads(request)
    can_upload_originals = original_allowed(request.user, store, "create")
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        try:
            if uploads and not can_upload_originals:
                raise ValueError("No tienes permiso para subir originales de compra en esta sucursal.")
            with original_write() as stored:
                updated = update_purchase_document_draft(
                    document.pk,
                    company_id=company_id,
                    store=store,
                    supplier=form.cleaned_data["supplier"],
                    purchase_order=form.cleaned_data.get("purchase_order"),
                    document_type=form.cleaned_data["document_type"],
                    lines=_lines(
                        formset,
                        update_purchase_prices=form.cleaned_data.get("update_purchase_prices", True),
                    ),
                    updated_by=request.user,
                    series=form.cleaned_data["series"],
                    number=form.cleaned_data["number"],
                    issue_date=form.cleaned_data["issue_date"],
                    due_date=form.cleaned_data.get("due_date"),
                    payment_method=form.cleaned_data.get("payment_method"),
                    currency=form.cleaned_data["currency"],
                    exchange_rate=form.cleaned_data["exchange_rate"],
                    register_inventory_movement=form.cleaned_data.get("register_inventory_movement", False),
                    receipt_movements=form.cleaned_data.get("receipt_movements"),
                    warehouse=form.cleaned_data.get("warehouse"),
                    inventory_receipt_date=form.cleaned_data.get("inventory_receipt_date"),
                    global_discount_amount=form.cleaned_data.get("global_discount_amount") or Decimal("0"),
                    global_discount_before_tax=form.cleaned_data.get("global_discount_before_tax", False),
                    notes=form.cleaned_data.get("notes", ""),
                    internal_reference=form.cleaned_data.get("internal_reference", ""),
                )
                for kind, upload in uploads:
                    add_original(updated, kind, upload, request.user, stored)
        except IntegrityError:
            form.add_error(None, "Ya existe un documento con el mismo proveedor, tipo, serie y numero.")
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
        except ValueError as exc:
            form.add_error(None, str(exc))
        except (BotoCoreError, ClientError, OSError):
            form.add_error(None, "No se pudo acceder a los originales. Verifica el almacenamiento y vuelve a intentarlo.")
        else:
            messages.success(request, "Documento de compra actualizado.")
            return redirect(document_list_url(request) or reverse("purchases:document_detail", args=[document.pk]))
    context = _form_context(form, formset, company_id, "Editar documento de compra", document)
    context["can_upload_originals"] = can_upload_originals
    return render(request, "purchases/document_form.html", context)


def _document_payment_context(document):
    payments = list(
        SupplierPayment.objects.filter(
            allocations__installment__purchase_document=document
        )
        .select_related("means_of_payment", "bank_movement__account__bank", "cash_movement__fund", "drawer_movement__cash_session__register")
        .prefetch_related("allocations__installment")
        .distinct()
    )
    installment_rows = []
    for installment in document.installments.order_by("due_date", "sequence"):
        paid = installment_paid_amount(installment)
        installment_rows.append({
            "installment": installment,
            "paid": paid,
            "balance": max(installment.amount - paid, Decimal("0")),
        })
    return {
        "payment_summary": document_payment_summary(document),
        "payment_total_in_words": amount_to_spanish_words(
            document.total, document.currency
        ),
        "supplier_payments": payments,
        "installment_rows": installment_rows,
    }


def _purchase_originals_context(request, document):
    from .group_registration import original_allowed

    can_read = original_allowed(request.user, document.store, "read")
    can_create = original_allowed(request.user, document.store, "create")
    can_manage = original_allowed(request.user, document.store, "manage")
    attachments = {}
    if can_read:
        attachments = {
            attachment.kind: attachment
            for attachment in document.originals.filter(removed_at__isnull=True)
        }
    return {
        "can_access_originals": can_read or can_create or can_manage,
        "can_read_originals": can_read,
        "can_manage_originals": can_manage,
        "can_create_originals": can_create and document.document_status in (
            PurchaseDocumentStatus.DRAFT, PurchaseDocumentStatus.REGISTERED,
        ),
        "original_count": len(attachments),
        "original_slots": [(label, attachments.get(kind)) for kind, label in PurchaseAttachmentKind.choices] if can_read else (),
    }


@never_cache
def purchase_document_detail(request, pk):
    denied = _require_permission(request, "read")
    if denied:
        return denied
    document = _document_or_404(request, pk)
    payment_context = _document_payment_context(document)
    payment_ids = [str(payment.pk) for payment in payment_context["supplier_payments"]]
    audit_logs = AuditLog.objects.filter(
        Q(entity="PurchaseDocument", entity_id=str(document.pk))
        | Q(entity="SupplierPayment", entity_id__in=payment_ids)
    ).select_related("user")
    landed_summary = document_landed_cost_summary(document)
    landed_rows = []
    for line in document.lines.all():
        allocated = landed_summary["by_line"].get(line.pk, 0)
        landed_rows.append({
            "line": line, "allocated": allocated,
            "acquired_unit_cost": line.unit_price + (allocated / line.quantity if line.quantity else 0),
        })
    linked_receipt_movements = _linked_receipt_movements(document)
    return render(request, "purchases/document_detail.html", {
        "purchase_document": document,
        "audit_logs": audit_logs,
        "landed_cost_summary": landed_summary, "landed_rows": landed_rows,
        "linked_receipt_movements": linked_receipt_movements,
        "receipt_link_form": PurchaseDocumentReceiptLinkForm(document=document),
        **_purchase_originals_context(request, document),
        **payment_context,
        **_permission_context(request),
    })


@require_POST
def purchase_document_reconcile_receipts(request, pk):
    denied = _require_permission(request, "manage")
    if denied:
        return denied
    company_id, _ = _active_scope(request)
    document = _document_or_404(request, pk)
    form = PurchaseDocumentReceiptLinkForm(request.POST, document=document)
    if form.is_valid():
        selected_receipts = (
            [] if request.POST.get("clear_receipts")
            else form.cleaned_data["receipt_movements"]
        )
        try:
            reconcile_purchase_document_receipts(
                document.pk,
                company_id=company_id,
                receipt_movements=selected_receipts,
                reconciled_by=request.user,
            )
        except ValueError as exc:
            messages.error(request, str(exc))
        else:
            if selected_receipts:
                messages.success(request, "Recepción conciliada con la factura.")
            else:
                messages.success(request, "Se retiraron las recepciones vinculadas a la factura.")
    else:
        messages.error(request, "No se pudo actualizar la conciliación de recepciones.")
    return redirect("purchases:document_detail", pk=document.pk)


@require_GET
@never_cache
def purchase_document_preview(request, pk):
    """Fragmento de detalle para la vista rápida del listado."""
    denied = _require_permission(request, "read")
    if denied:
        return denied
    document = _document_or_404(request, pk)
    linked_receipt_movements = _linked_receipt_movements(document)
    return render(request, "purchases/partials/document_preview_content.html", {
        "purchase_document": document,
        "linked_receipt_movements": linked_receipt_movements,
        **_purchase_originals_context(request, document),
        **_document_payment_context(document),
        **_permission_context(request),
    })


@require_POST
def purchase_document_register(request, pk):
    denied = _require_permission(request, "authorize")
    if denied:
        return denied
    company_id, _ = _active_scope(request)
    document = _document_or_404(request, pk)
    try:
        register_purchase_document(document.pk, company_id=company_id, registered_by=request.user)
        messages.success(request, "Documento de compra registrado correctamente.")
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect(document_list_url(request) or "purchases:document_list")


@require_POST
def purchase_document_cancel(request, pk):
    denied = _require_permission(request, "authorize")
    if denied:
        return denied
    company_id, _ = _active_scope(request)
    document = _document_or_404(request, pk)
    try:
        cancel_purchase_document(document.pk, company_id=company_id, cancelled_by=request.user)
        messages.success(request, "Documento de compra cancelado.")
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect(document_list_url(request) or reverse("purchases:document_detail", args=[document.pk]))


@require_POST
def purchase_document_delete(request, pk):
    denied = _require_permission(request, "manage")
    if denied:
        return denied
    company_id, _ = _active_scope(request)
    document = _document_or_404(request, pk)
    try:
        delete_purchase_document_draft(document.pk, company_id=company_id, deleted_by=request.user)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect(document_list_url(request) or reverse("purchases:document_detail", args=[document.pk]))
    messages.success(request, "Documento de compra eliminado.")
    return redirect(document_list_url(request) or "purchases:document_list")


def purchase_price_history(request):
    denied = _require_permission(request, "read")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    product_id = request.GET.get("product", "")
    supplier_id = request.GET.get("supplier", "")
    date_from_raw = request.GET.get("date_from", "")
    date_to_raw = request.GET.get("date_to", "")
    date_from = parse_date(date_from_raw) if date_from_raw else None
    date_to = parse_date(date_to_raw) if date_to_raw else None
    output_format = request.GET.get("format", "")
    operational_settings = CompanyOperationalSettings.objects.filter(
        company_id=company_id
    ).first()
    price_decimal_places = (
        operational_settings.price_decimal_places if operational_settings else 2
    )
    rows = get_purchase_price_comparison(
        company_id, store.pk,
        product_id=product_id or None,
        supplier_id=supplier_id or None,
        date_from=date_from,
        date_to=date_to,
        price_decimal_places=price_decimal_places,
        price_count=5,
    )
    query_params = request.GET.copy()
    query_params.pop("page", None)
    query_params.pop("format", None)
    page_obj = Paginator(rows, 50).get_page(request.GET.get("page"))
    context = {
        "rows": page_obj.object_list,
        "page_obj": page_obj,
        "list_filters": {"pagination_query": query_params.urlencode()},
        "products": Product.objects.filter(company_id=company_id, active=True).order_by("name"),
        "suppliers": Supplier.objects.filter(company_id=company_id, active=True).order_by("name"),
        "product_id": product_id,
        "supplier_id": supplier_id,
        "date_from": date_from_raw,
        "date_to": date_to_raw,
        "price_decimal_places": price_decimal_places,
    }
    if output_format == "xlsx":
        return _purchase_price_history_xlsx(rows, price_decimal_places)
    if output_format == "print":
        return render(
            request,
            "purchases/price_history_print.html",
            {**context, "rows": rows, "page_obj": None},
        )
    return render(request, "purchases/price_history.html", context)


def _purchase_price_history_xlsx(rows, price_decimal_places):
    """Export the product/supplier price-change comparison to Excel."""
    import io

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Histórico de precios"
    headers = [
        "Código", "Producto", "Proveedor", "Último precio (fecha)",
        "Anterior 1 (fecha)", "Anterior 2 (fecha)", "Anterior 3 (fecha)",
        "Anterior 4 (fecha)", "Variación S/.", "Variación %",
    ]
    worksheet.append([
        "Precios unitarios con IGV, convertidos a soles (S/.) y a la unidad base del "
        "producto. No se aplican descuentos globales; solo se muestran cambios de precio."
    ])
    worksheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers))
    worksheet["A1"].font = Font(italic=True, color="334155")
    worksheet["A1"].alignment = Alignment(wrap_text=True)
    worksheet.append([])
    worksheet.append(headers)
    header_fill = PatternFill("solid", fgColor="1A7F64")
    for cell in worksheet[3]:
        cell.fill = header_fill
        cell.font = Font(bold=True, color="FFFFFF")
        cell.alignment = Alignment(horizontal="center")

    for row in rows:
        price_cells = []
        for event in row["prices"]:
            if event is None:
                price_cells.append(None)
                continue
            document = event["document"]
            reference = "-".join(part for part in (document.series, document.number) if part)
            suffix = f" · {reference}" if reference else ""
            price_cells.append(
                f'{currency_symbol("PEN")} {event["price"]:.{price_decimal_places}f} '
                f'({document.issue_date:%d/%m/%Y}{suffix})'
            )
        worksheet.append([
            row["product"].sku,
            row["product"].name,
            str(row["supplier"]),
            *price_cells,
            float(row["latest_variance"]) if row["latest_variance"] is not None else None,
            float(row["latest_variance_percent"]) if row["latest_variance_percent"] is not None else None,
        ])

    price_format = "0" if price_decimal_places == 0 else "0." + ("0" * price_decimal_places)
    for row_number in range(4, worksheet.max_row + 1):
        worksheet.cell(row_number, 9).number_format = price_format
        worksheet.cell(row_number, 10).number_format = "0.00"
    worksheet.freeze_panes = "A4"
    worksheet.auto_filter.ref = f"A3:{get_column_letter(len(headers))}{worksheet.max_row}"
    for column_number in range(1, worksheet.max_column + 1):
        letter = get_column_letter(column_number)
        max_length = max(len(str(cell.value or "")) for cell in worksheet[letter])
        worksheet.column_dimensions[letter].width = min(max_length + 3, 55)

    output = io.BytesIO()
    workbook.save(output)
    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="historico_precios_compra.xlsx"'
    return response


def purchase_analytics(request):
    denied = _require_permission(request, "read")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    supplier_id = request.GET.get("supplier", "")
    date_from_raw = request.GET.get("date_from", "")
    date_to_raw = request.GET.get("date_to", "")
    date_from, date_to = parse_date(date_from_raw), parse_date(date_to_raw)
    report = get_purchase_analytics(
        company_id, store.pk, supplier_id=supplier_id or None,
        date_from=date_from, date_to=date_to,
    )
    if request.GET.get("format") == "csv":
        import csv
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="reporte_compras_proveedores.csv"'
        response.write("\ufeff")
        writer = csv.writer(response)
        pen = currency_symbol("PEN")
        writer.writerow(["Proveedor", "Documentos", f"Compras {pen}", f"Pagado {pen}", f"Saldo {pen}", f"Costos adicionales {pen}"])
        for row in report["supplier_rows"]:
            writer.writerow([
                row["supplier"].name, row["document_count"], row["spend_pen"],
                row["paid_pen"], row["balance_pen"], row["landed_cost_pen"],
            ])
        return response
    return render(request, "purchases/analytics.html", {
        "report": report,
        "suppliers": Supplier.objects.filter(company_id=company_id, active=True).order_by("name"),
        "supplier_id": supplier_id, "date_from": date_from_raw, "date_to": date_to_raw,
    })


def _order_or_404(request, pk):
    company_id, store = _active_scope(request)
    try:
        return PurchaseOrder.objects.select_related("supplier", "store").prefetch_related(
            "lines__product", "lines__purchase_category", "lines__unit"
        ).get(pk=pk, company_id=company_id, store_id=store.pk)
    except (PurchaseOrder.DoesNotExist, ValueError):
        raise Http404


def _order_initial_lines(order):
    return [{
        "product": line.product_id, "purchase_category": line.purchase_category_id,
        "description": line.description, "unit": line.unit_id,
        "quantity": line.quantity, "unit_price": line.unit_price,
        "discount_amount": line.discount_amount, "tax_type": line.tax_type,
        "igv_rate": line.igv_rate, "update_purchase_price": False, "memo": line.memo,
    } for line in order.lines.all()]


def _order_form_context(form, formset, company_id, title, order=None):
    context = _form_context(form, formset, company_id, title)
    context.update({"purchase_order": order, "is_purchase_order": True})
    return context


def purchase_order_list(request):
    denied = _require_permission(request, "read")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    filters = read_list_filters(request)
    orders = PurchaseOrder.objects.filter(company_id=company_id, store_id=store.pk).select_related("supplier")
    if filters["q"]:
        orders = orders.filter(
            Q(order_number__icontains=filters["q"])
            | Q(supplier__name__icontains=filters["q"])
            | Q(supplier__document_number__icontains=filters["q"])
        )
    if filters["status"]:
        orders = orders.filter(status=filters["status"])
    if filters["date_from_value"]:
        orders = orders.filter(order_date__gte=filters["date_from_value"])
    if filters["date_to_value"]:
        orders = orders.filter(order_date__lte=filters["date_to_value"])
    if filters["created_from_value"]:
        orders = orders.filter(created_at__date__gte=filters["created_from_value"])
    if filters["created_to_value"]:
        orders = orders.filter(created_at__date__lte=filters["created_to_value"])
    if filters["number"]:
        orders = orders.filter(order_number__icontains=filters["number"])
    if filters["party"]:
        orders = orders.filter(
            Q(supplier__name__icontains=filters["party"])
            | Q(supplier__document_number__icontains=filters["party"])
        )
    if filters["total_min_value"] is not None:
        orders = orders.filter(total__gte=filters["total_min_value"])
    if filters["total_max_value"] is not None:
        orders = orders.filter(total__lte=filters["total_max_value"])
    orders, table_sort = sort_queryset(
        request, orders, PURCHASE_ORDER_SORTS, default=("date", "desc")
    )
    return render(request, "purchases/order_list.html", {
        "page_obj": Paginator(orders, 80).get_page(request.GET.get("page")),
        "table_sort": table_sort,
        "q": filters["q"], "status": filters["status"],
        "status_choices": PurchaseOrderStatus.choices,
        "list_filters": filters,
        "filter_search_placeholder": "Número, proveedor o RUC",
        "filter_date_label": "Fechas de orden",
        "filter_collapse_id": "purchaseOrderAdvancedFilters",
        "filter_advanced_template": "purchases/partials/order_list_filters.html",
        "filter_reset_url": reverse("purchases:order_list"),
        **_permission_context(request),
    })


def purchase_order_create(request):
    denied = _require_permission(request, "manage")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    form = PurchaseOrderForm(request.POST or None, company_id=company_id, store_id=store.pk, initial={"order_date": timezone.localdate()})
    formset = PurchaseOrderLineFormSet(request.POST or None, prefix="lines", form_kwargs={"company_id": company_id})
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        try:
            order = create_purchase_order(
                company_id=company_id, store=store, supplier=form.cleaned_data["supplier"],
                lines=_lines(formset), created_by=request.user,
                order_number=form.cleaned_data["order_number"], order_date=form.cleaned_data["order_date"],
                expected_date=form.cleaned_data.get("expected_date"), currency=form.cleaned_data["currency"],
                exchange_rate=form.cleaned_data["exchange_rate"], notes=form.cleaned_data.get("notes", ""),
            )
        except IntegrityError:
            form.add_error("order_number", "Ya existe una orden con este numero.")
        except (ValidationError, ValueError) as exc:
            form.add_error(None, "; ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc))
        else:
            messages.success(request, "Orden de compra creada correctamente.")
            return redirect("purchases:order_detail", pk=order.pk)
    return render(request, "purchases/order_form.html", _order_form_context(form, formset, company_id, "Nueva orden de compra"))


def purchase_order_edit(request, pk):
    denied = _require_permission(request, "manage")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    order = _order_or_404(request, pk)
    if order.status != PurchaseOrderStatus.DRAFT:
        messages.error(request, "Solo se pueden editar ordenes en borrador.")
        return redirect("purchases:order_detail", pk=order.pk)
    form = PurchaseOrderForm(request.POST or None, instance=order, company_id=company_id, store_id=store.pk)
    formset = PurchaseOrderLineFormSet(
        request.POST or None, prefix="lines",
        initial=None if request.method == "POST" else _order_initial_lines(order),
        form_kwargs={"company_id": company_id},
    )
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        try:
            update_purchase_order(
                order.pk, company_id=company_id, store=store, supplier=form.cleaned_data["supplier"],
                lines=_lines(formset), updated_by=request.user,
                order_number=form.cleaned_data["order_number"], order_date=form.cleaned_data["order_date"],
                expected_date=form.cleaned_data.get("expected_date"), currency=form.cleaned_data["currency"],
                exchange_rate=form.cleaned_data["exchange_rate"], notes=form.cleaned_data.get("notes", ""),
            )
        except IntegrityError:
            form.add_error("order_number", "Ya existe una orden con este numero.")
        except (ValidationError, ValueError) as exc:
            form.add_error(None, "; ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc))
        else:
            messages.success(request, "Orden de compra actualizada.")
            return redirect("purchases:order_detail", pk=order.pk)
    return render(request, "purchases/order_form.html", _order_form_context(form, formset, company_id, "Editar orden de compra", order))


def purchase_order_detail(request, pk):
    denied = _require_permission(request, "read")
    if denied:
        return denied
    order = _order_or_404(request, pk)
    received = received_quantities(order)
    invoiced = {}
    for invoice_line in PurchaseDocumentLine.objects.filter(
        purchase_order_line__purchase_order=order,
        purchase_document__document_status=PurchaseDocumentStatus.REGISTERED,
        purchase_document__mode=PurchaseMode.OPERATIONAL,
    ):
        bucket = invoiced.setdefault(invoice_line.purchase_order_line_id, {"quantity": 0, "amount": 0})
        bucket["quantity"] += invoice_line.quantity
        bucket["amount"] += invoice_line.quantity * invoice_line.unit_price
    matching_rows = []
    for line in order.lines.all():
        received_qty = received.get(line.pk, 0)
        invoice_data = invoiced.get(line.pk, {"quantity": 0, "amount": 0})
        invoiced_qty = invoice_data["quantity"]
        invoiced_price = invoice_data["amount"] / invoiced_qty if invoiced_qty else None
        matching_rows.append({
            "line": line, "received": received_qty, "invoiced": invoiced_qty,
            "pending_receipt": max(line.quantity - received_qty, 0),
            "pending_invoice": max(line.quantity - invoiced_qty, 0),
            "invoiced_price": invoiced_price,
            "price_variance": invoiced_price - line.unit_price if invoiced_price is not None else None,
        })
    return render(request, "purchases/order_detail.html", {
        "purchase_order": order, "matching_rows": matching_rows,
        **_permission_context(request),
    })


@require_POST
def purchase_order_approve(request, pk):
    denied = _require_permission(request, "authorize")
    if denied:
        return denied
    company_id, _ = _active_scope(request)
    order = _order_or_404(request, pk)
    try:
        approve_purchase_order(order.pk, company_id=company_id, approved_by=request.user)
        messages.success(request, "Orden de compra aprobada.")
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect("purchases:order_detail", pk=order.pk)


@require_POST
def purchase_order_cancel(request, pk):
    denied = _require_permission(request, "authorize")
    if denied:
        return denied
    company_id, _ = _active_scope(request)
    order = _order_or_404(request, pk)
    try:
        cancel_purchase_order(order.pk, company_id=company_id, cancelled_by=request.user)
        messages.success(request, "Orden de compra cancelada.")
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect("purchases:order_detail", pk=order.pk)


def purchase_receipt_create(request, order_pk):
    denied = _require_permission(request, "manage")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    order = _order_or_404(request, order_pk)
    received = received_quantities(order)
    receivable_lines = [
        line for line in order.lines.all()
        if line.product_id and line.product.tracks_inventory and line.quantity > received.get(line.pk, 0)
    ]
    initial_lines = [{
        "purchase_order_line": line.pk,
        "quantity": line.quantity - received.get(line.pk, 0),
    } for line in receivable_lines]
    initial_header = {
        "receipt_date": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
        "receipt_number": f"REC-{order.receipts.count() + 1:03d}",
    }
    form = PurchaseReceiptForm(request.POST or None, store_id=store.pk, initial=initial_header)
    formset = PurchaseReceiptLineFormSet(
        request.POST or None, prefix="lines", initial=None if request.method == "POST" else initial_lines,
        form_kwargs={"order": order},
    )
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        try:
            register_purchase_receipt(
                order_id=order.pk, company_id=company_id,
                warehouse=form.cleaned_data["warehouse"], receipt_number=form.cleaned_data["receipt_number"],
                receipt_date=form.cleaned_data["receipt_date"], notes=form.cleaned_data.get("notes", ""),
                lines=[line.cleaned_data for line in formset if line.cleaned_data], created_by=request.user,
            )
        except IntegrityError:
            form.add_error("receipt_number", "Ya existe una recepcion con este numero para la orden.")
        except ValueError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Recepcion registrada e inventario actualizado.")
            return redirect("purchases:order_detail", pk=order.pk)
    return render(request, "purchases/receipt_form.html", {
        "form": form, "formset": formset, "purchase_order": order,
        "receivable_lines": receivable_lines,
        "receipt_rows": zip(formset.forms, receivable_lines),
    })


@require_POST
def purchase_receipt_cancel(request, pk):
    denied = _require_permission(request, "authorize")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    try:
        receipt = PurchaseReceipt.objects.select_related("purchase_order").get(
            pk=pk, purchase_order__company_id=company_id, purchase_order__store_id=store.pk
        )
    except PurchaseReceipt.DoesNotExist:
        raise Http404
    try:
        cancel_purchase_receipt(receipt.pk, company_id=company_id, cancelled_by=request.user)
        messages.success(request, "Recepcion cancelada y stock revertido.")
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect("purchases:order_detail", pk=receipt.purchase_order_id)


def supplier_advance_list(request):
    denied = _require_permission(request, "read")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    payments = SupplierPayment.objects.filter(company_id=company_id, store=store).select_related(
        "supplier", "means_of_payment", "cash_movement__fund", "bank_movement__account",
        "drawer_movement__cash_session__register", "drawer_movement__bank_movement__account",
    ).annotate(allocated=Sum("allocations__amount"))
    advances = [
        payment for payment in payments
        if payment.amount > (payment.allocated or Decimal("0"))
        and (payment.status == "PENDING" or (payment.status == "REGISTERED" and payment.has_confirmed_source))
    ]
    for payment in advances:
        payment.available = payment.amount - (payment.allocated or Decimal("0"))
    return render(request, "purchases/advance_list.html", {"advances": advances, **_permission_context(request)})


def supplier_advance_create(request):
    denied = _require_permission(request, "manage")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    initial = {"payment_number": f"PAG-{SupplierPayment.objects.filter(company_id=company_id).count() + 1:06d}",
               "payment_date": timezone.localtime().strftime("%Y-%m-%dT%H:%M"), "currency": "PEN", "exchange_rate": 1}
    from_treasury = request.GET.get("origin") == "treasury"
    if from_treasury:
        initial["source_type"] = "BANK"
    form = SupplierAdvanceForm(request.POST or None, company_id=company_id, store_id=store.pk, initial=initial)
    if from_treasury:
        form.fields["source_type"].choices = [("BANK", "Cuenta bancaria")]
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        permission = "manage.treasury.cash_safe" if data["source_type"] == "CASH" else "manage.treasury.bank_movements"
        if not user_has_company_permission(request.user, company_id, permission, store.pk):
            return HttpResponseForbidden("No tienes permiso para registrar este movimiento de Tesorería.")
        try:
            payment = register_supplier_payment(
                company_id=company_id, store=store, supplier=data["supplier"],
                payment_number=data["payment_number"], payment_date=data["payment_date"],
                currency=data["currency"], exchange_rate=data["exchange_rate"], means_of_payment=data["means_of_payment"],
                allocations=[], advance_amount=data["amount"], bank_account=data.get("bank_account"),
                origin="TREASURY" if from_treasury else "PURCHASES",
                cash_fund=data.get("cash_fund"), reference=data["reference"], notes=data["notes"], created_by=request.user,
            )
        except IntegrityError:
            form.add_error("payment_number", "Ya existe un pago con este número.")
        except (ValueError, TreasuryDomainError, ValidationError) as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Anticipo registrado." if payment.status == "REGISTERED" else
                             "Solicitud registrada; el anticipo estará disponible al aprobar el efectivo en Tesorería.")
            return redirect("treasury:bank_expense_list" if from_treasury else "purchases:advance_list")
    return render(request, "purchases/advance_form.html", {"form": form})


def supplier_advance_apply(request, document_pk):
    denied = _require_permission(request, "manage")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    document = _document_or_404(request, document_pk)
    if document.is_documentary or document.document_status != PurchaseDocumentStatus.REGISTERED:
        raise Http404
    form = SupplierAdvanceAllocationForm(request.POST or None, document=document)
    if request.method == "POST" and form.is_valid():
        try:
            apply_supplier_advance(payment_id=form.cleaned_data["payment"].pk, document_id=document.pk,
                                   company_id=company_id, store=store, amount=form.cleaned_data["amount"], user=request.user,
                                   request_key=form.cleaned_data.get("request_key"))
        except (ValueError, SupplierPayment.DoesNotExist, PurchaseDocument.DoesNotExist) as exc:
            form.add_error(None, str(exc) or "El anticipo o documento ya no está disponible.")
        else:
            messages.success(request, "Anticipo aplicado al documento sin una nueva salida de fondos.")
            return redirect("purchases:document_detail", pk=document.pk)
    return render(request, "purchases/advance_apply.html", {"form": form, "purchase_document": document})


def supplier_payment_create(request, document_pk):
    denied = _require_permission(request, "manage")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    document = _document_or_404(request, document_pk)
    list_url = document_list_url(request)
    target = list_url or reverse("purchases:document_detail", args=[document.pk])
    if document.is_documentary or document.document_status != PurchaseDocumentStatus.REGISTERED:
        messages.error(request, "Solo se pueden pagar documentos registrados.")
        return redirect(target)
    summary = document_payment_summary(document)
    if summary["balance"] <= 0:
        messages.info(request, "El documento ya se encuentra pagado.")
        return redirect(target)
    if summary["available"] <= 0:
        messages.warning(request, "El saldo está reservado por pagos pendientes de aprobación en Tesorería.")
        return redirect(target)
    initial = {
        "payment_number": f"PAG-{SupplierPayment.objects.filter(company_id=company_id).count() + 1:06d}",
        "payment_date": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
        "amount": summary["available"],
    }
    form = SupplierPaymentForm(request.POST or None, company_id=company_id, store_id=store.pk,
                               currency=document.currency, initial=initial, allow_drawer=True, supplier_id=document.supplier_id)
    form.fields["amount"].widget.attrs["max"] = str(summary["available"])
    if request.method == "POST" and form.is_valid():
        if form.cleaned_data["source_type"] == "DRAWER_EXISTING":
            advance = form.cleaned_data["advance"]
            try:
                if advance:
                    apply_supplier_advance(
                        payment_id=advance.pk, document_id=document.pk, company_id=company_id,
                        store=store, amount=form.cleaned_data["amount"], user=request.user,
                        request_key=form.cleaned_data.get("request_key"),
                    )
                else:
                    if not user_has_company_permission(request.user, company_id, "manage.pos.cash_movements", store.pk):
                        return HttpResponseForbidden("Se requiere permiso para vincular vales históricos.")
                    apply_legacy_voucher(
                        voucher=form.cleaned_data["drawer_movement"], document=document, store=store,
                        amount=form.cleaned_data["amount"], user=request.user,
                    )
            except (ValueError, IntegrityError, SupplierPayment.DoesNotExist, PurchaseDocument.DoesNotExist) as exc:
                form.add_error(None, str(exc) if isinstance(exc, ValueError) else "El adelanto ya no está disponible.")
            else:
                messages.success(request, "Adelanto aplicado.")
                return redirect(target)
            if list_url:
                messages.error(request, " ".join(error for errors in form.errors.values() for error in errors))
                return redirect(list_url)
            return render(request, "purchases/payment_form.html", {"form": form, "purchase_document": document})
        treasury_permission = ("manage.treasury.cash_safe" if form.cleaned_data["source_type"] == "CASH"
                               else "manage.pos.cash_movements" if form.cleaned_data["source_type"] == "DRAWER"
                               else "manage.treasury.bank_movements")
        if not user_has_company_permission(request.user, company_id, treasury_permission, store.pk):
            return HttpResponseForbidden("No tienes permiso para registrar este movimiento de Tesorería.")
        amount = form.cleaned_data["amount"]
        if amount > summary["available"]:
            form.add_error("amount", f"El importe supera el saldo disponible para registrar ({summary['available']}).")
        else:
            remaining = amount
            allocations = []
            for installment in document.installments.order_by("due_date", "sequence"):
                pending = installment.amount - installment_reserved_amount(installment)
                applied = min(remaining, pending)
                if applied > 0:
                    allocations.append({"installment": installment, "amount": applied})
                    remaining -= applied
                if remaining <= 0:
                    break
            try:
                payment = register_supplier_payment(
                    company_id=company_id, store=store, supplier=document.supplier,
                    payment_number=form.cleaned_data["payment_number"],
                    payment_date=form.cleaned_data["payment_date"], currency=document.currency,
                    exchange_rate=document.exchange_rate,
                    means_of_payment=form.cleaned_data["means_of_payment"], allocations=allocations,
                    cash_fund=form.cleaned_data.get("cash_fund"), bank_account=form.cleaned_data.get("bank_account"),
                    cash_session=form.cleaned_data.get("cash_session"),
                    reference=form.cleaned_data.get("reference", ""), notes=form.cleaned_data.get("notes", ""),
                    created_by=request.user,
                )
            except IntegrityError:
                form.add_error("payment_number", "Ya existe un pago con este numero.")
            except (ValueError, TreasuryDomainError, ValidationError) as exc:
                form.add_error(None, str(exc))
            else:
                if payment.status == "PENDING":
                    messages.success(request, f"Solicitud {payment.payment_number} registrada; el pago se aplicará al aprobar la salida de efectivo en Tesorería.")
                else:
                    messages.success(request, f"Pago {payment.payment_number} registrado correctamente.")
                return redirect(target)
    if list_url:
        messages.error(request, " ".join(error for errors in form.errors.values() for error in errors))
        return redirect(list_url)
    return render(request, "purchases/payment_form.html", {
        "form": form, "purchase_document": document, "payment_summary": summary,
    })


def supplier_payment_edit(request, pk):
    denied = _require_permission(request, "manage")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    try:
        payment = (
            SupplierPayment.objects.select_related("means_of_payment", "supplier")
            .prefetch_related("allocations__installment__purchase_document")
            .get(pk=pk, company_id=company_id, store_id=store.pk)
        )
    except SupplierPayment.DoesNotExist:
        raise Http404
    first_allocation = payment.allocations.first()
    if not first_allocation:
        raise Http404
    document = first_allocation.installment.purchase_document
    if payment.status != "REGISTERED":
        messages.error(request, "Solo se pueden modificar pagos registrados.")
        return redirect("purchases:document_detail", pk=document.pk)

    initial = {
        "payment_date": timezone.localtime(payment.payment_date).strftime("%Y-%m-%dT%H:%M"),
        "means_of_payment": payment.means_of_payment_id,
        "reference": payment.reference,
        "notes": payment.notes,
    }
    form = SupplierPaymentEditForm(
        request.POST or None, company_id=company_id, initial=initial
    )
    if request.method == "POST" and form.is_valid():
        try:
            update_supplier_payment_details(
                payment.pk,
                company_id=company_id,
                store=store,
                payment_date=form.cleaned_data["payment_date"],
                means_of_payment=form.cleaned_data["means_of_payment"],
                reference=form.cleaned_data.get("reference", ""),
                notes=form.cleaned_data.get("notes", ""),
                updated_by=request.user,
            )
        except ValueError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, f"Datos del pago {payment.payment_number} actualizados.")
            return redirect("purchases:document_detail", pk=document.pk)
    return render(request, "purchases/payment_edit_form.html", {
        "form": form,
        "payment": payment,
        "purchase_document": document,
    })


@require_POST
def supplier_advance_reverse(request, document_pk, pk):
    denied = _require_permission(request, "authorize")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    try:
        reverse_advance_application(
            payment_id=pk, document_id=document_pk, company_id=company_id, store=store, user=request.user,
        )
    except (SupplierPayment.DoesNotExist, PurchaseDocument.DoesNotExist):
        raise Http404
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Aplicación revertida. El adelanto vuelve a estar disponible.")
    return redirect("purchases:document_detail", pk=document_pk)


@require_POST
def supplier_payment_cancel(request, pk):
    denied = _require_permission(request, "authorize")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    try:
        payment = SupplierPayment.objects.prefetch_related(
            "allocations__installment"
        ).get(pk=pk, company_id=company_id, store_id=store.pk)
    except SupplierPayment.DoesNotExist:
        raise Http404
    allocation = payment.allocations.select_related("installment").first()
    document_id = allocation.installment.purchase_document_id if allocation else None
    target = redirect("purchases:document_detail", pk=document_id) if document_id else redirect("purchases:advance_list")
    permission = ("authorize.treasury.cash_safe" if payment.cash_movement_id else
                  "manage.treasury.bank_movements" if payment.bank_movement_id or (
                      payment.drawer_movement_id and payment.drawer_movement.bank_movement_id
                  ) else
                  "manage.pos.cash_movements" if payment.drawer_movement_id else None)
    if permission and not user_has_company_permission(request.user, company_id, permission, store.pk):
        return HttpResponseForbidden("No tienes permiso para revertir este movimiento de Tesorería.")
    try:
        cancel_supplier_payment(payment.pk, company_id=company_id, cancelled_by=request.user)
    except (TreasuryDomainError, ValidationError, ValueError) as exc:
        messages.error(request, str(exc))
        return target
    messages.success(request, "Pago anulado y saldos recalculados.")
    return target


def accounts_payable_list(request):
    denied = _require_permission(request, "read")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    supplier_id = request.GET.get("supplier", "")
    documents = PurchaseDocument.objects.filter(
        company_id=company_id, store_id=store.pk,
        document_status=PurchaseDocumentStatus.REGISTERED, mode=PurchaseMode.OPERATIONAL,
    ).select_related("supplier", "document_type").prefetch_related("installments")
    if supplier_id:
        documents = documents.filter(supplier_id=supplier_id)
    rows = []
    for document in documents.order_by("due_date", "issue_date"):
        summary = document_payment_summary(document)
        if summary["balance"] > 0:
            rows.append({
                "document": document, **summary,
                "due_date": document.due_date or document.issue_date,
                "overdue": (document.due_date or document.issue_date) < timezone.localdate(),
            })
    return render(request, "purchases/accounts_payable_list.html", {
        "rows": rows, "suppliers": Supplier.objects.filter(company_id=company_id, active=True).order_by("name"),
        "supplier_id": supplier_id,
    })


def purchase_installment_schedule(request, document_pk):
    denied = _require_permission(request, "manage")
    if denied:
        return denied
    company_id, _ = _active_scope(request)
    document = _document_or_404(request, document_pk)
    if document.is_documentary:
        raise Http404
    initial = [{"due_date": item.due_date, "amount": item.amount} for item in document.installments.all()]
    formset = PurchaseInstallmentFormSet(
        request.POST or None, prefix="installments",
        initial=None if request.method == "POST" else initial,
    )
    if request.method == "POST" and formset.is_valid():
        try:
            replace_installment_schedule(
                document.pk, company_id=company_id,
                schedule=[form.cleaned_data for form in formset if form.cleaned_data],
            )
        except ValueError as exc:
            formset._non_form_errors = formset.error_class([str(exc)])
        else:
            messages.success(request, "Programacion de cuotas actualizada.")
            return redirect("purchases:document_detail", pk=document.pk)
    return render(request, "purchases/installment_form.html", {
        "formset": formset, "purchase_document": document,
    })


def purchase_landed_cost_create(request, document_pk):
    denied = _require_permission(request, "manage")
    if denied:
        return denied
    company_id, _ = _active_scope(request)
    document = _document_or_404(request, document_pk)
    if document.is_documentary:
        raise Http404
    eligible_lines = list(document.lines.select_related("product").filter(
        product__isnull=False, product__tracks_inventory=True
    ).order_by("position"))
    initial_allocations = [{"line": line.pk, "amount": 0} for line in eligible_lines]
    form = PurchaseLandedCostForm(request.POST or None)
    formset = PurchaseLandedCostAllocationFormSet(
        request.POST or None, prefix="allocations",
        initial=None if request.method == "POST" else initial_allocations,
        form_kwargs={"document": document},
    )
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        try:
            allocate_landed_cost(
                document_id=document.pk, company_id=company_id,
                description=form.cleaned_data["description"], reference=form.cleaned_data.get("reference", ""),
                amount=form.cleaned_data["amount"], allocation_method=form.cleaned_data["allocation_method"],
                manual_allocations=[line.cleaned_data for line in formset if line.cleaned_data],
                notes=form.cleaned_data.get("notes", ""), created_by=request.user,
            )
        except ValueError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Cargo adicional distribuido correctamente.")
            return redirect("purchases:document_detail", pk=document.pk)
    return render(request, "purchases/landed_cost_form.html", {
        "form": form, "formset": formset, "purchase_document": document,
        "allocation_rows": zip(formset.forms, eligible_lines),
    })


@require_POST
def purchase_landed_cost_cancel(request, pk):
    denied = _require_permission(request, "authorize")
    if denied:
        return denied
    company_id, store = _active_scope(request)
    try:
        landed_cost = PurchaseLandedCost.objects.select_related("purchase_document").get(
            pk=pk, purchase_document__company_id=company_id, purchase_document__store_id=store.pk
        )
    except PurchaseLandedCost.DoesNotExist:
        raise Http404
    cancel_landed_cost(landed_cost.pk, company_id=company_id, cancelled_by=request.user)
    messages.success(request, "Cargo adicional anulado.")
    return redirect("purchases:document_detail", pk=landed_cost.purchase_document_id)
