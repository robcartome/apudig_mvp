from django.contrib import admin

from .models import (
    Company, CompanyBranding, CompanyDocumentSettings, CompanyGroup, CompanyOperationalSettings,
    Store, TaxRate, UserCompanyAccess, UserCompanyGroupAccess,
)
from .services import audit_company_group_change, save_group_configuration


class GroupConfigurationAdmin(admin.ModelAdmin):
    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        save_group_configuration(request.user, obj)


@admin.register(CompanyGroup)
class CompanyGroupAdmin(GroupConfigurationAdmin):
    list_display = ("name", "is_active")
    search_fields = ("name",)


@admin.register(UserCompanyGroupAccess)
class UserCompanyGroupAccessAdmin(GroupConfigurationAdmin):
    list_display = ("user", "group", "is_active", "can_manage_catalog")
    list_filter = ("group", "is_active")
    search_fields = ("user__email", "group__name")
    raw_id_fields = ("user",)

    def get_readonly_fields(self, request, obj=None):
        return ("user", "group") if obj else ()


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "ruc", "is_active")
    search_fields = ("name", "ruc")

    def get_exclude(self, request, obj=None):
        if not request.user.is_superuser:
            return ("group",)
        return super().get_exclude(request, obj)

    def save_model(self, request, obj, form, change):
        previous_group = None
        if change:
            previous_group = Company.objects.select_for_update().values_list("group_id", flat=True).get(pk=obj.pk)
        if not request.user.is_superuser:
            obj.group_id = previous_group
        super().save_model(request, obj, form, change)
        audit_company_group_change(request.user, obj, previous_group)


@admin.register(TaxRate)
class TaxRateAdmin(admin.ModelAdmin):
    list_display = ("company", "code", "affectation_type", "rate", "valid_from", "valid_until", "active", "is_default")
    list_filter = ("company", "affectation_type", "active", "is_default")
    search_fields = ("company__name", "code", "name")


@admin.register(CompanyBranding)
class CompanyBrandingAdmin(admin.ModelAdmin):
    list_display = (
        "company", "show_company_name_with_logo", "primary_color", "secondary_color",
    )
    search_fields = ("company__name",)


@admin.register(Store)
class StoreAdmin(admin.ModelAdmin):
    list_display = ("id", "company", "name", "active", "lock_movement_edits")
    list_filter = ("company", "active", "lock_movement_edits")
    search_fields = ("name",)


@admin.register(UserCompanyAccess)
class UserCompanyAccessAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "company", "store", "is_default")
    list_filter = ("company", "is_default")


@admin.register(CompanyDocumentSettings)
class CompanyDocumentSettingsAdmin(admin.ModelAdmin):
    list_display = ("id", "company", "document_type", "format", "template_name")
    list_filter = ("company",)
    search_fields = ("document_type",)


@admin.register(CompanyOperationalSettings)
class CompanyOperationalSettingsAdmin(admin.ModelAdmin):
    list_display = (
        "company", "inventory_allow_negative_stock", "sales_delivery_enabled",
        "sales_price_unit_editable", "purchases_price_unit_editable",
    )
    search_fields = ("company__name", "company__ruc")
