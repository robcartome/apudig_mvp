"""
sales/views/documents.py — Vistas del ciclo de documentos de venta.

Rutas:
  document_list      GET      /ventas/comprobantes/
  document_create    GET+POST /ventas/comprobantes/nuevo/
  document_from_order  POST     /ventas/ordenes/<uuid:pk>/emitir/
  document_detail    GET      /ventas/comprobantes/<uuid:pk>/
  document_issue     POST     /ventas/comprobantes/<uuid:pk>/emitir/
  document_void      POST     /ventas/comprobantes/<uuid:pk>/anular/
  document_cancel    POST     /ventas/comprobantes/<uuid:pk>/cancelar/
  document_credit    GET+POST /ventas/comprobantes/<uuid:pk>/nota-credito/
  document_pdf       GET      /ventas/comprobantes/<uuid:pk>/pdf/
"""
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.http import Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.html import format_html
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from apps.sales.forms import (
    DispatchForm,
    TrackingForm,
    CreditNoteReasonForm,
    SalesDocumentHeaderForm,
    SalesDocumentLineFormSet,
)
from apps.sales.models import (
    DeliveryEvent,
    FulfillmentMethod,
    DocumentSeries,
    SaleOrder,
    SalesDocument,
    SalesQuotation,
    SALES_DOCUMENT_STATUS_CHOICES,
)
from apps.sales.printing import (
    CommercialPrintDocument,
    commercial_pdf_response,
    render_commercial_print,
)
from apps.sales.selectors import (
    get_document_detail, get_series_for_store, search_sales_documents, with_document_payments,
)
from apps.sales.payment_forms import SalesCollectionForm
from apps.sales.payment_services import document_payment_summary, register_document_collection
from apps.pos.services import PosDomainError
from apps.sales.services import (
    cancel_sales_document,
    copy_sales_document,
    create_credit_note,
    create_document_from_quotation,
    create_sales_document_draft,
    delete_sales_document_draft,
    issue_sales_document,
    normalize_taxed_line_rates,
    update_sales_document_draft,
    void_sales_document,
)
from apps.inventory.pricing import tax_rate_for_company
from apps.inventory.models import PriceList, Product, Warehouse
from apps.partners.models import Customer, DocumentType
from apps.core.models import AuditLog
from apps.core.list_filters import read_list_filters, sort_queryset
from apps.companies.models import CompanyOperationalSettings
from apps.users.permissions import user_can_access_context, user_has_company_permission


SALES_DOCUMENT_SORTS = {
    "created": "created_at",
    "issue_date": ("issue_date", "created_at"),
    "series": ("series_code", "number"),
    "number": ("number", "series_code"),
    "customer": "customer_legal_name",
    "total": "total",
    "status": "status",
}

# ── Helpers ───────────────────────────────────────────────────────────────────

def _require_auth(request):
    if not request.user.is_authenticated:
        return redirect("login")
    return None


def _get_ids(request):
    company_id = getattr(request, "active_company_id", None) or request.session.get("active_company_id")
    store_id = getattr(request, "active_store_id", None) or request.session.get("active_store_id")
    return company_id, store_id


def _require_document_permission(request, action):
    redirect_response = _require_auth(request)
    if redirect_response:
        return redirect_response
    company_id, store_id = _get_ids(request)
    if not store_id or not user_can_access_context(request.user, company_id, store_id):
        return HttpResponseForbidden("Seleccione una sucursal autorizada.")
    if not user_has_company_permission(
        request.user, company_id, f"{action}.sales.documents", store_id
    ):
        return HttpResponseForbidden(
            "No tienes permiso para realizar esta acción sobre documentos de venta."
        )
    return None


def _document_permissions_context(request):
    company_id, store_id = _get_ids(request)
    return {
        "can_collect_sales_documents": _can_collect_documents(request),
        "can_manage_sales_documents": user_has_company_permission(
            request.user, company_id, "manage.sales.documents", store_id
        ),
        "can_authorize_sales_documents": user_has_company_permission(
            request.user, company_id, "authorize.sales.documents", store_id
        ),
    }


def _can_collect_documents(request):
    company_id, store_id = _get_ids(request)
    return (
        user_can_access_context(request.user, company_id, store_id)
        and user_has_company_permission(request.user, company_id, "manage.sales.documents", store_id)
        and user_has_company_permission(request.user, company_id, "manage.pos.collections", store_id)
    )


def _lines_from_formset(formset) -> list[dict]:
    return [
        form.cleaned_data
        for form in formset
        if form.cleaned_data
        and not form.cleaned_data.get("DELETE")
        and form.cleaned_data.get("product")   # ignorar filas extra vacías
    ]


