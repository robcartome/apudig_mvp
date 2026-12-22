from django.db import migrations


def create_permissions(apps, schema_editor):
    permissions = apps.get_model("users", "Permission").objects.using(schema_editor.connection.alias)
    for module, description in (
        ("company_groups.purchases", "Consultar compras consolidadas del grupo"),
        ("company_groups.purchase_amounts", "Consultar importes e impuestos de compras del grupo"),
        ("company_groups.purchase_payments", "Consultar el estado y las aplicaciones de pago de compras del grupo"),
        ("company_groups.purchase_pdf", "Visualizar la representación en PDF de una compra del grupo"),
    ):
        permissions.get_or_create(
            code=f"read.{module}", defaults={"action_name": "read", "module": module, "description": description},
        )


class Migration(migrations.Migration):
    dependencies = [
        ("purchases", "0017_supplierpayment_supplier_payment_one_drawer_source"),
        ("users", "0001_initial"),
    ]

    operations = [migrations.RunPython(create_permissions, migrations.RunPython.noop)]
