import calendar
from datetime import date

from django import forms
from django.utils import timezone

from apps.inventory.models import Warehouse
from apps.partners.models import Customer, DocumentType
from apps.users.models import Employee
from .models import PaymentMethod


class SalesReportForm(forms.Form):
    year = forms.IntegerField(label="Periodo (año)", min_value=1900, max_value=9998)
    date_from = forms.DateField(label="Desde", widget=forms.DateInput(attrs={"type": "date"}))
    date_to = forms.DateField(label="Hasta", widget=forms.DateInput(attrs={"type": "date"}))
    store = forms.ModelChoiceField(label="Tienda", queryset=None, required=False, empty_label="Todas las tiendas autorizadas")
    customer = forms.ModelChoiceField(label="Socio de negocio (cliente)", queryset=Customer.objects.none(), required=False, empty_label="Todos los clientes")
    warehouse = forms.ModelChoiceField(label="Almacén", queryset=Warehouse.objects.none(), required=False, empty_label="Todos los almacenes")
    payment_method = forms.ModelChoiceField(label="Condición de pago", queryset=PaymentMethod.objects.none(), required=False, empty_label="Todas")
    seller = forms.ModelChoiceField(label="Vendedor", queryset=Employee.objects.none(), required=False, empty_label="Todos")
    document_type = forms.ModelChoiceField(label="Tipo de documento", queryset=DocumentType.objects.none(), required=False, empty_label="Todos")
    channel = forms.ChoiceField(label="Canal", required=False, choices=[("", "Todos"), ("POS", "POS"), ("OTHER", "Otras ventas")])
    include_lines = forms.BooleanField(label="Agregar líneas del comprobante", required=False)

    def __init__(self, data=None, *, company_id, stores):
        today = timezone.localdate()
        values = data.copy() if data is not None else {}
        values.setdefault("year", str(today.year))
        try:
            year = int(values["year"])
            start = date(year, today.month, 1)
            end = date(year, today.month, calendar.monthrange(year, today.month)[1])
        except (ValueError, TypeError, OverflowError):
            start = today.replace(day=1)
            end = today.replace(day=calendar.monthrange(today.year, today.month)[1])
        values.setdefault("date_from", start.isoformat())
        values.setdefault("date_to", end.isoformat())
        super().__init__(values)
        self.fields["store"].queryset = stores
        self.fields["customer"].queryset = Customer.objects.filter(company_id=company_id)
        self.fields["warehouse"].queryset = Warehouse.objects.filter(store__in=stores).select_related("store")
        self.fields["payment_method"].queryset = PaymentMethod.objects.filter(company_id=company_id)
        self.fields["seller"].queryset = Employee.objects.filter(company_id=company_id).order_by("first_name", "last_name")
        self.fields["document_type"].queryset = DocumentType.objects.filter(code__in=("NV", "01", "03", "07", "08"))
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-check-input" if isinstance(field.widget, forms.CheckboxInput) else "form-control"

    def clean(self):
        data = super().clean()
        start, end, year = data.get("date_from"), data.get("date_to"), data.get("year")
        if start and end and start > end:
            self.add_error("date_to", "La fecha final debe ser igual o posterior a la inicial.")
        if year and any(day and day.year != year for day in (start, end)):
            self.add_error("year", "Las fechas deben pertenecer al periodo seleccionado.")
        store, warehouse = data.get("store"), data.get("warehouse")
        if store and warehouse and warehouse.store_id != store.pk:
            self.add_error("warehouse", "El almacén debe pertenecer a la tienda seleccionada.")
        return data


class ProductsSoldReportForm(forms.Form):
    date_from = forms.DateField(label="Desde", widget=forms.DateInput(attrs={"type": "date"}))
    date_to = forms.DateField(label="Hasta", widget=forms.DateInput(attrs={"type": "date"}))
    search = forms.CharField(label="Producto, descripción o SKU", required=False, max_length=100)
    line_type = forms.ChoiceField(label="Tipo de línea", required=False, choices=[
        ("", "Todos"), ("registered", "Productos registrados"), ("free", "Líneas libres"),
    ])
    store = forms.ModelChoiceField(label="Tienda", queryset=None, required=False, empty_label="Todas las tiendas autorizadas")
    warehouse = forms.ModelChoiceField(label="Almacén", queryset=Warehouse.objects.none(), required=False, empty_label="Todos los almacenes")

    def __init__(self, data=None, *, stores):
        today = timezone.localdate()
        values = data.copy() if data is not None else {}
        values.setdefault("date_from", today.replace(day=1).isoformat())
        values.setdefault("date_to", today.isoformat())
        super().__init__(values)
        self.fields["store"].queryset = stores
        self.fields["warehouse"].queryset = Warehouse.objects.filter(store__in=stores).select_related("store")
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"

    def clean(self):
        data = super().clean()
        start, end = data.get("date_from"), data.get("date_to")
        if start and end:
            if end.year == 9999:
                self.add_error("date_to", "Seleccione una fecha anterior al año 9999.")
            if start > end:
                self.add_error("date_to", "La fecha final debe ser igual o posterior a la inicial.")
            elif (end - start).days > 365:
                self.add_error("date_to", "Seleccione un rango de hasta 366 días.")
        store, warehouse = data.get("store"), data.get("warehouse")
        if store and warehouse and warehouse.store_id != store.pk:
            self.add_error("warehouse", "El almacén debe pertenecer a la tienda seleccionada.")
        return data
