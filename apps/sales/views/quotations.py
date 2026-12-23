"""
sales/views/quotations.py — Vistas del ciclo de cotizaciones.

Rutas:
  quotation_list    GET      /ventas/cotizaciones/
  quotation_create  GET+POST /ventas/cotizaciones/nueva/
  quotation_detail  GET      /ventas/cotizaciones/<uuid:pk>/
  quotation_update  GET+POST /ventas/cotizaciones/<uuid:pk>/editar/   (solo DRAFT)
  quotation_approve POST     /ventas/cotizaciones/<uuid:pk>/aprobar/
  quotation_reject  POST     /ventas/cotizaciones/<uuid:pk>/rechazar/
  quotation_cancel  POST     /ventas/cotizaciones/<uuid:pk>/cancelar/
"""
from decimal import Decimal, ROUND_HALF_UP

from django.contrib import messages
from django.core.paginator import Paginator
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.html import format_html
from django.views.decorators.http import require_GET

from apps.partners.document_policy import enabled_document_types
from apps.sales.forms import QuotationHeaderForm, QuotationLineFormSet
from apps.sales.models import SalesDocument, SalesQuotation, QUOTATION_STATUS_CHOICES, DocumentSeries
from apps.sales.selectors import search_quotations, get_quotation_detail
from apps.sales.services import (
    approve_quotation,
    cancel_quotation,
    create_quotation,
    normalize_taxed_line_rates,
    reject_quotation,
    update_quotation,
)
from apps.inventory.models import PriceList, Unit, Warehouse
from apps.inventory.pricing import tax_rate_for_company
from apps.core.list_filters import read_list_filters, sort_queryset
from apps.users.permissions import user_has_company_permission

