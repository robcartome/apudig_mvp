from django import forms
from django.db.models import Q

from apps.companies.models import Store
from apps.inventory.models import Unit

from .forms import PurchaseDocumentForm, PurchaseDocumentLineForm
from .models import PurchaseAttachmentKind, PurchaseCategory, PurchaseMode


class PurchaseDestinationForm(forms.Form):
    store = forms.ModelChoiceField(label="Empresa compradora / sucursal", queryset=Store.objects.none())
    mode = forms.ChoiceField(label="Modalidad", choices=PurchaseMode.choices, initial=PurchaseMode.DOCUMENTARY)

    def __init__(self, *args, stores, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["store"].queryset = stores.select_related("company").order_by("company__name", "name")


class GroupRegistrationForm(PurchaseDocumentForm):
    recipient = forms.CharField(label="RUC receptor del comprobante", max_length=20)
    token = forms.CharField(widget=forms.HiddenInput())

    def __init__(self, *args, mode, allow_receipts, allow_prices, allow_uploads, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["supplier"].widget = forms.Select(attrs={"class": "form-select"})
        self.fields["supplier"].queryset = self.fields["supplier"].queryset
        self.fields["supplier"].label_from_instance = lambda supplier: f"{supplier.document_number} · {supplier.name}"
        self.fields["series"].required = True
        self.fields["number"].required = True
        self.fields["update_purchase_prices"].initial = False
        if mode == PurchaseMode.DOCUMENTARY:
            for name in ("purchase_order", "due_date", "payment_method"):
                self.fields.pop(name)
        if mode == PurchaseMode.DOCUMENTARY or not allow_receipts:
            for name in ("register_inventory_movement", "receipt_movements", "warehouse", "inventory_receipt_date"):
                self.fields.pop(name)
        if mode == PurchaseMode.DOCUMENTARY or not allow_prices:
            self.fields.pop("update_purchase_prices")
        if allow_uploads:
            for kind, label in PurchaseAttachmentKind.choices:
                self.fields[kind.lower()] = forms.FileField(
                    required=False, label=label, widget=forms.ClearableFileInput(attrs={
                        "class": "form-control", "accept": ".pdf" if kind == PurchaseAttachmentKind.PDF else ".xml",
                    }),
                )

    def clean(self):
        if self.data.get("register_inventory_movement") and self.data.getlist("receipt_movements"):
            raise forms.ValidationError("Selecciona una recepción previa o una nueva entrada.")
        return super().clean()

    def purchase_header(self):
        return {field: self.cleaned_data[field] for field in (
            "supplier", "purchase_order", "document_type", "series", "number", "issue_date", "due_date", "payment_method",
            "currency", "exchange_rate", "register_inventory_movement", "receipt_movements", "warehouse",
            "inventory_receipt_date", "global_discount_amount", "global_discount_before_tax", "notes", "internal_reference",
        ) if field in self.cleaned_data}


class GroupRegistrationLineForm(PurchaseDocumentLineForm):
    purchase_category = forms.ModelChoiceField(label="Categoría para línea libre", queryset=PurchaseCategory.objects.none(), required=False)

    def __init__(self, *args, documentary=False, company_id=None, **kwargs):
        super().__init__(*args, company_id=company_id, **kwargs)
        for name in ("product", "unit"):
            self.fields[name].widget = forms.Select(attrs={"class": "form-select"})
            self.fields[name].queryset = self.fields[name].queryset
        self.fields["unit"].queryset = Unit.objects.filter(
            Q(products__company_id=company_id, products__active=True)
            | Q(product_conversions__product__company_id=company_id, product_conversions__active=True),
        ).order_by("code").distinct()
        self.fields["product"].required = not documentary
        self.fields["description"].widget = forms.TextInput(attrs={"class": "form-control"})
        self.fields["unit_price"].widget = forms.NumberInput(attrs={"class": "form-control", "step": "0.000001"})
        self.fields["unit_price"].label = "Valor unitario neto"
        self.fields.pop("update_purchase_price")
        if documentary:
            self.fields["purchase_category"].queryset = PurchaseCategory.objects.filter(company_id=company_id, active=True).order_by("name")
        else:
            self.fields.pop("purchase_category")

    def clean(self):
        data = super().clean()
        if not self.errors and bool(data.get("product")) == bool(data.get("purchase_category")):
            raise forms.ValidationError("Selecciona un producto o la categoría de una línea libre.")
        if data.get("purchase_category") and not data.get("description"):
            self.add_error("description", "Describe el concepto de la línea libre.")
        return data


GroupRegistrationLineSet = forms.formset_factory(
    GroupRegistrationLineForm, extra=0, min_num=1, max_num=100, absolute_max=100, validate_min=True, validate_max=True, can_delete=True,
)


class OriginalUploadForm(forms.Form):
    kind = forms.ChoiceField(label="Tipo de original", choices=PurchaseAttachmentKind.choices)
    file = forms.FileField(label="Archivo")
    replace = forms.BooleanField(label="Reemplazar el original activo de este tipo", required=False)
