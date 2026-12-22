import uuid


def _validate_uuid(value) -> str | None:
    """Valida y normaliza un UUID de sesión; devuelve None si el valor es inválido."""
    if not value:
        return None
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError):
        return None


class ActiveCompanyMiddleware:
    """
    Inyecta active_company_id y active_store_id en cada request
    leyendo de la sesión. Valida que los valores sean UUIDs legítimos
    para prevenir inyección de sesión.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.active_company_group = None
        if request.session.get("work_context") == "group":
            from .selectors import selectable_company_groups

            request.active_company_id = None
            request.active_store_id = None
            request.session.pop("active_company_id", None)
            request.session.pop("active_store_id", None)
            group_id = _validate_uuid(request.session.get("active_group_id"))
            if group_id:
                request.active_company_group = selectable_company_groups(request.user).filter(pk=group_id).first()
            if request.active_company_group is None:
                request.session.pop("active_group_id", None)
                request.session.pop("work_context", None)
            return self.get_response(request)

        request.active_company_id = _validate_uuid(request.session.get("active_company_id"))
        request.active_store_id = _validate_uuid(request.session.get("active_store_id"))

        if request.user.is_authenticated and request.active_company_id:
            from apps.users.permissions import user_can_access_context

            if not user_can_access_context(
                request.user,
                request.active_company_id,
                request.active_store_id,
            ):
                request.session.pop("active_company_id", None)
                request.session.pop("active_store_id", None)
                request.active_company_id = None
                request.active_store_id = None
        return self.get_response(request)


class WorkContextNoticeMiddleware:
    """Explain a navigation context mismatch before entering a business view.

    Authorization failures and missing records still belong to the owning view.
    API requests retain their existing response contract.
    """

    COMPANY_NAMESPACES = {"inventory", "purchases", "sales", "partners", "pos", "treasury"}

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if not request.user.is_authenticated:
            return None
        match = request.resolver_match
        if match is None or request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return None
        route_parts = match.route.split("/")
        if "api" in route_parts or "api" in match.namespaces or (match.url_name or "").startswith("api_"):
            return None
        group_page = match.url_name == "company_group_workspace" or (
            match.namespace in self.COMPANY_NAMESPACES and "grupo" in route_parts
        )
        company_page = not group_page and (
            match.namespace in self.COMPANY_NAMESPACES or match.view_name == "dashboard"
        )
        active_group = getattr(request, "active_company_group", None)
        active_company = getattr(request, "active_company_id", None)
        if group_page and active_company:
            required_context = "group"
        elif company_page and active_group:
            required_context = "company"
        else:
            return None

        from django.shortcuts import render
        from django.utils.cache import add_never_cache_headers

        response = render(request, "web/work_context_notice.html", {
            "required_context": required_context,
            "cancelled_submission": request.method not in {"GET", "HEAD"},
        }, status=200 if request.method in {"GET", "HEAD"} else 409)
        add_never_cache_headers(response)
        return response
