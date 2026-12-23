from django.db import migrations


def initialize(apps, schema_editor):
    Store = apps.get_model("companies", "Store")
    DocumentType = apps.get_model("partners", "DocumentType")
    Setting = apps.get_model("partners", "StoreDocumentType")
    Series = apps.get_model("sales", "DocumentSeries")
    alias = schema_editor.connection.alias
    types = list(DocumentType.objects.using(alias).filter(active=True))
    for store in Store.objects.using(alias).all().iterator():
        sales_ids = set(Series.objects.using(alias).filter(
            store_id=store.pk, company_id=store.company_id, active=True,
        ).values_list("document_type_id", flat=True))
        rows = []
        for kind in types:
            if kind.pk in sales_ids:
                rows.append(Setting(store_id=store.pk, document_type_id=kind.pk, operation="SALES"))
            # Purchases and warehouse had no branch restriction before this migration.
            if kind.category in ("SALES", "BILLING") or kind.code == "NV":
                rows.append(Setting(store_id=store.pk, document_type_id=kind.pk, operation="PURCHASES"))
            rows.append(Setting(store_id=store.pk, document_type_id=kind.pk, operation="INVENTORY"))
        Setting.objects.using(alias).bulk_create(rows, ignore_conflicts=True)


class Migration(migrations.Migration):
    dependencies = [
        ("partners", "0006_store_document_types"),
        ("sales", "0007_unify_document_types"),
    ]
    operations = [migrations.RunPython(initialize, migrations.RunPython.noop)]
