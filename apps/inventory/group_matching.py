"""Deterministic evidence for reviewing group product identity."""
import hashlib
import json
import re
import unicodedata

from django.db.models import F, Prefetch


MEASURE = re.compile(r'(?:\b\d+(?:[.,/]\d+)*(?:\s*(?:mm|cm|m|ml|l|kg|g|pulg(?:adas)?))\b|\b\d+(?:[.,/]\d+)*\s*")', re.I)
PACK = re.compile(r"\b(?:caja|pack|paquete|bolsa|rollo)\s*(?:de\s*|x\s*)?(\d+)\b", re.I)
MANUFACTURER = re.compile(r"\b(?:c[oó]d(?:igo)?\.?\s+(?:de\s+)?(?:fabricante|f[aá]brica)|mpn)\s*[:#-]?\s*([a-z0-9][\w./-]*)", re.I)


def normalized(value):
    plain = unicodedata.normalize("NFKD", str(value or "").casefold())
    plain = "".join(char for char in plain if not unicodedata.combining(char))
    return " ".join(re.findall(r"\w+", plain))


def normalize_sku(value):
    return unicodedata.normalize("NFKC", value or "").strip().upper()


def master_signature(master):
    values = [normalized(getattr(master, field)) for field in ("name", "brand_name", "model", "manufacturer_code", "barcode")]
    values.extend((normalized(master.specification), str(master.unit_id)))
    # Preserve numeric fractions, decimal places and packaging punctuation in specifications.
    values.extend(sorted(_measurements(f"{master.name} {master.specification}")))
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def _measurements(text):
    return {re.sub(r"\s+", "", match.group().lower().replace(",", ".")) for match in MEASURE.finditer(text)}


def matching_products(queryset):
    from .models import ProductSupplier

    suppliers = ProductSupplier.objects.filter(
        active=True, supplier__active=True, company_id=F("product__company_id"),
        supplier__company_id=F("company_id"),
    ).exclude(supplier_code="").select_related("supplier")
    return queryset.select_related("company", "brand", "unit").prefetch_related(
        Prefetch("supplier_relations", queryset=suppliers, to_attr="match_suppliers"),
    )


def evidence(product):
    master = hasattr(product, "specification")
    text = f"{product.name} {product.description} {product.specification if master else ''}"
    manufacturers = {normalized(code) for code in MANUFACTURER.findall(text)}
    if master and product.manufacturer_code:
        manufacturers.add(normalized(product.manufacturer_code))
    vendors = set()
    for relation in getattr(product, "match_suppliers", ()):
        ruc = relation.supplier.document_number.strip()
        if re.fullmatch(r"\d{11}", ruc):
            vendors.add((ruc, normalize_sku(relation.supplier_code)))
    return {
        "sku": normalize_sku(product.sku), "name": normalized(product.name),
        "barcode": normalize_sku(product.barcode), "model": normalized(product.model),
        "brand": normalized(product.brand_name if master else (
            product.brand.name if product.brand and product.brand.company_id == product.company_id else ""
        )),
        "unit": product.unit_id, "measures": _measurements(text), "packs": set(PACK.findall(text)),
        "manufacturers": manufacturers, "vendors": vendors,
    }


def compare(left, right):
    same_sku = bool(left["sku"] and left["sku"] == right["sku"])
    same_name = bool(left["name"] and left["name"] == right["name"])
    same_barcode = bool(left["barcode"] and left["barcode"] == right["barcode"])
    same_model = bool(left["model"] and left["model"] == right["model"])
    same_brand = bool(left["brand"] and left["brand"] == right["brand"])
    manufacturer = bool(left["manufacturers"] & right["manufacturers"])
    supplier = bool(left["vendors"] & right["vendors"])
    signals = [label for yes, label in (
        (same_sku, "SKU igual"), (same_name, "nombre normalizado igual"), (same_barcode, "código de barras igual"),
        (same_model, "modelo igual"), (same_brand, "marca igual"), (manufacturer, "código de fabricante igual"),
        (supplier, "código igual para el mismo RUC proveedor"),
    ) if yes]
    if not any((same_sku, same_name, same_barcode, manufacturer, supplier, same_model and same_brand)):
        return "Sin coincidencias", signals
    if left["measures"] and right["measures"] and left["measures"] != right["measures"]:
        return "Medidas diferentes", [*signals, "medidas declaradas distintas"]
    if left["unit"] != right["unit"] or (left["packs"] and right["packs"] and left["packs"] != right["packs"]):
        return "Presentación diferente", [*signals, "unidad base o empaque distinto"]
    incompatible = any(left[key] and right[key] and left[key] != right[key] for key in ("brand", "model"))
    if same_sku and (incompatible or not any((same_name, same_barcode, manufacturer, supplier, same_model and same_brand))):
        return "Conflicto de SKU", signals
    if not incompatible and ((same_name and same_brand) or (same_barcode and same_name) or (manufacturer and same_brand) or (supplier and same_name)):
        return "Coincidencia alta", signals
    return "Posible coincidencia", signals
