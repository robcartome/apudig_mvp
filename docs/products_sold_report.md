# Productos vendidos

Disponible en **Reportes → Reportes de venta → Productos vendidos**,
`/sales/reports/products-sold/`. Implementación Django MVT, sin API nueva,
dependencias adicionales, migraciones ni cambios en documentos históricos.

## Auditoría de la arquitectura

- `SalesDocument` guarda la tienda (`Store`), almacén (`Warehouse`), fecha de
  emisión con hora, tipo (`DocumentType`), serie, número, estado y documento
  referenciado. La empresa se obtiene de `store.company`; no hay una empresa
  independiente en el comprobante. Los documentos sin tienda no se incluyen.
- `SalesDocumentLine` hereda `SaleLineBase`: producto obligatorio, descripción
  histórica, cantidad, unidad, factor de conversión y cantidad de stock congelada.
  No existen líneas de venta con FK nula válidas en el esquema actual.
- Las líneas libres de cotización y POS usan los productos técnicos `VARIOS-COT`
  y `VARIOS-POS`, como reconoce `SaleLineBase.is_free_line`. El reporte no crea
  productos y también contempla una referencia nula si el esquema la permitiera.
- `Product.unit` es la unidad base y `ProductUnit` configura presentaciones.
  `_normalize_line_uom` conserva el factor y `stock_quantity` en cada línea.
- `tracks_inventory=False` significa servicio **u otro concepto sin stock**;
  no permite identificar un servicio libre. Las líneas libres no guardan una
  clasificación artículo/servicio. Se incluyen todos los conceptos comerciales
  libres, incluidos servicios, sin deducir su naturaleza de palabras del texto.
- `create_credit_note` puede copiar todas las cantidades originales incluso
  para descuentos. Las notas no generan una entrada física de inventario ni
  guardan un indicador independiente de recepción de devolución. Los motivos
  06/07 del formulario identifican devolución total/por ítem.
- `void_sales_document` marca `VOIDED` y revierte el movimiento de stock;
  `cancel_sales_document` cancela borradores. Los documentos eliminados ya no
  tienen líneas consultables. No hay un campo de borrado lógico adicional.
- Se reutiliza `get_sales_report_documents`: estados comerciales válidos y
  exclusión de facturas consolidadas mediante `SalesDocumentSource`. El registro
  de ventas existente tiene agrupación por comprobante, no este resumen por
  producto; su comportamiento permanece intacto.
- `ActiveCompanyMiddleware` valida el contexto de sesión. Se comprueba acceso
  a la empresa y tienda activa, y se limitan los datos a tiendas activas de esa
  empresa con acceso y permiso `read.sales.documents`. Se aplica el mismo alcance
  al resumen, detalle, opciones de filtros y Excel. Los tokens firmados del grupo
  no sustituyen la autorización: se vuelve a consultar dentro del alcance actual.

## Reglas del reporte

1. Periodo inicial: primer día del mes hasta hoy, en la zona horaria de Django.
   Fechas inclusivas con límites de medianoche local; rango máximo de 366 días.
   Fechas inválidas, rango inverso, año final 9999 y filtros fuera del alcance
   devuelven HTTP 400 y no generan una descarga.
2. Se cuentan NV, facturas 01 y boletas 03 en estados `ISSUED`, `SUNAT_PENDING`,
   `SUNAT_ACCEPTED`, `SUNAT_OBSERVED`. Se excluyen borradores, anulados,
   cancelados, rechazados, cotizaciones y pedidos sin emisión.
3. Se conservan los tickets originales y se excluyen facturas que los consolidan,
   incluso cuando pertenecen a otro periodo, como en el reporte existente.
4. Solo las notas de crédito **06 y 07** descuentan sus cantidades, en la fecha de
   emisión de la nota. Su referencia debe ser una NV/01/03 de la misma empresa
   con estado comercial válido. Una venta fuera del periodo puede originar una
   devolución dentro del periodo; por ello pueden existir cantidades netas negativas.
   Se excluyen notas con referencia anulada para no restar una venta ya excluida.
