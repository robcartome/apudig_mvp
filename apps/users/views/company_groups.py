from functools import wraps

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from apps.companies.forms import CompanyGroupForm, CompanyGroupMemberForm, UserGroupAssignmentForm
from apps.companies.models import CompanyGroup, UserCompanyGroupAccess
from apps.companies.selectors import selectable_company_groups
from apps.companies.services import save_group_configuration, set_company_group, set_user_group_access

from .admin import _superuser_required


def _platform_view(view):
    @login_required
    @never_cache
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        allowed, response = _superuser_required(request)
        return view(request, *args, **kwargs) if allowed else response
    return wrapper


@_platform_view
@require_safe
def group_list(request):
    query = request.GET.get("q", "").strip()[:120]
    groups = CompanyGroup.objects.annotate(
        company_total=Count("companies", distinct=True),
        access_total=Count("user_accesses", filter=Q(user_accesses__is_active=True), distinct=True),
    ).order_by("name", "pk")
    if query:
        groups = groups.filter(name__icontains=query)
    page = Paginator(groups, 24).get_page(request.GET.get("page"))
    return render(request, "admin_panel/group_list.html", {
        "active_tab": "grupos", "page_obj": page, "query": query,
    })


@_platform_view
@require_http_methods(["GET", "POST"])
def group_create(request):
    form = CompanyGroupForm(request.POST or None, initial={"is_active": True})
    if request.method == "POST" and form.is_valid():
        group = save_group_configuration(request.user, form.save(commit=False))
        messages.success(request, "Grupo empresarial creado.")
        return redirect("users:group_detail", pk=group.pk)
    return render(request, "admin_panel/group_detail.html", {
        "active_tab": "grupos", "form": form,
    })


@_platform_view
@require_http_methods(["GET", "POST"])
def group_detail(request, pk):
    group = get_object_or_404(CompanyGroup, pk=pk)
    action = request.POST.get("action")
    form = CompanyGroupForm(request.POST if action == "settings" else None, instance=group)
    membership = CompanyGroupMemberForm(request.POST if action == "add_company" else None)
    if action == "settings" and form.is_valid():
        save_group_configuration(request.user, form.save(commit=False))
        messages.success(request, "Configuración del grupo guardada.")
        return redirect("users:group_detail", pk=pk)
    if action == "add_company" and membership.is_valid():
        try:
            company = set_company_group(request.user, membership.cleaned_data["company"].pk, group)
        except ValidationError as error:
            membership.add_error("company", error.messages[0])
        else:
            messages.success(request, f"{company.name} se incorporó al grupo.")
            return redirect("users:group_detail", pk=pk)

    companies = group.companies.order_by("name", "pk")
    grants = group.user_accesses.select_related("user").order_by("-is_active", "user__email", "pk")
    return render(request, "admin_panel/group_detail.html", {
        "active_tab": "grupos", "group": group, "form": form, "membership_form": membership,
        "companies": companies, "access_page": Paginator(grants, 20).get_page(request.GET.get("page")),
    })


@_platform_view
@require_POST
def group_remove_company(request, pk, company_pk):
    group = get_object_or_404(CompanyGroup, pk=pk)
    company = get_object_or_404(group.companies, pk=company_pk)
    try:
        set_company_group(request.user, company.pk, group, remove=True)
    except ValidationError as error:
        messages.error(request, error.messages[0])
    else:
        messages.success(request, f"{company.name} se retiró del grupo.")
    return redirect("users:group_detail", pk=pk)


@_platform_view
@require_http_methods(["GET", "POST"])
def user_groups(request, pk):
    target = get_object_or_404(get_user_model(), pk=pk)
    grants = target.company_group_accesses.select_related("group").order_by("-is_active", "group__name")
    form = UserGroupAssignmentForm(request.POST if request.method == "POST" else None, user=target)
    if request.method == "POST" and form.is_valid():
        try:
            set_user_group_access(
                request.user, target, form.cleaned_data["group"], active=True,
                manage_catalog=form.cleaned_data["can_manage_catalog"], create_only=True,
            )
        except ValidationError as error:
            form.add_error("group", error.messages[0])
        else:
            messages.success(request, "Acceso al grupo asignado.")
            return redirect("users:user_groups", pk=pk)
    selectable_ids = set(selectable_company_groups(target).values_list("pk", flat=True))
    for grant in grants:
        grant.can_enter_group = grant.group_id in selectable_ids
    return render(request, "admin_panel/user_groups.html", {
        "active_tab": "usuarios", "target": target, "form": form, "grants": grants,
    })


@_platform_view
@require_POST
def user_group_update(request, pk, group_pk):
    grant = get_object_or_404(UserCompanyGroupAccess.objects.select_related("group", "user"), user_id=pk, group_id=group_pk)
    try:
        set_user_group_access(
            request.user, grant.user, grant.group, active=request.POST.get("is_active") == "on",
            manage_catalog=request.POST.get("can_manage_catalog") == "on",
        )
    except ValidationError as error:
        messages.error(request, error.messages[0])
    else:
        messages.success(request, "Acceso al grupo actualizado.")
    return redirect("users:user_groups", pk=pk)
