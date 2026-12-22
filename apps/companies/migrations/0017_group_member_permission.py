from django.db import migrations


def create_permissions(apps, schema_editor):
    permission = apps.get_model("users", "Permission")
    for action, module, description in (
        ("read", "company_groups.members", "Consultar empresas y sucursales autorizadas del grupo"),
        ("manage", "inventory.warehouses", "Modificar almacenes desde la API"),
    ):
        permission.objects.using(schema_editor.connection.alias).get_or_create(
            code=f"{action}.{module}",
            defaults={"action_name": action, "module": module, "description": description},
        )


class Migration(migrations.Migration):
    dependencies = [
        ("companies", "0016_companygroup_company_group_usercompanygroupaccess"),
        ("users", "0005_useroperationalflags_can_correct_pos_payment"),
    ]

    operations = [migrations.RunPython(create_permissions, migrations.RunPython.noop)]
