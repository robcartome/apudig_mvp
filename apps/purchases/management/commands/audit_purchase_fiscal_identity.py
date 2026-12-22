from collections import defaultdict

from django.core.management.base import BaseCommand

from apps.purchases.fiscal_identity import fiscal_key
from apps.purchases.models import PurchaseDocument


class Command(BaseCommand):
    help = "Report possible purchase fiscal duplicates without changing historical records."

    def handle(self, *args, **options):
        keys = defaultdict(list)
        incomplete = 0
        for document in PurchaseDocument.objects.select_related("document_type").order_by().iterator(chunk_size=1000):
            key = fiscal_key(document.supplier_document_number, document.document_type, document.series, document.number)
            if key is None:
                incomplete += 1
            else:
                keys[document.company_id, key].append(document.pk)
        for (company, _), ids in keys.items():
            if len(ids) > 1:
                self.stdout.write(f"Empresa {company}: {', '.join(map(str, ids))}")
        self.stdout.write(f"Comprobantes sin identidad fiscal comparable: {incomplete}")
