"""Read-only classification diagnostics. No automatic mappings or repairs."""
import json

from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models import F, Q, Count
from django.db.models.functions import Upper
from apps.inventory.product_codes import STRUCTURED, product_code_suggestion

from apps.inventory.models import Category, Product


class Command(BaseCommand):
    help = "Diagnóstico de solo lectura de empresas, familias y categorías (JSON agregado)."

    def add_arguments(self, parser):
        parser.add_argument("--company", help="UUID de empresa; omitir para diagnóstico global.")

    def handle(self, *args, **options):
        executor = MigrationExecutor(connection)
        if any(m.app_label == "inventory" for m, _ in executor.migration_plan(executor.loader.graph.leaf_nodes())):
            raise CommandError("Hay migraciones de inventario pendientes. Revisa el esquema antes del diagnóstico.")
        categories, products = Category.objects.all(), Product.objects.all()
        if options["company"]:
            categories = categories.filter(company_id=options["company"])
            products = products.filter(company_id=options["company"])
        report = {
            "categories_without_company": categories.filter(company__isnull=True).count(),
            "products_without_company": products.filter(company__isnull=True).count(),
            "products_without_category": products.filter(category__isnull=True).count(),
            "categories_pending_enablement": categories.filter(product_codes_enabled=False).count(),
            "categories_without_family": categories.filter(family__isnull=True).count(),
            "category_family_company_mismatch": categories.filter(family__isnull=False).filter(Q(company__isnull=True) | ~Q(company_id=F("family__company_id"))).count(),
            "product_category_company_mismatch": products.filter(category__isnull=False).filter(Q(company__isnull=True, category__company__isnull=False) | Q(company__isnull=False, category__company__isnull=True) | ~Q(company_id=F("category__company_id"))).count(),
            "structured_category_candidates": categories.filter(code__regex=r"^[A-Z0-9]{2}(0[1-9]|[1-9][0-9])$").count(),
            "structured_product_candidates": products.filter(sku__iregex=r"^[A-Z0-9]{2}(0[1-9]|[1-9][0-9])[0-9]{3,}$").count(),
        }
        report["numbering"] = [{"company": str(c.company_id), "category": str(c.pk), "prefix": c.numbering_prefix, **product_code_suggestion(c)} for c in categories.filter(sequence_number__isnull=False).select_related("family")]
        known = {(row["company"], row["prefix"]) for row in report["numbering"]}
        report["unknown_prefix_candidates"] = sum(1 for company, sku in products.values_list("company_id", "sku") if (match := STRUCTURED.fullmatch(sku.upper())) and (str(company), match[1]) not in known)
        report["noncanonical_structured_candidates"] = sum(1 for sku in products.values_list("sku", flat=True) if (match := STRUCTURED.fullmatch(sku.upper())) and sku != f"{match[1]}{int(match[2]):03d}")
        report["case_collision_groups"] = products.annotate(normalized=Upper("sku")).values("company_id", "normalized").annotate(total=Count("pk")).filter(total__gt=1).count()
        maxima = {}
        for company, sku in products.values_list("company_id", "sku"):
            match = STRUCTURED.fullmatch(sku.upper())
            if match and sku.upper() == f"{match[1]}{int(match[2]):03d}" and int(match[2]) > 0:
                key = (str(company), match[1])
                maxima[key] = max(maxima.get(key, 0), int(match[2]))
        report["existing_prefix_maxima"] = [
            {"company": company, "prefix": prefix, "highest_number": number, "known": (company, prefix) in known}
            for (company, prefix), number in sorted(maxima.items())
        ]
        self.stdout.write(json.dumps(report, indent=2))
