from django.db.models import DecimalField, Prefetch, Q, Sum
from django.db.models.functions import Coalesce
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, permissions

from apps.api.v1.base import BaseCompanyAPIView
from apps.api.v1.inventory.serializers import (
    CategorySerializer,
    BrandSerializer,
    DocumentTypeSerializer,
    ProductDetailSerializer,
    ProductListSerializer,
    UnitSerializer,
    WarehouseSerializer,
    WarehouseUpdateSerializer,
)
from apps.inventory import selectors as inventory_selectors
from apps.inventory.models import ProductPrice, StockByWarehouse, Warehouse
from apps.partners.models import DocumentType
from apps.users.permissions import accessible_stores


READ_INVENTORY_PRODUCTS = "read.inventory.products"
MANAGE_WAREHOUSES = "manage.inventory.warehouses"


def inventory_store_scope(user, company_id, store_id, permission_code=None):
    stores = accessible_stores(user, permission_code).filter(company_id=company_id)
    return stores.filter(pk=store_id) if store_id else stores


def scoped_stock_rows(stores):
    from apps.inventory.reservation_services import with_stock_availability
    return with_stock_availability(StockByWarehouse.objects.filter(warehouse__store__in=stores)).select_related("warehouse").order_by("warehouse__name")


class ProductListAPIView(BaseCompanyAPIView, generics.ListAPIView):
    serializer_class = ProductListSerializer
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        tags=["Inventory"],
        summary="List products",
        description="List products with optional search, brand/category filters and limit/offset pagination.",
        parameters=[
            OpenApiParameter(name="search", required=False, type=str, description="Search by name or SKU."),
            OpenApiParameter(name="brand", required=False, type=str, description="Filter by brand UUID."),
            OpenApiParameter(name="category", required=False, type=str, description="Filter by category UUID."),
            OpenApiParameter(name="limit", required=False, type=int, description="Pagination size (max 100)."),
            OpenApiParameter(name="offset", required=False, type=int, description="Pagination offset."),
        ],
        responses={200: ProductListSerializer(many=True)},
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        company_id, store_id = self.require_company_context(READ_INVENTORY_PRODUCTS)
        stores = inventory_store_scope(self.request.user, company_id, store_id)
        search = (self.request.query_params.get("search") or "").strip()
        brand = (self.request.query_params.get("brand") or "").strip()
        category = (self.request.query_params.get("category") or "").strip()

        qs = inventory_selectors.get_products(company_id=company_id, active_only=True)
        if search:
            qs = qs.filter(Q(name__icontains=search) | Q(sku__icontains=search))
        if brand:
            qs = qs.filter(brand_id=brand)
        if category:
            qs = qs.filter(category_id=category)

        return qs.annotate(
            stock=Coalesce(
                Sum("stocks__quantity", filter=Q(stocks__warehouse__store__in=stores)),
                0, output_field=DecimalField(max_digits=14, decimal_places=3),
            )
        )


class ProductDetailAPIView(BaseCompanyAPIView, generics.RetrieveAPIView):
    serializer_class = ProductDetailSerializer
    permission_classes = [permissions.IsAuthenticated]
    lookup_field = "pk"

    @extend_schema(
        tags=["Inventory"],
        summary="Retrieve product",
        description="Retrieve a single product including price-list values and stock by warehouse.",
        responses={200: ProductDetailSerializer},
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        company_id, store_id = self.require_company_context(READ_INVENTORY_PRODUCTS)
        stores = inventory_store_scope(self.request.user, company_id, store_id)
        prices = ProductPrice.objects.filter(price_list__company_id=company_id).select_related("price_list")
        return (
            inventory_selectors.get_products(company_id=company_id, active_only=True)
            .prefetch_related(Prefetch("prices", queryset=prices), Prefetch("stocks", queryset=scoped_stock_rows(stores)))
        )


class CategoryListAPIView(BaseCompanyAPIView, generics.ListAPIView):
    serializer_class = CategorySerializer
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(tags=["Inventory"], summary="List categories")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        company_id, _ = self.require_company_context(READ_INVENTORY_PRODUCTS)
        active_only = (self.request.query_params.get("active_only") or "true").lower() != "false"
        query = (self.request.query_params.get("search") or "").strip()
        qs = inventory_selectors.get_categories(company_id=company_id, active_only=active_only)
        if query:
            qs = qs.filter(Q(name__icontains=query) | Q(code__icontains=query))
        return qs


class BrandListAPIView(BaseCompanyAPIView, generics.ListAPIView):
    serializer_class = BrandSerializer
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(tags=["Inventory"], summary="List brands")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        company_id, _ = self.require_company_context(READ_INVENTORY_PRODUCTS)
        active_only = (self.request.query_params.get("active_only") or "true").lower() != "false"
        query = (self.request.query_params.get("search") or "").strip()
        qs = inventory_selectors.get_brands(company_id=company_id, active_only=active_only)
        if query:
            qs = qs.filter(name__icontains=query)
        return qs


class UnitListAPIView(generics.ListAPIView):
    serializer_class = UnitSerializer
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(tags=["Inventory"], summary="List units")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        query = (self.request.query_params.get("search") or "").strip()
        qs = inventory_selectors.get_units()
        if query:
            qs = qs.filter(Q(code__icontains=query) | Q(name__icontains=query))
        return qs


class WarehouseListAPIView(BaseCompanyAPIView, generics.ListAPIView):
    serializer_class = WarehouseSerializer
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        tags=["Inventory"],
        summary="List warehouses",
        parameters=[
            OpenApiParameter(name="active_only", required=False, type=bool, description="Filter active warehouses."),
        ],
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        company_id, store_id = self.require_company_context(READ_INVENTORY_PRODUCTS)
        active_only = (self.request.query_params.get("active_only") or "true").lower() != "false"
        stores = inventory_store_scope(self.request.user, company_id, store_id)
        qs = Warehouse.objects.filter(store__in=stores).select_related("store").order_by("name")
        return qs.filter(active=True) if active_only else qs


class WarehouseDetailAPIView(BaseCompanyAPIView, generics.UpdateAPIView):
    serializer_class = WarehouseUpdateSerializer
    permission_classes = [permissions.IsAuthenticated]
    lookup_field = "pk"

    @extend_schema(tags=["Inventory"], summary="Update warehouse")
    def put(self, request, *args, **kwargs):
        return self.update(request, *args, **kwargs)

    def get_queryset(self):
        company_id, store_id = self.require_company_context(MANAGE_WAREHOUSES)
        stores = inventory_store_scope(self.request.user, company_id, store_id, MANAGE_WAREHOUSES)
        return Warehouse.objects.filter(store__in=stores).select_related("store")


class DocumentTypeListAPIView(generics.ListAPIView):
    serializer_class = DocumentTypeSerializer
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(tags=["Inventory"], summary="List document types")
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        active_only = (self.request.query_params.get("active_only") or "true").lower() != "false"
        query = (self.request.query_params.get("search") or "").strip()
        qs = DocumentType.objects.all().order_by("code")
        if active_only:
            qs = qs.filter(active=True)
        if query:
            qs = qs.filter(Q(code__icontains=query) | Q(name__icontains=query) | Q(abbreviation__icontains=query))
        return qs
