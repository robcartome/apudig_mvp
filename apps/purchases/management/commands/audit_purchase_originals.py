from pathlib import Path
from uuid import UUID

from django.core.management.base import BaseCommand

from apps.purchases.models import PurchaseAttachment
from apps.purchases.originals import original_storage


class Command(BaseCommand):
    help = "List private purchase file keys missing on disk or without database metadata."

    def handle(self, *args, **options):
        storage = original_storage()
        root = Path(storage.location)
        known = set(PurchaseAttachment.objects.exclude(storage_key__startswith="r2-private/").values_list("storage_key", flat=True))
        remote = PurchaseAttachment.objects.filter(storage_key__startswith="r2-private/").count()
        present = set()
        for item in root.glob("*/*/*"):
            key = item.relative_to(root)
            if not item.is_file() or item.suffix not in (".pdf", ".xml", ".webp"):
                continue
            try:
                for part in (*key.parts[:2], item.stem):
                    UUID(part)
            except ValueError:
                continue
            present.add(key.as_posix())
        for key in sorted(known - present):
            self.stdout.write(f"Falta archivo: {key}")
        for key in sorted(present - known):
            self.stdout.write(f"Archivo sin metadatos: {key}")
        self.stdout.write(f"Metadatos: {len(known)}. Archivos: {len(present)}.")
        self.stdout.write(f"Originales R2 no auditados por este comando: {remote}.")
