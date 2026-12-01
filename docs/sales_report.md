# Reporte de ventas

Disponible en **Ventas → Reporte de ventas** (`/sales/reports/`) y desde
la lista de documentos de venta.

- Abre con el mes actual, según la zona horaria configurada en Django.
- Permite filtrar por tienda, año, fechas de emisión (ambas inclusive), cliente,
  almacén, condición de pago, vendedor, tipo de documento y canal POS/otras ventas.
- Todos los clientes y tipos están seleccionados inicialmente; todas las tiendas
  significa únicamente las tiendas autorizadas del usuario en la empresa activa.
- Al cambiar el año en pantalla, las fechas conservan mes y día dentro del año
  seleccionado. El rango debe pertenecer al periodo indicado.
- Incluye notas de venta, facturas, boletas y notas de crédito/débito emitidas,
  pendientes, aceptadas u observadas por SUNAT. Excluye borradores, anulados,
  cancelados y rechazados, además de cotizaciones y pedidos sin comprobante.
- Las notas de crédito restan. El total representa ventas, independientemente de
  cuándo se cobraron. Los importes se separan por moneda original, sin conversión.
- Sigue el criterio del dashboard: conserva los tickets POS originales y excluye
  las facturas que los consolidan para evitar duplicar ventas, incluso cuando la
  factura se emite en otro mes. Por eso no sustituye al registro tributario.

La consulta y el Excel permiten dos modalidades: una fila por comprobante o una
fila por producto. Los importes de líneas suman el total del documento; cualquier
ajuste de cabecera no distribuido se aplica a la última línea. El resumen siempre
cuenta documentos, nunca líneas. La pantalla pagina 50 comprobantes; Excel incluye
todo el resultado filtrado y una hoja de resumen. Los comprobantes sin líneas
siguen visibles en ambas modalidades.

Las columnas se adaptan a los datos almacenados en ApuDig: comprobante, cliente,
tienda/almacén/vendedor, producto y unidad, bases tributarias, descuentos, IGV,
total, estado de pago, referencias, operaciones de cobro y trazabilidad POS.
No se inventan campos del ejemplo externo que el ERP no registra (percepción,
detracción, ISC, ICBPER, cuenta contable, etc.). Ubigeo conserva su código registrado.

El reporte y la descarga requieren `read.sales.documents` y acceso a cada tienda.
No requiere migraciones ni dependencias adicionales (`openpyxl` ya está instalado).
En despliegues con manifiesto de estáticos, ejecutar `collectstatic --noinput`
como parte del despliegue habitual para incluir `js/sales-report.js`.

Verificación:

```bash
python manage.py test apps.sales.tests.test_reports --settings=config.settings_test
python manage.py test --settings=config.settings_test
python manage.py makemigrations --check --dry-run --settings=config.settings_test
```

El aviso de Visualcont sirve de referencia: este reporte incluye notas de venta POS, excluye anulados, conserva la moneda original y descarga todos los resultados en un archivo; no aplica divisi?n en bloques de 5000.
