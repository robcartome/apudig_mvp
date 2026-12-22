from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("purchases", "0020_group_purchase_registration_permissions")]

    operations = [
        migrations.AlterField(
            model_name="purchaseattachment",
            name="kind",
            field=models.CharField(max_length=3, choices=[
                ("PDF", "PDF original"), ("XML", "XML del comprobante"),
                ("CDR", "CDR (XML)"), ("IMG", "Imagen del comprobante"),
            ]),
        ),
    ]