5. Motivos 01/02/03/04/05/08/13, vacíos o desconocidos y notas de débito no afectan
   cantidades. En particular, el motivo 01 no prueba una devolución física: no se
   presume que la copia de sus líneas sea mercancía devuelta. Esta interpretación
   conservadora requiere revisar el proceso si se desea contabilizar también
   anulaciones mediante notas con motivo 01.
6. Los registrados se agrupan por ID real de producto y unidad resultante;
   SKU y nombre actuales son información de presentación, no identidad.
   Diferencias históricas de descripción no dividen un producto registrado.
7. Los libres se agrupan por descripción en minúsculas, espacios consecutivos
   reducidos a uno, sin espacios exteriores, y unidad. Se preservan acentos,
   puntuación y palabras; se muestra una descripción original elegida de forma
   determinista con `Min`. No se mezclan con registrados. PostgreSQL usa su
   conversión de minúsculas y expresión regular; SQLite cubre espacios comunes
   y mayúsculas españolas para desarrollo. Otros alfabetos pueden tener reglas
   distintas en SQLite.
8. Se usa `stock_quantity` en la unidad base cuando existe un factor histórico
   positivo y coincide con cantidad × factor dentro de media millonésima (precisión
   almacenada de seis decimales). Los registros antiguos sin conversión fiable
   conservan cantidad y unidad de línea. Los libres nunca usan la unidad base
   del producto técnico. No se consulta el factor actual de `ProductUnit`.
9. Orden por código de unidad y, dentro de ella, cantidad neta descendente con
   desempate estable por identidad. El ranking es la posición en ese orden;
   no expresa comparación entre unidades distintas. Los indicadores muestran
   productos registrados distintos, documentos únicos y cantidades por unidad.
10. Cada documento del detalle acumula las líneas del mismo precio, unidad de
    venta y moneda; precios diferentes del mismo documento tienen filas distintas.
    Se presentan cantidades comerciales y cantidades en la unidad del resumen.
    Resumen y detalle paginan
    50 filas en SQL; no se precargan documentos ni pagos en la pantalla inicial.
    El enlace usa `sales:document_detail`; los documentos de otra tienda requieren
    seleccionarla como activa con el selector existente.
11. Excel descarga todos los grupos filtrados, con las mismas cantidades y
    conteos, más una hoja de filtros/reglas. Usa `openpyxl` ya instalado y fuerza
    el texto a celdas de texto para evitar fórmulas introducidas en descripciones.

### Precios de venta y Excel ampliado (05/12/2026)

El detalle **Ver documentos** muestra siempre **P. Venta**, moneda, cantidad y
unidad de venta, además de **Total vendido**. Si el mismo documento tiene varias
líneas del producto al mismo precio, unidad y moneda, se acumulan; los precios
distintos se separan. Se conserva también la cantidad y unidad del resumen para
conciliar el total aunque se hayan vendido presentaciones como cajas.

El filtro **Excel con precios de venta** (`include_prices=on`) afecta únicamente
la descarga. Sin marcarlo se mantiene el Excel anterior de cantidades. Marcado,
la descarga agrupa por producto real o descripción normalizada de línea libre,
precio, unidad de venta, moneda y unidad resultante del resumen. No mezcla
precios distintos ni monedas diferentes. Los productos registrados aparecen
primero y las líneas libres al final, con descripción, cantidad, precio e importe.
Incluye todas las filas de precios, independientemente de la página de pantalla.

Por ejemplo, tres ventas del mismo producto: 1 a 2,00; 2 a 1,50; 1 a 2,00, en la
misma unidad y moneda y sin descuentos, generan dos filas:

| Cantidad | P. Venta | Total vendido |
| ---: | ---: | ---: |
| 2 | 1,50 | 3,00 |
| 2 | 2,00 | 4,00 |

