from apps.core.form_helpers import restore_product_initial
from decimal import Decimal
from uuid import uuid4

from apps.partners.document_policy import enabled_document_types
from django import forms
from django.db.models import F, Q, Sum
from django.utils import timezone

from apps.core.currency import currency_choices

from apps.inventory.models import Movement, MovementStatus, MovementType, Product, Unit, Warehouse
from apps.partners.models import DocumentType, Supplier
from apps.sales.models import MeansOfPayment, PaymentMethod

from .models import (
    LandedCostAllocationMethod, PurchaseCategory, PurchaseDocument,
    PurchaseDocumentLine, PurchaseOrder, PurchaseOrderLine, PurchaseTaxType, SupplierPayment,
)
from .payment_terms import requires_purchase_due_date


_text = {"class": "form-control"}
_select = {"class": "form-select"}
_quantity = {
    "class": "form-control form-control-sm text-end quantity-input",
    "inputmode": "decimal", "autocomplete": "off", "maxlength": "15",
}


class PurchaseDocumentForm(forms.ModelForm):
    update_purchase_prices = forms.BooleanField(
        required=False,
        initial=True,
        label="Actualizar precios de compra al registrar",
        help_text="Actualiza el precio de compra del producto y del proveedor con el precio unitario del comprobante.",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    global_discount_amount = forms.DecimalField(
        min_value=Decimal("0"), max_digits=14, decimal_places=2,
        required=False, initial=Decimal("0"),
        widget=forms.NumberInput(attrs={
            "class": "form-control form-control-sm text-end",
            "min": "0", "step": "0.01",
        }),
    )
    receipt_movements = forms.ModelMultipleChoiceField(
        queryset=Movement.objects.none(),
        required=False,
        label="Guías / ingresos ya recibidos",
        help_text="Relaciona ingresos previamente registrados. Las cantidades se concilian por producto.",
        widget=forms.SelectMultiple(attrs={"class": "form-select", "size": 4}),
    )
    class Meta:
        model = PurchaseDocument
        fields = (
            "supplier", "purchase_order", "document_type", "series", "number", "payment_method", "issue_date", "due_date",
            "currency", "exchange_rate", "register_inventory_movement", "warehouse", "inventory_receipt_date",
            "global_discount_amount", "global_discount_before_tax", "notes", "internal_reference",
        )
        widgets = {
            "supplier": forms.HiddenInput(),
            "purchase_order": forms.Select(attrs=_select),
            "document_type": forms.Select(attrs=_select),
            "series": forms.TextInput(attrs=_text),
            "number": forms.TextInput(attrs=_text),
            "payment_method": forms.Select(attrs=_select),
            # HTML date inputs only display ISO values (YYYY-MM-DD).  An
            # explicit format also keeps existing dates visible when editing.
            "issue_date": forms.DateInput(format="%Y-%m-%d", attrs={**_text, "type": "date"}),
            "due_date": forms.DateInput(format="%Y-%m-%d", attrs={**_text, "type": "date"}),
            "currency": forms.Select(choices=currency_choices(), attrs=_select),
            "exchange_rate": forms.NumberInput(attrs={**_text, "step": "0.000001", "min": "0.000001"}),
            "register_inventory_movement": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "warehouse": forms.Select(attrs=_select),
            "inventory_receipt_date": forms.DateInput(format="%Y-%m-%d", attrs={**_text, "type": "date"}),
            "global_discount_amount": forms.NumberInput(attrs={**_text, "min": "0", "step": "0.01"}),
            "global_discount_before_tax": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "notes": forms.Textarea(attrs={**_text, "rows": 3}),
            "internal_reference": forms.TextInput(attrs=_text),
        }

    def __init__(self, *args, company_id=None, store_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["inventory_receipt_date"].initial = timezone.localdate
        self.fields["issue_date"].input_formats = ["%Y-%m-%d"]
        self.fields["due_date"].input_formats = ["%Y-%m-%d"]
        self.fields["global_discount_amount"].required = False
        if company_id and not self.instance.company_id:
            self.instance.company_id = company_id
        # ModelForm ejecuta PurchaseDocument.clean() durante is_valid(). La
        # sucursal no es un campo editable del formulario, por lo que debe
        # mantenerse sincronizada con el alcance activo antes de esa validación.
        if store_id:
            self.instance.store_id = store_id
        self.fields["supplier"].queryset = Supplier.objects.filter(
            company_id=company_id, active=True
        ).order_by("name") if company_id else Supplier.objects.none()
        self.fields["payment_method"].queryset = PaymentMethod.objects.filter(
            company_id=company_id, active=True
        ).order_by("name") if company_id else PaymentMethod.objects.none()
        self.fields["purchase_order"].queryset = PurchaseOrder.objects.filter(
            company_id=company_id, store_id=store_id,
            status__in=("APPROVED", "CLOSED"),
        ).select_related("supplier").order_by("-order_date") if company_id and store_id else PurchaseOrder.objects.none()
        self.fields["document_type"].queryset = enabled_document_types(store_id, "PURCHASES", company_id)
        self.fields["warehouse"].queryset = Warehouse.objects.filter(
            store_id=store_id, active=True
        ).order_by("name") if store_id else Warehouse.objects.none()
        receipt_qs = Movement.objects.filter(
            store_id=store_id,
            type=MovementType.ENTRY,
            status=MovementStatus.CONFIRMED,
        ).select_related("supplier", "warehouse").order_by("-date")
        if self.instance.pk:
            if not self.is_bound:
                self.initial.setdefault(
                    "update_purchase_prices",
                    not self.instance.lines.filter(
                        product__isnull=False,
                        update_purchase_price=False,
                    ).exists(),
                )
            linked_ids = self.instance.lines.filter(
                receipt_matches__isnull=False
            ).values_list("receipt_matches__movement_detail__movement_id", flat=True)
            receipt_qs = receipt_qs.filter(
                Q(purchase_document__isnull=True) | Q(pk__in=linked_ids)
            ).distinct()
            self.initial.setdefault("receipt_movements", list(linked_ids))
        else:
            receipt_qs = receipt_qs.filter(purchase_document__isnull=True)
        self.fields["receipt_movements"].queryset = receipt_qs

    def clean_series(self):
        return (self.cleaned_data.get("series") or "").strip().upper()

    def clean_number(self):
        return (self.cleaned_data.get("number") or "").strip()

    def clean_global_discount_amount(self):
        return self.cleaned_data.get("global_discount_amount") or Decimal("0")

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("currency") == "PEN":
            cleaned["exchange_rate"] = Decimal("1")
            self.instance.exchange_rate = Decimal("1")
        payment_method = cleaned.get("payment_method")
        issue_date = cleaned.get("issue_date")
        if not payment_method and cleaned.get("due_date"):
            self.add_error("payment_method", "Selecciona una condición de pago para indicar un vencimiento.")
        elif payment_method and not requires_purchase_due_date(payment_method) and issue_date:
            cleaned["due_date"] = issue_date
            self.instance.due_date = issue_date
        elif requires_purchase_due_date(payment_method) and not cleaned.get("due_date"):
            self.add_error("due_date", "Indica la fecha de vencimiento para una compra a credito.")
        if cleaned.get("receipt_movements"):
            cleaned["register_inventory_movement"] = False
        if cleaned.get("register_inventory_movement"):
            if not cleaned.get("warehouse"):
                self.add_error("warehouse", "Selecciona un almacén para la recepción.")
            if not cleaned.get("inventory_receipt_date"):
                self.add_error("inventory_receipt_date", "Indica la fecha de ingreso.")
        return cleaned


class ReceiptMovementChoiceField(forms.ModelMultipleChoiceField):
    def label_from_instance(self, movement):
        supplier = movement.supplier.name if movement.supplier_id else "Sin proveedor"
        warehouse = movement.warehouse.name if movement.warehouse_id else "Sin almacen"
        return (
            f"{movement.source_document_label} | {supplier} | "
            f"Ingreso {movement.operation_code} | {movement.date:%d/%m/%Y} | {warehouse}"
        )


class PurchaseDocumentReceiptLinkForm(forms.Form):
    receipt_movements = ReceiptMovementChoiceField(
        queryset=Movement.objects.none(),
        required=False,
        label="Guías / ingresos confirmados",
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
    )

    def __init__(self, *args, document=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.movement_options = []
        self.linked_movement_ids = set()
        if not document:
            return
        linked_ids = list(document.lines.filter(receipt_matches__isnull=False).values_list(
            "receipt_matches__movement_detail__movement_id", flat=True
        ).distinct())
        self.fields["receipt_movements"].queryset = Movement.objects.filter(
            store_id=document.store_id,
            supplier_id=document.supplier_id,
            type=MovementType.ENTRY,
            status=MovementStatus.CONFIRMED,
        ).filter(Q(purchase_document__isnull=True) | Q(pk__in=linked_ids)).select_related(
            "document_type", "supplier", "warehouse"
        ).distinct().order_by("-date")
        self.initial["receipt_movements"] = linked_ids
        self.linked_movement_ids = {str(value) for value in linked_ids}
        self.movement_options = list(self.fields["receipt_movements"].queryset)


class PurchaseDocumentLineForm(forms.Form):
    product = forms.ModelChoiceField(queryset=Product.objects.none(), widget=forms.HiddenInput())
    description = forms.CharField(max_length=500, required=False, widget=forms.HiddenInput())
    unit = forms.ModelChoiceField(queryset=Unit.objects.all().order_by("code"), required=False, widget=forms.HiddenInput())
    quantity = forms.DecimalField(min_value=Decimal("0.0001"), max_digits=14, decimal_places=4, widget=forms.TextInput(attrs=_quantity))
    unit_price = forms.DecimalField(min_value=0, max_digits=14, decimal_places=6, widget=forms.HiddenInput())
    discount_amount = forms.DecimalField(min_value=0, max_digits=14, decimal_places=2, required=False, initial=0, widget=forms.NumberInput(attrs={"class": "form-control form-control-sm", "step": "0.01"}))
    tax_type = forms.ChoiceField(choices=PurchaseTaxType.choices, initial=PurchaseTaxType.TAXED, widget=forms.Select(attrs={"class": "form-select form-select-sm"}))
    igv_rate = forms.DecimalField(min_value=0, max_digits=5, decimal_places=2, required=False, initial=0, widget=forms.NumberInput(attrs={"class": "form-control form-control-sm", "step": "0.01"}))
    update_purchase_price = forms.BooleanField(required=False, initial=True, widget=forms.CheckboxInput(attrs={"class": "form-check-input"}))
    memo = forms.CharField(max_length=1000, required=False, widget=forms.HiddenInput())

    def __init__(self, *args, company_id=None, default_igv_rate=0, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["igv_rate"].initial = default_igv_rate
        self.fields["product"].queryset = Product.objects.filter(
            company_id=company_id, active=True
        ).select_related("unit").order_by("name") if company_id else Product.objects.none()
        restore_product_initial(self)

    def clean_discount_amount(self):
        return self.cleaned_data.get("discount_amount") or Decimal("0")

    def clean_igv_rate(self):
        return self.cleaned_data.get("igv_rate") or Decimal("0")


PurchaseDocumentLineFormSet = forms.formset_factory(
    PurchaseDocumentLineForm, extra=0, min_num=1, validate_min=True, can_delete=True
)


class PurchaseExpenseLineForm(forms.Form):
    purchase_category = forms.ModelChoiceField(
        queryset=PurchaseCategory.objects.none(),
        widget=forms.Select(attrs=_select),
        label="Categoría del gasto",
    )
    description = forms.CharField(max_length=500, widget=forms.TextInput(attrs=_text))
    quantity = forms.DecimalField(
        min_value=Decimal("0.0001"), max_digits=14, decimal_places=4, initial=1,
        widget=forms.TextInput(attrs=_quantity),
    )
    unit_price = forms.DecimalField(
        min_value=0, max_digits=14, decimal_places=6,
        widget=forms.NumberInput(attrs={"class": "form-control form-control-sm text-end price-unit-input", "step": "0.000001", "inputmode": "decimal", "placeholder": "0.00"}),
        label="Valor unitario",
    )
    discount_amount = forms.DecimalField(required=False, initial=0, min_value=0, max_digits=14, decimal_places=2, widget=forms.HiddenInput())
    tax_type = forms.ChoiceField(choices=PurchaseTaxType.choices, initial=PurchaseTaxType.TAXED, widget=forms.Select(attrs=_select))
    igv_rate = forms.DecimalField(required=False, initial=0, min_value=0, max_digits=5, decimal_places=2, widget=forms.HiddenInput())
    memo = forms.CharField(required=False, max_length=1000, widget=forms.Textarea(attrs={**_text, "rows": 2}))

    def __init__(self, *args, company_id=None, default_igv_rate=0, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["igv_rate"].initial = default_igv_rate
        self.fields["purchase_category"].queryset = PurchaseCategory.objects.filter(
            company_id=company_id, active=True
        ).order_by("name") if company_id else PurchaseCategory.objects.none()

    def clean(self):
        cleaned = super().clean()
        cleaned.update(product=None, unit=None, update_purchase_price=False)
        return cleaned


PurchaseExpenseLineFormSet = forms.formset_factory(
    PurchaseExpenseLineForm, extra=1, min_num=1, validate_min=True, can_delete=True
)


class PurchaseCategoryForm(forms.ModelForm):
    class Meta:
        model = PurchaseCategory
        fields = ("code", "name", "active")
        widgets = {
            "code": forms.TextInput(attrs={**_text, "maxlength": 50}),
            "name": forms.TextInput(attrs={**_text, "maxlength": 200}),
            "active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, company_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.company_id = company_id

    def clean_code(self):
        code = (self.cleaned_data.get("code") or "").strip().upper()
        qs = PurchaseCategory.objects.filter(company_id=self.company_id, code__iexact=code)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("Ya existe una categoria de gasto con este codigo.")
        return code


class PurchaseOrderForm(forms.ModelForm):
    class Meta:
        model = PurchaseOrder
        fields = (
            "supplier", "order_number", "order_date", "expected_date",
            "currency", "exchange_rate", "notes",
        )
        widgets = {
            "supplier": forms.HiddenInput(),
            "order_number": forms.TextInput(attrs=_text),
            "order_date": forms.DateInput(attrs={**_text, "type": "date"}),
            "expected_date": forms.DateInput(attrs={**_text, "type": "date"}),
            "currency": forms.Select(choices=currency_choices(), attrs=_select),
            "exchange_rate": forms.NumberInput(attrs={**_text, "step": "0.000001", "min": "0.000001"}),
            "notes": forms.Textarea(attrs={**_text, "rows": 3}),
        }

    def __init__(self, *args, company_id=None, store_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        if company_id and not self.instance.company_id:
            self.instance.company_id = company_id
        if store_id and not self.instance.store_id:
            self.instance.store_id = store_id
        self.fields["supplier"].queryset = Supplier.objects.filter(
            company_id=company_id, active=True
        ).order_by("name") if company_id else Supplier.objects.none()

    def clean_order_number(self):
        return (self.cleaned_data.get("order_number") or "").strip().upper()


PurchaseOrderLineFormSet = forms.formset_factory(
    PurchaseDocumentLineForm, extra=1, min_num=1, validate_min=True, can_delete=True
)


class PurchaseReceiptForm(forms.Form):
    warehouse = forms.ModelChoiceField(queryset=Warehouse.objects.none(), widget=forms.Select(attrs=_select))
    receipt_number = forms.CharField(max_length=30, widget=forms.TextInput(attrs=_text))
    receipt_date = forms.DateTimeField(
        widget=forms.DateTimeInput(attrs={**_text, "type": "datetime-local"}, format="%Y-%m-%dT%H:%M")
    )
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={**_text, "rows": 2}))

    def __init__(self, *args, store_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["warehouse"].queryset = Warehouse.objects.filter(store_id=store_id, active=True).order_by("name")


class PurchaseReceiptLineForm(forms.Form):
    purchase_order_line = forms.ModelChoiceField(
        queryset=PurchaseOrderLine.objects.none(), widget=forms.HiddenInput()
    )
    quantity = forms.DecimalField(
        required=False, min_value=0, max_digits=14, decimal_places=4,
        widget=forms.NumberInput(attrs={"class": "form-control form-control-sm", "step": "0.0001", "min": "0"}),
    )

    def __init__(self, *args, order=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["purchase_order_line"].queryset = order.lines.all() if order else PurchaseOrderLine.objects.none()


PurchaseReceiptLineFormSet = forms.formset_factory(PurchaseReceiptLineForm, extra=0)


class SessionSelect(forms.Select):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        if getattr(value, "instance", None):
            option["attrs"]["data-currency"] = value.instance.currency
        return option


class DrawerVoucherSelect(forms.Select):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        movement = getattr(value, "instance", None)
        if movement:
            option["attrs"].update({"data-supplier": str(movement.supplier_id or ""),
                "data-amount": str(movement.amount), "data-currency": movement.cash_session.currency,
                "data-description": movement.description, "data-register": movement.cash_session.register.name})
        return option


class AdvanceSelect(forms.Select):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        payment = getattr(value, "instance", None)
        if payment:
            option["attrs"].update({
                "data-supplier": str(payment.supplier_id), "data-currency": payment.currency,
                "data-title": f"{payment.payment_number} | {payment.payment_date:%d/%m/%Y}",
                "data-means": payment.means_of_payment.name,
                "data-amount": str(payment.amount - (payment.allocated or 0)),
            })
        return option


class SupplierAdvanceChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, payment):
        applied = payment.allocated or Decimal("0")
        return (
            f"{payment.payment_number} | {payment.payment_date:%d/%m/%Y} | "
            f"{payment.means_of_payment} | {payment.source_label} | {payment.currency} "
            f"{payment.amount:.2f} | aplicado {applied:.2f} | disponible {payment.amount - applied:.2f}"
        )


class SupplierPaymentForm(forms.Form):
    request_key = forms.UUIDField(required=False, initial=uuid4, widget=forms.HiddenInput)
    advance = SupplierAdvanceChoiceField(
        queryset=SupplierPayment.objects.none(), required=False, label="Adelanto",
        widget=AdvanceSelect(attrs=_select),
    )
    payment_number = forms.CharField(max_length=30, widget=forms.TextInput(attrs=_text))
    payment_date = forms.DateTimeField(
        widget=forms.DateTimeInput(attrs={**_text, "type": "datetime-local"}, format="%Y-%m-%dT%H:%M")
    )
    amount = forms.DecimalField(
        min_value=Decimal("0.01"), max_digits=14, decimal_places=2,
        widget=forms.NumberInput(attrs={**_text, "step": "0.01", "min": "0.01"}),
    )
    means_of_payment = forms.ModelChoiceField(
        queryset=MeansOfPayment.objects.none(), widget=forms.Select(attrs=_select)
    )
    source_type = forms.ChoiceField(
        label="Origen del dinero", choices=(("", "Seleccionar"), ("CASH", "Fondo de efectivo"), ("BANK", "Cuenta bancaria")),
        widget=forms.Select(attrs=_select),
    )
    cash_fund = forms.ModelChoiceField(queryset=None, required=False, label="Fondo de efectivo", widget=forms.Select(attrs=_select))
    bank_account = forms.ModelChoiceField(queryset=None, required=False, label="Cuenta bancaria de origen", widget=forms.Select(attrs=_select))
    cash_session = forms.ModelChoiceField(queryset=None, required=False, label="Gaveta abierta", widget=SessionSelect(attrs=_select))
    drawer_movement = forms.ModelChoiceField(queryset=None, required=False, label="Vale de salida existente", widget=DrawerVoucherSelect(attrs=_select))
    reference = forms.CharField(max_length=100, required=False, widget=forms.TextInput(attrs=_text))
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={**_text, "rows": 2}))

    def __init__(self, *args, company_id=None, store_id=None, currency=None, allow_drawer=False, supplier_id=None, **kwargs):
        from apps.treasury.models import BankAccount, TreasuryFund
        super().__init__(*args, **kwargs)
        self.fields["means_of_payment"].queryset = MeansOfPayment.objects.filter(
            company_id=company_id, active=True
        ).order_by("name") if company_id else MeansOfPayment.objects.none()
        self.fields["cash_fund"].queryset = TreasuryFund.objects.filter(
            company_id=company_id, store_id=store_id, active=True
        ).order_by("name")
        from apps.pos.models import CashSession, CashMovement
        self.fields["cash_session"].queryset = CashSession.objects.filter(
            company_id=company_id, store_id=store_id, status="OPEN"
        ).select_related("register") if allow_drawer else CashSession.objects.none()
        if currency:
            self.fields["cash_session"].queryset = self.fields["cash_session"].queryset.filter(currency=currency)
        self.fields["drawer_movement"].queryset = CashMovement.objects.filter(
            cash_session__company_id=company_id, cash_session__store_id=store_id,
            movement_type="PAY_OUT", supplier_payment__isnull=True, reversal__isnull=True, reversal_of__isnull=True,
        ).select_related("cash_session__register", "supplier") if allow_drawer else CashMovement.objects.none()
        self.fields["drawer_movement"].queryset = self.fields["drawer_movement"].queryset.filter(
            Q(means_of_payment__isnull=True) | Q(means_of_payment__kind="CASH"),
            bank_movement__isnull=True,
        )
        if supplier_id:
            self.fields["drawer_movement"].queryset = self.fields["drawer_movement"].queryset.filter(Q(supplier_id=supplier_id) | Q(supplier__isnull=True))
        if currency:
            self.fields["drawer_movement"].queryset = self.fields["drawer_movement"].queryset.filter(cash_session__currency=currency)
        self.fields["cash_session"].label_from_instance = lambda session: f"{session.register.name} · Sesión {session.session_number} · {session.currency}"
        self.fields["drawer_movement"].label_from_instance = lambda m: f"VAL-{str(m.pk)[:8].upper()} · {m.cash_session.currency} {m.amount:.2f} · {timezone.localtime(m.created_at):%d/%m/%Y} · {m.supplier.name if m.supplier_id else 'Sin proveedor'}"
        if allow_drawer:
            from .selectors import available_supplier_advances
            self.fields["advance"].queryset = available_supplier_advances(
                company_id=company_id, store_id=store_id, supplier_id=supplier_id, currency=currency,
            )
            if self.is_bound and self.data.get("source_type") == "DRAWER_EXISTING":
                for name in ("payment_number", "payment_date", "means_of_payment"):
                    self.fields[name].required = False
            self.fields["source_type"].choices = (*self.fields["source_type"].choices, ("DRAWER", "Pagar desde la gaveta"), ("DRAWER_EXISTING", "Aplicar adelanto existente"))
        else:
            self.fields.pop("advance")
            self.fields.pop("cash_session")
            self.fields.pop("drawer_movement")
        accounts = BankAccount.objects.filter(company_id=company_id, active=True, use_for_payments=True)
        self.fields["bank_account"].queryset = (accounts.filter(currency=currency) if currency else accounts).select_related("bank")

    def clean(self):
        cleaned = super().clean()
        source = cleaned.get("source_type")
        if source == "DRAWER_EXISTING":
            if bool(cleaned.get("advance")) == bool(cleaned.get("drawer_movement")):
                self.add_error(None, "Seleccione un único adelanto o vale histórico.")
            return cleaned
        if source == "CASH" and not cleaned.get("cash_fund"):
            self.add_error("cash_fund", "Selecciona el fondo de efectivo.")
        if source == "BANK" and not cleaned.get("bank_account"):
            self.add_error("bank_account", "Selecciona la cuenta bancaria de origen.")
        if source == "CASH":
            cleaned["cash_session"] = None
            cleaned["bank_account"] = None
        elif source == "BANK":
            cleaned["cash_session"] = None
            cleaned["cash_fund"] = None
        if source == "DRAWER":
            if not cleaned.get("cash_session"):
                self.add_error("cash_session", "Selecciona el origen de la gaveta.")
            cleaned["bank_account"] = None
            cleaned["cash_fund"] = None
        return cleaned

    def clean_payment_number(self):
        return (self.cleaned_data.get("payment_number") or "").strip().upper()


class SupplierAdvanceForm(SupplierPaymentForm):
    supplier = forms.ModelChoiceField(queryset=Supplier.objects.none(), label="Proveedor", widget=forms.Select(attrs=_select))
    currency = forms.ChoiceField(choices=currency_choices(), label="Moneda", widget=forms.Select(attrs=_select))
    exchange_rate = forms.DecimalField(min_value=Decimal("0.000001"), max_digits=14, decimal_places=6,
                                       initial=1, label="Tipo de cambio", widget=forms.NumberInput(attrs={**_text, "step": "0.000001"}))

    def __init__(self, *args, company_id=None, **kwargs):
        super().__init__(*args, company_id=company_id, **kwargs)
        self.fields.pop("request_key")
        self.fields["supplier"].queryset = Supplier.objects.filter(company_id=company_id, active=True).order_by("name")

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("currency") == "PEN":
            cleaned["exchange_rate"] = Decimal("1")
        return cleaned


class SupplierAdvanceAllocationForm(forms.Form):
    request_key = forms.UUIDField(required=False, initial=uuid4, widget=forms.HiddenInput)
    payment = SupplierAdvanceChoiceField(queryset=SupplierPayment.objects.none(), label="Anticipo", widget=forms.Select(attrs=_select))
    amount = forms.DecimalField(min_value=Decimal("0.01"), max_digits=14, decimal_places=2,
                                label="Importe a aplicar", widget=forms.NumberInput(attrs={**_text, "step": "0.01"}))

    def __init__(self, *args, document=None, **kwargs):
        from .selectors import available_supplier_advances
        super().__init__(*args, **kwargs)
        self.fields["payment"].queryset = available_supplier_advances(
            company_id=document.company_id, store_id=document.store_id,
            supplier_id=document.supplier_id, currency=document.currency,
        )


class SupplierPaymentEditForm(forms.Form):
    payment_date = forms.DateTimeField(
        widget=forms.DateTimeInput(
            attrs={**_text, "type": "datetime-local"},
            format="%Y-%m-%dT%H:%M",
        )
    )
    means_of_payment = forms.ModelChoiceField(
        queryset=MeansOfPayment.objects.none(), widget=forms.Select(attrs=_select)
    )
    reference = forms.CharField(
        max_length=100, required=False, widget=forms.TextInput(attrs=_text)
    )
    notes = forms.CharField(
        required=False, widget=forms.Textarea(attrs={**_text, "rows": 2})
    )

    def __init__(self, *args, company_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["means_of_payment"].queryset = (
            MeansOfPayment.objects.filter(company_id=company_id, active=True).order_by("name")
            if company_id else MeansOfPayment.objects.none()
        )


class PurchaseInstallmentForm(forms.Form):
    due_date = forms.DateField(widget=forms.DateInput(attrs={**_text, "type": "date"}))
    amount = forms.DecimalField(
        min_value=Decimal("0.01"), max_digits=14, decimal_places=2,
        widget=forms.NumberInput(attrs={**_text, "step": "0.01", "min": "0.01"}),
    )


PurchaseInstallmentFormSet = forms.formset_factory(
    PurchaseInstallmentForm, extra=0, min_num=1, validate_min=True
)


class PurchaseLandedCostForm(forms.Form):
    description = forms.CharField(max_length=200, widget=forms.TextInput(attrs=_text))
    reference = forms.CharField(max_length=100, required=False, widget=forms.TextInput(attrs=_text))
    amount = forms.DecimalField(
        min_value=Decimal("0.01"), max_digits=14, decimal_places=2,
        widget=forms.NumberInput(attrs={**_text, "step": "0.01", "min": "0.01"}),
    )
    allocation_method = forms.ChoiceField(
        choices=LandedCostAllocationMethod.choices, widget=forms.Select(attrs=_select)
    )
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={**_text, "rows": 2}))


class PurchaseLandedCostAllocationForm(forms.Form):
    line = forms.ModelChoiceField(queryset=PurchaseDocumentLine.objects.none(), widget=forms.HiddenInput())
    amount = forms.DecimalField(
        required=False, min_value=0, max_digits=14, decimal_places=2,
        widget=forms.NumberInput(attrs={"class": "form-control form-control-sm manual-allocation", "step": "0.01", "min": "0"}),
    )

    def __init__(self, *args, document=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["line"].queryset = document.lines.all() if document else PurchaseDocumentLine.objects.none()


PurchaseLandedCostAllocationFormSet = forms.formset_factory(
    PurchaseLandedCostAllocationForm, extra=0
)