def _document_form_context(company_id, header_form, line_formset, title, document=None):
    operational_settings = CompanyOperationalSettings.objects.filter(company_id=company_id).first()
    settings = operational_settings or CompanyOperationalSettings(company_id=company_id)
    _restore_posted_line_metadata(line_formset, company_id)
    for form in line_formset.forms:
        form.fields["igv_rate"].initial = settings.default_igv_rate
    if header_form.is_bound:
        for form in [header_form, *line_formset.forms]:
            for name in form.errors:
                if name in form.fields:
                    field = form[name]
                    field.field.widget.attrs["aria-invalid"] = "true"
                    field.field.widget.attrs["class"] = (field.field.widget.attrs.get("class", "") + " is-invalid").strip()
    return {
        "credit_payment_ids": [str(pk) for pk in header_form.fields["payment_method"].queryset.filter(is_credit=True).values_list("pk", flat=True)],
        "header_form": header_form,
        "line_formset": line_formset,
        "title": title,
        "sales_document": document,
        "igv_rate": settings.default_igv_rate,
        "price_decimal_places": settings.price_decimal_places,
        "price_lists": PriceList.objects.filter(
            company_id=company_id, active=True
        ).order_by("name") if company_id else PriceList.objects.none(),
        "operational_settings": settings,
    }


def _restore_posted_line_metadata(line_formset, company_id):
    """Restore display-only product data after an invalid document POST."""
    if not line_formset.is_bound:
        return

    product_ids = {
        str(form["product"].value())
        for form in line_formset.forms
        if form["product"].value()
    }
    products = {
        str(product.pk): product
        for product in Product.objects.filter(
            Q(company_id=company_id) | Q(company__isnull=True),
            pk__in=product_ids,
        )
        .select_related("unit")
        .prefetch_related("unit_conversions__unit")
    }
    for form in line_formset.forms:
        product = products.get(str(form["product"].value()))
        if not product:
            continue

        unit_id = str(form["unit"].value() or product.unit_id)
        unit_code = product.unit.code
        for conversion in product.unit_conversions.all():
            if str(conversion.unit_id) == unit_id:
                unit_code = conversion.unit.code
                break

        form.initial.update({
            "product": str(product.pk),
            "product_name": product.name,
            "product_sku": product.sku,
            "product_unit_id": unit_id,
            "product_unit": unit_code,
            "base_unit_id": str(product.unit_id),
            "base_unit_code": product.unit.code,
            "product_units": product.unit_conversions.all(),
        })

        try:
            unit_price = Decimal(str(form["unit_price"].value() or "0"))
            tax_type = str(form["tax_type"].value() or "10")
            igv_rate = Decimal(str(form["igv_rate"].value() or "0"))
            multiplier = (
                Decimal("1") + igv_rate / Decimal("100")
                if tax_type == "10"
                else Decimal("1")
            )
            form.initial["price_with_igv"] = unit_price * multiplier
        except (ArithmeticError, ValueError):
            pass


def _document_service_fields(cleaned_data):
    return {
        "issue_date": cleaned_data["issue_date"],
        "currency": cleaned_data.get("currency", "PEN"),
        "exchange_rate": cleaned_data.get("exchange_rate") or 1,
        "payment_method": cleaned_data.get("payment_method"),
        "due_date": cleaned_data.get("due_date"),
        "seller": cleaned_data.get("seller"),
        "price_list": cleaned_data.get("price_list"),
        "register_inventory_movement": cleaned_data.get("register_inventory_movement", False),
        "delivery_mode": cleaned_data["delivery_mode"],
        "fulfillment_method": cleaned_data["fulfillment_method"],
        "delivery_address": cleaned_data.get("delivery_address", ""),
        "expected_delivery_date": cleaned_data.get("expected_delivery_date"),
        "delivery_notes": cleaned_data.get("delivery_notes", ""),
        "warehouse": cleaned_data.get("warehouse"),
        "global_discount_amount": cleaned_data.get("global_discount_amount") or Decimal("0"),
        "global_discount_before_tax": cleaned_data.get("global_discount_before_tax", False),
        "notes": cleaned_data.get("notes", ""),
        "internal_reference": cleaned_data.get("internal_reference", ""),
        "number": cleaned_data.get("number") if cleaned_data.get("manual_number") else None,
    }


def _document_reference(document, *, link=True):
    """Safe document identifier for interactive flash messages."""
    series = document.series_code or getattr(document.series, "series", "")
    identifier = f"{series}-{document.number}" if document.number else f"{series} (correlativo pendiente)"
    if not link:
        return format_html("<strong>{}</strong>", identifier)
    return format_html(
        '<a href="{}"><strong>{}</strong></a>',
        reverse("sales:document_detail", args=[document.pk]),
        identifier,
    )


# ── Vistas ────────────────────────────────────────────────────────────────────

