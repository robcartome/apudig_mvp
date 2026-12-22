"""
companies/forms.py — Formularios de empresa y sucursal.
"""
from django import forms

from .models import Company, CompanyBranding, CompanyGroup, Store


class CompanyForm(forms.ModelForm):
    class Meta:
        model = Company
        fields = ("name", "ruc", "is_active")


class CompanyGroupForm(forms.ModelForm):
    class Meta:
        model = CompanyGroup
        fields = ("name", "is_active")
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "placeholder": "Nombre del grupo"}),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }


class CompanyGroupMemberForm(forms.Form):
    company = forms.ModelChoiceField(
        label="Empresa", empty_label="Selecciona una empresa",
        queryset=Company.objects.filter(group__isnull=True, is_active=True),
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["company"].label_from_instance = lambda company: f"{company.name} · {company.ruc}"


class CompanyGroupSelectionForm(forms.Form):
    group = forms.ModelChoiceField(
        label="Grupo empresarial", empty_label="Selecciona un grupo",
        queryset=CompanyGroup.objects.filter(is_active=True), widget=forms.Select(attrs={"class": "form-select"}),
    )


class UserGroupAssignmentForm(forms.Form):
    group = forms.ModelChoiceField(
        label="Grupo empresarial", empty_label="Selecciona un grupo",
        queryset=CompanyGroup.objects.none(), widget=forms.Select(attrs={"class": "form-select"}),
    )
    can_manage_catalog = forms.BooleanField(
        label="Puede administrar el catálogo maestro", required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["group"].queryset = CompanyGroup.objects.filter(is_active=True).exclude(user_accesses__user=user)


class CompanyBrandingForm(forms.ModelForm):
    class Meta:
        model = CompanyBranding
        fields = (
            "app_logo_url", "pdf_logo_url", "show_company_name_with_logo",
            "primary_color", "secondary_color",
        )
        widgets = {
            "primary_color": forms.TextInput(attrs={"type": "color"}),
            "secondary_color": forms.TextInput(attrs={"type": "color"}),
        }


class StoreForm(forms.ModelForm):
    class Meta:
        model = Store
        fields = ("company", "name", "address", "active", "lock_movement_edits")
