from django.contrib import admin

from .models import (
    Brand,
    Category,
    ProductFamily,
    Movement,
    MovementDetail,
    PriceList,
    Product,
    ProductPrice,
    ProductSupplier,
    StockByWarehouse,
    Unit,
    Warehouse,
    WarehouseLocation,
)


class GlobalClassificationAdmin(admin.ModelAdmin):
    """These masters require global administration in Django admin.

    Company administrators use the tenant-scoped MVT maintenance instead.
    """
    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser and (obj is None or not self.is_protected(obj))

    def get_actions(self, request):
        actions = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions


@admin.register(ProductFamily)
class ProductFamilyAdmin(GlobalClassificationAdmin):
    list_display = ("code", "name", "company", "active", "last_category_number")
    search_fields = ("code", "name")
    list_filter = ("company", "active")
    readonly_fields = ("last_category_number",)

    def is_protected(self, obj):
        return obj.last_category_number or obj.categories.exists()

    def get_readonly_fields(self, request, obj=None):
        return self.readonly_fields + (("code", "company") if obj and self.is_protected(obj) else ())


@admin.register(Category)
class CategoryAdmin(GlobalClassificationAdmin):
    list_display = ("code", "name", "family", "numbering_prefix", "company", "active")
    search_fields = ("code", "name")
    list_filter = ("company", "active")
    readonly_fields = ("sequence_number", "numbering_prefix")

    def is_protected(self, obj):
        return obj.sequence_number is not None or obj.products.exists()

    def get_readonly_fields(self, request, obj=None):
        return self.readonly_fields + (("code", "company", "family") if obj and obj.sequence_number is not None else ())


@admin.register(Brand)
class BrandAdmin(admin.ModelAdmin):
    list_display = ("name", "active")
    search_fields = ("name",)
    list_filter = ("active",)


@admin.register(Unit)
class UnitAdmin(admin.ModelAdmin):
    list_display = ("code", "name")
    search_fields = ("code", "name")


@admin.register(PriceList)
class PriceListAdmin(admin.ModelAdmin):
    list_display = ("name", "description", "active")
    list_filter = ("active",)


@admin.register(Product)
class ProductAdmin(GlobalClassificationAdmin):
    def get_readonly_fields(self, request, obj=None):
        from .product_codes import has_product_operations
        if obj and obj.group_product_id:
            return ("sku", "company", "unit") if has_product_operations(obj) else ("company", "unit")
        return ("sku", "company") if obj and has_product_operations(obj) else ()

    def is_protected(self, obj):
        from .product_codes import can_delete_product
        return not can_delete_product(obj)[0]

    list_display = ("sku", "name", "price_sale", "price_purchase", "category", "brand", "unit", "active")
    list_filter = ("active", "category", "brand")
    search_fields = ("name", "sku", "barcode")
    ordering = ("name",)


@admin.register(ProductPrice)
class ProductPriceAdmin(admin.ModelAdmin):
    list_display = ("product", "price_list", "amount", "currency", "active")
    list_filter = ("price_list", "active")


@admin.register(ProductSupplier)
class ProductSupplierAdmin(admin.ModelAdmin):
    list_display = ("product", "supplier", "supplier_code", "purchase_price", "is_preferred", "active")
    list_filter = ("company", "supplier", "is_preferred", "active")
    search_fields = ("product__sku", "product__name", "supplier__name", "supplier_code", "supplier_product_name")
    list_select_related = ("product", "supplier", "company")


@admin.register(Warehouse)
class WarehouseAdmin(admin.ModelAdmin):
    list_display = ("name", "store", "is_default", "active")
    list_filter = ("store", "active", "is_default")
    search_fields = ("name",)


@admin.register(WarehouseLocation)
class WarehouseLocationAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "warehouse", "active")
    list_filter = ("warehouse", "active")
    search_fields = ("code", "name")


class ReadOnlyInventoryAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StockByWarehouse)
class StockByWarehouseAdmin(ReadOnlyInventoryAdmin):
    list_display = ("product", "warehouse", "quantity")
    list_filter = ("warehouse",)
    search_fields = ("product__sku", "product__name")


class MovementDetailInline(admin.TabularInline):
    model = MovementDetail
    extra = 0
    fields = ("product", "quantity", "unit_price", "physical_quantity")


@admin.register(Movement)
class MovementAdmin(ReadOnlyInventoryAdmin):
    list_display = ("operation_code", "type", "status", "date", "store", "warehouse", "number", "created_by")
    list_filter = ("type", "status", "store", "warehouse")
    search_fields = ("number", "reason")
    readonly_fields = ("operation_year", "operation_number")
    inlines = [MovementDetailInline]