def document_list(request, deliveries=False):
    from ..delivery_selectors import LABELS, can_dispatch, delivery_summary, pending_deliveries
    from ..tracking_services import shipping_enabled
    redirect_resp = _require_document_permission(request, "read")
    if redirect_resp:
        return redirect_resp

    company_id, store_id = _get_ids(request)
    shipping = shipping_enabled(company_id)
    filters = read_list_filters(request, default_current_month=not deliveries)
    q = filters["q"]
    status = filters["status"]
    document_type = request.GET.get("document_type", "")
    date_from_text = filters["date_from"]
    date_to_text = filters["date_to"]
    created_from_text = filters["created_from"]
    created_to_text = filters["created_to"]
    number = filters["number"]
    series = filters["series"]
    customer = filters["party"]
    total_min_text = filters["total_min"]
    total_max_text = filters["total_max"]

    qs = search_sales_documents(
        store_id,
        query=q or None,
        status=status or None,
        date_from=filters["date_from_value"],
        date_to=filters["date_to_value"],
        created_from=filters["created_from_value"],
        created_to=filters["created_to_value"],
        number=number or None,
        series=series or None,
        customer=customer or None,
        customer_id=filters["customer_id_value"],
        total_min=filters["total_min_value"],
        total_max=filters["total_max_value"],
    )
    if document_type:
        qs = qs.filter(document_type__code=document_type)
    qs = qs.filter(store__company_id=company_id, store_id=store_id)
    if deliveries:
        expected = None
        if request.GET.get("expected"):
            from django.utils.dateparse import parse_date
            try:
                expected = parse_date(request.GET["expected"])
            except ValueError:
                expected = None
            if not expected:
                qs = qs.none()
        qs = pending_deliveries(
            qs, method=request.GET.get("method", ""), state=request.GET.get("tracking", ""),
            overdue=request.GET.get("overdue") == "1", expected=expected,
        )
        warehouse = request.GET.get("warehouse")
        if warehouse:
            from django import forms
            from django.core.exceptions import ValidationError
            try:
                qs = qs.filter(warehouse_id=forms.UUIDField().clean(warehouse))
            except ValidationError:
                qs = qs.none()
    qs, table_sort = sort_queryset(
        request, qs, SALES_DOCUMENT_SORTS, default=("issue_date", "desc")
    )

    filtered_totals = list(
        SalesDocument.objects.filter(pk__in=qs.order_by().values("pk"))
        .exclude(status__in=("VOIDED", "CANCELLED", "SUNAT_REJECTED"))
        .values("currency")
        .annotate(amount=Sum("total"))
        .order_by("currency")
    )
    paginator = Paginator(qs, 80)
    page = paginator.get_page(request.GET.get("page"))
    page.object_list = list(with_document_payments(page.object_list).select_related("warehouse").prefetch_related(
        "source_document_links", "lines__delivery_lines__delivery__events", "lines__reservations",
        "inventory_movements__sales_delivery", "deliveries__events",
    ))
    for document in page.object_list:
        document.payment_summary = document_payment_summary(document)
        summary = delivery_summary(document)
        document.delivery_label = LABELS[summary["status"]]
        document.can_dispatch = can_dispatch(document, summary)
        document.shipments = list(document.deliveries.all())
        if any(item.method in ("OWN_DELIVERY", "THIRD_PARTY") for item in document.shipments):
            shipping = True
    selected_filter_customer = Customer.objects.filter(
        pk=filters["customer_id_value"], company_id=company_id
    ).first() if filters["customer_id_value"] else None
    query_params = request.GET.copy()
    query_params.pop("page", None)

    context = {
        "page_obj": page,
        "table_sort": table_sort,
        "q": q,
        "status": status,
        "document_type": document_type,
        "date_from": date_from_text,
        "date_to": date_to_text,
        "created_from": created_from_text,
        "created_to": created_to_text,
        "number": number,
        "series": series,
        "customer": customer,
        "selected_filter_customer": selected_filter_customer,
        "total_min": total_min_text,
        "total_max": total_max_text,
        "filtered_totals": filtered_totals,
        "pagination_query": query_params.urlencode(),
        "advanced_filters_active": deliveries or any((
            created_from_text, created_to_text, number, series, customer,
            filters["customer_id"],
            total_min_text, total_max_text, status, document_type,
        )),
        "list_filters": {
            **filters,
            "party": customer,
            "advanced_filters_active": deliveries or any((
                created_from_text, created_to_text, number, series, customer,
                filters["customer_id"],
                total_min_text, total_max_text, status, document_type,
            )),
        },
        "filter_search_placeholder": "Cliente, documento, serie o número",
        "filter_date_label": "Fechas de emisión",
        "filter_collapse_id": "salesAdvancedFilters",
        "filter_advanced_template": "sales/partials/document_list_filters.html",
        "deliveries": deliveries,
        "shipping_enabled": shipping,
        "methods": FulfillmentMethod.choices,
        "tracking_states": DeliveryEvent.State.choices,
        "warehouses": Warehouse.objects.filter(store_id=store_id, store__company_id=company_id) if deliveries else [],
        "filter_reset_url": reverse("sales:delivery_list" if deliveries else "sales:document_list"),
        "status_choices": SALES_DOCUMENT_STATUS_CHOICES,
        "document_types": DocumentType.objects.filter(
            active=True, category__in=("SALES", "BILLING")
        ).order_by("code"),
        **_document_permissions_context(request),
    }
    return render(request, "sales/document_list.html", context)


