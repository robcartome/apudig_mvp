from decimal import Decimal

from django.conf import settings
from django.db.models import DecimalField, F, OuterRef, Prefetch, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, permissions
from rest_framework.exceptions import ValidationError

from apps.api.v1.base import BaseCompanyAPIView
from apps.api.v1.catalog.pagination import CatalogLegacyPagination
from apps.api.v1.catalog.serializers import (
    CatalogProductDetailSerializer,
    CatalogProductListSerializer,
    PublicCatalogProductDetailSerializer,
    PublicCatalogProductListSerializer,
)
from apps.api.v1.inventory.views import READ_INVENTORY_PRODUCTS, inventory_store_scope, scoped_stock_rows
from apps.companies.middleware import _validate_uuid
from apps.inventory import selectors as inventory_selectors
from apps.inventory.models import ProductPrice


def _published_products():
    company_ids = [company_id for value in settings.PUBLIC_CATALOG_COMPANY_IDS if (company_id := _validate_uuid(value))]
    return inventory_selectors.get_products(active_only=True).filter(
        Q(brand__isnull=True) | Q(brand__company_id=F("company_id")),
        Q(category__isnull=True) | Q(category__company_id=F("company_id")),
        company_id__in=company_ids, company__is_active=True,
    )


def _filter_products(queryset, params):
    for field in ("brand", "category"):
        value = params.get(field, "").strip()
        if value:
            identifier = _validate_uuid(value)
            if identifier is None:
                raise ValidationError({field: "UUID inválido."})
            queryset = queryset.filter(**{f"{field}_id": identifier})
    return queryset


class CatalogProductListAPIView(BaseCompanyAPIView, generics.ListAPIView):
    serializer_class = PublicCatalogProductListSerializer
    permission_classes = [permissions.AllowAny]
    pagination_class = CatalogLegacyPagination
    company_required = False

    def get_queryset(self):
        search = (self.request.query_params.get("search") or "").strip()
        products = _published_products().filter(Q(name__icontains=search) | Q(sku__icontains=search))
        return _filter_products(products, self.request.query_params)

    @extend_schema(
        tags=["Catalog"],
        summary="Public product catalog",
        description="Descriptions from explicitly published companies, searchable by name or SKU.",
        parameters=[
            OpenApiParameter(
                name="search", required=False, type=str,
                description="Search by name or SKU.",
            ),
            OpenApiParameter(name="brand", required=False, type=str),
            OpenApiParameter(name="category", required=False, type=str),
            OpenApiParameter(name="limit", required=False, type=int),
            OpenApiParameter(name="offset", required=False, type=int),
        ],
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)


class CatalogProductDetailAPIView(BaseCompanyAPIView, generics.RetrieveAPIView):
    serializer_class = PublicCatalogProductDetailSerializer
    permission_classes = [permissions.AllowAny]
    company_required = False

    def get_queryset(self):
        return _published_products()

    @extend_schema(
        tags=["Catalog"],
        summary="Public product detail",
        description="Descriptive detail from an explicitly published company.",
    )
    def retrieve(self, request, *args, **kwargs):
        return super().retrieve(request, *args, **kwargs)


class PrivateCatalogProductListAPIView(CatalogProductListAPIView):
    serializer_class = CatalogProductListSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        company_id, store_id = self.require_company_context(READ_INVENTORY_PRODUCTS)
        stores = inventory_store_scope(self.request.user, company_id, store_id)
        search = (self.request.query_params.get("search") or "").strip()
        products = inventory_selectors.search_products(search, company_id=company_id, active_only=True)
        products = _filter_products(products, self.request.query_params)
        stock = (
            scoped_stock_rows(stores).filter(product=OuterRef("pk")).order_by().values("product")
            .annotate(total=Sum("quantity")).values("total")
        )
        stock = Coalesce(Subquery(stock), Decimal("0"), output_field=DecimalField(max_digits=18, decimal_places=6))
        return products.prefetch_related(inventory_selectors.get_active_supplier_codes_prefetch()).annotate(stock=stock)

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["include_purchase_price"] = True
        return context


class PrivateCatalogProductDetailAPIView(CatalogProductDetailAPIView):
    serializer_class = CatalogProductDetailSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        company_id, store_id = self.require_company_context(READ_INVENTORY_PRODUCTS)
        stores = inventory_store_scope(self.request.user, company_id, store_id)
        prices = ProductPrice.objects.filter(
            active=True, price_list__active=True, price_list__company_id=company_id,
        ).select_related("price_list").order_by("price_list__name")
        return inventory_selectors.get_products(company_id, active_only=True).prefetch_related(
            Prefetch("prices", queryset=prices, to_attr="active_prices"),
            Prefetch("stocks", queryset=scoped_stock_rows(stores)),
            inventory_selectors.get_active_supplier_codes_prefetch(),
        )

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["include_purchase_price"] = True
        return context
