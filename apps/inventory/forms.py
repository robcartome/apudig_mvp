from decimal import Decimal
from uuid import UUID

from apps.core.form_helpers import restore_product_initial
from apps.partners.document_policy import enabled_document_types
from django import forms
from django.conf import settings
from django.core import signing
from django.db.models import Q
from django.utils import timezone

from apps.core.currency import currency_choices

from apps.partners.models import Carrier, Customer, DocumentType, Supplier

from .models import ProductFamily, Brand, Category, Movement, MovementDetail, MovementType, PriceList, Product, ProductPrice, ProductSupplier, ProductUnit, Unit, Warehouse, WarehouseLocation
from .product_image_storage import ProductImageStorageError, inspect_product_image

_text = {"class": "form-control"}
_select = {"class": "form-select"}
_check = {"class": "form-check-input"}


class ProductFamilyForm(forms.ModelForm):
    class Meta:
        model = ProductFamily
        labels = {"code": "Código", "name": "Nombre", "active": "Activa"}
        fields = ("code", "name", "active")
        widgets = {"code": forms.TextInput(attrs=_text), "name": forms.TextInput(attrs=_text), "active": forms.CheckboxInput(attrs=_check)}

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.company = company
        if not self.instance._state.adding and (self.instance.last_category_number or self.instance.categories.exists()):
            self.fields["code"].disabled = True

    def clean(self):
        data = super().clean()
        if not self.instance.company_id:
            raise forms.ValidationError("Selecciona una empresa.")
        if ProductFamily.objects.filter(company=self.instance.company, code=data.get("code")).exclude(pk=self.instance.pk).exists():
            self.add_error("code", "El código ya existe en esta empresa.")
        return data


class CategoryForm(forms.ModelForm):
    enable_product_codes = forms.BooleanField(required=False, label="Generar SKU automáticamente para esta categoría", widget=forms.CheckboxInput(attrs=_check), help_text="La categoría debe tener familia y numeración. La siguiente numeración considera los SKU existentes de la empresa.")
    numbering_mode = forms.ChoiceField(label="Numeración", required=False, choices=(("legacy", "Conservar código / sin numeración"), ("automatic", "Automática"), ("manual", "Correlativo manual")), widget=forms.Select(attrs=_select))

    class Meta:
        model = Category
        labels = {"family": "Familia", "code": "Código existente (solo heredados)", "name": "Nombre", "active": "Activa"}
        fields = ("family", "code", "name", "sequence_number", "active")
        widgets = {"family": forms.Select(attrs=_select), "code": forms.TextInput(attrs=_text), "name": forms.TextInput(attrs=_text), "sequence_number": forms.NumberInput(attrs={**_text, "min": 1, "max": 99}), "active": forms.CheckboxInput(attrs=_check)}

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._company = company
        self.instance.company = company
        self.fields["code"].required = False
        self.fields["family"].queryset = ProductFamily.objects.filter(company=company).filter(Q(active=True) | Q(pk=self.instance.family_id)) if company else ProductFamily.objects.none()
        self.numbering_families = {str(f.pk): {"code": f.code, "next": f.last_category_number + 1} for f in self.fields["family"].queryset}
        self.fields["sequence_number"].label = "Correlativo (01 a 99)"
        self.fields["enable_product_codes"].initial = self.instance.product_codes_enabled if not self.instance._state.adding else True
        if self.instance._state.adding:
            self.fields["numbering_mode"].initial = "automatic"
        if self.instance.sequence_number is not None:
            for name in ("family", "code", "sequence_number", "numbering_mode"):
                self.fields[name].disabled = True
            self.fields["numbering_mode"].initial = "legacy"
        self.order_fields(("family", "name", "numbering_mode", "sequence_number", "code", "enable_product_codes", "active"))

    def clean(self):
        data = super().clean()
        if not self._company:
            raise forms.ValidationError("Selecciona una empresa.")
        mode = data.get("numbering_mode") or "legacy"
        if self.instance.sequence_number is None:
            if mode in ("automatic", "manual") and not data.get("family"):
                self.add_error("family", "Selecciona una familia.")
            if mode == "manual" and data.get("sequence_number") is None:
                self.add_error("sequence_number", "Introduce un correlativo.")
            if mode == "legacy":
                data["sequence_number"] = None
            if mode == "automatic":
                data["sequence_number"] = None
        if (mode == "legacy" or not self.instance._state.adding) and not data.get("code"):
            self.add_error("code", "Introduce el código existente.")
        code = data.get("code")
        if code and Category.objects.filter(company=self._company, code=code).exclude(pk=self.instance.pk).exists():
            self.add_error("code", "El código ya existe en esta empresa.")
        return data

    def _get_validation_exclusions(self):
        exclusions = super()._get_validation_exclusions()
        if not self.cleaned_data.get("code"):
            exclusions.add("code")
        return exclusions

    def save(self, commit=True):
        from .services import save_category
        instance = super().save(commit=False)
        if commit:
            return save_category(instance, company=self._company, automatic=self.cleaned_data.get("numbering_mode") == "automatic", sequence_number=self.cleaned_data.get("sequence_number"), enable_product_codes=self.cleaned_data.get("enable_product_codes", False))
        return instance