def document_create(request):
    redirect_resp = _require_document_permission(request, "manage")
    if redirect_resp:
        return redirect_resp

    company_id, store_id = _get_ids(request)
    company_settings = CompanyOperationalSettings.objects.filter(company_id=company_id).first()
    configured_document_type = (
        str(company_settings.default_sales_document_type_id)
        if company_settings and company_settings.default_sales_document_type_id else "NV"
    )
    document_type = request.GET.get("document_type", configured_document_type)

    if request.method == "POST":
        document_type = request.POST.get("document_type", "NV")
        header_form = SalesDocumentHeaderForm(
            request.POST, company_id=company_id, store_id=store_id, document_type=document_type
        )
        line_formset = SalesDocumentLineFormSet(request.POST, prefix="lines")

        if header_form.is_valid() and line_formset.is_valid():
            lines = normalize_taxed_line_rates(
                _lines_from_formset(line_formset),
                tax_rate_for_company(company_id),
            )
            if not lines:
                messages.error(request, "El documento debe tener al menos una línea.")
            else:
                cd = header_form.cleaned_data
                try:
                    sales_document = create_sales_document_draft(
                        store_id=str(cd["store"].pk),
                        customer=cd["customer"],
                        document_type=cd["document_type"],
                        series=cd["series"],
                        lines=lines,
                        created_by=request.user,
                        **_document_service_fields(cd),
                    )
                    messages.success(request, format_html("Documento creado como borrador: {}.", _document_reference(sales_document)))
                    return redirect("sales:document_list")
                except ValueError as exc:
                    messages.error(request, str(exc))
    else:
        initial = {"document_type": document_type, "store": store_id}
        if company_settings:
            initial.update(
                customer=company_settings.default_customer_id,
                payment_method=company_settings.default_sales_payment_method_id,
            )
        header_form = SalesDocumentHeaderForm(
            company_id=company_id, store_id=store_id, document_type=document_type,
            initial=initial,
        )
        line_formset = SalesDocumentLineFormSet(prefix="lines")

    return render(
        request,
        "sales/document_form.html",
        _document_form_context(company_id, header_form, line_formset, "Nuevo documento de venta"),
    )


def document_edit(request, pk):
    redirect_resp = _require_document_permission(request, "manage")
    if redirect_resp:
        return redirect_resp

    company_id, store_id = _get_ids(request)
    document = get_object_or_404(
        SalesDocument.objects.prefetch_related("lines__product__unit"),
        pk=pk,
        store_id=store_id,
    )
    if document.status != "DRAFT":
        messages.error(request, "Solo se pueden editar documentos en Borrador.")
        return redirect("sales:document_detail", pk=pk)
    if hasattr(document, "pos_transaction"):
        messages.info(request, "Este borrador debe editarse y cobrarse desde el POS.")
        return redirect(f"{reverse('pos:sale')}?draft={document.pos_transaction.pk}")

    if request.method == "POST":
        document_type = request.POST.get("document_type", document.document_type_id)
        header_form = SalesDocumentHeaderForm(
            request.POST,
            instance=document,
            company_id=company_id,
            store_id=store_id,
            document_type=document_type,
        )
        line_formset = SalesDocumentLineFormSet(request.POST, prefix="lines")
        if header_form.is_valid() and line_formset.is_valid():
            lines = normalize_taxed_line_rates(
                _lines_from_formset(line_formset),
                tax_rate_for_company(company_id),
            )
            if not lines:
                messages.error(request, "El documento debe tener al menos una línea.")
            else:
                cd = header_form.cleaned_data
                try:
                    update_sales_document_draft(
                        pk,
                        customer=cd["customer"],
                        series=cd["series"],
                        lines=lines,
                        updated_by=request.user,
                        store_id=str(cd["store"].pk),
                        document_type=cd["document_type"],
                        **_document_service_fields(cd),
                    )
                    messages.success(request, format_html("Documento actualizado: {}.", _document_reference(document)))
                    return redirect("sales:document_detail", pk=pk)
                except ValueError as exc:
                    messages.error(request, str(exc))
    else:
        header_form = SalesDocumentHeaderForm(
            instance=document,
            company_id=company_id,
            store_id=store_id,
            document_type=document.document_type_id,
        )
        initial_lines = [
            {
                "product": str(line.product_id),
                "product_name": line.product.name,
                "product_sku": line.product.sku,
                "unit": str(line.unit_id or line.product.unit_id),
                "product_unit": line.unit_code,
                "product_unit_id": str(line.unit_id or line.product.unit_id),
                "base_unit_id": str(line.product.unit_id),
                "base_unit_code": line.product.unit.code,
                "product_units": line.product.unit_conversions.filter(active=True).select_related("unit"),
                "description": line.printable_secondary_description,
                "quantity": line.quantity,
                "unit_price": line.unit_price,
                "price_with_igv": line.price_unit,
                "discount_amount": line.discount_amount,
                "tax_type": line.tax_type,
                "igv_rate": line.igv_rate,
                "memo": line.memo,
            }
            for line in document.lines.all()
        ]
        line_formset = SalesDocumentLineFormSet(initial=initial_lines, prefix="lines")

    return render(
        request,
        "sales/document_form.html",
        _document_form_context(
            company_id, header_form, line_formset, "Editar documento de venta", document
        ),
    )


