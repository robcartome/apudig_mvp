"""
sales/forms.py — Formularios del módulo de ventas.
"""
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

from apps.partners.document_policy import enabled_document_types
from django import forms
from django.db.models import Q
from django.utils import timezone

from apps.core.form_helpers import restore_product_initial
from apps.core.managers import filter_by_company
from apps.core.currency import currency_choices
from apps.companies.models import Store
from apps.inventory.models import PriceList, Product, Warehouse
from apps.partners.models import Customer, DocumentType
from apps.users.models import Employee, UserStore
from apps.users.permissions import user_store_role

from .models import (
    FulfillmentMethod,
    DocumentSeries,
    PaymentMethod,
    MeansOfPayment,
    SalesQuotation,
    SalesQuotationLine,
    SaleOrder,
    SalesDocument,
    TAX_TYPE_CHOICES,
    DOC_CATEGORY_CHOICES,
)

# ── Widget constants ──────────────────────────────────────────────────────────

_text = {"class": "form-control"}
_select = {"class": "form-select"}
_check = {"class": "form-check-input"}
_date = {"class": "form-control", "type": "date"}
_textarea = {"class": "form-control", "rows": 3}


def _quantity_widget():
    """Quantity input without browser increment/decrement controls."""
    return forms.TextInput(attrs={
        **_text,
        "class": "form-control form-control-sm text-end quantity-input",
        "inputmode": "decimal",
        "autocomplete": "off",
        "maxlength": "15",
    })


def _set_default_issue_date(form, *, include_time=False):
    """Set a local initial issue date only when creating an unbound form."""
    if form.is_bound or not form.instance._state.adding or form.initial.get("issue_date"):
        return
    if include_time:
        form.initial["issue_date"] = timezone.localtime().strftime("%Y-%m-%dT%H:%M")
    else:
        form.initial["issue_date"] = timezone.localdate().isoformat()


