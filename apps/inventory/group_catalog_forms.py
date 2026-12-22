from decimal import Decimal

from django import forms

from apps.companies.models import Company

from .group_catalog_services import MASTER_FIELDS
from .models import GroupProduct


class CatalogBatchFilters(forms.Form):
    company = forms.ModelChoiceField(label="Empresa de origen", queryset=Company.objects.none())
    q = forms.CharField(label="Nombre, SKU o código de barras", required=False, max_length=120)
    shared_only = forms.BooleanField(label="Solo SKU compartidos con otras empresas autorizadas", required=False)

    def __init__(self, data, *, companies):
        super().__init__(data)
        self.fields["company"].queryset = companies.order_by("name", "pk")
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-check-input" if isinstance(field.widget, forms.CheckboxInput) else (
                "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            )


class GroupProductForm(forms.ModelForm):
    version = forms.CharField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = GroupProduct
        fields = MASTER_FIELDS
        widgets = {"description": forms.Textarea(attrs={"rows": 3}), "specification": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if not field.widget.is_hidden:
                field.widget.attrs["class"] = "form-check-input" if name == "active" else (
                    "form-select" if name == "unit" else "form-control"
                )


class ProductLinkForm(forms.Form):
    version = forms.CharField(widget=forms.HiddenInput)
    master = forms.ModelChoiceField(queryset=GroupProduct.objects.none(), label="Producto maestro", widget=forms.Select(attrs={"class": "form-select"}))
    factor = forms.DecimalField(
        label="Unidades canónicas por unidad base local", min_value=Decimal("0.000001"), max_digits=18, decimal_places=6,
        required=False, widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.000001"}),
    )
    justification = forms.CharField(label="Evidencia de la equivalencia", max_length=500, required=False, widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}))
    reason = forms.CharField(label="Motivo de la corrección", max_length=500, required=False, widget=forms.TextInput(attrs={"class": "form-control"}))

    def __init__(self, *args, master_choices, can_verify, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["master"].queryset = master_choices
        if not can_verify:
            self.fields.pop("factor")
            self.fields.pop("justification")
