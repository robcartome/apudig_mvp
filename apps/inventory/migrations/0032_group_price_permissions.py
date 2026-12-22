from django.db import migrations


def create_permissions(apps, schema_editor):
    permissions = apps.get_model("users", "Permission").objects.using(schema_editor.connection.alias)
    for action, module, description in (
        ("read", "company_groups.purchase_price_history", "Consultar el historial comparativo de precios de compra"),
        ("manage", "company_groups.purchase_references", "Publicar y revocar referencias en la empresa destino"),
    ):
        permissions.get_or_create(code=f"{action}.{module}", defaults={
            "action_name": action, "module": module, "description": description,
        })


class Migration(migrations.Migration):
    dependencies = [("inventory", "0031_productreferenceprice")]
    operations = [migrations.RunPython(create_permissions, migrations.RunPython.noop)]