def document_from_order(request, pk):
    """Crea un borrador de venta a partir de una orden confirmada."""
    redirect_resp = _require_document_permission(request, "manage")
    if redirect_resp:
        return redirect_resp

    if request.method != "POST":
        return redirect("sales:order_detail", pk=pk)

    company_id, store_id = _get_ids(request)
    order = get_object_or_404(SaleOrder, pk=pk, store_id=store_id)

    series_id = request.POST.get("series_id")
    document_type = request.POST.get("document_type", "01")

    if not series_id:
        messages.error(request, "Debe seleccionar una serie.")
        return redirect("sales:order_detail", pk=pk)

    try:
        series = DocumentSeries.objects.get(
            pk=series_id,
            company_id=company_id,
            store_id=store_id,
            document_type__code=document_type,
            active=True,
        )
        lines = [
            {
                "product": line.product,
                "description": line.description,
                "quantity": line.quantity,
                "unit_price": line.unit_price,
                "unit_code": line.unit_code,
                "discount_amount": line.discount_amount,
                "tax_type": line.tax_type,
                "igv_rate": line.igv_rate,
                "sunat_product_code": line.sunat_product_code,
                "product_code": line.product_code,
            }
            for line in order.lines.all()
        ]
        sales_document = create_sales_document_draft(
            store_id=str(order.store_id) if order.store_id else None,
            customer=order.customer,
            document_type=series.document_type,
            series=series,
            lines=lines,
            sale_order=order,
            created_by=request.user,
            issue_date=timezone.now(),
            currency=order.currency,
            notes=order.notes,
        )
        messages.success(request, format_html("Documento creado como borrador: {}.", _document_reference(sales_document)))
        return redirect("sales:document_detail", pk=sales_document.pk)
    except (DocumentSeries.DoesNotExist, ValueError) as exc:
        messages.error(request, str(exc))
        return redirect("sales:order_detail", pk=pk)


def document_from_quotation(request, pk):
    """Crea un único borrador de venta desde una cotización aprobada."""
    redirect_resp = _require_document_permission(request, "manage")
    if redirect_resp:
        return redirect_resp
    if request.method != "POST":
        return redirect("sales:quotation_detail", pk=pk)

    company_id, store_id = _get_ids(request)
    quotation = get_object_or_404(SalesQuotation, pk=pk, store_id=store_id)
    series = get_object_or_404(
        DocumentSeries,
        pk=request.POST.get("series_id"),
        company_id=company_id,
        store_id=store_id,
        document_type__code__in=("NV", "01", "03"),
        active=True,
    )
    document_type = series.document_type
    register_inventory = request.POST.get("register_inventory_movement") == "on"
    warehouse = None
    if register_inventory:
        warehouse = get_object_or_404(
            Warehouse,
            pk=request.POST.get("warehouse_id"),
            store_id=store_id,
            active=True,
        )
    try:
        document = create_document_from_quotation(
            quotation.pk,
            document_type=document_type,
            series=series,
            created_by=request.user,
            register_inventory_movement=register_inventory,
            warehouse=warehouse,
        )
        messages.success(request, format_html("Cotización convertida en documento de venta: {}.", _document_reference(document)))
        return redirect("sales:document_detail", pk=document.pk)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("sales:quotation_detail", pk=pk)


def document_detail(request, pk):
    from uuid import uuid4
    from ..delivery_selectors import (
        LABELS, can_dispatch, can_restore_reservations, delivery_history, delivery_summary, tracking_actions,
    )
    from ..tracking_services import CHANNELS, shipping_enabled
    redirect_resp = _require_document_permission(request, "read")
    if redirect_resp:
        return redirect_resp

    company_id, store_id = _get_ids(request)
    try:
        sales_document = get_document_detail(pk, store_id=store_id)
        if not store_id or str(sales_document.store.company_id) != str(company_id):
            raise Http404
    except SalesDocument.DoesNotExist:
        raise Http404
    # Pass available series for credit note quick-form
    cn_series = get_series_for_store(company_id, store_id, document_type="07") if company_id and store_id else []

    summary = delivery_summary(sales_document)
    shipping = shipping_enabled(company_id)
    history = list(delivery_history(sales_document))
    schedules = AuditLog.objects.filter(
        entity="SalesDelivery", action="SCHEDULE_RETRY", entity_id__in=[str(item.pk) for item in history],
    ).select_related("user").order_by("created_at")
    by_dispatch = {}
    for schedule in schedules:
        by_dispatch.setdefault(schedule.entity_id, []).append(schedule)
    for dispatch in history:
        dispatch.schedules = by_dispatch.get(str(dispatch.pk), [])
        dispatch.actions = tracking_actions(sales_document, dispatch, shipping_enabled=shipping)
        dispatch.event_key = uuid4()
        dispatch.retry_key = uuid4()
    return render(request, "sales/document_detail.html", {
        "delivery_summary": summary,
        "shipping_enabled": shipping,
        "delivery_label": LABELS[summary["status"]],
        "delivery_history": history,
        "methods": FulfillmentMethod.choices,
        "channels": CHANNELS.items(),
        "can_dispatch": can_dispatch(sales_document, summary),
        "can_restore_reservations": can_restore_reservations(sales_document, summary),
        "restore_key": uuid4(),
        "delivery_key": uuid4(),
        "sales_document": sales_document,
        "payment_summary": document_payment_summary(sales_document),
        "cn_series": cn_series,
        "audit_logs": AuditLog.objects.filter(
            entity="SalesDocument", entity_id=str(sales_document.pk)
        ).select_related("user")[:50],
        **_document_permissions_context(request),
    })