QUOTATION_SORTS = {
    "issue_date": ("issue_date", "created_at"),
    "series": ("series_code", "number"),
    "number": ("number", "series_code"),
    "customer": "customer_legal_name",
    "payment_method": "payment_method__name",
    "valid_until": "valid_until",
    "currency": "currency",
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


def _lines_from_formset(formset) -> list[dict]:
    lines = []
    for form in formset:
        if not form.cleaned_data or form.cleaned_data.get("DELETE"):
            continue
        if not form.cleaned_data.get("product") and not form.cleaned_data.get("is_manual"):
            continue
        lines.append(form.cleaned_data)
    return lines


def _quotation_reference(quotation):
    return format_html(
        '<a href="{}"><strong>{}</strong></a>',
        reverse("sales:quotation_detail", args=[quotation.pk]),
        f"{quotation.series_code}-{quotation.number:08d}",
    )


def _quantity_form_value(value):
    """Presenta cantidades con los 2 decimales admitidos por el formulario."""
    return format(
        Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        "f",
    )


def _build_lines_view(quotation) -> list[dict]:
    """Arma una vista de líneas con valor unitario sin/con IGV."""
    lines_view = []
    for line in quotation.lines.all():
        unit_price_ex = Decimal(str(line.unit_price or 0))
        igv_rate = Decimal(str(line.igv_rate or 0))
        multiplier = Decimal("1") + (igv_rate / Decimal("100")) if line.tax_type == "10" else Decimal("1")
        unit_price_inc = (unit_price_ex * multiplier).quantize(Decimal("0.01"))
        lines_view.append({
            "line": line,
            "unit_price_ex": unit_price_ex,
            "unit_price_inc": unit_price_inc,
        })
    return lines_view

def _default_quotation_series(company_id, store_id):
    if not company_id or not store_id:
        return None
    return (
        DocumentSeries.objects.filter(
            company_id=company_id,
            store_id=store_id,
            document_type__code="COT",
            document_type__in=enabled_document_types(store_id, "SALES", company_id),
            active=True,
        )
        .order_by("series")
        .first()
    )


# ── Vistas ────────────────────────────────────────────────────────────────────

def quotation_list(request):
    redirect_resp = _require_auth(request)
    if redirect_resp:
        return redirect_resp

    _, store_id = _get_ids(request)
    filters = read_list_filters(request)
    qs = search_quotations(
        store_id, query=filters["q"] or None, status=filters["status"] or None,
        date_from=filters["date_from_value"], date_to=filters["date_to_value"],
        created_from=filters["created_from_value"], created_to=filters["created_to_value"],
        number=filters["number"] or None, series=filters["series"] or None,
        customer=filters["party"] or None, total_min=filters["total_min_value"],
        total_max=filters["total_max_value"],
    )
    qs, table_sort = sort_queryset(
        request, qs, QUOTATION_SORTS, default=("issue_date", "desc")
    )
    paginator = Paginator(qs, 80)
    page_obj = paginator.get_page(request.GET.get("page"))

    return render(request, "sales/quotation_list.html", {
        "page_obj": page_obj,
        "table_sort": table_sort,
        "query": filters["q"],
        "status": filters["status"],
        "status_choices": QUOTATION_STATUS_CHOICES,
        "list_filters": filters,
        "filter_search_placeholder": "Cliente, documento, serie o número",
        "filter_date_label": "Fechas de emisión",
        "filter_collapse_id": "quotationAdvancedFilters",
        "filter_advanced_template": "sales/partials/commercial_list_filters.html",
        "filter_reset_url": reverse("sales:quotation_list"),
    })


def quotation_create(request):
    redirect_resp = _require_auth(request)
    if redirect_resp:
        return redirect_resp

    company_id, store_id = _get_ids(request)
    price_lists = PriceList.objects.filter(
        company_id=company_id, active=True
    ).order_by("name") if company_id else PriceList.objects.none()
    default_pl = PriceList.objects.filter(company_id=company_id, is_default=True, active=True).first() if company_id else None
    default_series = _default_quotation_series(company_id, store_id)

    if request.method == "POST":
        header_form = QuotationHeaderForm(
            request.POST, company_id=company_id, store_id=store_id, user=request.user
        )
        line_formset = QuotationLineFormSet(request.POST, prefix="lines")

        if header_form.is_valid() and line_formset.is_valid():
            cd = header_form.cleaned_data
            lines = normalize_taxed_line_rates(
                _lines_from_formset(line_formset),
                cd.get("igv_rate_default"),
            )
            if not lines:
                messages.error(request, "La cotización debe tener al menos una línea.")
            else:
                series = cd.get("series") or _default_quotation_series(company_id, store_id)
                if not series:
                    messages.error(request, "No hay una serie activa para cotizaciones en esta sucursal.")
                    series = None
                if not series:
                    return render(request, "sales/quotation_form.html", {
                        "header_form": header_form,
                        "line_formset": line_formset,
                        "title": "Nueva cotización",
                        "price_lists": price_lists,
                        "default_price_list_id": str(default_pl.pk) if default_pl else "",
                        "igv_rate": tax_rate_for_company(company_id),
                        "units": Unit.objects.all(),
                    })
                try:
                    q = create_quotation(
                        store_id=str(cd["store"].pk),
                        customer=cd["customer"],
                        series=series,
                        number=cd.get("number"),
                        lines=lines,
                        created_by=request.user,
                        issue_date=cd["issue_date"],
                        valid_until=cd.get("valid_until"),
                        currency=cd.get("currency", "PEN"),
                        exchange_rate=cd.get("exchange_rate") or 1,
                        price_list=cd.get("price_list"),
                        notes=cd.get("notes", ""),
                        internal_reference=cd.get("internal_reference", ""),
                        payment_method=cd.get("payment_method"),
                        means_of_payment=cd.get("means_of_payment"),
                        seller_name=cd.get("seller_name", ""),
                    )
                    messages.success(request, format_html("Cotización creada: {}.", _quotation_reference(q)))
                    return redirect("sales:quotation_detail", pk=q.pk)
                except ValueError as exc:
                    messages.error(request, str(exc))
    else:
        header_form = QuotationHeaderForm(
            initial={"store": store_id, "series": default_series.pk if default_series else None},
            company_id=company_id, store_id=store_id, user=request.user,
        )
        line_formset = QuotationLineFormSet(prefix="lines")

    return render(request, "sales/quotation_form.html", {
        "header_form": header_form,
        "line_formset": line_formset,
        "title": "Nueva cotización",
        "price_lists": price_lists,
        "default_price_list_id": str(default_pl.pk) if default_pl else "",
        "igv_rate": tax_rate_for_company(company_id),
        "units": Unit.objects.all(),
    })


def quotation_detail(request, pk):
    redirect_resp = _require_auth(request)
    if redirect_resp:
        return redirect_resp

    company_id, store_id = _get_ids(request)
    try:
        quotation = get_quotation_detail(pk)
    except SalesQuotation.DoesNotExist:
        raise Http404
    if str(quotation.store_id) != str(store_id):
        raise Http404

    lines_view = _build_lines_view(quotation)
    return render(request, "sales/quotation_detail.html", {
        "quotation": quotation,
        "lines_view": lines_view,
        "converted_document": SalesDocument.objects.filter(
            source_quotation=quotation
        ).first(),
        "sales_document_series": DocumentSeries.objects.filter(
            company_id=company_id,
            store_id=store_id,
            document_type__code__in=("NV", "01", "03"),
            document_type__in=enabled_document_types(store_id, "SALES", company_id),
            active=True,
        ).order_by("document_type", "series"),
        "warehouses": Warehouse.objects.filter(
            store_id=store_id, active=True
        ).order_by("name"),
        "can_manage_sales_documents": user_has_company_permission(
            request.user, company_id, "manage.sales.documents", store_id
        ),
    })


@require_GET
def quotation_preview(request, pk):
    """Vista rápida HTML para modal desde la lista de cotizaciones."""
    redirect_resp = _require_auth(request)
    if redirect_resp:
        return redirect_resp

    try:
        quotation = get_quotation_detail(pk)
    except SalesQuotation.DoesNotExist:
        raise Http404

    lines_view = _build_lines_view(quotation)
    return render(request, "sales/partials/quotation_preview_content.html", {
        "quotation": quotation,
        "lines_view": lines_view,
    })


def quotation_update(request, pk):
    redirect_resp = _require_auth(request)
    if redirect_resp:
        return redirect_resp

    company_id, store_id = _get_ids(request)
    quotation = get_object_or_404(SalesQuotation, pk=pk, store_id=store_id)

    if quotation.status != "DRAFT":
        messages.error(request, "Solo se pueden editar cotizaciones en estado Borrador.")
        return redirect("sales:quotation_detail", pk=pk)

    if request.method == "POST":
        header_form = QuotationHeaderForm(
            request.POST, instance=quotation, company_id=company_id,
            store_id=store_id, user=request.user,
        )
        line_formset = QuotationLineFormSet(request.POST, prefix="lines")

        if header_form.is_valid() and line_formset.is_valid():
            cd = header_form.cleaned_data
            lines = normalize_taxed_line_rates(
                _lines_from_formset(line_formset),
                cd.get("igv_rate_default"),
            )
            if not lines:
                messages.error(request, "La cotización debe tener al menos una línea.")
            else:
                series = cd.get("series") or _default_quotation_series(company_id, store_id)
                if not series:
                    messages.error(request, "No hay una serie activa para cotizaciones en esta sucursal.")
                    return render(request, "sales/quotation_form.html", {
                        "header_form": header_form,
                        "line_formset": line_formset,
                        "title": "Editar cotización",
                        "quotation": quotation,
                        "price_lists": PriceList.objects.filter(company_id=company_id, active=True).order_by("name") if company_id else PriceList.objects.none(),
                        "default_price_list_id": str(PriceList.objects.filter(company_id=company_id, is_default=True, active=True).values_list("pk", flat=True).first() or ""),
                        "igv_rate": tax_rate_for_company(company_id),
                        "units": Unit.objects.all(),
                    })
                try:
                    update_quotation(
                        quotation_id=pk,
                        lines=lines,
                        store=cd["store"],
                        customer=cd["customer"],
                        issue_date=cd["issue_date"],
                        valid_until=cd.get("valid_until"),
                        currency=cd.get("currency", "PEN"),
                        payment_method=cd.get("payment_method"),
                        means_of_payment=cd.get("means_of_payment"),
                        seller_name=cd.get("seller_name", ""),
                        series=series,
                        number=cd.get("number"),
                        exchange_rate=cd.get("exchange_rate", 1),
                        price_list=cd.get("price_list"),
                        notes=cd.get("notes", ""),
                        internal_reference=cd.get("internal_reference", ""),
                    )
                    messages.success(request, format_html("Cotización actualizada: {}.", _quotation_reference(quotation)))
                    return redirect("sales:quotation_detail", pk=pk)
                except ValueError as exc:
                    messages.error(request, str(exc))
    else:
        header_form = QuotationHeaderForm(
            instance=quotation, company_id=company_id,
            store_id=store_id, user=request.user,
        )
        initial = [
            {
                "product": "" if line.is_manual else str(line.product_id),
                "product_name": "" if line.is_manual else line.product.name,
                "product_sku": "" if line.is_manual else line.product.sku,
                "unit": str(line.unit_id or line.product.unit_id),
                "product_unit": line.unit_code,
                "product_unit_id": str(line.unit_id or line.product.unit_id),
                "base_unit_id": str(line.product.unit_id),
                "base_unit_code": line.product.unit.code,
                "product_units": [] if line.is_manual else line.product.unit_conversions.filter(active=True).select_related("unit"),
                "description": line.description if line.is_manual else line.printable_secondary_description,
                "product_code": line.product_code,
                "is_manual": line.is_manual,
                "quantity": _quantity_form_value(line.quantity),
                "unit_price": line.unit_price,
                "price_with_igv": line.price_unit,
                "discount_amount": line.discount_amount,
                "tax_type": line.tax_type,
                "igv_rate": line.igv_rate,
                "memo": line.memo,
            }
            for line in quotation.lines.select_related("product__unit").all()
        ]
        line_formset = QuotationLineFormSet(initial=initial, prefix="lines")

    return render(request, "sales/quotation_form.html", {
        "header_form": header_form,
        "line_formset": line_formset,
        "title": "Editar cotización",
        "quotation": quotation,
        "price_lists": PriceList.objects.filter(company_id=company_id, active=True).order_by("name") if company_id else PriceList.objects.none(),
        "default_price_list_id": str(PriceList.objects.filter(company_id=company_id, is_default=True, active=True).values_list("pk", flat=True).first() or ""),
        "igv_rate": tax_rate_for_company(company_id),
        "units": Unit.objects.all(),
    })


# ── Transiciones de estado ────────────────────────────────────────────────────

def _status_transition(request, pk, service_fn, success_msg):
    redirect_resp = _require_auth(request)
    if redirect_resp:
        return redirect_resp

    if request.method != "POST":
        return redirect("sales:quotation_detail", pk=pk)

    quotation = get_object_or_404(SalesQuotation, pk=pk, store_id=_get_ids(request)[1])
    try:
        service_fn(pk)
        messages.success(
            request,
            format_html("{}: {}.", success_msg.rstrip("."), _quotation_reference(quotation)),
        )
    except (ValueError, SalesQuotation.DoesNotExist) as exc:
        messages.error(request, str(exc))
    return redirect("sales:quotation_detail", pk=pk)


def quotation_approve(request, pk):
    return _status_transition(request, pk, approve_quotation, "Cotización aprobada.")


def quotation_reject(request, pk):
    return _status_transition(request, pk, reject_quotation, "Cotización rechazada.")


def quotation_cancel(request, pk):
    return _status_transition(request, pk, cancel_quotation, "Cotización cancelada.")


# ── Copiar cotización ─────────────────────────────────────────────────────────

def quotation_copy(request, pk):
    redirect_resp = _require_auth(request)
    if redirect_resp:
        return redirect_resp

    company_id, store_id = _get_ids(request)
    source = get_object_or_404(SalesQuotation, pk=pk, store_id=store_id)

    initial_lines = [
        {
            "product": "" if line.is_manual else str(line.product_id),
            "product_name": "" if line.is_manual else line.product.name,
            "product_sku": "" if line.is_manual else line.product.sku,
            "unit": str(line.unit_id or line.product.unit_id),
            "product_unit": line.unit_code,
            "product_unit_id": str(line.unit_id or line.product.unit_id),
            "base_unit_id": str(line.product.unit_id),
            "base_unit_code": line.product.unit.code,
            "product_units": [] if line.is_manual else line.product.unit_conversions.filter(active=True).select_related("unit"),
            "description": line.description if line.is_manual else line.printable_secondary_description,
            "product_code": line.product_code,
            "is_manual": line.is_manual,
            "quantity": _quantity_form_value(line.quantity),
            "unit_price": line.unit_price,
            "price_with_igv": line.price_unit,
            "discount_amount": line.discount_amount,
            "tax_type": line.tax_type,
            "igv_rate": line.igv_rate,
            "memo": line.memo,
        }
        for line in source.lines.select_related("product__unit").all()
    ]

    if request.method == "POST":
        header_form = QuotationHeaderForm(
            request.POST, company_id=company_id, store_id=store_id, user=request.user
        )
        line_formset = QuotationLineFormSet(request.POST, prefix="lines")

        if header_form.is_valid() and line_formset.is_valid():
            cd = header_form.cleaned_data
            lines = normalize_taxed_line_rates(
                _lines_from_formset(line_formset),
                cd.get("igv_rate_default"),
            )
            if not lines:
                messages.error(request, "La cotización debe tener al menos una línea.")
            else:
                series = cd.get("series") or _default_quotation_series(company_id, store_id)
                if not series:
                    messages.error(request, "No hay una serie activa para cotizaciones en esta sucursal.")
                    return render(request, "sales/quotation_form.html", {
                        "header_form": header_form,
                        "line_formset": line_formset,
                        "title": "Copiar cotización",
                        "price_lists": PriceList.objects.filter(company_id=company_id, active=True).order_by("name") if company_id else PriceList.objects.none(),
                        "default_price_list_id": str(PriceList.objects.filter(company_id=company_id, is_default=True, active=True).values_list("pk", flat=True).first() or ""),
                        "igv_rate": tax_rate_for_company(company_id),
                        "units": Unit.objects.all(),
                    })
                try:
                    q = create_quotation(
                        store_id=str(cd["store"].pk),
                        customer=cd["customer"],
                        series=series,
                        lines=lines,
                        created_by=request.user,
                        issue_date=cd["issue_date"],
                        valid_until=cd.get("valid_until"),
                        currency=cd.get("currency", "PEN"),
                        exchange_rate=cd.get("exchange_rate") or 1,
                        price_list=cd.get("price_list"),
                        notes=cd.get("notes", ""),
                        internal_reference=cd.get("internal_reference", ""),
                        payment_method=cd.get("payment_method"),
                        means_of_payment=cd.get("means_of_payment"),
                        seller_name=cd.get("seller_name", ""),
                    )
                    messages.success(request, format_html("Cotización copiada: {}.", _quotation_reference(q)))
                    return redirect("sales:quotation_detail", pk=q.pk)
                except ValueError as exc:
                    messages.error(request, str(exc))
    else:
        from django.utils import timezone
        initial_header = {
            "store": source.store_id,
            "customer": source.customer_id,
            "customer_text": f"{source.customer.document_number} — {source.customer.legal_name}" if source.customer_id else "",
            "series": source.series_id,
            "issue_date": timezone.now().date(),
            "currency": source.currency,
            "notes": source.notes,
            "internal_reference": source.internal_reference,
            "seller_name": source.seller_name,
            "exchange_rate": source.exchange_rate,
            "payment_method": source.payment_method_id,
            "means_of_payment": source.means_of_payment_id,
        }
        header_form = QuotationHeaderForm(
            initial=initial_header, company_id=company_id,
            store_id=store_id, user=request.user,
        )
        line_formset = QuotationLineFormSet(initial=initial_lines, prefix="lines")

    return render(request, "sales/quotation_form.html", {
        "header_form": header_form,
        "line_formset": line_formset,
        "title": "Copiar cotización",
        "price_lists": PriceList.objects.filter(company_id=company_id, active=True).order_by("name") if company_id else PriceList.objects.none(),
        "default_price_list_id": str(PriceList.objects.filter(company_id=company_id, is_default=True, active=True).values_list("pk", flat=True).first() or ""),
        "igv_rate": tax_rate_for_company(company_id),
        "units": Unit.objects.all(),
    })


# ── API: previsualizar siguiente número de una serie ─────────────────────────

@require_GET
def api_series_next_number(request, pk):
    """Devuelve el siguiente número (sin incrementar) para la serie dada."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Unauthorized"}, status=401)
    company_id, store_id = _get_ids(request)
    try:
        series = DocumentSeries.objects.get(
            pk=pk, company_id=company_id, store_id=store_id, active=True
        )
        raw_number = (request.GET.get("number") or "").strip()
        if raw_number:
            if not raw_number.isdigit() or int(raw_number) < 1:
                return JsonResponse({"available": False, "message": "Correlativo inválido."})
            query = SalesQuotation.objects.filter(series=series, number=int(raw_number))
            exclude_id = request.GET.get("exclude")
            if exclude_id:
                query = query.exclude(pk=exclude_id)
            available = not query.exists()
            return JsonResponse({
                "available": available,
                "message": "" if available else f"Ya existe la cotización {series.series}-{int(raw_number):08d}.",
            })
        return JsonResponse({
            "next_number": series.current_number + 1,
            "series_code": series.series,
            "formatted": f"{series.series}-{series.current_number + 1:08d}",
        })
    except DocumentSeries.DoesNotExist:
        return JsonResponse({"error": "Serie no encontrada"}, status=404)
