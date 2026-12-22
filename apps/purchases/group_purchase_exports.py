from io import BytesIO
from tempfile import SpooledTemporaryFile
from xml.sax.saxutils import escape

from django.http import FileResponse

EXCEL_DATA_ROWS_PER_SHEET = 1_048_575


def group_purchases_xlsx(documents, totals, *, show_amounts, show_payments, archived_totals=()):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell

    def append(sheet, values):
        cells = []
        for value in values:
            cell = WriteOnlyCell(sheet, value=value)
            if isinstance(value, str):
                cell.data_type = "s"
            cells.append(cell)
        sheet.append(cells)

    workbook = Workbook(write_only=True)
    headers = ["Emisión", "Empresa", "Sucursal", "Proveedor", "RUC proveedor", "Tipo", "Serie", "Número", "Moneda", "Estado"]
    if show_amounts:
        headers.append("Total del comprobante")
    if show_payments:
        headers.append("Estado de pago")
    headers.append("Modalidad")
    def document_sheet(number):
        title = "Comprobantes" if number == 1 else f"Comprobantes {number}"
        sheet = workbook.create_sheet(title)
        sheet.freeze_panes = "C2"
        append(sheet, headers)
        return sheet

    sheet = document_sheet(1)
    for index, doc in enumerate(documents.prefetch_related(None).iterator(chunk_size=500)):
        if index and index % EXCEL_DATA_ROWS_PER_SHEET == 0:
            sheet = document_sheet(index // EXCEL_DATA_ROWS_PER_SHEET + 1)
        values = [
            doc.issue_date, doc.company.name, doc.store.name, doc.supplier_name, doc.supplier_document_number,
            doc.document_type.name, doc.series, doc.number, doc.currency, doc.get_document_status_display(),
        ]
        if show_amounts:
            values.append(doc.total if doc.can_view_amounts else None)
        if show_payments:
            values.append(doc.get_payment_status_display() if doc.can_view_payment_status else None)
        values.append(doc.get_mode_display())
        append(sheet, values)
    if show_amounts:
        summary = workbook.create_sheet("Registrados por moneda")
        append(summary, ["Moneda", "Comprobantes con permiso de importes", "Total registrado"])
        for row in totals:
            append(summary, [row["currency"], row["count"], row["total"]])
    if archived_totals:
        summary = workbook.create_sheet("Documentarios por moneda")
        append(summary, ["Moneda", "Registros documentarios", "Importe documentado"])
        for row in archived_totals:
            append(summary, [row["currency"], row["count"], row["total"]])

    output = SpooledTemporaryFile(max_size=4 * 1024 * 1024)
    try:
        workbook.save(output)
        output.seek(0)
        return FileResponse(output, as_attachment=True, filename="compras-grupo.xlsx")
    except Exception:
        output.close()
        raise


def group_purchase_pdf(document, lines):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

    output = BytesIO()
    pdf = SimpleDocTemplate(output, pagesize=A4, title="Representación del registro de compra APUDIG")
    styles = getSampleStyleSheet()

    def paragraph(text, style="Normal"):
        return Paragraph(escape(str(text)), styles[style])

    parts = [
        paragraph("Representación del registro de compra APUDIG", "Title"),
        paragraph("El comprobante original se solicita al proveedor."),
        Spacer(1, 12),
        paragraph(f"{document.company.name} · RUC {document.company.ruc} · {document.store.name}"),
        paragraph(f"Proveedor: {document.supplier_name} · {document.supplier_document_number}"),
        paragraph(f"{document.document_type.name} {document.series} {document.number} · "
                  f"{document.issue_date:%d/%m/%Y} · {document.get_document_status_display()} · {document.currency}"),
        Spacer(1, 12),
    ]
    headers = ["Descripción", "Unidad", "Cantidad"]
    widths = [pdf.width - 130, 65, 65]
    if document.can_view_amounts:
        headers += ["Valor neto", "IGV", "Total"]
        widths = [pdf.width - 340, 45, 55, 80, 80, 80]
    table_rows = [[paragraph(value) for value in headers]]
    for line in lines:
        row = [" · ".join(filter(None, (line.product_code, line.description))), line.unit_code, f"{line.quantity:f}"]
        if document.can_view_amounts:
            row += [f"{line.unit_price:f}", f"{line.igv_amount:.2f}", f"{line.total:.2f}"]
        table_rows.append([paragraph(value) for value in row])
    table = LongTable(table_rows, colWidths=widths, repeatRows=1, splitInRow=1)
    table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e6edf5")), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    parts.append(table)
    if document.can_view_amounts:
        parts.extend([
            Spacer(1, 12),
            paragraph(f"Subtotal {document.subtotal:.2f} · IGV {document.igv_total:.2f} · "
                      f"Descuentos {document.total_discount:.2f}"),
            paragraph(f"Total del comprobante: {document.currency} {document.total:.2f}", "Heading2"),
        ])
    pdf.build(parts)
    output.seek(0)
    return FileResponse(output, content_type="application/pdf", filename="registro-compra-apudig.pdf")
