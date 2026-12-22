from django.core.management.base import BaseCommand, CommandError

from apps.purchases.models import PendingPurchaseOriginalDeletion
from apps.purchases.originals import delete_pending_original


class Command(BaseCommand):
    help = "Retry deleting files for deleted purchase drafts."

    def handle(self, *args, **options):
        keys = list(PendingPurchaseOriginalDeletion.objects.values_list("pk", flat=True))
        failed = sum(not delete_pending_original(key) for key in keys)
        if failed:
            raise CommandError(f"{failed} archivos siguen pendientes de eliminación.")
        self.stdout.write(f"Archivos eliminados: {len(keys)}.")