El **P. Venta** reproduce el precio comercial histórico `SaleLineBase.price_unit`:
`unit_price × (1 + igv_rate / 100)` si `tax_type=10`, y `unit_price` para las demás
afectaciones. Se agrupa con cuatro decimales, igual que el precio mostrado en
el detalle actual del comprobante, para evitar diferencias residuales al
reconstruir IGV desde el valor unitario de seis decimales. No se usa el precio
actual del catálogo ni se divide un precio de caja entre cantidades base sin
explicarlo. Las cantidades comerciales conservan su unidad original.

**Total vendido** suma los totales históricos de las líneas (`line.total`),
después de los descuentos guardados. Por ello puede diferir de cantidad ×
P. Venta. No incluye cargos de cabecera no distribuidos ni ajustes exclusivamente
monetarios: mantiene el alcance del reporte de cantidades. Las devoluciones
06/07 restan tanto su cantidad como su total de línea; su precio se conserva
positivo. Si la devolución tiene un precio diferente, aparece en otra fila.

La nueva descarga y el detalle reutilizan el alcance multiempresa, los permisos,
fechas y estados existentes. No se incorporan APIs, dependencias ni migraciones.

### Filtro reutilizable y avisos compactos (05/12/2026)

El campo `search` usa el mismo `ProductPicker`/Select2 que los movimientos,
con su endpoint existente de búsqueda de productos. En el reporte se desactiva
la creación rápida y se omiten stock y precios de catálogo para no confundirlos
con las cifras históricas. Elegir un producto envía su UUID y filtra por identidad
exacta; el servidor valida que pertenezca a la empresa activa. La selección se
conserva al paginar, consultar documentos y exportar. Se aceptan también productos
históricos inactivos mediante su selección persistida.

La opción **Buscar texto** del combo conserva las consultas anteriores por nombre,
SKU o descripción de línea libre. El selector AJAX existente lista productos
activos; para consultar artículos inactivos se puede buscar su nombre como texto.

`static/css/components/alerts.css`, cargado en ambas plantillas base, hace más
compactos todos los `alert-info` de ventas, compras, inventario, tesorería, POS
y demás pantallas que usan esas bases. Reduce relleno, tamaño de texto e
intensidad de fondo, manteniendo el contenido y cierre accesibles. Las reglas
extensas de este reporte están plegadas inicialmente en un `<details>`.
En el despliegue, ejecutar `collectstatic` como de costumbre para incluir los
nuevos recursos `alerts.css` y `js/sales/products-sold-report.js`.

Validación específica: **44 pruebas Django correctas** de los dos reportes en
SQLite, incluidas selección exacta, texto libre y rechazo de productos ajenos;
**3 comprobaciones JavaScript correctas** del componente compartido (filtro sin
modal, creación predeterminada en movimientos y validación de configuración).
Las comprobaciones JavaScript se pueden ejecutar con:

```powershell
node --test apps/core/tests/test_product_picker_js.cjs
```

La suite global diagnóstica ejecutó 790 pruebas y conservó los mismos 74 fallos,
24 errores y 10 omisiones; los nombres de los fallos/errores coinciden con la
verificación anterior. Log local: `.venv/products-report-picker-suite.log`.

## Archivos de implementación

- `apps/sales/product_report.py`: consultas ORM agregadas, normalización,
  conversión histórica, identidad firmada del grupo y Excel.
- `apps/sales/report_forms.py`: formulario del nuevo reporte.
- `apps/sales/views/reports.py`, `apps/sales/urls.py`: vista MVT y ruta.
- `templates/sales/products_sold_report.html`,
  `templates/sales/products_sold_documents.html`,
  `templates/sales/partials/products_sold_pagination.html`: pantalla, detalle
  bajo demanda y paginación, con componentes visuales existentes.
- `templates/components/sidebar.html`: acceso y estado activo en Reportes.
- `apps/sales/tests/test_products_sold_report.py`: regresiones del nuevo reporte.

## Verificación reproducible

```powershell
.venv/Scripts/python.exe manage.py test apps.sales.tests.test_products_sold_report apps.sales.tests.test_reports --settings=config.settings_test --noinput
.venv/Scripts/python.exe manage.py test apps.sales.tests.test_products_sold_report apps.sales.tests.test_reports --settings=config.settings_test_postgres --noinput
.venv/Scripts/python.exe manage.py test --settings=config.settings_test --noinput
.venv/Scripts/python.exe manage.py makemigrations --check --dry-run --settings=config.settings_test
git diff --check
```

