from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from apps.companies.selectors import group_company_contexts

from .group_price_selectors import (
    CRITERION, PUBLISH_REFERENCE, can_open_price_history, comparable_line, destination_references,
    administrative_price_history_stores, last_price_changes, latest_company_prices, link_events,
    price_history_lines, price_history_stores, price_masters, publication_destinations,
)
from .group_price_services import latest_link_id, publish_reference, revoke_reference


def _group(request):
    group = request.active_company_group
    if group is None:
        raise Http404
    return group


def _history_url(master_id):
    return f"{reverse('purchases:group_price_history')}?master={master_id}"


def _reference_rows(references, eligible_lines, companies, group_id, master):
    sources = eligible_lines.in_bulk({reference.source_line_id for reference in references})
    product_ids = {source.product_id for source in sources.values()}
    product_ids.update(ref.destination_id for ref in references)
    events = link_events(group_id, product_ids)
    for reference in references:
        source = sources.get(reference.source_line_id)
        if source and source.product.group_product_id != master.pk:
            source = None
        source_current = source and latest_link_id(events[str(source.product_id)]) == reference.snapshot.get("source_link")
        destination = reference.destination
        destination_current = (
            destination.active and destination.group_product_id == master.pk
            and latest_link_id(events[str(destination.pk)]) == reference.snapshot.get("destination_link")
        )
        yield {
            "reference": reference, "source": source,
            "effective": bool(source_current and destination_current and master.active and reference.closed_at is None),
            "can_revoke": destination.company_id in companies and reference.closed_at is None,
        }


@login_required
@require_safe
@never_cache
def group_price_history(request):
    group = _group(request)
    if not can_open_price_history(request.user, group.pk):
        raise Http404
    lines = price_history_lines(administrative_price_history_stores(request.user, group.pk), group.pk)
    references = destination_references(request.user, group.pk)
    form = forms.Form(request.GET)
    form.fields["master"] = forms.ModelChoiceField(
        label="Producto maestro", queryset=price_masters(group.pk, lines, references), required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    context = {"group": group, "form": form, "criterion": CRITERION}
    if not form.is_valid():
        return render(request, "purchases/group_price_history.html", context, status=400)
    master = form.cleaned_data["master"]
    if master:
        selected = lines.filter(product__group_product=master)
        chronological = selected.order_by("-purchase_document__issue_date", "-purchase_document__created_at", "-position", "-pk")
        page = Paginator(chronological, 25).get_page(request.GET.get("page"))
        events = link_events(group.pk, selected.order_by().values_list("product_id", flat=True).distinct())
        companies = set(group_company_contexts(
            request.user, group.pk, PUBLISH_REFERENCE, explicit=True,
        ).values_list("pk", flat=True))
        destination_companies = set(publication_destinations(
            request.user, group.pk, master.pk, None,
        ).order_by().values_list("company_id", flat=True))
        comparisons = [comparable_line(line, events[str(line.product_id)]) for line in page]
        for row in comparisons:
            row["can_publish"] = master.active and bool(
                destination_companies - {row["line"].purchase_document.company_id}
            )
        refs = Paginator(references.filter(master=master), 20).get_page(request.GET.get("references_page"))
        context.update(
            master=master, page_obj=page, comparisons=comparisons, changes=last_price_changes(selected, events),
            latest_prices=latest_company_prices(selected, group.pk),
            reference_page=refs, references=list(_reference_rows(refs, lines, companies, group.pk, master)),
            list_filters={"pagination_query": f"master={master.pk}&references_page={refs.number}"},
        )
    return render(request, "purchases/group_price_history.html", context)


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def group_price_publish(request, line_id):
    group = _group(request)
    line = get_object_or_404(price_history_lines(price_history_stores(request.user, group.pk), group.pk), pk=line_id)
    master = line.product.group_product
    destinations = publication_destinations(request.user, group.pk, master.pk, line.product.company_id)
    if not master.active or not destinations.exists():
        raise Http404
    events = link_events(group.pk, [line.product_id])
    comparison = comparable_line(line, events[str(line.product_id)])
    if comparison["amount"] is None:
        raise Http404
    form = forms.Form(request.POST if request.method == "POST" else None)
    form.fields["destination"] = forms.ModelChoiceField(
        label="Producto en la empresa destino", queryset=destinations,
        label_suffix="", widget=forms.Select(attrs={"class": "form-select"}),
    )
    form.fields["destination"].label_from_instance = lambda product: f"{product.company.name} · {product.sku} · {product.name}"
    if request.method == "POST" and form.is_valid():
        try:
            publish_reference(request.user, group.pk, line_id, form.cleaned_data["destination"].pk)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, "Referencia publicada.")
            return redirect(_history_url(master.pk))
    return render(request, "purchases/group_price_publish.html", {
        "master": master, "row": comparison, "line": line, "form": form, "criterion": CRITERION,
    })


@login_required
@require_POST
@never_cache
def group_price_revoke(request, pk):
    group = _group(request)
    reference = revoke_reference(request.user, group.pk, pk)
    messages.success(request, "Referencia revocada.")
    return redirect(_history_url(reference.master_id))
