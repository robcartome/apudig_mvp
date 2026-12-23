from uuid import UUID
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.http import Http404
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from apps.companies.models import Store
from apps.partners.forms import StoreDocumentSettingsForm
from apps.partners.services import set_store_document_types
from .admin import _get_active_company, _staff_required


@login_required
@require_http_methods(["GET", "POST"])
def store_document_settings(request):
    ok, error = _staff_required(request)
    if not ok:
        return error
    company = _get_active_company(request)
    stores = Store.objects.filter(company=company).order_by("name") if company else Store.objects.none()
    store_id = request.GET.get("store") or request.session.get("active_store_id")
    if store_id:
        try:
            store_id = UUID(str(store_id))
        except ValueError:
            raise Http404("Sucursal inválida.")
    store = get_object_or_404(stores, pk=store_id) if store_id else stores.first()
    form = StoreDocumentSettingsForm(request.POST if request.method == "POST" else None, store=store)
    if request.method == "POST" and store and form.is_valid():
        set_store_document_types(store, company=company, selections=form.selected())
        messages.success(request, "Comprobantes habilitados actualizados para la sucursal.")
        return redirect(reverse("users:store_document_settings") + f"?store={store.pk}")
    return render(request, "admin_panel/store_document_settings.html", {
        "active_tab": "configuracion", "stores": stores, "store": store,
        "rows": form.rows, "operations": form.operations, "form": form,
    })
