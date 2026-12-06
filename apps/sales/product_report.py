"""Read-only quantity report. See docs/products_sold_report.md for business rules."""
from io import BytesIO
from decimal import Decimal

from django.core import signing
from django.db.models import (
    Case, CharField, Count, DecimalField, ExpressionWrapper, F, Func, Min, Q, Sum, Value, When,
)
from django.http import HttpResponse
from django.db.models.functions import Abs, Cast, Round
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from .models import SalesDocumentLine
from .selectors import get_sales_report_documents


FREE_SKUS = ("VARIOS-COT", "VARIOS-POS")
VALID_STATUSES = ("ISSUED", "SUNAT_PENDING", "SUNAT_ACCEPTED", "SUNAT_OBSERVED")
GROUP_FIELDS = ("report_product", "report_description", "report_unit")
SIGNING_SALT = "sales.products-sold"


class NormalizedDescription(Func):
    output_field = CharField()

    def as_postgresql(self, compiler, connection, **extra_context):
        sql, params = compiler.compile(self.source_expressions[0])
        # Explicit Spanish mapping also works with PostgreSQL's C locale.
        return (
            f"LOWER(TRIM(REGEXP_REPLACE(TRANSLATE({sql}, %s, %s), %s, %s, 'g')))",
            [*params, "ÁÉÍÓÚÜÑ", "áéíóúüñ", "[\\s\u00a0]+", " "],
        )

    def as_sqlite(self, compiler, connection, **extra_context):
        sql, params = compiler.compile(self.source_expressions[0])
        # A description is at most 500 characters; nine passes collapse any run.
        for whitespace in ("\t", "\n", "\r", "\v", "\f", "\u00a0"):
            sql = f"REPLACE({sql}, %s, ' ')"
            params = [*params, whitespace]
        for _ in range(9):
            sql = f"REPLACE({sql}, '  ', ' ')"
        # SQLite LOWER handles ASCII only; keep Spanish case normalization
        # consistent with PostgreSQL for local development and tests.
        for upper, lower in zip("ÁÉÍÓÚÜÑ", "áéíóúüñ"):
            sql = f"REPLACE({sql}, %s, %s)"
            params = [*params, upper, lower]
        return f"LOWER(TRIM({sql}))", params


def product_report_lines(company_id, stores, filters):
    documents = get_sales_report_documents(company_id, stores, filters).order_by()
    free = Q(product__sku__in=FREE_SKUS) | Q(product__isnull=True)
    # Only explicit return reasons affect quantities. Monetary notes often copy
    # all original lines, so their quantity must never be treated as a return.
    sale = Q(sales_document__document_type__code__in=("NV", "01", "03"))
    returned = Q(
        sales_document__document_type__code="07",
        sales_document__note_reason_code__in=("06", "07"),
        sales_document__reference_document__status__in=VALID_STATUSES,
        sales_document__reference_document__store__company_id=company_id,
        sales_document__reference_document__document_type__code__in=("NV", "01", "03"),
    )
    lines = SalesDocumentLine.objects.filter(
        sales_document_id__in=documents.values("pk"), quantity__gt=0,
    ).filter(sale | returned).filter(
        Q(product__company_id=company_id) | Q(product__isnull=True)
    )
    if filters.get("line_type") == "registered":
        lines = lines.exclude(free)
    elif filters.get("line_type") == "free":
        lines = lines.filter(free)
    if filters.get("product"):
        lines = lines.filter(product=filters["product"])
    elif filters.get("search"):
        term = filters["search"]
        lines = lines.filter(
            (free & Q(description__icontains=term))
            | (~free & (Q(product__sku__icontains=term) | Q(product__name__icontains=term)))
        )
    # Use only the frozen conversion, never today's ProductUnit configuration.
    amount_field = DecimalField(max_digits=24, decimal_places=6)
    lines = lines.annotate(report_conversion_delta=Abs(ExpressionWrapper(
        F("stock_quantity") - F("quantity") * F("conversion_factor"), output_field=amount_field,
    )))
    converted = ~free & Q(conversion_factor__gt=0, stock_quantity__gt=0,
                          report_conversion_delta__lte=Decimal("0.0000005"))
    return lines.order_by().annotate(
        report_product=Case(When(free, then=Value("")), default=Cast("product_id", CharField()), output_field=CharField()),
        report_description=Case(When(free, then=NormalizedDescription("description")), default=Value(""), output_field=CharField()),
        report_unit=Case(When(converted, then=F("product__unit__code")), default=F("unit__code"), output_field=CharField()),
        report_quantity=Case(When(converted, then=F("stock_quantity")), default=F("quantity"), output_field=amount_field),
    ).annotate(net_quantity=Case(
        When(sales_document__document_type__code="07", then=-F("report_quantity")),
        default=F("report_quantity"), output_field=amount_field,
    ))


def product_report_summary(lines):
    free = Q(report_product="")
    return lines.values(*GROUP_FIELDS).annotate(
        sku=Min(Case(When(free, then=Value("")), default=F("product__sku"))),
        description=Min(Case(When(free, then=F("description")), default=F("product__name"))),
        quantity=Sum("net_quantity"), document_count=Count("sales_document_id", distinct=True),
    ).order_by("report_unit", "-quantity", "report_product", "report_description")


def product_report_documents(lines, group):
    return product_report_prices(lines.filter(**group)).values(
        "sales_document_id", "sales_document__document_type__name",
        "sales_document__series_code", "sales_document__number",
        "sales_document__issue_date", "sales_document__store_id",
        "sales_document__store__name", "report_unit", "sale_unit", "sale_price", "sale_currency",
    ).annotate(quantity=Sum("net_quantity"), sale_quantity=Sum("signed_sale_quantity"),
               sale_total=Sum("signed_sale_total")).order_by(
        "sales_document__issue_date", "sales_document_id", "sale_unit", "sale_price", "sale_currency",
    )