class DocumentSeriesForm(forms.ModelForm):
    """Formulario para crear/editar una serie documental."""

    def __init__(self, *args, company_id=None, store_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["store"].queryset = Store.objects.filter(
            company_id=company_id, active=True
        ).order_by("name") if company_id else Store.objects.none()
        if store_id and not self.is_bound and self.instance._state.adding:
            self.initial["store"] = store_id
        self.fields["document_type"].queryset = DocumentType.objects.filter(active=True).order_by("code")
        self.fields["store"].required = True
        self.fields["document_type"].widget.attrs.update(_select)
        self.fields["series"].widget.attrs.update(_text)
        self.fields["store"].widget.attrs.update(_select)
        self.fields["active"].widget.attrs.update(_check)

    class Meta:
        model = DocumentSeries
        fields = ("store", "document_type", "series", "active")

    def clean_series(self):
        return self.cleaned_data["series"].upper().strip()

    def clean(self):
        cleaned = super().clean()
        if not self.instance._state.adding and any(
            field in self.changed_data for field in ("store", "document_type", "series")
        ) and (self.instance.quotations.exists() or self.instance.sale_orders.exists() or self.instance.sales_documents.exists()):
            raise forms.ValidationError("Esta serie ya tiene documentos. Crea otra serie para cambiar sucursal, tipo o código.")
        return cleaned


class DocumentTypeForm(forms.ModelForm):
    """Formulario para tipos de documento comercial."""

    class Meta:
        model = DocumentType
        fields = (
            "code",
            "name",
            "category",
            "is_sunat",
            "sunat_code",
            "affects_stock",
            "affects_accounting",
            "active",
        )
        widgets = {
            "code": forms.TextInput(attrs=_text),
            "name": forms.TextInput(attrs=_text),
            "category": forms.Select(attrs=_select),
            "sunat_code": forms.TextInput(attrs=_text),
            "is_sunat": forms.CheckboxInput(attrs=_check),
            "affects_stock": forms.CheckboxInput(attrs=_check),
            "affects_accounting": forms.CheckboxInput(attrs=_check),
            "active": forms.CheckboxInput(attrs=_check),
        }

    def clean_code(self):
        code = self.cleaned_data["code"].upper().strip()
        if not self.instance._state.adding and code != self.instance.code:
            raise forms.ValidationError("El código de un tipo existente no se puede cambiar.")
        return code


class PaymentMethodForm(forms.ModelForm):
    class Meta:
        model = PaymentMethod
        fields = (
            "name", "is_cash", "receives_change", "immediate_payment",
            "is_credit", "allows_advance", "credit_days", "active",
        )
        widgets = {
            "name": forms.TextInput(attrs={**_text, "placeholder": "Ej: Contado, Crédito 30 días"}),
            "is_cash": forms.CheckboxInput(attrs=_check),
            "receives_change": forms.CheckboxInput(attrs=_check),
            "immediate_payment": forms.CheckboxInput(attrs=_check),
            "is_credit": forms.CheckboxInput(attrs=_check),
            "allows_advance": forms.CheckboxInput(attrs=_check),
            "credit_days": forms.NumberInput(attrs={**_text, "min": "0", "step": "1"}),
            "active": forms.CheckboxInput(attrs=_check),
        }

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("is_credit") and cleaned.get("immediate_payment"):
            raise forms.ValidationError("Una condición de crédito no puede ser pago inmediato.")
        if not cleaned.get("is_credit"):
            cleaned["credit_days"] = 0
        if cleaned.get("receives_change") and not cleaned.get("is_cash"):
            self.add_error("receives_change", "Solo una condición en efectivo puede recibir vuelto.")
        return cleaned


class MeansOfPaymentForm(forms.ModelForm):
    class Meta:
        model = MeansOfPayment
        fields = ("name", "kind", "bank_account", "requires_reference", "active")
        widgets = {
            "name": forms.TextInput(attrs={**_text, "placeholder": "Ej: Efectivo, Yape, Plin"}),
            "kind": forms.Select(attrs=_select),
            "bank_account": forms.Select(attrs=_select),
            "requires_reference": forms.CheckboxInput(attrs=_check),
            "active": forms.CheckboxInput(attrs=_check),
        }

    def __init__(self, *args, company_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.company_id = company_id or self.instance.company_id
        from apps.treasury.models import BankAccount

        accounts = BankAccount.objects.filter(company_id=self.company_id, active=True)
        if self.instance.pk and self.instance.bank_account_id:
            accounts = BankAccount.objects.filter(company_id=self.company_id).filter(
                Q(active=True) | Q(pk=self.instance.bank_account_id)
            )
        self.fields["bank_account"].queryset = accounts.select_related("bank")
        self.fields["bank_account"].required = False
        self.fields["bank_account"].empty_label = "Sin cuenta bancaria vinculada"

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if self.company_id and MeansOfPayment.objects.filter(
            company_id=self.company_id,
            name__iexact=name,
        ).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Ya existe un medio de pago con este nombre.")
        return name

    def clean(self):
        cleaned = super().clean()
        account = cleaned.get("bank_account")
        if account and cleaned.get("kind") == MeansOfPayment.Kind.CASH:
            self.add_error(
                "bank_account", "El efectivo se controla en caja y no debe vincularse a un banco."
            )
        return cleaned


# ── Cotizaciones ──────────────────────────────────────────────────────────────

class QuotationHeaderForm(forms.ModelForm):
    """Cabecera de cotización con serie y correlativo editables."""

    number = forms.CharField(required=False, max_length=8)

    # ── Campos de solo-UI (no se guardan directamente en el modelo) ───────────
    igv_rate_default = forms.DecimalField(
        label="IGV",
        min_value=Decimal("0"), max_value=Decimal("100"),
        max_digits=5, decimal_places=2, initial=Decimal("0"),
        required=False,
        widget=forms.NumberInput(attrs={**_text, "step": "0.01"}),
    )
    payment_method = forms.ModelChoiceField(
        queryset=PaymentMethod.objects.none(),
        label="Forma de Pago",
        required=False,
        widget=forms.HiddenInput(),
    )
    means_of_payment = forms.ModelChoiceField(
        queryset=MeansOfPayment.objects.none(),
        label="Medio de Pago",
        required=False,
        widget=forms.HiddenInput(),
    )
    seller_name = forms.ChoiceField(
        label="Vendedor",
        required=False,
        choices=(),
        widget=forms.Select(attrs=_select),
    )

    def __init__(self, *args, company_id=None, store_id=None, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        selected_store_id = store_id
        if self.is_bound and self.data.get("store"):
            selected_store_id = self.data.get("store")
        elif self.instance.pk and self.instance.store_id:
            selected_store_id = self.instance.store_id
        self._configure_seller_field(user, company_id, selected_store_id)
        if company_id and not self.is_bound:
            from apps.inventory.pricing import tax_rate_for_company
            self.fields["igv_rate_default"].initial = tax_rate_for_company(company_id)
        self.fields["customer"].queryset = filter_by_company(
            Customer.objects.filter(active=True), company_id
        ).order_by("legal_name")
        self.fields["customer"].widget = forms.HiddenInput()
        self.fields["customer"].required = True
        if company_id:
            self.fields["store"].queryset = Store.objects.filter(
                company_id=company_id, active=True
            ).order_by("name")
        if company_id and store_id:
            self.fields["series"].queryset = DocumentSeries.objects.filter(
                company_id=company_id,
                store_id=store_id,
                document_type__code="COT",
                document_type__in=enabled_document_types(store_id, "SALES", company_id),
                active=True,
            )
        if company_id:
            self.fields["price_list"].queryset = PriceList.objects.filter(
                company_id=company_id, active=True
            ).order_by("name")
            self.fields["payment_method"].queryset = PaymentMethod.objects.filter(
                company_id=company_id, active=True
            )
            self.fields["means_of_payment"].queryset = MeansOfPayment.objects.filter(
                company_id=company_id, active=True
            )
        self.fields["series"].widget.attrs.update(_select)
        self.fields["store"].widget.attrs.update(_select)
        self.fields["currency"].widget.attrs.update(_select)
        self.fields["price_list"].widget.attrs.update({**_select, "id": "price-list-select"})
        self.fields["notes"].widget.attrs.update(_textarea)
        self.fields["exchange_rate"].widget.attrs.update({**_text, "step": "0.000001", "min": "0"})
        self.fields["exchange_rate"].required = False
        self.fields["number"].widget.attrs.update({
            **_text,
            "readonly": "readonly",
            "inputmode": "numeric",
            "autocomplete": "off",
        })
        if self.instance.pk and self.instance.number and not self.is_bound:
            self.initial["number"] = f"{self.instance.number:08d}"
        # La cotización trabaja con fechas comerciales, no con horas.
        for fname in ("issue_date", "valid_until"):
            self.fields[fname].widget = forms.DateInput(
                format='%Y-%m-%d',
                attrs={"class": "form-control", "type": "date"},
            )
            self.fields[fname].input_formats = ['%Y-%m-%d']
        _set_default_issue_date(self)
        if not self.is_bound and self.instance._state.adding and not self.initial.get("valid_until"):
            self.initial["valid_until"] = (
                timezone.localdate() + timedelta(days=15)
            ).isoformat()

    def _configure_seller_field(self, user, company_id, store_id):
        choices = [("", "— Seleccionar —")]
        current_name = ""
        if user and user.is_authenticated:
            current_name = user.display_name
            if user_store_role(user, company_id, store_id) == "ADMIN":
                accesses = (
                    UserStore.objects.filter(
                        store_id=store_id,
                        store__company_id=company_id,
                        is_active=True,
                        user__is_active=True,
                    )
                    .select_related("user")
                    .order_by("user__name", "user__email")
                )
                role_labels = dict(UserStore.ROLE_CHOICES)
                choices.extend(
                    (
                        access.user.display_name,
                        f"{access.user.display_name} · {role_labels.get(access.role, access.role)}",
                    )
                    for access in accesses
                )
            else:
                choices.append((current_name, current_name))

        existing_name = self.initial.get("seller_name") or getattr(
            self.instance, "seller_name", ""
        )
        known_values = {value for value, _label in choices}
        if existing_name and existing_name not in known_values:
            choices.append((existing_name, existing_name))
        self.fields["seller_name"].choices = choices
        if (
            current_name
            and not self.is_bound
            and self.instance._state.adding
            and not self.initial.get("seller_name")
        ):
            self.initial["seller_name"] = current_name

    def clean(self):
        cleaned_data = super().clean()
        series = cleaned_data.get("series")
        number = (cleaned_data.get("number") or "").strip()
        if not number:
            cleaned_data["number"] = None
        elif not number.isdigit() or int(number) < 1:
            self.add_error("number", "Ingrese un correlativo numérico mayor que cero.")
        elif series:
            numeric_number = int(number)
            cleaned_data["number"] = numeric_number
            duplicate = SalesQuotation.objects.filter(series=series, number=numeric_number)
            if self.instance.pk:
                duplicate = duplicate.exclude(pk=self.instance.pk)
            if duplicate.exists():
                self.add_error(
                    "number",
                    f"Ya existe la cotización {series.series}-{numeric_number:08d}.",
                )
        return cleaned_data

    class Meta:
        model = SalesQuotation
        fields = (
            "store", "customer", "series", "number", "issue_date", "valid_until",
            "currency", "exchange_rate", "price_list", "notes", "internal_reference",
            "payment_method", "means_of_payment", "seller_name",
        )
        widgets = {
            "internal_reference": forms.TextInput(attrs=_text),
            "currency": forms.Select(
                choices=currency_choices(),
                attrs=_select,
            ),
        }


class QuotationLineForm(forms.Form):
    """Línea individual de cotización (usado en formset)."""

    product = forms.ModelChoiceField(
        queryset=Product.objects.filter(active=True).select_related("unit").order_by("name"),  # noqa: E501
        empty_label=None,
        widget=forms.HiddenInput(),
        required=False,
        error_messages={"required": "Seleccione un producto."},
    )
    description = forms.CharField(
        max_length=500,
        required=False,
        widget=forms.HiddenInput(),
    )
    product_code = forms.CharField(max_length=50, required=False, widget=forms.HiddenInput())
    is_manual = forms.BooleanField(required=False, widget=forms.HiddenInput())
    unit = forms.UUIDField(required=False, widget=forms.HiddenInput())
    quantity = forms.DecimalField(
        label="Cantidad",
        min_value=Decimal("0.01"),
        max_digits=14,
        decimal_places=2,
        widget=_quantity_widget(),
    )
    unit_price = forms.DecimalField(
        min_value=Decimal("0"),
        max_digits=14,
        decimal_places=6,
        widget=forms.HiddenInput(),
    )
    discount_amount = forms.DecimalField(
        min_value=Decimal("0"),
        max_digits=14,
        decimal_places=2,
        required=False,
        initial=Decimal("0"),
        widget=forms.HiddenInput(),
    )
    tax_type = forms.ChoiceField(
        choices=TAX_TYPE_CHOICES,
        initial="10",
        widget=forms.Select(attrs={**_select, "class": "form-select form-select-sm"}),
    )
    igv_rate = forms.DecimalField(
        min_value=Decimal("0"),
        max_digits=5,
        decimal_places=2,
        initial=Decimal("0"),
        required=False,
        widget=forms.HiddenInput(),
    )
    memo = forms.CharField(
        max_length=1000,
        required=False,
        widget=forms.HiddenInput(),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        restore_product_initial(self)

    def clean_discount_amount(self):
        return self.cleaned_data.get("discount_amount") or Decimal("0")

    def clean_igv_rate(self):
        return self.cleaned_data.get("igv_rate") or Decimal("0")

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("DELETE"):
            return cleaned
        if cleaned.get("is_manual"):
            if not (cleaned.get("description") or "").strip():
                self.add_error("description", "Ingrese la descripción del producto o servicio.")
            if not cleaned.get("unit"):
                self.add_error("unit", "Seleccione una unidad de medida.")
        elif not cleaned.get("product"):
            self.add_error("product", "Seleccione un producto o use una línea libre.")
        return cleaned


QuotationLineFormSet = forms.formset_factory(
    QuotationLineForm,
    extra=0,
    min_num=1,
    validate_min=True,
    can_delete=True,
)


# ── Órdenes de venta ──────────────────────────────────────────────────────────

class SaleOrderHeaderForm(forms.ModelForm):
    """Cabecera de orden de venta."""

    def __init__(self, *args, company_id=None, store_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["customer"].queryset = filter_by_company(
            Customer.objects.filter(active=True), company_id
        ).order_by("legal_name")
        self.fields["customer"].widget.attrs.update(_select)
        self.fields["document_type"].queryset = enabled_document_types(store_id, "SALES", company_id)
        self.fields["document_type"].widget.attrs.update(_select)
        if company_id and store_id:
            self.fields["series"].queryset = DocumentSeries.objects.filter(
                company_id=company_id,
                store_id=store_id,
                document_type__code="OV",
                document_type__in=enabled_document_types(store_id, "SALES", company_id),
                active=True,
            )
        self.fields["series"].widget.attrs.update(_select)
        self.fields["store"].widget.attrs.update(_select)
        self.fields["currency"].widget.attrs.update(_select)
        self.fields["notes"].widget.attrs.update(_textarea)
        self.fields["issue_date"].widget.attrs.update({"class": "form-control", "type": "date"})
        _set_default_issue_date(self)
        self.fields["due_date"].widget.attrs.update({"class": "form-control", "type": "date"})
        self.fields["payment_term_days"].widget.attrs.update(_text)
        self.fields["internal_reference"].widget.attrs.update(_text)

    class Meta:
        model = SaleOrder
        fields = (
            "store",
            "customer",
            "document_type",
            "series",
            "issue_date",
            "due_date",
            "currency",
            "payment_term_days",
            "notes",
            "internal_reference",
        )
        widgets = {
            "currency": forms.Select(
                choices=currency_choices(),
                attrs=_select,
            ),
        }


class SaleOrderLineForm(forms.Form):
    """Línea individual de orden de venta (usado en formset)."""

    product = forms.ModelChoiceField(
        queryset=Product.objects.filter(active=True).select_related("unit").order_by("name"),
        empty_label="— Seleccionar producto —",
        widget=forms.Select(attrs=_select),
        error_messages={"required": "Seleccione un producto."},
    )
    description = forms.CharField(
        max_length=500,
        required=False,
        widget=forms.TextInput(attrs=_text),
    )
    unit = forms.UUIDField(required=False, widget=forms.HiddenInput())
    quantity = forms.DecimalField(
        min_value=Decimal("0.01"),
        max_digits=14,
        decimal_places=2,
        widget=_quantity_widget(),
    )
    unit_price = forms.DecimalField(
        min_value=Decimal("0"),
        max_digits=14,
        decimal_places=2,
        widget=forms.NumberInput(attrs={**_text, "step": "0.01", "min": "0"}),
    )
    discount_amount = forms.DecimalField(
        min_value=Decimal("0"),
        max_digits=14,
        decimal_places=2,
        required=False,
        initial=Decimal("0"),
        widget=forms.NumberInput(attrs={**_text, "step": "0.01", "min": "0"}),
    )
    tax_type = forms.ChoiceField(
        choices=TAX_TYPE_CHOICES,
        initial="10",
        widget=forms.Select(attrs=_select),
    )
    igv_rate = forms.DecimalField(
        min_value=Decimal("0"),
        max_digits=5,
        decimal_places=2,
        initial=Decimal("0"),
        required=False,
        widget=forms.NumberInput(attrs={**_text, "step": "0.01"}),
    )

    def clean_discount_amount(self):
        return self.cleaned_data.get("discount_amount") or Decimal("0")

    def clean_igv_rate(self):
        return self.cleaned_data.get("igv_rate") or Decimal("0")


SaleOrderLineFormSet = forms.formset_factory(
    SaleOrderLineForm,
    extra=1,
    min_num=1,
    validate_min=True,
    can_delete=True,
)


# ── Documentos de venta ──────────────────────────────────────────────────────

_NOTE_REASON_CODES = [
    ("01", "01 - Anulación de la operación"),
    ("02", "02 - Anulación por error en el RUC"),
    ("03", "03 - Corrección por error en la descripción"),
    ("04", "04 - Descuento global"),
    ("05", "05 - Descuento por ítem"),
    ("06", "06 - Devolución total"),
    ("07", "07 - Devolución por ítem"),
    ("08", "08 - Bonificación"),
    ("13", "13 - Ajustes de operaciones de exportación"),
]


class SalesDocumentHeaderForm(forms.ModelForm):
    """Cabecera de un documento de venta."""

    number = forms.CharField(required=False, max_length=8)
    fulfillment_method = forms.ChoiceField(choices=FulfillmentMethod.choices, required=False,
                                           initial=FulfillmentMethod.PICKUP, widget=forms.Select(attrs=_select))
    delivery_mode = forms.ChoiceField(
        choices=SalesDocument._meta.get_field("delivery_mode").choices,
        required=False, initial="IMMEDIATE", widget=forms.Select(attrs=_select),
    )
    manual_number = forms.BooleanField(required=False, widget=forms.HiddenInput())
    global_discount_amount = forms.DecimalField(
        min_value=Decimal("0"), max_digits=14, decimal_places=2,
        required=False, initial=Decimal("0"),
        widget=forms.NumberInput(attrs={
            "class": "form-control form-control-sm text-end",
            "min": "0", "step": "0.01",
        }),
    )

    def __init__(self, *args, company_id=None, store_id=None, document_type=None, **kwargs):
        super().__init__(*args, **kwargs)
        from .tracking_services import shipping_enabled
        if not shipping_enabled(company_id):
            self.fields["fulfillment_method"].choices = [(FulfillmentMethod.PICKUP, FulfillmentMethod.PICKUP.label)]
            self.initial["fulfillment_method"] = FulfillmentMethod.PICKUP
        self.fields["customer"].queryset = filter_by_company(
            Customer.objects.filter(active=True), company_id
        ).order_by("legal_name")
        self.fields["customer"].widget = forms.HiddenInput()
        self.fields["customer"].required = True
        self.fields["store"].queryset = Store.objects.filter(
            company_id=company_id, active=True
        ) if company_id else Store.objects.none()
        if store_id:
            self.fields["store"].queryset = self.fields["store"].queryset.filter(pk=store_id)
        self.fields["document_type"].widget.attrs.update(_select)
        self.fields["document_type"].queryset = enabled_document_types(store_id, "SALES", company_id).exclude(code__in=("COT", "OV"))
        selected_document_type = None
        if document_type:
            try:
                selected_document_type = DocumentType.objects.filter(pk=UUID(str(document_type))).first()
            except ValueError:
                selected_document_type = DocumentType.objects.filter(code=document_type).first()
            if selected_document_type and not self.is_bound:
                self.initial["document_type"] = selected_document_type.pk
        if company_id and store_id and document_type:
            self.fields["series"].queryset = DocumentSeries.objects.filter(
                company_id=company_id,
                store_id=store_id,
                document_type=selected_document_type,
                document_type__in=enabled_document_types(store_id, "SALES", company_id),
                active=True,
            )
        else:
            self.fields["series"].queryset = DocumentSeries.objects.none()
        self.fields["payment_method"].queryset = PaymentMethod.objects.filter(
            company_id=company_id, active=True
        ) if company_id else PaymentMethod.objects.none()
        self.fields["seller"].queryset = Employee.objects.filter(
            company_id=company_id, is_active=True
        ) if company_id else Employee.objects.none()
        self.fields["price_list"].queryset = PriceList.objects.filter(
            company_id=company_id, active=True
        ) if company_id else PriceList.objects.none()
        self.fields["warehouse"].queryset = Warehouse.objects.filter(
            store_id=store_id, active=True
        ) if store_id else Warehouse.objects.none()
        self.fields["series"].widget.attrs.update(_select)
        self.fields["store"].widget.attrs.update(_select)
        self.fields["currency"].widget.attrs.update(_select)
        for field_name in (
            "payment_method", "seller", "price_list", "warehouse"
        ):
            self.fields[field_name].widget.attrs.update(_select)
        self.fields["due_date"].widget = forms.DateInput(attrs={"class": "form-control", "type": "date"})
        self.fields["notes"].widget.attrs.update(_textarea)
        self.fields["issue_date"].widget = forms.DateTimeInput(
            format="%Y-%m-%dT%H:%M",
            attrs={"class": "form-control", "type": "datetime-local"},
        )
        self.fields["issue_date"].input_formats = [
            "%Y-%m-%dT%H:%M",
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%d",
        ]
        _set_default_issue_date(self, include_time=True)
        self.fields["exchange_rate"].widget.attrs.update({**_text, "step": "0.000001", "min": "0"})
        self.fields["exchange_rate"].required = False
        self.fields["internal_reference"].widget.attrs.update(_text)
        self.fields["register_inventory_movement"].widget.attrs.update(_check)
        self.fields["number"].widget.attrs.update({
            **_text,
            "readonly": "readonly",
            "inputmode": "numeric",
            "autocomplete": "off",
        })
        if self.instance.pk and self.instance.number and not self.is_bound:
            self.initial["manual_number"] = True

    def clean_global_discount_amount(self):
        return self.cleaned_data.get("global_discount_amount") or Decimal("0")

    def clean(self):
        cleaned_data = super().clean()
        mode = cleaned_data.get("delivery_mode") or "IMMEDIATE"
        cleaned_data["delivery_mode"] = mode
        method = cleaned_data.get("fulfillment_method") or FulfillmentMethod.PICKUP
        cleaned_data["fulfillment_method"] = method
        if method != FulfillmentMethod.PICKUP:
            cleaned_data["register_inventory_movement"] = True
            if not cleaned_data.get("delivery_address"):
                self.add_error("delivery_address", "Indique la dirección de destino.")
        else:
            cleaned_data["delivery_address"] = ""
        if mode == "DEFERRED":
            cleaned_data["register_inventory_movement"] = True
            if cleaned_data.get("expected_delivery_date") and cleaned_data.get("issue_date"):
                if cleaned_data["expected_delivery_date"] < timezone.localtime(cleaned_data["issue_date"]).date():
                    self.add_error("expected_delivery_date", "La fecha prevista debe ser igual o posterior a la emisión.")
        elif method == FulfillmentMethod.PICKUP:
            cleaned_data["expected_delivery_date"] = None
            cleaned_data["delivery_notes"] = ""
        store = cleaned_data.get("store")
        series = cleaned_data.get("series")
        document_type = cleaned_data.get("document_type")
        warehouse = cleaned_data.get("warehouse")
        number = (cleaned_data.get("number") or "").strip()
        manual_number = cleaned_data.get("manual_number", False)
        payment_method = cleaned_data.get("payment_method")
        issue_date = cleaned_data.get("issue_date")
        due_date = cleaned_data.get("due_date")
        if payment_method and payment_method.is_credit and not due_date and "due_date" not in self.errors:
            self.add_error("due_date", "Indica la fecha de vencimiento para la venta a crédito.")
        if payment_method and payment_method.is_credit and issue_date and due_date and due_date < issue_date.date():
            self.add_error("due_date", "El vencimiento no puede ser anterior a la emisión.")
        if payment_method and not payment_method.is_credit and issue_date:
            cleaned_data["due_date"] = issue_date.date()

        if series and store and document_type and (
            series.store_id != store.id or series.document_type_id != document_type.id
        ):
            self.add_error("series", "La serie no corresponde a la sucursal y tipo de documento.")
        if cleaned_data.get("register_inventory_movement") and not warehouse:
            self.add_error("warehouse", "Seleccione un almacén para registrar la salida.")
        if not cleaned_data.get("register_inventory_movement"):
            cleaned_data["warehouse"] = None
            self.instance.warehouse = None
        if warehouse and store and warehouse.store_id != store.id:
            self.add_error("warehouse", "El almacén no pertenece a la sucursal seleccionada.")
        if manual_number:
            if not number.isdigit() or int(number) < 1:
                self.add_error("number", "Ingrese un correlativo numérico mayor que cero.")
            elif len(number) > 8:
                self.add_error("number", "El correlativo admite como máximo 8 dígitos.")
            else:
                cleaned_data["number"] = number.zfill(8)
        else:
            cleaned_data["number"] = ""
        return cleaned_data

    class Meta:
        model = SalesDocument
        fields = (
            "store",
            "customer",
            "document_type",
            "series",
            "number",
            "manual_number",
            "issue_date",
            "currency",
            "exchange_rate",
            "payment_method",
            "due_date",
            "seller",
            "price_list",
            "register_inventory_movement",
            "delivery_mode",
            "fulfillment_method",
            "delivery_address",
            "expected_delivery_date",
            "delivery_notes",
            "warehouse",
            "global_discount_amount",
            "global_discount_before_tax",
            "notes",
            "internal_reference",
        )
        widgets = {
            "currency": forms.Select(
                choices=currency_choices(),
                attrs=_select,
            ),
            "register_inventory_movement": forms.CheckboxInput(attrs=_check),
            "expected_delivery_date": forms.DateInput(format="%Y-%m-%d", attrs={**_text, "type": "date"}),
            "delivery_address": forms.TextInput(attrs=_text),
            "delivery_notes": forms.Textarea(attrs={**_text, "rows": 2}),
            "global_discount_amount": forms.NumberInput(
                attrs={**_text, "min": "0", "step": "0.01"}
            ),
            "global_discount_before_tax": forms.CheckboxInput(attrs=_check),
        }


class DispatchForm(forms.Form):
    method = forms.ChoiceField(choices=FulfillmentMethod.choices)
    destination = forms.CharField(max_length=500, required=False)
    carrier = forms.CharField(max_length=160, required=False)
    phone = forms.CharField(max_length=40, required=False)
    provider = forms.CharField(max_length=160, required=False)
    tracking_code = forms.CharField(max_length=100, required=False)
    expected_receipt = forms.DateField(required=False, input_formats=["%Y-%m-%d"])

    def transport(self):
        from .tracking_services import Transport
        if not self.is_valid():
            raise ValueError("Revise los datos del envío.")
        return Transport(**self.cleaned_data)


class TrackingForm(forms.Form):
    request_id = forms.UUIDField()
    state = forms.CharField(max_length=16)
    reason = forms.CharField(max_length=500)
    receiver = forms.CharField(max_length=160, required=False)
    channel = forms.CharField(max_length=40, required=False)
    reference = forms.CharField(max_length=100, required=False)
    occurred_at = forms.DateTimeField(required=False)


class SalesDocumentLineForm(forms.Form):
    """Línea individual de documento de venta (usada en formset).

    Usa HiddenInput para campos que maneja el ProductPicker JS,
    igual que QuotationLineForm.
    """

    product = forms.ModelChoiceField(
        queryset=Product.objects.filter(active=True).select_related("unit").order_by("name"),
        empty_label=None,
        widget=forms.HiddenInput(),
        required=False,
        error_messages={"required": "Seleccione un producto."},
    )
    description = forms.CharField(
        max_length=500,
        required=False,
        widget=forms.HiddenInput(),
    )
    unit = forms.UUIDField(required=False, widget=forms.HiddenInput())
    quantity = forms.DecimalField(
        min_value=Decimal("0.01"),
        max_digits=14,
        decimal_places=2,
        widget=_quantity_widget(),
    )
    unit_price = forms.DecimalField(
        min_value=Decimal("0"),
        max_digits=14,
        decimal_places=6,
        widget=forms.HiddenInput(),
    )
    discount_amount = forms.DecimalField(
        min_value=Decimal("0"),
        max_digits=14,
        decimal_places=2,
        required=False,
        initial=Decimal("0"),
        widget=forms.HiddenInput(),
    )
    tax_type = forms.ChoiceField(
        choices=TAX_TYPE_CHOICES,
        initial="10",
        widget=forms.Select(attrs={**_select, "class": "form-select form-select-sm"}),
    )
    igv_rate = forms.DecimalField(
        min_value=Decimal("0"),
        max_digits=5,
        decimal_places=2,
        initial=Decimal("0"),
        required=False,
        widget=forms.HiddenInput(),
    )
    memo = forms.CharField(
        max_length=1000,
        required=False,
        widget=forms.HiddenInput(),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        restore_product_initial(self)

    def clean_discount_amount(self):
        return self.cleaned_data.get("discount_amount") or Decimal("0")

    def clean_igv_rate(self):
        return self.cleaned_data.get("igv_rate") or Decimal("0")


SalesDocumentLineFormSet = forms.formset_factory(
    SalesDocumentLineForm,
    extra=0,
    min_num=1,
    validate_min=True,
    can_delete=True,
)


class CreditNoteReasonForm(forms.Form):
    """Formulario para crear una nota de crédito desde un documento emitido."""

    reason_code = forms.ChoiceField(
        choices=_NOTE_REASON_CODES,
        label="Motivo",
        widget=forms.Select(attrs=_select),
    )
    reason_description = forms.CharField(
        max_length=200,
        label="Descripción del motivo",
        widget=forms.TextInput(attrs=_text),
    )
    series = forms.ModelChoiceField(
        queryset=DocumentSeries.objects.none(),
        label="Serie nota de crédito",
        widget=forms.Select(attrs=_select),
    )

    def __init__(self, *args, company_id=None, store_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        if company_id and store_id:
            self.fields["series"].queryset = DocumentSeries.objects.filter(
                company_id=company_id,
                store_id=store_id,
                document_type__code="07",
                document_type__in=enabled_document_types(store_id, "SALES", company_id),
                active=True,
            )