@require_GET
def document_preview(request, pk):
    from ..delivery_selectors import LABELS, delivery_summary
    redirect_resp = _require_document_permission(request, "read")
    if redirect_resp:
        return redirect_resp
    _, store_id = _get_ids(request)
    try:
        sales_document = get_document_detail(pk, store_id=store_id)
    except SalesDocument.DoesNotExist:
        raise Http404
    summary = delivery_summary(sales_document)
    return render(
        request,
        "sales/partials/document_preview_content.html",
        {"sales_document": sales_document, "payment_summary": document_payment_summary(sales_document),
         "delivery_summary": summary, "delivery_label": LABELS[summary["status"]]},
    )


@require_http_methods(["GET", "POST"])
def document_payment_create(request, pk):
    denied = _require_document_permission(request, "read")
    if denied:
        return denied
    if not _can_collect_documents(request):
        return HttpResponseForbidden("No tienes permiso para registrar cobranzas en esta sucursal.")
    company_id, store_id = _get_ids(request)
    document = get_object_or_404(
        SalesDocument.objects.select_related("payment_method", "pos_transaction", "document_type"),
        pk=pk, store_id=store_id, store__company_id=company_id,
    )
    summary = document_payment_summary(document)
    form = SalesCollectionForm(
        request.POST if request.method == "POST" else None,
        company_id=company_id, store_id=store_id, currency=document.currency,
        balance=summary["balance"] or Decimal("0.00"),
    )
    ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    if request.method == "POST" and form.is_valid():
        try:
            data = form.cleaned_data
            register_document_collection(
                document_id=document.pk, company_id=company_id, store_id=store_id,
                cash_session_id=data["cash_session"].pk,
                means_of_payment_id=data["means_of_payment"].pk,
                amount=data["amount"], operation_reference=data["operation_reference"],
                idempotency_key=data["idempotency_key"], created_by=request.user,
            )
        except (ValueError, PosDomainError, ValidationError, ObjectDoesNotExist) as exc:
            form.add_error(None, str(exc) or "La venta o la sesión de caja ya no está disponible.")
            document.refresh_from_db()
            summary = document_payment_summary(document)
            form.fields["amount"].widget.attrs["max"] = summary["balance"] or Decimal("0.00")
        else:
            messages.success(request, "Cobranza registrada correctamente.")
            if ajax:
                return JsonResponse({"success": True})
            return redirect("sales:document_list")
    return render(request, "sales/partials/collection_form.html" if ajax else "sales/collection_form.html", {
        "form": form, "sales_document": document, "payment_summary": summary,
    }, status=400 if request.method == "POST" else 200)


@require_POST
def document_restore_reservations(request, pk):
    from django import forms
    from apps.inventory.reservation_services import restore_released_reservations

    for action in ("read", "authorize"):
        denied = _require_document_permission(request, action)
        if denied:
            return denied
    company_id, store_id = _get_ids(request)
    try:
        reason = forms.CharField(max_length=500).clean(request.POST.get("reason"))
        restore_released_reservations(
            document_id=pk, company_id=company_id, store_id=store_id, user=request.user,
            idempotency_key=request.POST.get("restore_key"), reason=reason,
        )
    except SalesDocument.DoesNotExist:
        raise Http404
    except (ValidationError, ValueError) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Reserva recuperada. Revise el saldo antes de despachar.")
    return redirect("sales:document_detail", pk=pk)


@require_POST
def document_reschedule(request, pk):
    from django import forms
    from django.core.exceptions import ValidationError
    from ..services import reschedule_delivery

    for action in ("read", "authorize"):
        denied = _require_document_permission(request, action)
        if denied:
            return denied
    company_id, store_id = _get_ids(request)
    try:
        expected = forms.DateField(input_formats=["%Y-%m-%d"]).clean(request.POST.get("expected_date"))
        reschedule_delivery(document_id=pk, company_id=company_id, store_id=store_id,
                            user=request.user, expected_date=expected)
    except SalesDocument.DoesNotExist:
        raise Http404
    except (ValidationError, ValueError) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Fecha prevista actualizada.")
    return redirect("sales:document_detail", pk=pk)


