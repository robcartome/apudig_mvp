from django.db import migrations


def create_permission(apps, schema_editor):
    apps.get_model("users", "Permission").objects.using(schema_editor.connection.alias).get_or_create(
        code="read.company_groups.movements", defaults={
            "action_name": "read", "module": "company_groups.movements",
            "description": "Consultar movimientos de almacén del grupo en sucursales autorizadas",
        },
    )


class Migration(migrations.Migration):
    dependencies = [("inventory", "0032_group_price_permissions")]
    operations = [migrations.RunPython(create_permission, migrations.RunPython.noop)]
