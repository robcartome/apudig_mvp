"""
partners/forms.py — Formularios de clientes, proveedores y transportistas.
"""
from django import forms

from .models import Carrier, Customer, SalesCustomerContact, SalesCustomerProfile, Supplier
from .models import DocumentType, StoreDocumentType
from .document_policy import eligible_document_types


class StoreDocumentSettingsForm(forms.Form):
    def __init__(self, *args, store, **kwargs):
        super().__init__(*args, **kwargs)
        self.types = list(DocumentType.objects.order_by("code"))
        self.operations = StoreDocumentType.Operation.choices
        self.rows = []
        current = set(StoreDocumentType.objects.filter(store=store).values_list("document_type_id", "operation")) if store else set()
        eligible = {operation: set(eligible_document_types(operation).values_list("pk", flat=True)) for operation, _ in self.operations}
        for kind in self.types:
            cells = []
            for operation, label in self.operations:
                key = f"{kind.pk}_{operation}"
                self.fields[key] = forms.BooleanField(
                    required=False, initial=(kind.pk, operation) in current and kind.pk in eligible[operation],
                    label=f"{kind.name}: {label}", disabled=kind.pk not in eligible[operation],
                    widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
                )
                cells.append(self[key])
            self.rows.append({"type": kind, "cells": cells})

    def selected(self):
        return [(kind, operation) for kind in self.types for operation, _ in self.operations
                if self.cleaned_data[f"{kind.pk}_{operation}"]]

_text = {"class": "form-control"}
_select = {"class": "form-select"}
_check = {"class": "form-check-input"}
_textarea = {"class": "form-control", "rows": 3}


class CustomerForm(forms.ModelForm):
    class Meta:
        model = Customer
        fields = (
            "document_type",
            "document_number",
            "legal_name",
            "trade_name",
            "address",
            "phone",
            "email",
            "active",
        )
        widgets = {
            "document_type": forms.Select(attrs=_select),
            "document_number": forms.TextInput(attrs=_text),
            "legal_name": forms.TextInput(attrs=_text),
            "trade_name": forms.TextInput(attrs=_text),
            "address": forms.TextInput(attrs=_text),
            "phone": forms.TextInput(attrs=_text),
            "email": forms.EmailInput(attrs=_text),
            "active": forms.CheckboxInput(attrs=_check),
        }

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._company = company
        self.fields["document_type"].widget = forms.Select(
            attrs=_select,
            choices=[("", "— Seleccione —"), *Customer.IdentityDocumentType.choices],
        )
        self.fields["document_number"].required = False
        self.fields["trade_name"].required = False
        self.fields["address"].required = False
        self.fields["phone"].required = False
        self.fields["email"].required = False

    def save(self, commit=True):
        instance = super().save(commit=False)
        if self._company is not None:
            instance.company = self._company
        if commit:
            instance.save()
        return instance

    def clean(self):
        cleaned_data = super().clean()
        document_type = cleaned_data.get("document_type")
        document_number = (cleaned_data.get("document_number") or "").strip()
        if document_type == Customer.IdentityDocumentType.NO_DOCUMENT:
            cleaned_data["document_number"] = ""
        elif document_type and not document_number:
            self.add_error("document_number", "Ingrese el número de documento.")
        if self._company and document_type and document_number:
            qs = Customer.objects.filter(
                company=self._company,
                document_type=document_type,
                document_number=document_number,
            )
            if self.instance and self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                self.add_error("document_number", "Ya existe un cliente con ese tipo y número de documento.")
        return cleaned_data


class CustomerProfileForm(forms.ModelForm):
    class Meta:
        model = SalesCustomerProfile
        fields = ("taxpayer_status", "taxpayer_condition", "is_retention_agent",
                  "payment_term_days", "price_list", "notes", "active")
        widgets = {
            "taxpayer_status": forms.TextInput(attrs=_text),
            "taxpayer_condition": forms.TextInput(attrs=_text),
            "is_retention_agent": forms.CheckboxInput(attrs=_check),
            "payment_term_days": forms.NumberInput(attrs={**_text, "min": 0}),
            "price_list": forms.Select(attrs=_select),
            "notes": forms.Textarea(attrs=_textarea),
            "active": forms.CheckboxInput(attrs=_check),
        }

    def __init__(self, *args, company_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        if company_id:
            self.fields["price_list"].queryset = self.fields["price_list"].queryset.filter(
                company_id=company_id
            )


class CustomerContactForm(forms.ModelForm):
    class Meta:
        model = SalesCustomerContact
        fields = ("name", "phone", "email", "position")
        widgets = {
            "name": forms.TextInput(attrs=_text),
            "phone": forms.TextInput(attrs=_text),
            "email": forms.EmailInput(attrs=_text),
            "position": forms.TextInput(attrs=_text),
        }


class SupplierForm(forms.ModelForm):
    class Meta:
        model = Supplier
        fields = ("name", "document_number", "address", "phone", "email", "contact_name", "active")
        widgets = {
            "name": forms.TextInput(attrs=_text),
            "document_number": forms.TextInput(attrs=_text),
            "address": forms.TextInput(attrs=_text),
            "phone": forms.TextInput(attrs=_text),
            "email": forms.EmailInput(attrs=_text),
            "contact_name": forms.TextInput(attrs=_text),
            "active": forms.CheckboxInput(attrs=_check),
        }

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._company = company

    def save(self, commit=True):
        instance = super().save(commit=False)
        if self._company is not None:
            instance.company = self._company
        if commit:
            instance.save()
        return instance

    def clean_document_number(self):
        document_number = self.cleaned_data["document_number"]
        if self._company:
            qs = Supplier.objects.filter(company=self._company, document_number=document_number)
            if self.instance and self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise forms.ValidationError("Ya existe un proveedor con ese número de documento.")
        return document_number


class CarrierForm(forms.ModelForm):
    class Meta:
        model = Carrier
        fields = ("business_name", "document_number", "license_plate",
                  "driver_name", "driver_license", "phone", "active")
        widgets = {
            "business_name": forms.TextInput(attrs=_text),
            "document_number": forms.TextInput(attrs=_text),
            "license_plate": forms.TextInput(attrs=_text),
            "driver_name": forms.TextInput(attrs=_text),
            "driver_license": forms.TextInput(attrs=_text),
            "phone": forms.TextInput(attrs=_text),
            "active": forms.CheckboxInput(attrs=_check),
        }

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._company = company

    def save(self, commit=True):
        instance = super().save(commit=False)
        if self._company is not None:
            instance.company = self._company
        if commit:
            instance.save()
        return instance

    def clean_document_number(self):
        document_number = self.cleaned_data["document_number"]
        if self._company:
            qs = Carrier.objects.filter(company=self._company, document_number=document_number)
            if self.instance and self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise forms.ValidationError("Ya existe un transportista con ese número de documento.")
        return document_number
