from collections import defaultdict
from itertools import combinations
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.db.models.functions import Trim, Upper

from .group_catalog_selectors import scoped_products, search_masters
from .group_catalog_services import (
    _lock_products, _save_master, _verify_identity, _write_link, master_fields_from_product, product_version,
)
from .group_matching import compare, evidence, master_signature, matching_products, normalize_sku
from .models import GroupProduct

MAX_BATCH = 25
MAX_MATCHES = 20


def batch_products(user, group_id):
    return scoped_products(user, group_id, for_write=True).filter(active=True).annotate(
        batch_sku=Upper(Trim("sku")),
    )


def pending_batch_products(user, group_id, *, company=None, query="", shared_only=False):
    eligible = batch_products(user, group_id)
    others = eligible.filter(batch_sku=OuterRef("batch_sku")).exclude(company_id=OuterRef("company_id"))
    products = eligible.filter(group_product__isnull=True).annotate(
        shared_sku=Exists(others.exclude(batch_sku="")),
    )
    if company:
        products = products.filter(company=company)
    if query:
        products = products.filter(Q(sku__icontains=query) | Q(name__icontains=query) | Q(barcode__icontains=query))
    if shared_only:
        products = products.filter(shared_sku=True)
    return products.select_related("company", "unit").order_by("sku", "name", "pk")


def _snapshot(proposal):
    return {
        "source": str(proposal["source"].pk),
        "versions": {str(product.pk): product_version(product) for product in proposal["products"]},
        "master": str(proposal["master"].pk) if proposal["master"] else None,
        "master_version": product_version(proposal["master"]) if proposal["master"] else None,
    }


def review_batch(user, group_id, source_ids):
    if not 1 <= len(source_ids) <= MAX_BATCH or len(set(source_ids)) != len(source_ids):
        raise ValidationError(f"Selecciona entre 1 y {MAX_BATCH} productos distintos de una empresa.")
    eligible = batch_products(user, group_id)
    sources = list(matching_products(eligible.filter(pk__in=source_ids, group_product__isnull=True)).order_by("sku", "pk"))
    if len(sources) != len(source_ids) or len({source.company_id for source in sources}) != 1:
        raise ValidationError("Revisa los productos pendientes y el permiso de vinculación de la empresa seleccionada.")
    keys = {source.batch_sku for source in sources if source.batch_sku}
    candidates = list(matching_products(eligible.filter(batch_sku__in=keys)).order_by("company__name", "pk")[:MAX_BATCH * MAX_MATCHES + 1])
    if len(candidates) > MAX_BATCH * MAX_MATCHES:
        raise ValidationError("Hay demasiadas coincidencias para este lote. Selecciona menos productos.")
    by_sku = defaultdict(list)
    for product in candidates:
        by_sku[product.batch_sku].append(product)
    signatures = {
        source.pk: master_signature(GroupProduct(**master_fields_from_product(source))) for source in sources
    }
    masters = list(search_masters(group_id).filter(
        Q(sku__in=[normalize_sku(source.sku) for source in sources if source.sku.strip()])
        | Q(identity_signature__in=signatures.values())
        | Q(pk__in=[product.group_product_id for product in candidates if product.group_product_id]),
    ))
    occupied = defaultdict(set)
    for company_id, master_id, product_id in eligible.filter(group_product__in=masters).values_list("company_id", "group_product_id", "pk"):
        occupied[company_id, master_id].add(product_id)
    proposals = []
    for source in sources:
        products = by_sku[source.batch_sku] if source.batch_sku else [source]
        linked = {product.group_product_id for product in products if product.group_product_id}
        matches = [master for master in masters if (
            master.pk in linked or master.identity_signature == signatures[source.pk]
            or bool(source.sku.strip() and master.sku == normalize_sku(source.sku))
        )]
        master = matches[0] if len(matches) == 1 else None
        proposal = {"source": source, "products": products, "master": master, "error": "", "signals": []}
        if len(products) > MAX_MATCHES:
            proposal["error"] = f"Hay más de {MAX_MATCHES} coincidencias. Revisa este SKU individualmente."
        elif len({product.company_id for product in products}) != len(products):
            proposal["error"] = "Hay varios productos con este SKU dentro de una empresa. Revisa cuál corresponde."
        elif len(linked) > 1 or len(matches) > 1:
            proposal["error"] = "Las coincidencias corresponden a varios maestros. Revisa el vínculo individual."
        elif master and not master.active:
            proposal["error"] = "El maestro encontrado está inactivo. Revisa su ficha."
        else:
            try:
                for left, right in combinations(products, 2):
                    _verify_identity(left, right)
                for product in products:
                    if master:
                        _verify_identity(product, master)
                        if occupied[product.company_id, master.pk] - {product.pk}:
                            raise ValidationError("Una empresa ya tiene otro producto activo vinculado a este maestro.")
                    if product.pk != source.pk:
                        classification, signals = compare(evidence(source), evidence(product))
                        proposal["signals"].append(f"{product.company.name}: {classification} ({', '.join(signals)})")
            except ValidationError as exc:
                proposal["error"] = " ".join(exc.messages)
        proposal["snapshot"] = _snapshot(proposal)
        proposals.append(proposal)
    new_signatures = defaultdict(list)
    for proposal in proposals:
        if proposal["master"] is None and not proposal["error"]:
            new_signatures[signatures[proposal["source"].pk]].append(proposal)
    for duplicates in new_signatures.values():
        if len(duplicates) > 1:
            for proposal in duplicates:
                proposal["error"] = "Varios productos seleccionados generarían la misma ficha maestra. Revisa sus variantes individualmente."
    return proposals


@transaction.atomic
def confirm_batch(user, group_id, snapshots):
    if not 1 <= len(snapshots) <= MAX_BATCH:
        raise ValidationError("Revisa la cantidad de productos seleccionados.")
    try:
        sources = [UUID(item["source"]) for item in snapshots]
        versions = {UUID(pk): version for item in snapshots for pk, version in item["versions"].items()}
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValidationError("La revisión del lote no es válida. Prepara una nueva previsualización.") from exc
    if len(set(sources)) != len(sources) or len(versions) > MAX_BATCH * MAX_MATCHES:
        raise ValidationError("El lote contiene selecciones repetidas o demasiadas coincidencias.")
    group, actor, _ = _lock_products(user, group_id, versions)
    proposals = review_batch(actor, group.pk, sources)
    reviewed = {item["source"]: item for item in snapshots}
    for proposal in proposals:
        if proposal["error"]:
            raise ValidationError(proposal["error"])
        if proposal["snapshot"] != reviewed[str(proposal["source"].pk)]:
            raise ValidationError("Las coincidencias o el maestro cambiaron. Prepara una nueva revisión del lote.")
    created, linked = 0, 0
    for proposal in proposals:
        master = proposal["master"]
        if master is None:
            master = _save_master(actor, group, master_fields_from_product(proposal["source"]))
            created += 1
        for product in proposal["products"]:
            if product.group_product_id is None:
                _write_link(actor, group, product, master, None, "", "Confirmación del lote revisado por SKU")
                linked += 1
    return created, linked