El perfil PostgreSQL apunta a un servidor **de pruebas local y descartable** en
127.0.0.1:55439; no hereda credenciales de producción. Django crea y destruye su
base de pruebas. No ejecutar estos comandos contra producción.

Las pruebas cubren acumulación entre fechas y documentos, repeticiones internas,
líneas libres y normalización, separación de tipos/unidades, conversiones
fraccionarias, estados, devoluciones y ajustes monetarios, filtros, permisos y
aislamiento multiempresa, consistencia de detalle/Excel, texto seguro,
paginación y carga diferida, y deduplicación de facturas POS.

### Resultados de esta implementación

- Los dos módulos de pruebas de reportes: **33 pruebas correctas** en SQLite y
  **33 correctas** en PostgreSQL 17, incluido un clúster con locale C.
- `makemigrations --check --dry-run`: **No changes detected**.
- `git diff --check`: correcto.
- Suite global diagnóstica: **779 pruebas**, 74 fallos, 24 errores y 10 omitidas.
  Comparación con una copia intacta de `HEAD` (`d928377`): **759 pruebas**, los
  mismos 74 fallos, 24 errores y 10 omitidas. La comparación de los 98 nombres
  de pruebas con fallo/error no mostró diferencias. Las 20 pruebas nuevas pasan.
  Los fallos existentes incluyen expectativas de permisos y configuración de
  otros módulos; no se modificaron para este trabajo.

La ejecución global diagnóstica usó el ejecutor local de revisión existente con
SQLite en memoria, `StaticFilesStorage` y `MD5PasswordHasher` para agilizar los
fixtures, en ambas copias por igual. La ejecución directa de la suite global se
interrumpió al avanzar lentamente; los resultados completos anteriores pertenecen
al diagnóstico, no a una ejecución exitosa del comando global sin ajustes.
El diagnóstico se puede reproducir desde la raíz con:

```powershell
python -c "import os; os.environ['DJANGO_SETTINGS_MODULE']='config.settings_test'; import django; django.setup(); from django.conf import settings; settings.STORAGES={**settings.STORAGES,'staticfiles':{'BACKEND':'django.contrib.staticfiles.storage.StaticFilesStorage'}}; settings.PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher']; from django.core.management import call_command; call_command('test',interactive=False)"
```

Los logs locales de la comparación están en `.venv/products-report-suite-fast.log`
y `.venv/products-report-baseline-tests.log`; no forman parte del código entregado.

### Verificación de la ampliación con precios (05/12/2026)

- **41 pruebas correctas en SQLite y 41 en PostgreSQL 17**: los dos módulos de
  reportes, con ocho pruebas nuevas de precios y exportación.
- Suite global con el mismo ejecutor diagnóstico: **787 pruebas**, 74 fallos,
  24 errores y 10 omitidas. Los nombres de las 98 pruebas con fallo/error
  coinciden con la ejecución anterior de 779 pruebas: no aparecen fallos nuevos.
- Se verificaron el ejemplo 2 unidades a 2,00 / 2 a 1,50, precios distintos en
  un mismo documento, IGV y precisión, unidades comerciales frente a unidad
  base, monedas, descuentos, líneas libres al final y texto seguro, devoluciones,
  aislamiento de empresa y descarga completa de más de 50 grupos de precios.
- Log global local: `.venv/products-report-prices-suite.log`.

## Límites conocidos

No existe un evento separado de devolución física: 06/07 es la evidencia funcional
disponible. Tampoco existe clasificación histórica de servicios libres ni unidad
base histórica independiente del producto; la conversión supone que la unidad
base del producto mantiene su significado. Las cantidades sin conversión fiable
permanecen separadas por unidad. No se altera inventario, facturación, cobros,
otros reportes, modelos ni datos para suplir esas limitaciones.
