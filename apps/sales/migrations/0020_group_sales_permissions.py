from django.db import migrations


def create_permissions(apps, schema_editor):
    permissions = apps.get_model("users", "Permission").objects.using(schema_editor.connection.alias)
    for module, description in (
        ("company_groups.sales", "Consultar documentos de venta del grupo en sucursales autorizadas"),
        ("company_groups.sales_amounts", "Consultar importes de ventas del grupo en sucursales autorizadas"),
    ):
        permissions.get_or_create(code=f"read.{module}", defaults={
            "action_name": "read", "module": module, "description": description,
        })


class Migration(migrations.Migration):
    dependencies = [("sales", "0019_quotation_manual_lines_and_seller")]
    operations = [migrations.RunPython(create_permissions, migrations.RunPython.noop)]
