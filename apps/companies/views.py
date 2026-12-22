from django.contrib.auth.decorators import login_required
import mimetypes

from django.http import FileResponse, Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from .models import Company, CompanyBranding, Store, UserCompanyAccess
from .logo_images import normalized_logo_stream
from .middleware import _validate_uuid
from .selectors import (
    READ_GROUP_MEMBERS, get_user_selectable_accesses, group_company_contexts,
    group_stores, selectable_company_groups,
)
from .services import set_active_group_session, set_active_session


def _safe_next_url(request):
    next_url = request.POST.get("next") or request.GET.get("next")
    if next_url and url_has_allowed_host_and_scheme(
        url=next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return next_url
    return None


def select_company_context(request):
    # Superusuario: sincronizar siempre con todas las empresas y sucursales activas.
    # Se ejecuta en cada carga del selector para capturar nuevas empresas/sucursales.
    if request.user.is_superuser:
        for company in Company.objects.filter(is_active=True):
            UserCompanyAccess.objects.get_or_create(
                user=request.user, company=company, store=None,
                defaults={"is_default": False},
            )
            for store in Store.objects.filter(company=company, active=True):
                UserCompanyAccess.objects.get_or_create(
                    user=request.user, company=company, store=store,
                    defaults={"is_default": False},
                )

    accesses = get_user_selectable_accesses(request.user)
    next_url = _safe_next_url(request)

    # If there is only one possible context, auto-select it and continue.
    group_options = list(selectable_company_groups(request.user)) if request.method == "GET" else []
    if request.method == "GET" and (next_url or not group_options) and accesses.count() == 1:
        only_access = accesses.first()
        set_active_session(request, only_access)
        return redirect(next_url or "dashboard")

    if request.method == "POST":
        access_id = _validate_uuid(request.POST.get("access_id"))
        if not access_id:
            return HttpResponseBadRequest("Debes seleccionar una empresa/sucursal.")
        selected = get_object_or_404(accesses, id=access_id)
        set_active_session(request, selected)

        if next_url:
            return redirect(next_url)
        return redirect("dashboard")

    default_company = Company.objects.filter(id=request.session.get("active_company_id")).first()
    default_store = Store.objects.filter(id=request.session.get("active_store_id")).first()

    return render(
        request,
        "web/select_company.html",
        {
            "accesses": accesses,
            "default_company": default_company,
            "default_store": default_store,
            "group_options": group_options,
            "next": next_url,
        },
    )


@login_required
@never_cache
def select_company(request):
    return select_company_context(request)


@login_required
@require_POST
def select_company_group(request, pk):
    group = get_object_or_404(selectable_company_groups(request.user), pk=pk)
    set_active_group_session(request, group)
    from .group_navigation import GROUP_DESTINATIONS
    destination = request.POST.get("destination")
    route = GROUP_DESTINATIONS.get(destination, "company_group_workspace")
    master = _validate_uuid(request.POST.get("master"))
    if destination in {"prices", "traceability"} and master:
        from django.urls import reverse
        return redirect(f"{reverse(route)}?master={master}")
    return redirect(route)


@login_required
@require_safe
@never_cache
def company_group_workspace(request):
    from apps.inventory.group_catalog_selectors import can_read_catalog
    from apps.inventory.group_stock_selectors import group_stock_warehouses
    from apps.purchases.group_purchase_selectors import administrative_purchase_stores
    from apps.purchases.group_price_selectors import can_open_price_history

    group = request.active_company_group
    if group is None:
        raise Http404

    stores = list(group_stores(request.user, group.pk, READ_GROUP_MEMBERS).select_related("company"))
    companies = group_company_contexts(request.user, group.pk, READ_GROUP_MEMBERS).exclude(
        pk__in={store.company_id for store in stores},
    )
    return render(request, "web/company_group.html", {
        "group": group, "group_stores": stores, "group_companies": companies,
        "can_read_group_catalog": can_read_catalog(request.user, group.pk),
        "can_read_group_stock": group_stock_warehouses(request.user, group.pk).exists(),
        "can_read_group_purchases": administrative_purchase_stores(request.user, group.pk).exists(),
        "can_open_price_history": can_open_price_history(request.user, group.pk),
    })


@login_required
def branding_logo(request, pk):
    """Entrega el logo cargado sin publicar el resto de MEDIA_ROOT."""
    from apps.users.permissions import user_can_access_context

    if not user_can_access_context(request.user, pk):
        raise Http404
    branding = get_object_or_404(CompanyBranding, company_id=pk)
    if not branding.logo_file:
        raise Http404
    branding.logo_file.open("rb")
    try:
        logo_stream = normalized_logo_stream(branding.logo_file)
        branding.logo_file.close()
        content_type = "image/png"
    except (OSError, ValueError):
        branding.logo_file.seek(0)
        logo_stream = branding.logo_file
        content_type = mimetypes.guess_type(branding.logo_file.name)[0] or "application/octet-stream"
    response = FileResponse(logo_stream, content_type=content_type)
    response["Cache-Control"] = "private, no-cache, max-age=0, must-revalidate"
    return response
