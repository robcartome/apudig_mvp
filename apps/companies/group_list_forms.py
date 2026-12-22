from django import forms

from .models import Company, Store


class GroupListFilters(forms.Form):
    company = forms.ModelChoiceField(label="Empresa", required=False, empty_label="Todas las autorizadas", queryset=Company.objects.none())
    store = forms.ModelChoiceField(label="Sucursal", required=False, empty_label="Todas las autorizadas", queryset=Store.objects.none())
    q = forms.CharField(label="Buscar", max_length=120, required=False)
    date_from = forms.DateField(label="Desde", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    date_to = forms.DateField(label="Hasta", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    status = forms.ChoiceField(label="Estado", required=False)

    def __init__(self, data, *, stores, statuses):
        super().__init__(data)
        self.fields["company"].queryset = Company.objects.filter(pk__in=stores.values("company_id")).order_by("name", "pk")
        self.fields["store"].queryset = stores.select_related("company").order_by("company__name", "name", "pk")
        self.fields["status"].choices = [("", "Todos"), *statuses]
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-select" if isinstance(field.widget, forms.Select) else "form-control"

    def clean(self):
        data = super().clean()
        if data.get("date_from") and data.get("date_to") and data["date_from"] > data["date_to"]:
            raise forms.ValidationError("La fecha inicial debe ser anterior o igual a la final.")
        if data.get("company") and data.get("store") and data["store"].company_id != data["company"].pk:
            raise forms.ValidationError("La sucursal no corresponde a la empresa elegida.")
        return data
