from django.db import migrations


def create_permission(apps, schema_editor):
    permission = apps.get_model("users", "Permission")
    permission.objects.using(schema_editor.connection.alias).get_or_create(
        code="read.company_groups.stock",
        defaults={
            "action_name": "read",
            "module": "company_groups.stock",
            "description": "Consultar y exportar stock del grupo en sucursales autorizadas",
        },
    )


class Migration(migrations.Migration):
    dependencies = [("inventory", "0029_manualmovementsubmission")]

    operations = [migrations.RunPython(create_permission, migrations.RunPython.noop)]