class BrandForm(forms.ModelForm):
    class Meta:
        model = Brand
        fields = ("name", "active")
        widgets = {
            "name": forms.TextInput(attrs={**_text, "placeholder": "Nombre de marca"}),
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


class UnitForm(forms.ModelForm):
    class Meta:
        model = Unit
        fields = ("code", "name")
        widgets = {
            "code": forms.TextInput(attrs={**_text, "placeholder": "Ej: UND"}),
            "name": forms.TextInput(attrs={**_text, "placeholder": "Unidad"}),
        }


class WarehouseForm(forms.ModelForm):
    class Meta:
        model = Warehouse
        fields = ("name", "description", "active", "is_default")
        widgets = {
            "name": forms.TextInput(attrs={**_text, "placeholder": "Almacén principal"}),
            "description": forms.TextInput(attrs={**_text, "placeholder": "Descripción (opcional)"}),
            "active": forms.CheckboxInput(attrs=_check),
            "is_default": forms.CheckboxInput(attrs=_check),
        }

    def __init__(self, *args, store=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._store = store

    def save(self, commit=True):
        instance = super().save(commit=False)
        if self._store is not None:
            instance.store_id = self._store
        if commit:
            instance.save()
        return instance


class WarehouseLocationForm(forms.ModelForm):
    class Meta:
        model = WarehouseLocation
        fields = ("warehouse", "code", "name", "description", "active")
        widgets = {
            "warehouse": forms.Select(attrs=_select),
            "code": forms.TextInput(attrs={**_text, "placeholder": "Ej: A-01, PASILLO-B"}),
            "name": forms.TextInput(attrs={**_text, "placeholder": "Pasillo A estante 1"}),
            "description": forms.TextInput(attrs={**_text, "placeholder": "Descripción (opcional)"}),
            "active": forms.CheckboxInput(attrs=_check),
        }

    def __init__(self, *args, store_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        if store_id:
            self.fields["warehouse"].queryset = Warehouse.objects.filter(
                store_id=store_id, active=True
            ).order_by("name")
        else:
            self.fields["warehouse"].queryset = Warehouse.objects.filter(active=True).order_by("name")


class ProductForm(forms.ModelForm):
    creation_token = forms.CharField(widget=forms.HiddenInput)
    code_mode = forms.ChoiceField(label="Código interno", choices=(("manual", "Manual / conservar"), ("automatic", "Automático")), required=False, widget=forms.Select(attrs=_select))
    family = forms.ModelChoiceField(queryset=ProductFamily.objects.none(), required=False, label="Familia", widget=forms.Select(attrs=_select))
    image_file = forms.FileField(
        required=False,
        label="Imagen del producto",
        widget=forms.ClearableFileInput(
            attrs={"class": "visually-hidden product-image-input", "accept": "image/jpeg,image/png,image/webp"}
        ),
    )
    remove_image = forms.BooleanField(required=False, label="Quitar imagen")
    secondary_image_file = forms.FileField(
        required=False,
        label="Imagen secundaria",
        widget=forms.ClearableFileInput(
            attrs={"class": "visually-hidden product-image-input", "accept": "image/jpeg,image/png,image/webp"}
        ),
    )
    remove_secondary_image = forms.BooleanField(required=False, label="Quitar imagen secundaria")
    tertiary_image_file = forms.FileField(
        required=False,
        label="Imagen adicional",
        widget=forms.ClearableFileInput(
            attrs={"class": "visually-hidden product-image-input", "accept": "image/jpeg,image/png,image/webp"}
        ),
    )
    remove_tertiary_image = forms.BooleanField(required=False, label="Quitar imagen adicional")

    class Meta:
        model = Product
        fields = (
            "name", "sku", "barcode", "description", "model",
            "price_purchase", "price_sale", "tax_affectation",
            "category", "brand", "unit", "tracks_inventory", "active",
        )
        widgets = {
            "name": forms.TextInput(attrs={**_text, "placeholder": "Nombre del producto"}),
            "sku": forms.TextInput(attrs={**_text, "placeholder": "SKU único"}),
            "barcode": forms.TextInput(attrs={**_text, "placeholder": "Código de barras"}),
            "description": forms.Textarea(attrs={**_text, "rows": 3}),
            "model": forms.TextInput(attrs=_text),
            "price_purchase": forms.NumberInput(attrs={**_text, "step": "0.01", "placeholder": "0"}),
            "price_sale": forms.NumberInput(attrs={**_text, "step": "0.01"}),
            "tax_affectation": forms.Select(attrs={"class": "form-select"}),
            "category": forms.Select(attrs=_select),
            "brand": forms.HiddenInput(),
            "unit": forms.Select(attrs={"class": "form-select form-select-sm"}),
            "tracks_inventory": forms.CheckboxInput(attrs=_check),
            "active": forms.CheckboxInput(attrs=_check),
        }

    def _clean_product_image(self, field_name):
        image = self.cleaned_data.get(field_name)
        if not image:
            return image
        if image.size > settings.PRODUCT_IMAGE_MAX_SIZE:
            max_mb = settings.PRODUCT_IMAGE_MAX_SIZE // (1024 * 1024)
            raise forms.ValidationError(f"La imagen no debe superar {max_mb} MB.")
        try:
            inspect_product_image(image)
        except ProductImageStorageError as exc:
            raise forms.ValidationError(str(exc)) from exc
        return image

    def clean_image_file(self):
        return self._clean_product_image("image_file")

    def clean_secondary_image_file(self):
        return self._clean_product_image("secondary_image_file")

    def clean_tertiary_image_file(self):
        return self._clean_product_image("tertiary_image_file")

    def __init__(self, *args, company=None, protect_creation=False, **kwargs):
        super().__init__(*args, **kwargs)
        if protect_creation and self.instance._state.adding and company:
            self.fields["creation_token"].initial = signing.dumps(
                {"product": str(self.instance.pk), "company": str(company.pk)},
                salt="inventory.product.create",
            )
        else:
            self.fields.pop("creation_token")
        self.fields["sku"].required = False
        self._company = company
        if company is not None:
            self.instance.company = company
        if not self.is_bound and not self.instance.pk:
            self.fields["unit"].initial = Unit.objects.filter(code="NIU").first()
        max_mb = settings.PRODUCT_IMAGE_MAX_SIZE / (1024 * 1024)
        help_text = f"JPEG, PNG o WebP. Máximo {max_mb:g} MB."
        for field_name in ("image_file", "secondary_image_file", "tertiary_image_file"):
            self.fields[field_name].help_text = help_text
        self.fields["category"].queryset = Category.objects.none()
        self.fields["category"].label_from_instance = lambda category: f"{category.code} — {category.name}" if category.code else category.name
        if company is not None:
            current = self.instance.category if self.instance.category_id else None
            current_family_id = current.family_id if current else None
            self.fields["family"].queryset = ProductFamily.objects.filter(company=company).filter(Q(active=True) | Q(pk=current_family_id))
            if not self.is_bound:
                self.initial["family"] = current_family_id
            categories = Category.objects.filter(company=company).filter(Q(active=True) | Q(pk=self.instance.category_id)).select_related("family")
            self.fields["category"].queryset = categories.order_by("name")
            self.category_families = {str(c.pk): str(c.family_id) if c.family_id else "" for c in categories}
            self.fields["brand"].queryset = Brand.objects.filter(company=company, active=True).order_by("name")
        else:
            self.fields["brand"].queryset = Brand.objects.none()
            self.category_families = {}

    def clean_creation_token(self):
        token = self.cleaned_data["creation_token"]
        try:
            identity = signing.loads(token, salt="inventory.product.create", max_age=86400)
            if identity["company"] != str(self._company.pk):
                raise ValueError
            self.instance.pk = UUID(identity["product"])
        except (signing.BadSignature, KeyError, ValueError, TypeError):
            raise forms.ValidationError("El formulario venció o no es válido. Abre un formulario nuevo.")
        if Product.objects.filter(pk=self.instance.pk).exists():
            raise forms.ValidationError("Este formulario ya creó un producto. Abre un formulario nuevo para otra alta.", code="already_created")
        return token

    def clean(self):
        data = super().clean()
        family, category = data.get("family"), data.get("category")
        if not self._company:
            raise forms.ValidationError("Selecciona una empresa.")
        if category and category.family_id != (family.pk if family else None):
            self.add_error("category", "La categoría no corresponde a la familia seleccionada.")
        if data.get("sku") in {"VARIOS-COT", "VARIOS-POS"} and (self.instance._state.adding or self.instance.sku != data.get("sku")):
            self.add_error("sku", "Código reservado para operaciones técnicas.")
        automatic = data.get("code_mode") == "automatic"
        self.instance._automatic_code = automatic
        if automatic:
            if not self.instance._state.adding:
                from .product_codes import has_product_operations
                if has_product_operations(self.instance):
                    self.add_error("code_mode", "El SKU de un producto con operaciones no puede cambiarse.")
            if not family or not category or not category.family_id:
                self.add_error("category", "El código automático requiere una familia y categoría. También puedes ingresar un SKU manual.")
            elif not category.product_codes_enabled or not category.active or not family.active:
                self.add_error("category", "La generación automática no está habilitada para esta categoría. Ingresa un SKU manual.")
            data["sku"] = ""
        elif not data.get("sku"):
            self.add_error("sku", "Introduce un código manual.")
        return data

    @property
    def only_duplicate_sku_error(self):
        errors = self.errors.as_data()
        return set(errors) == {"sku"} and all(error.code == "duplicate_sku" for error in errors["sku"])

    def save(self, commit=True):
        instance = super().save(commit=False)
        if self._company is not None:
            instance.company = self._company
        instance._automatic_code = self.cleaned_data.get("code_mode") == "automatic"
        if commit:
            instance.save()
        return instance


class ProductUnitForm(forms.ModelForm):
    class Meta:
        model = ProductUnit
        fields = (
            "unit", "conversion_factor", "sale_price", "purchase_price", "active",
        )
        widgets = {
            "unit": forms.Select(attrs={"class": "form-select form-select-sm"}),
            "conversion_factor": forms.NumberInput(attrs={"class": "form-control form-control-sm", "step": "0.000001", "min": "0.000001"}),
            "sale_price": forms.NumberInput(attrs={"class": "form-control form-control-sm", "step": "0.000001", "min": "0"}),
            "purchase_price": forms.NumberInput(attrs={"class": "form-control form-control-sm", "step": "0.000001", "min": "0"}),
            "active": forms.CheckboxInput(attrs=_check),
        }


class BaseProductUnitFormSet(forms.BaseInlineFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return

        for form in self.forms:
            data = getattr(form, "cleaned_data", None) or {}
            if not data or data.get("DELETE"):
                continue
            if self.instance.unit_id and data.get("unit") == self.instance.unit:
                raise forms.ValidationError(
                    "La unidad principal no debe repetirse como presentación adicional."
                )


ProductUnitFormSet = forms.inlineformset_factory(
    Product, ProductUnit, form=ProductUnitForm, formset=BaseProductUnitFormSet,
    extra=2, can_delete=True,
)


class ProductSupplierForm(forms.ModelForm):
    class Meta:
        model = ProductSupplier
        fields = (
            "supplier", "supplier_code", "supplier_product_name",
            "supplier_description", "purchase_price", "is_preferred", "active",
        )
        widgets = {
            "supplier": forms.Select(attrs={"class": "form-select form-select-sm"}),
            "supplier_code": forms.TextInput(attrs={"class": "form-control form-control-sm"}),
            "supplier_product_name": forms.TextInput(attrs={"class": "form-control form-control-sm"}),
            "supplier_description": forms.Textarea(attrs={"class": "form-control form-control-sm", "rows": 2}),
            "purchase_price": forms.NumberInput(attrs={"class": "form-control form-control-sm", "step": "0.000001", "min": "0"}),
            "is_preferred": forms.CheckboxInput(attrs=_check),
            "active": forms.CheckboxInput(attrs=_check),
        }

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._company = company
        if company is None:
            self.fields["supplier"].queryset = Supplier.objects.none()
        else:
            self.fields["supplier"].queryset = Supplier.objects.filter(
                Q(active=True) | Q(pk=self.instance.supplier_id), company=company
            ).order_by("name")

    def _post_clean(self):
        if self._company is not None:
            self.instance.company = self._company
        super()._post_clean()

    def clean_supplier_code(self):
        supplier_code = (self.cleaned_data.get("supplier_code") or "").strip()
        supplier = self.cleaned_data.get("supplier")
        if self._company and supplier and supplier_code:
            duplicates = ProductSupplier.objects.filter(
                company=self._company,
                supplier=supplier,
                supplier_code=supplier_code,
            )
            if self.instance.pk:
                duplicates = duplicates.exclude(pk=self.instance.pk)
            if duplicates.exists():
                raise forms.ValidationError(
                    "Este proveedor ya utiliza este código en otro producto."
                )
        return supplier_code

    def save(self, commit=True):
        instance = super().save(commit=False)
        if self._company is not None:
            instance.company = self._company
        if commit:
            instance.save()
        return instance


class BaseProductSupplierFormSet(forms.BaseInlineFormSet):
    def __init__(self, *args, company=None, **kwargs):
        self.company = company
        super().__init__(*args, **kwargs)

    def get_form_kwargs(self, index):
        kwargs = super().get_form_kwargs(index)
        kwargs["company"] = self.company
        return kwargs

    def clean(self):
        super().clean()
        if any(self.errors):
            return
        suppliers = set()
        codes = set()
        preferred = 0
        for form in self.forms:
            data = getattr(form, "cleaned_data", None) or {}
            if not data or data.get("DELETE"):
                continue
            supplier = data.get("supplier")
            code = (data.get("supplier_code") or "").strip()
            if supplier and supplier.pk in suppliers:
                raise forms.ValidationError("No se puede repetir un proveedor para el mismo producto.")
            if supplier:
                suppliers.add(supplier.pk)
            if supplier and code:
                key = (supplier.pk, code)
                if key in codes:
                    raise forms.ValidationError("El código de proveedor no puede repetirse.")
                codes.add(key)
            if data.get("is_preferred"):
                preferred += 1
        if preferred > 1:
            raise forms.ValidationError("Solo un proveedor puede marcarse como preferido.")


ProductSupplierFormSet = forms.inlineformset_factory(
    Product, ProductSupplier, form=ProductSupplierForm,
    formset=BaseProductSupplierFormSet, extra=2, can_delete=True,
)

_date = {"class": "form-control", "type": "datetime-local"}
_date_format = "%Y-%m-%dT%H:%M"
_date_input_formats = (
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
)
_textarea = {"class": "form-control", "rows": 2}


def _set_default_movement_date(form):
    """Set the current local datetime only for new, unbound movements."""
    if form.is_bound or form.instance.pk or form.initial.get("date"):
        return
    form.initial["date"] = timezone.localtime().strftime(_date_format)


class MovementHeaderForm(forms.ModelForm):
    """Cabecera común de movimiento. El campo 'type' se fija por la vista."""

    class Meta:
        model = Movement
        fields = ("date", "warehouse", "series", "number",
                  "reason", "reference_doc", "description",
                  "supplier", "customer", "carrier", "document_type")
        widgets = {
            "date": forms.DateTimeInput(format=_date_format, attrs=_date),
            "warehouse": forms.Select(attrs=_select),
            "series": forms.TextInput(attrs={**_text, "placeholder": "0000"}),
            "number": forms.TextInput(attrs={**_text, "placeholder": "0"}),
            "reason": forms.HiddenInput(),
            "reference_doc": forms.TextInput(attrs=_text),
            "description": forms.Textarea(attrs={**_text, "rows": 2, "placeholder": "Información adicional (opcional)"}),
            "supplier": forms.HiddenInput(),
            "customer": forms.HiddenInput(),
            "carrier": forms.Select(attrs=_select),
            "document_type": forms.Select(attrs=_select),
        }

    def __init__(self, *args, store_id=None, company_id=None, movement_type="ENTRY", **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["date"].input_formats = _date_input_formats
        _set_default_movement_date(self)
        self.fields["date"].required = True
        self.fields["warehouse"].required = movement_type in (
            MovementType.ENTRY,
            MovementType.EXIT,
            MovementType.ADJUSTMENT,
        )
        self.fields["reason"].required = False
        self.fields["series"].required = False
        self.fields["number"].required = False
        self.fields["reference_doc"].required = False
        self.fields["description"].required = False
        self.fields["supplier"].required = False
        self.fields["customer"].required = False
        self.fields["carrier"].required = False
        self.fields["document_type"].required = False

        # Scope warehouses to the active store
        if store_id:
            self.fields["warehouse"].queryset = Warehouse.objects.filter(
                store_id=store_id, active=True
            ).order_by("name")
        else:
            self.fields["warehouse"].queryset = Warehouse.objects.none()

        self.fields["supplier"].queryset = Supplier.objects.filter(active=True).order_by("name")
        self.fields["customer"].queryset = Customer.objects.filter(active=True).order_by("legal_name")
        self.fields["carrier"].queryset = Carrier.objects.filter(active=True).order_by("business_name")
        if company_id:
            self.fields["supplier"].queryset = self.fields["supplier"].queryset.filter(company_id=company_id)
            self.fields["customer"].queryset = self.fields["customer"].queryset.filter(company_id=company_id)
            self.fields["carrier"].queryset = self.fields["carrier"].queryset.filter(company_id=company_id)
        else:
            self.fields["supplier"].queryset = Supplier.objects.none()
            self.fields["customer"].queryset = Customer.objects.none()
            self.fields["carrier"].queryset = Carrier.objects.none()
        self.fields["document_type"].queryset = enabled_document_types(store_id, "INVENTORY", company_id)

        # Show/hide fields by type
        if movement_type in (MovementType.TRANSFER, MovementType.ADJUSTMENT):
            self.fields["carrier"].widget = forms.HiddenInput()


class MovementTransferForm(forms.ModelForm):
    """Para transferencias: requiere almacén origen y destino."""

    class Meta:
        model = Movement
        fields = ("date", "warehouse_origin", "warehouse_dest",
                  "reason", "reference_doc", "description")
        widgets = {
            "date": forms.DateTimeInput(format=_date_format, attrs=_date),
            "warehouse_origin": forms.Select(attrs=_select),
            "warehouse_dest": forms.Select(attrs=_select),
            "reason": forms.HiddenInput(),
            "reference_doc": forms.TextInput(attrs=_text),
            "description": forms.Textarea(attrs={**_text, "rows": 2, "placeholder": "Información adicional (opcional)"}),
        }

    def __init__(self, *args, store_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["date"].input_formats = _date_input_formats
        _set_default_movement_date(self)
        self.fields["warehouse_origin"].required = True
        self.fields["warehouse_dest"].required = True
        self.fields["reason"].required = False
        self.fields["reference_doc"].required = False
        self.fields["description"].required = False
        qs = Warehouse.objects.none()
        if store_id:
            qs = Warehouse.objects.for_store(store_id).filter(active=True).order_by("name")
        self.fields["warehouse_origin"].queryset = qs
        self.fields["warehouse_dest"].queryset = qs

    def clean(self):
        cleaned_data = super().clean()
        origin = cleaned_data.get("warehouse_origin")
        dest = cleaned_data.get("warehouse_dest")
        if origin and dest and origin == dest:
            raise forms.ValidationError("El almacén de origen y destino no pueden ser el mismo.")
        return cleaned_data


_sm = "form-control form-control-sm"


def _quantity_widget():
    return forms.TextInput(attrs={
        "class": f"{_sm} text-end quantity-input",
        "inputmode": "decimal",
        "autocomplete": "off",
        "maxlength": "15",
    })


class MovementDetailForm(forms.Form):
    product = forms.ModelChoiceField(
        queryset=Product.objects.filter(active=True).select_related("unit").order_by("name"),
        widget=forms.HiddenInput(),  # UI managed by JS product-picker
        label="Producto",
    )
    unit = forms.UUIDField(required=False, widget=forms.HiddenInput())
    quantity = forms.DecimalField(
        max_digits=10, decimal_places=3, min_value=Decimal("0.001"),
        widget=_quantity_widget(),
        label="Cantidad",
    )
    detail_id = forms.UUIDField(required=False, widget=forms.HiddenInput())
    location = forms.UUIDField(
        required=False,
        widget=forms.HiddenInput(),
        label="Ubicación",
    )

    def __init__(self, *args, company_id=None, allow_zero=False, **kwargs):
        super().__init__(*args, **kwargs)
        if allow_zero:
            self.fields["quantity"] = forms.DecimalField(
                max_digits=10,
                decimal_places=3,
                min_value=Decimal("0"),
                widget=_quantity_widget(),
                label="Cantidad",
            )
        if company_id:
            self.fields["product"].queryset = (
                Product.objects
                .filter(active=True, company_id=company_id)
                .select_related("unit")
                .order_by("name")
            )

        restore_product_initial(self)

MovementDetailFormSet = forms.formset_factory(
    MovementDetailForm, extra=0, min_num=1, validate_min=True
)

MovementDetailEditFormSet = forms.formset_factory(
    MovementDetailForm, extra=0, min_num=1, validate_min=True
)


# ── Listas de precio ──────────────────────────────────────────────────────────────────

class PriceListForm(forms.ModelForm):
    class Meta:
        model = PriceList
        fields = ("name", "description", "prices_include_tax", "active")
        widgets = {
            "name": forms.TextInput(attrs={**_text, "placeholder": "Ej: Lista minorista"}),
            "description": forms.TextInput(attrs={**_text, "placeholder": "Descripción (opcional)"}),
            "active": forms.CheckboxInput(attrs=_check),
            "prices_include_tax": forms.CheckboxInput(attrs=_check),
        }


class ProductPriceForm(forms.Form):
    """Usado en el formset de precios dentro del detalle de lista."""
    product = forms.ModelChoiceField(
        queryset=Product.objects.filter(active=True).select_related("unit").order_by("name"),
        empty_label="— Seleccionar producto —",
        widget=forms.Select(attrs=_select),
    )
    amount = forms.DecimalField(
        min_value=Decimal("0"),
        max_digits=10,
        decimal_places=2,
        widget=forms.NumberInput(attrs={**_text, "step": "0.01", "min": "0"}),
    )
    currency = forms.ChoiceField(
        choices=currency_choices(),
        initial="PEN",
        widget=forms.Select(attrs=_select),
    )

    def __init__(self, *args, company_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        if company_id:
            self.fields["product"].queryset = (
                Product.objects
                .filter(active=True, company_id=company_id)
                .select_related("unit")
                .order_by("name")
            )


ProductPriceFormSet = forms.formset_factory(
    ProductPriceForm, extra=1, min_num=0, validate_min=False, can_delete=True
)


class BulkImportForm(forms.Form):
    file = forms.FileField(
        label="Archivo",
        widget=forms.ClearableFileInput(attrs={"class": "form-control", "accept": ".xlsx,.csv"}),
        help_text="Formatos permitidos: .xlsx, .csv",
    )
    dry_run = forms.BooleanField(
        required=False,
        initial=True,
        label="Solo validar (no guardar)",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
