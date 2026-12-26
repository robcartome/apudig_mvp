from django import forms
from django.contrib.auth import get_user_model
from django.db import transaction

from apps.companies.models import Company, CompanyBranding, CompanyOperationalSettings, Store
from apps.partners.models import Customer, DocumentType, Supplier
from apps.sales.models import PaymentMethod
from .models import Permission, Role, UserOperationalFlags

User = get_user_model()


class UserCreateForm(forms.ModelForm):
    password1 = forms.CharField(
        label="Contraseña",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    password2 = forms.CharField(
        label="Confirmar contraseña",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    class Meta:
        model = User
        fields = ("email", "name", "phone", "is_active")

    def clean_email(self):
        email = self.cleaned_data["email"].lower().strip()
        if User.objects.filter(email=email).exists():
            raise forms.ValidationError("Ya existe un usuario con este correo.")
        return email

    def clean(self):
        cleaned = super().clean()
        p1 = cleaned.get("password1")
        p2 = cleaned.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "Las contraseñas no coinciden.")
        return cleaned

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password1"])
        if commit:
            user.save()
        return user


class UserEditForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ("email", "name", "phone", "is_active")

    def clean_email(self):
        email = self.cleaned_data["email"].lower().strip()
        qs = User.objects.filter(email=email)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("Ya existe un usuario con este correo.")
        return email


class SetPasswordForm(forms.Form):
    password1 = forms.CharField(
        label="Nueva contraseña",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        min_length=8,
    )
    password2 = forms.CharField(
        label="Confirmar contraseña",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    def clean(self):
        cleaned = super().clean()
        p1 = cleaned.get("password1")
        p2 = cleaned.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "Las contraseñas no coinciden.")
        return cleaned


class UserOperationalFlagsForm(forms.ModelForm):
    class Meta:
        model = UserOperationalFlags
        exclude = ("user", "company", "created_at", "updated_at")
        widgets = {
            field: forms.CheckboxInput(attrs={"class": "form-check-input"})
            for field in [
                "is_operation_admin", "ignore_notification_emails",
                "is_seller_profile", "restricted_shop_access",
                "can_authorize_purchase_request", "can_close_purchase_order",
                "restrict_unaccepted_po_pdf", "can_close_sale_order",
                "see_all_price_lists", "can_close_credits", "can_correct_pos_payment",
            ]
        }


class RoleForm(forms.ModelForm):
    class Meta:
        model = Role
        fields = ("name", "description")
        widgets = {
            "name": forms.TextInput(attrs={"autofocus": True}),
        }

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        qs = Role.objects.filter(name__iexact=name)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("Ya existe un rol con este nombre.")
        return name


class PermissionForm(forms.ModelForm):
    class Meta:
        model = Permission
        fields = ("code", "action_name", "module", "description")


class CompanyAdminForm(forms.ModelForm):
    class Meta:
        model = Company
        fields = ("name", "ruc", "address", "email", "phone", "is_active")
        widgets = {
            "name": forms.TextInput(attrs={"autofocus": True}),
            "address": forms.TextInput(),
        }

    def clean_ruc(self):
        ruc = self.cleaned_data["ruc"].strip()
        qs = Company.objects.filter(ruc=ruc)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("Ya existe una empresa con este RUC.")
        return ruc


class CompanyBrandingAdminForm(forms.ModelForm):
    class Meta:
        model = CompanyBranding
        fields = (
            "logo_file", "app_logo_url", "show_company_name_with_logo",
            "primary_color", "secondary_color",
        )
        widgets = {
            "primary_color": forms.TextInput(attrs={"type": "color", "class": "form-control form-control-color"}),
            "secondary_color": forms.TextInput(attrs={"type": "color", "class": "form-control form-control-color"}),
            "app_logo_url": forms.URLInput(attrs={"placeholder": "https://...  (URL del logo)"}),
            "logo_file": forms.ClearableFileInput(attrs={"class": "form-control", "accept": "image/png,image/jpeg,image/webp"}),
            "show_company_name_with_logo": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }
        labels = {
            "logo_file": "Archivo del logo",
            "app_logo_url": "URL del logo",
            "show_company_name_with_logo": "Mostrar razón social junto al logo",
            "primary_color": "Color primario",
            "secondary_color": "Color secundario",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        logo = getattr(self.instance, "logo_file", None)
        self._original_logo_name = logo.name if logo else ""
        self._original_logo_storage = logo.storage if logo else None

    def clean_logo_file(self):
        logo = self.cleaned_data.get("logo_file")
        if not logo:
            return logo
        # Al editar, Django devuelve el FieldFile ya almacenado si no se
        # seleccionó un archivo nuevo; ese valor ya fue validado al subirlo.
        if not hasattr(logo, "content_type"):
            return logo
        if logo.size > 2 * 1024 * 1024:
            raise forms.ValidationError("El logo no debe superar 2 MB.")
        if getattr(logo, "content_type", "") not in {"image/png", "image/jpeg", "image/webp"}:
            raise forms.ValidationError("Use una imagen PNG, JPG o WebP.")
        width = getattr(logo.image, "width", 0)
        height = getattr(logo.image, "height", 0)
        if width < 240 or height < 80:
            raise forms.ValidationError("El logo debe medir al menos 240 × 80 px.")
        return logo

    def save(self, commit=True):
        branding = super().save(commit=commit)
        new_logo = self.files.get(self.add_prefix("logo_file"))
        new_name = branding.logo_file.name if branding.logo_file else ""
        if (
            commit
            and new_logo
            and self._original_logo_name
            and self._original_logo_name != new_name
            and self._original_logo_storage
        ):
            old_name = self._original_logo_name
            old_storage = self._original_logo_storage
            transaction.on_commit(lambda: old_storage.delete(old_name))
        return branding


class StoreAdminForm(forms.ModelForm):
    class Meta:
        model = Store
        fields = ("name", "address", "active", "lock_movement_edits")
        widgets = {
            "name": forms.TextInput(attrs={"autofocus": True}),
        }


class CompanyOperationalSettingsForm(forms.ModelForm):
    class Meta:
        model = CompanyOperationalSettings
        exclude = ("company", "created_at", "updated_at")
        widgets = {
            name: forms.CheckboxInput(attrs={"class": "form-check-input"})
            for name in (
                "inventory_quantity_editable", "inventory_unit_cost_editable",
                "inventory_allow_negative_stock",
                "sales_delivery_enabled",
                "sales_value_unit_editable", "sales_price_unit_editable", "sales_total_editable",
                "purchases_value_unit_editable", "purchases_price_unit_editable", "purchases_total_editable",
            )
        }

    price_decimal_places = forms.TypedChoiceField(
        label="Decimales para precios",
        choices=[(value, f"{value} decimales") for value in range(0, 7)],
        coerce=int,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    default_igv_rate = forms.DecimalField(
        label="IGV predeterminado (%)", min_value=0, max_value=100,
        max_digits=5, decimal_places=2,
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    purchase_due_notification_days = forms.IntegerField(
        label="Avisar compras antes del vencimiento",
        min_value=0,
        max_value=30,
        required=False,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": 0, "max": 30}),
        help_text="Días de anticipación para las facturas de compra a crédito.",
    )
    pos_product_search_mode = forms.ChoiceField(
        label="Modo de búsqueda de productos en POS",
        choices=CompanyOperationalSettings.PosProductSearchMode.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.company = company
        self.fields["default_customer"].queryset = Customer.objects.filter(company=company, active=True).order_by("legal_name")
        self.fields["default_supplier"].queryset = Supplier.objects.filter(company=company, active=True).order_by("name")
        document_types = DocumentType.objects.filter(active=True, category__in=("SALES", "BILLING")).order_by("code")
        self.fields["default_sales_document_type"].queryset = document_types
        self.fields["default_purchase_document_type"].queryset = document_types
        methods = PaymentMethod.objects.filter(company=company, active=True).order_by("name")
        self.fields["default_sales_payment_method"].queryset = methods
        self.fields["default_purchase_payment_method"].queryset = methods
        for name, field in self.fields.items():
            if not isinstance(field.widget, (forms.CheckboxInput, forms.NumberInput)):
                field.widget.attrs["class"] = "form-select"

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("purchase_due_notification_days") is None:
            cleaned["purchase_due_notification_days"] = (
                self.instance.purchase_due_notification_days
                if self.instance and self.instance.pk else 3
            )
        for field_name in ("default_customer", "default_supplier", "default_sales_payment_method", "default_purchase_payment_method"):
            obj = cleaned.get(field_name)
            if obj and obj.company_id != self.company.pk:
                self.add_error(field_name, "La opcion debe pertenecer a la empresa activa.")
        return cleaned
