from rest_framework.exceptions import PermissionDenied
from rest_framework.views import APIView

from apps.companies.middleware import _validate_uuid
from apps.core.managers import filter_by_company
from apps.users.permissions import user_can_access_context, user_has_company_permission


class BaseCompanyAPIView(APIView):
    """Reusable API base that resolves and applies active company scoping."""

    company_required = False

    def get_company_id(self):
        raw_request = getattr(self.request, "_request", None)

        auth_company_id = None
        if isinstance(self.request.auth, dict):
            auth_company_id = self.request.auth.get("company_id")

        active_company_id = (
            getattr(self.request, "active_company_id", None)
            or (getattr(raw_request, "active_company_id", None) if raw_request else None)
        )
        session = getattr(raw_request, "session", None) if raw_request else None
        session_company_id = session.get("active_company_id") if session is not None else None

        company_id = (
            auth_company_id
            or active_company_id
            or session_company_id
        )

        if self.company_required and not company_id:
            return None
        return company_id

    def scope_queryset(self, queryset):
        return filter_by_company(queryset, self.get_company_id())

    def require_company_context(self, permission_code):
        """Resolve company and store from a single source and revalidate the grant."""
        if isinstance(self.request.auth, dict):
            company = self.request.auth.get("company_id")
            store = self.request.auth.get("store_id")
        else:
            company = getattr(self.request, "active_company_id", None)
            store = getattr(self.request, "active_store_id", None)

        company_id = _validate_uuid(company)
        store_id = _validate_uuid(store)
        user = self.request.user
        if (
            not company_id
            or (store and not store_id)
            or not user_can_access_context(user, company_id, store_id)
            or not user_has_company_permission(user, company_id, permission_code, store_id)
        ):
            raise PermissionDenied("Selecciona una empresa o sucursal autorizada para esta acción.")
        return company_id, store_id