@require_GET
def delivery_print(request, pk):
    from ..delivery_selectors import delivery_history

    denied = _require_document_permission(request, "read")
    if denied:
        return denied
    company_id, store_id = _get_ids(request)
    document = get_object_or_404(SalesDocument, store_id=store_id, store__company_id=company_id,
                                  deliveries__pk=pk)
    delivery = get_object_or_404(delivery_history(document), pk=pk)
    return render(request, "sales/delivery_print.html", {"document": document, "delivery": delivery})


@require_POST
def delivery_event(request, pk, delivery_id):
    from ..tracking_services import schedule_retry, track_delivery

    for action in ("read", "authorize"):
        denied = _require_document_permission(request, action)
        if denied:
            return denied
    company_id, store_id = _get_ids(request)
    form = TrackingForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Revise la fecha, el motivo y los datos de la operación.")
    else:
        try:
            scope = dict(document_id=pk, delivery_id=delivery_id, company_id=company_id,
                         store_id=store_id, user=request.user)
            if form.cleaned_data["state"] == "SCHEDULE_RETRY":
                from django import forms
                expected = forms.DateField(input_formats=["%Y-%m-%d"]).clean(request.POST.get("expected_date"))
                schedule_retry(**scope, expected_date=expected, request_id=form.cleaned_data["request_id"],
                               reason=form.cleaned_data["reason"])
            else:
                track_delivery(**scope, **form.cleaned_data)
        except ObjectDoesNotExist:
            raise Http404
        except (ValueError, ValidationError) as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Seguimiento actualizado.")
    return redirect("sales:document_detail", pk=pk)


@require_POST
def document_delivery(request, pk):
    from ..delivery_services import deliver_deferred_sale

    for action in ("read", "authorize"):
        denied = _require_document_permission(request, action)
        if denied:
            return denied
    company_id, store_id = _get_ids(request)
    quantities = {
        name[5:]: value.strip() for name, value in request.POST.items()
        if name.startswith("line_") and value.strip()
    }
    try:
        deliver_deferred_sale(
            document_id=pk, company_id=company_id, store_id=store_id, delivered_by=request.user,
            idempotency_key=request.POST.get("delivery_key"), quantities=quantities,
            transport=DispatchForm(request.POST).transport() if "method" in request.POST else None,
        )
    except SalesDocument.DoesNotExist:
        raise Http404
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Entrega registrada.")
    return redirect("sales:document_detail", pk=pk)


@require_POST
def document_copy(request, pk):
    redirect_resp = _require_document_permission(request, "manage")
    if redirect_resp:
        return redirect_resp
    _, store_id = _get_ids(request)
    get_object_or_404(SalesDocument, pk=pk, store_id=store_id)
    try:
        copied = copy_sales_document(pk, copied_by=request.user)
        messages.success(request, format_html("Documento copiado como borrador: {}.", _document_reference(copied)))
        return redirect("sales:document_edit", pk=copied.pk)
    except (SalesDocument.DoesNotExist, ValueError) as exc:
        messages.error(request, str(exc))
        return redirect("sales:document_list")


@require_POST
def document_delete(request, pk):
    redirect_resp = _require_document_permission(request, "manage")
    if redirect_resp:
        return redirect_resp
    _, store_id = _get_ids(request)
    document = get_object_or_404(SalesDocument, pk=pk, store_id=store_id)
    if hasattr(document, "pos_transaction"):
        messages.error(request, "Los borradores POS se descartan desde el punto de venta.")
        return redirect("sales:document_list")
    try:
        delete_sales_document_draft(pk, deleted_by=request.user)
        messages.success(request, format_html("Documento borrador eliminado: {}.", _document_reference(document, link=False)))
    except (SalesDocument.DoesNotExist, ValueError) as exc:
        messages.error(request, str(exc))
    return redirect("sales:document_list")


def document_issue(request, pk):
    redirect_resp = _require_document_permission(request, "authorize")
    if redirect_resp:
        return redirect_resp
    if request.method != "POST":
        return redirect("sales:document_list")
    _, store_id = _get_ids(request)
    document = get_object_or_404(SalesDocument, pk=pk, store_id=store_id)
    if hasattr(document, "pos_transaction"):
        messages.error(request, "El borrador POS debe cobrarse y emitirse desde el punto de venta.")
        return redirect(f"{reverse('pos:sale')}?draft={document.pos_transaction.pk}")
    if document.document_type.code in ("NV", "01", "03", "08"):
        if not document.payment_method_id:
            messages.error(request, "Selecciona una forma de pago antes de emitir el documento.")
            return redirect("sales:document_edit", pk=pk)
        if document.payment_method.is_credit and not document.due_date:
            messages.error(request, "Indica la fecha de vencimiento para la venta a crédito.")
            return redirect("sales:document_edit", pk=pk)
        if document.payment_method.is_credit and document.due_date < timezone.localtime(document.issue_date).date():
            messages.error(request, "El vencimiento no puede ser anterior a la emisión.")
            return redirect("sales:document_edit", pk=pk)
    try:
        transport = None
        if document.delivery_mode == "IMMEDIATE" and document.fulfillment_method != "PICKUP":
            transport = DispatchForm(request.POST).transport()
        v = issue_sales_document(pk, issued_by=request.user, transport=transport)
        messages.success(request, format_html("Documento emitido: {}.", _document_reference(v)))
    except (SalesDocument.DoesNotExist, ValueError) as exc:
        messages.error(request, str(exc))
        if document.fulfillment_method != "PICKUP":
            return redirect("sales:document_detail", pk=pk)
    return redirect("sales:document_list")