def product_report_prices(lines):
    """Historical commercial prices, in the unit actually sold (not base units)."""
    amount_field = DecimalField(max_digits=24, decimal_places=6)
    commercial_price = Case(
        When(tax_type="10", then=F("unit_price") * (
            Value(Decimal("1")) + F("igv_rate") * Value(Decimal("0.01"))
        )), default=F("unit_price"), output_field=amount_field,
    )
    return lines.annotate(
        # Match the four-decimal commercial price displayed in document detail;
        # stored six-decimal tax-exclusive values can leave calculation tails.
        sale_price=Round(commercial_price, precision=4),
        sale_unit=F("unit__code"), sale_currency=F("sales_document__currency"),
        signed_sale_quantity=Case(
            When(sales_document__document_type__code="07", then=-F("quantity")),
            default=F("quantity"), output_field=amount_field,
        ),
        signed_sale_total=Case(
            When(sales_document__document_type__code="07", then=-F("total")),
            default=F("total"), output_field=amount_field,
        ),
    )


def product_report_price_summary(lines):
    free = Q(report_product="")
    return product_report_prices(lines).annotate(
        free_order=Case(When(free, then=Value(1)), default=Value(0)),
    ).values(*GROUP_FIELDS, "sale_unit", "sale_price", "sale_currency", "free_order").annotate(
        sku=Min(Case(When(free, then=Value("")), default=F("product__sku"))),
        description=Min(Case(When(free, then=F("description")), default=F("product__name"))),
        quantity=Sum("net_quantity"), sale_quantity=Sum("signed_sale_quantity"),
        sale_total=Sum("signed_sale_total"), document_count=Count("sales_document_id", distinct=True),
    ).order_by("free_order", "sku", "report_product", "report_description", "sale_unit",
               "sale_currency", "sale_price", "report_unit")


def group_token(row):
    return signing.dumps({field: str(row[field]) for field in GROUP_FIELDS}, salt=SIGNING_SALT, compress=True)


def read_group_token(token):
    group = signing.loads(token, salt=SIGNING_SALT)
    if not isinstance(group, dict) or set(group) != set(GROUP_FIELDS):
        raise signing.BadSignature("Invalid group")
    return group


def products_sold_xlsx(rows, filters):
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("Productos vendidos")
    sheet.freeze_panes = "A2"
    headers = ("Ranking (orden por unidad)", "SKU", "Producto o descripción", "Tipo", "Unidad", "Cantidad neta", "Documentos")
    widths = (27, 22, 60, 18, 16, 22, 18)
    include_prices = filters.get("include_prices", False)
    if include_prices:
        headers = ("N°", "SKU", "Producto o descripción", "Tipo", "Unidad de venta", "Cantidad neta",
                   "P. Venta (incl. IGV)", "Moneda", "Total vendido", "Cantidad en unidad del resumen",
                   "Unidad del resumen", "Documentos")
        widths = (10, 22, 60, 18, 20, 22, 24, 14, 22, 32, 24, 18)
    for index, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    cells = []
    for value in headers:
        cell = WriteOnlyCell(sheet, value=value)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="206B7A")
        cells.append(cell)
    sheet.append(cells)
    for rank, row in enumerate(rows.iterator(chunk_size=500), 1):
        values = (rank, row["sku"], row["description"], "Registrado" if row["report_product"] else "Línea libre",
                  row["report_unit"], row["quantity"], row["document_count"])
        if include_prices:
            values = (rank, row["sku"], row["description"], values[3], row["sale_unit"], row["sale_quantity"],
                      row["sale_price"], row["sale_currency"], row["sale_total"], row["quantity"],
                      row["report_unit"], row["document_count"])
        cells = []
        for value in values:
            cell = WriteOnlyCell(sheet, value=value)
            if isinstance(value, str):
                cell.data_type = "s"
            cells.append(cell)
        cells[5].number_format = "0.00####"
        if include_prices:
            cells[6].number_format = "0.00##"
            cells[8].number_format = '#,##0.00;[Red]-#,##0.00'
            cells[9].number_format = "0.00####"
        sheet.append(cells)
    notes = workbook.create_sheet("Reglas y filtros")
    notes.append(["Empresa", str(filters["company_id"])])
    notes.append(["Modo", "Por producto, precio, unidad y moneda" if include_prices else "Resumen de cantidades"])
    for key in ("date_from", "date_to", "search", "product", "line_type", "store", "warehouse"):
        cell = WriteOnlyCell(notes, value=str(filters.get(key) or "Todos"))
        cell.data_type = "s"
        notes.append([key, cell])
    notes.append(["Reglas", "Cantidades por unidad; devoluciones 06/07 restan en su fecha de emisión. Ajustes monetarios y notas de débito no afectan cantidades."])
    if include_prices:
        notes.append(["Precios", "P. Venta histórico por unidad comercial, incluido IGV cuando corresponde, antes de descuentos. Precisión: 4 decimales, igual que el detalle del comprobante."])
        notes.append(["Importes", "Total vendido: suma neta de los totales históricos de línea, después de descuentos guardados. No incluye ajustes monetarios, cargos de cabecera no distribuidos ni conversión de moneda."])
        notes.append(["Agrupación", "Productos registrados primero y líneas libres al final. Misma identidad, precio, unidad y moneda acumulan cantidades. Unidad del resumen permite conciliar conversiones."])
    output = BytesIO()
    workbook.save(output)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="productos_vendidos_{filters["date_from"]}_{filters["date_to"]}.xlsx"'
    return response
