from django.db import migrations


def create_permission(apps, schema_editor):
    Permission = apps.get_model("users", "Permission")
    Permission.objects.using(schema_editor.connection.alias).get_or_create(
        code="create.company_groups.local_products",
        defaults={"action_name": "create", "module": "company_groups.local_products",
                  "description": "Incorporar o reactivar productos del catálogo maestro en el ámbito local"},
    )


class Migration(migrations.Migration):
    dependencies = [("inventory", "0027_group_catalog_permissions")]

    operations = [migrations.RunPython(create_permission, migrations.RunPython.noop)]
