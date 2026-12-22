import json
from collections import defaultdict
from itertools import combinations
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count, Exists, OuterRef, Q

from apps.companies.models import CompanyGroup
from apps.inventory.group_matching import compare, evidence, matching_products
from apps.inventory.models import Product, StockByWarehouse


class Command(BaseCommand):
    help = "Genera un informe JSON de solo lectura de un grupo, para datos de prueba o una copia autorizada."

    def add_arguments(self, parser):
        parser.add_argument("group", type=UUID, help="UUID exacto del grupo empresarial")
        parser.add_argument("--limit", type=int, default=50, help="Máximo de ejemplos por categoría")

    def handle(self, *args, **options):
        limit = options["limit"]
        if not 1 <= limit <= 1000:
            raise CommandError("--limit debe estar entre 1 y 1000.")
        group = CompanyGroup.objects.filter(pk=options["group"]).first()
        if group is None:
            raise CommandError("Grupo empresarial inexistente.")
        products = Product.objects.filter(company__group=group).order_by("pk")
        orphan_ids = Product.objects.filter(company__isnull=True).filter(
            Q(stocks__warehouse__store__company__group=group) | Q(group_product__group=group),
        ).values_list("pk", flat=True).order_by("pk").distinct()
        in_stock = StockByWarehouse.objects.filter(product_id=OuterRef("pk"), warehouse__store__company__group=group).exclude(quantity=0)
        invalid = products.filter(group_product__isnull=False).filter(
            ~Q(group_product__group=group) | Q(group_product__active=False),
        )
        if group.is_active:
            suspended = products.filter(group_product__isnull=False, company__is_active=False)
        else:
            suspended = products.filter(group_product__isnull=False)

        rows = {
            "grupo": {"uuid": group.pk, "nombre": group.name, "activo": group.is_active},
            "por_empresa": list(group.companies.values("pk", "name").annotate(
                productos=Count("products"), pendientes=Count("products", filter=Q(products__group_product__isnull=True)),
                inactivos=Count("products", filter=Q(products__active=False)),
            ).order_by("name", "pk")),
            "sin_propietario_con_origen_en_grupo": {"total": orphan_ids.count(), "uuid": list(orphan_ids[:limit])},
            "inactivos_con_stock": self._summary(products.filter(active=False).filter(Exists(in_stock)), limit),
            "sin_vincular": self._summary(products.filter(group_product__isnull=True), limit),
            "vinculos_invalidos": self._summary(invalid, limit),
            "vinculos_suspendidos": self._summary(suspended, limit),
            "vinculos_sin_equivalencia": self._summary(products.filter(group_product__isnull=False, group_factor__isnull=True), limit),
            "referencias_externas_al_maestro_total": Product.objects.filter(group_product__group=group).exclude(company__group=group).count(),
            "coincidencias": self._pairs(products, limit),
        }
        self.stdout.write(json.dumps(rows, ensure_ascii=False, indent=2, default=str))

    @staticmethod
    def _summary(products, limit):
        return {"total": products.count(), "uuid": list(products.values_list("pk", flat=True)[:limit])}

    @staticmethod
    def _pairs(products, limit):
        buckets = defaultdict(list)
        feature_groups = ("sku", "name", "barcode", "manufacturers", "vendors")
        for product in matching_products(products).iterator(chunk_size=250):
            features = evidence(product)
            for group in feature_groups:
                values = features[group] if isinstance(features[group], set) else [features[group]]
                for value in sorted(values):
                    if value:
                        buckets[group, value].append((product.pk, product.company_id, features))
            if features["brand"] and features["model"]:
                buckets["brand_model", (features["brand"], features["model"])].append((product.pk, product.company_id, features))
        counts = defaultdict(int)
        examples = defaultdict(list)
        seen = set()
        truncated = False
        for bucket in buckets.values():
            # Cap oversized ambiguous buckets to keep the report usable on generic names.
            truncated |= len(bucket) > 200
            for left, right in combinations(bucket[:200], 2):
                pair = (left[0], right[0])
                if left[1] == right[1] or pair in seen:
                    continue
                seen.add(pair)
                classification, signals = compare(left[2], right[2])
                if left[2]["sku"] and left[2]["sku"] == right[2]["sku"]:
                    counts["SKU coincidentes"] += 1
                    if len(examples["SKU coincidentes"]) < limit:
                        examples["SKU coincidentes"].append({"productos": pair, "evidencia": signals})
                counts[classification] += 1
                if len(examples[classification]) < limit:
                    examples[classification].append({"productos": pair, "evidencia": signals})
        return {"conteos_comparados": dict(counts), "ejemplos": dict(examples), "grupos_de_evidencia_recortados": truncated}
