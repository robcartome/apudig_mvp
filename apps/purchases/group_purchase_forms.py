from calendar import monthrange

from django import forms
from django.utils import timezone

from apps.companies.models import Company, Store
from apps.partners.models import DocumentType, Supplier

from .models import PurchaseDocumentStatus, PurchaseMode, PurchasePaymentStatus


class GroupPurchaseFilters(forms.Form):
    date_from = forms.DateField(label="Desde", required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    date_to = forms.DateField(label="Hasta", required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    company = forms.ModelChoiceField(label="Empresa compradora", required=False, queryset=Company.objects.none())
    store = forms.ModelChoiceField(label="Sucursal", required=False, queryset=Store.objects.none())
    supplier = forms.ModelChoiceField(label="Proveedor", required=False, queryset=Supplier.objects.none())
    supplier_query = forms.CharField(label="Nombre o RUC del proveedor", required=False, max_length=120)
    document_type = forms.ModelChoiceField(label="Tipo de comprobante", required=False, queryset=DocumentType.objects.none())
    series = forms.CharField(label="Serie", required=False, max_length=20)
    number = forms.CharField(label="Número", required=False, max_length=30)
    status = forms.ChoiceField(label="Estado del documento", required=False, choices=[("", "Todos"), *PurchaseDocumentStatus.choices])
    mode = forms.ChoiceField(label="Modalidad", required=False, choices=[("", "Todas"), *PurchaseMode.choices])
    payment_status = forms.ChoiceField(label="Estado de pago", required=False, choices=[
        ("", "Todos"), *(choice for choice in PurchasePaymentStatus.choices if choice[0] != PurchasePaymentStatus.NOT_APPLICABLE),
    ])
    currency = forms.ChoiceField(label="Moneda", required=False)
    product = forms.CharField(label="Producto o descripción de línea", required=False, max_length=120)
    local_sku = forms.CharField(label="SKU local", required=False, max_length=100)
    master_name = forms.CharField(label="Nombre del maestro", required=False, max_length=120)
    master_sku = forms.CharField(label="SKU maestro", required=False, max_length=100)

    def __init__(self, data, stores, documents, can_filter_payments):
        data = data.copy()
        if "date_from" not in data and "date_to" not in data:
            today = timezone.localdate()
            data["date_from"] = today.replace(day=1).isoformat()
            data["date_to"] = today.replace(day=monthrange(today.year, today.month)[1]).isoformat()
        super().__init__(data)
        self.can_filter_payments = can_filter_payments
        if not can_filter_payments:
            self.fields.pop("payment_status")
        self.fields["company"].queryset = Company.objects.filter(
            pk__in=stores.values("company_id"),
        ).order_by("name", "pk")
        self.fields["store"].queryset = stores.select_related("company").order_by("company__name", "name", "pk")
        self.fields["supplier"].queryset = Supplier.objects.filter(
            pk__in=documents.order_by().values("supplier_id"),
        ).select_related("company").order_by("company__name", "name", "pk")
        self.fields["supplier"].label_from_instance = lambda supplier: f"{supplier.name} · {supplier.company.name}"
        self.fields["document_type"].queryset = DocumentType.objects.filter(pk__in=documents.order_by().values("document_type_id"))
        currencies = documents.order_by("currency").values_list("currency", flat=True).distinct()
        self.fields["currency"].choices = [("", "Todas"), *((currency, currency) for currency in currencies)]
        for field in self.fields.values():
            if isinstance(field, forms.ModelChoiceField):
                field.empty_label = "Todos"
            field.widget.attrs["class"] = "form-select" if isinstance(field.widget, forms.Select) else "form-control"

    def clean(self):
        data = super().clean()
        if data.get("date_from") and data.get("date_to") and data["date_from"] > data["date_to"]:
            self.add_error("date_to", "La fecha final debe ser igual o posterior a la inicial.")
        if not self.can_filter_payments and self.data.get("payment_status"):
            raise forms.ValidationError("Ese filtro no está disponible.")
        return data
