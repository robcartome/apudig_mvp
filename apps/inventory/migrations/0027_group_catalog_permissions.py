from django.db import migrations


def create_permissions(apps, schema_editor):
    permission = apps.get_model("users", "Permission")
    for action, module, description in (
        ("read", "company_groups.catalog", "Consultar el catálogo maestro del grupo"),
        ("manage", "company_groups.catalog", "Crear y editar maestros del grupo"),
        ("read", "company_groups.local_products", "Consultar productos locales y candidatos de la empresa en el grupo"),
        ("manage", "company_groups.product_links", "Administrar vínculos maestros de productos de la empresa"),
        ("manage", "company_groups.equivalences", "Verificar equivalencias de la empresa con la unidad canónica"),
    ):
        permission.objects.using(schema_editor.connection.alias).get_or_create(
            code=f"{action}.{module}",
            defaults={"action_name": action, "module": module, "description": description},
        )


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0026_product_group_factor_product_group_factor_evidence_and_more"),
        ("companies", "0017_group_member_permission"),
    ]

    # Retain the codes if the schema is rolled back, including any grants added by administrators.
    operations = [migrations.RunPython(create_permissions, migrations.RunPython.noop)]
