from django.db import migrations


def create_permissions(apps, schema_editor):
    permissions = apps.get_model("users", "Permission").objects.using(schema_editor.connection.alias)
    for code, description in (
        ("create.company_groups.purchases", "Registrar comprobantes desde el grupo"),
        ("authorize.company_groups.operational_purchases", "Confirmar compras operativas desde el grupo"),
        ("manage.company_groups.purchase_receipts", "Conciliar o crear recepciones desde compras del grupo"),
        ("manage.company_groups.purchase_prices", "Actualizar precios propios desde compras del grupo"),
        ("create.company_groups.purchase_suppliers", "Crear un proveedor local desde compras del grupo"),
        ("manage.partners.suppliers", "Gestionar proveedores de la empresa"),
        ("create.company_groups.purchase_attachments", "Cargar originales desde el grupo"),
        ("read.company_groups.purchase_attachments", "Descargar originales desde el grupo"),
        ("manage.company_groups.purchase_attachments", "Reemplazar y retirar originales desde el grupo"),
        ("create.purchases.originals", "Cargar originales de la empresa"),
        ("read.purchases.originals", "Descargar originales completos de la empresa"),
        ("manage.purchases.originals", "Reemplazar y retirar originales de la empresa"),
    ):
        action, module = code.split(".", 1)
        permissions.get_or_create(
            code=code, defaults={"action_name": action, "module": module, "description": description},
        )


class Migration(migrations.Migration):
    dependencies = [("purchases", "0019_purchaseattachment_purchasedocument_fiscal_key_and_more")]
    operations = [migrations.RunPython(create_permissions, migrations.RunPython.noop)]