def document_void(request, pk):
    redirect_resp = _require_document_permission(request, "authorize")
    if redirect_resp:
        return redirect_resp
    if request.method != "POST":
        return redirect("sales:document_detail", pk=pk)
    _, store_id = _get_ids(request)
    document = get_object_or_404(SalesDocument, pk=pk, store_id=store_id)
    if hasattr(document, "pos_transaction"):
        messages.error(request, "Las ventas emitidas por POS se anulan desde el punto de venta.")
        return redirect(f"{reverse('pos:sale')}?draft={document.pos_transaction.pk}")
    reason = request.POST.get("reason", "")
    try:
        void_sales_document(pk, reason=reason, voided_by=request.user,
                            physical_return_confirmed=request.POST.get("physical_return_confirmed") == "1")
        messages.success(request, format_html("Documento de venta anulado: {}.", _document_reference(document)))
    except (SalesDocument.DoesNotExist, ValueError) as exc:
        messages.error(request, str(exc))
    return redirect("sales:document_detail", pk=pk)


def document_cancel(request, pk):
    redirect_resp = _require_document_permission(request, "manage")
    if redirect_resp:
        return redirect_resp
    if request.method != "POST":
        return redirect("sales:document_detail", pk=pk)
    _, store_id = _get_ids(request)
    document = get_object_or_404(SalesDocument, pk=pk, store_id=store_id)
    if hasattr(document, "pos_transaction"):
        messages.error(request, "Los borradores POS se descartan desde el punto de venta.")
        return redirect(f"{reverse('pos:sale')}?draft={document.pos_transaction.pk}")
    try:
        cancel_sales_document(pk, cancelled_by=request.user)
        messages.success(request, format_html("Documento de venta cancelado: {}.", _document_reference(document)))
    except (SalesDocument.DoesNotExist, ValueError) as exc:
        messages.error(request, str(exc))
    return redirect("sales:document_detail", pk=pk)


def document_credit(request, pk):
    """Genera una nota de crédito a partir de un comprobante ISSUED."""
    redirect_resp = _require_document_permission(request, "authorize")
    if redirect_resp:
        return redirect_resp

    company_id, store_id = _get_ids(request)
    sales_document = get_object_or_404(SalesDocument, pk=pk, store_id=store_id)

    if request.method == "POST":
        form = CreditNoteReasonForm(request.POST, company_id=company_id, store_id=store_id)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                note = create_credit_note(
                    sales_document_id=pk,
                    reason_code=cd["reason_code"],
                    reason_description=cd["reason_description"],
                    series=cd["series"],
                    created_by=request.user,
                )
                messages.success(request, format_html("Nota de crédito creada: {}.", _document_reference(note)))
                return redirect("sales:document_detail", pk=note.pk)
            except ValueError as exc:
                messages.error(request, str(exc))
    else:
        form = CreditNoteReasonForm(company_id=company_id, store_id=store_id)

    return render(request, "sales/document_credit_form.html", {
        "form": form,
        "sales_document": sales_document,
    })


def document_pdf(request, pk):
    redirect_resp = _require_document_permission(request, "read")
    if redirect_resp:
        return redirect_resp
    _, store_id = _get_ids(request)
    try:
        sales_document = get_document_detail(pk, store_id=store_id)
    except SalesDocument.DoesNotExist:
        raise Http404
    pos_transaction = getattr(sales_document, "pos_transaction", None)
    return commercial_pdf_response(
        request,
        CommercialPrintDocument(sales_document, "sales", pos_transaction),
    )


def document_print(request, pk):
    redirect_resp = _require_document_permission(request, "read")
    if redirect_resp:
        return redirect_resp
    _, store_id = _get_ids(request)
    try:
        sales_document = get_document_detail(pk, store_id=store_id)
    except SalesDocument.DoesNotExist:
        raise Http404
    pos_transaction = getattr(sales_document, "pos_transaction", None)
    return render_commercial_print(
        request,
        CommercialPrintDocument(sales_document, "sales", pos_transaction),
        back_url=reverse("sales:document_detail", args=[sales_document.pk]),
        pdf_url=reverse("sales:document_pdf", args=[sales_document.pk]),
    )
