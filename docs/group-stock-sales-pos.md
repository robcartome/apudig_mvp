# M7 · Consulta de stock grupal en el contexto operativo

**Actualización:** en ventas, cotizaciones y POS, **Stock en otras empresas del grupo** aparece debajo de la tabla local del modal **Ver stock por almacén**. Se consulta al desplegar la sección. Está disponible para usuarios con un rol en el contexto activo, aunque carezcan del permiso del reporte consolidado. La consulta muestra cantidades de almacenes activos de otras empresas activas del mismo grupo y cruza los artículos por su vínculo al maestro. Los totales usan equivalencias verificadas. La disponibilidad mostrada es informativa y la venta utiliza su almacén local.

La ficha y el listado de productos conservan el panel **Consultar stock del grupo** con sus permisos existentes. El panel consulta al abrirse o al pulsar **Actualizar**.

## Archivos de la implementación

| Área | Archivos |
| --- | --- |
| Consulta y alcance compartidos | `apps/inventory/group_stock_selectors.py`, `apps/inventory/urls.py`, `apps/inventory/views/operational_group_stock.py`, `apps/inventory/templatetags/group_stock_ui.py` |
| Componente del panel | `templates/components/operational_group_stock_dialog.html`, `templates/components/group_stock_line_button.html`, `static/js/components/operational-group-stock.js` |
| Datos de la consulta | `templates/inventory/partials/operational_group_stock.html`, `templates/inventory/partials/group_stock_lookup_rows.html`, `templates/inventory/partials/group_stock_subtotal.html` |
| Ficha y listado | `templates/inventory/product_detail.html`, `templates/inventory/partials/product_detail.html`, `templates/inventory/product_list.html` |
| Cotizaciones y ventas | `templates/sales/quotation_form.html`, `templates/sales/document_form.html`, `static/js/sales/document-lines.js` |
| POS | `templates/pos/sale.html`, `static/js/pos.js`, `static/css/pos.css` |
| Pruebas | `apps/inventory/tests/test_operational_group_stock.py`, `apps/inventory/tests/test_group_stock_lookup_js.cjs` |
| Documentación | `docs/group-stock-sales-pos.md`, `docs/company-groups-architecture.md`, `docs/company-groups-implementation-plan.md` |

## Alcance y permisos

La ruta privada de inventario identifica el producto por UUID y obtiene el grupo de la empresa activa de la sesión. Verifica la sucursal operativa y el permiso explícito `read.company_groups.stock` en el origen y en cada destino mediante los selectores de M4. Acepta el rol de empresa con el contexto correspondiente o el de las sucursales concedidas. Revocar el permiso o la membresía surte efecto en la siguiente consulta. La empresa y sucursal que envía el navegador solo sirven para detectar un cambio de contexto. La respuesta está excluida de caché y contiene cantidades, unidades y datos identificativos de inventario. Los flujos de empresa independiente conservan sus pantallas habituales.

## Cómo se calcula

- El servidor reutiliza la consulta de M4 para leer el físico y los compromisos de ventas en borrador en la misma sentencia. Usa el maestro vinculado y las equivalencias acreditadas. Dos productos con igual SKU pueden pertenecer a maestros distintos.
- Se distingue el almacén seleccionado, los otros registros de la empresa activa y las otras empresas dentro del permiso. Si la pantalla carece de selector, se identifica el almacén predeterminado o el único activo de la sucursal. Los subtotales suman cada producto y almacén una vez. Las filas pendientes de equivalencia conservan su cantidad local y quedan fuera del subtotal canónico.
- El producto sin vínculo activo conserva la consulta local y muestra el mensaje correspondiente. Un producto que no gestiona inventario se identifica con ese estado.
- El panel muestra la unidad y cantidad de la línea y la equivalencia calculada con `ProductUnit` del producto. Una equivalencia local convierte esa cantidad a la base de la empresa. El factor de grupo convierte a la unidad del maestro. La hoja de venta conserva sus conversiones originales.
- Para la venta editada se acepta un identificador firmado del borrador, asociado al usuario y sucursal de la vista de edición. En POS se valida que el borrador siga en la sesión de caja abierta. Solo se excluye ese borrador de los compromisos para comparar la cantidad actual de la línea. Los otros borradores siguen descontándose. La cantidad del carrito se muestra aparte. Las cotizaciones no intervienen en los compromisos M4.
- Una alerta identifica stock local estimado insuficiente cuando existen cantidades positivas en otros ámbitos autorizados. La validación definitiva de ventas y POS sigue usando únicamente su almacén local y sus reglas de stock. Los importes de referencia de M6 se mantienen fuera de este recorrido.

## Rendimiento y estado del panel

La ficha, el listado, la cotización, la venta y el POS renderizan la capacidad una vez por petición. Las empresas independientes omiten esta comprobación. En el escenario SQLite se midió la misma pantalla con la elegibilidad deshabilitada y activada, con los mismos datos y la configuración de cotizaciones ya inicializada:

| Pantalla | Sin comprobación | Con la acción habilitada |
| --- | ---: | ---: |
| Listado de productos | 61 | 64 |
| Cotización | 60 | 63 |
| Venta | 66 | 69 |
| POS | 54 | 57 |

La consolidación se ejecuta al pedir el dato y usa una sola sentencia de físico y compromisos. El fragmento omite los procesadores globales de navegación y se midieron **18 consultas tanto con un almacén como con ocho**, frente a 58 durante la medición inicial con los procesadores globales. Los tiempos observados en esa pasada sintética fueron 118 y 109 ms, respectivamente. La medición de latencia del piloto se debe realizar con su volumen real de datos y concurrencia.

El JavaScript cancela la consulta anterior al cambiar de producto o cerrar, y compara la selección vigente antes de mostrar una respuesta. Los cambios de producto, unidad, cantidad, almacén o sesión también descartan un resultado ya presentado. El panel pide actualizar y la siguiente consulta ocurre al pulsar **Actualizar**. Un fallo de conexión, dato desactualizado o acceso revocado se muestra dentro del diálogo. El POS conserva su buscador y su operación.

Cada subtotal identifica cuántas filas tienen equivalencia pendiente cuando ese ámbito contiene cantidades sin conversión verificada. La fila conserva el detalle en su unidad local.

## Pruebas visuales

1. Con una cuenta autorizada, elige **Ferretol / La Soledad**. Abre un producto y pulsa **Consultar stock del grupo**. Repite desde el menú de acciones de Productos y con un producto sin maestro. Comprueba que los almacenes de Kumo queden fuera y que el acceso grupal no aparezca en su contexto.
2. En una cotización selecciona una caja y escribe una cantidad. Abre el panel desde la línea y revisa las unidades al regresar. Cambia la presentación y repite. Verifica que la cotización conserva precio, impuestos, cantidades y descuentos.
3. Abre una venta en edición con un borrador que mueve stock y otro borrador independiente. Comprueba que solo el segundo se descuente en el panel. Elige un almacén con stock insuficiente y confirma que el saldo de otra empresa no permite emitir esa venta.
4. En una caja POS abierta, agrega un producto vinculado al maestro. Pulsa **Ver stock por almacén** y despliega **Stock en otras empresas del grupo** debajo del stock local. Comprueba que aparece la disponibilidad estimada de otros almacenes del grupo.
5. Repite con una cuenta limitada a una sucursal, revoca un permiso y actualiza el diálogo. Comprueba que el detalle excluya los almacenes ajenos y que el permiso se revalide.
6. Compara dos almacenes locales con un tercero de otra empresa. Confirma que el almacén activo se cuenta una vez y que el subtotal indique las filas con equivalencia pendiente. Si una actualización del formulario o del carrito cambia la selección mientras se consulta, comprueba que el panel pida actualizar y descarte la respuesta anterior.

La comprobación visual con las cuentas y datos del piloto queda pendiente. El piloto debe revisar los roles y equivalencias del grupo y medir la consulta con su volumen de almacenes y borradores. M7 usa el permiso existente y carece de migraciones propias.

## Verificación automatizada

La revisión del 20 de diciembre pasó 92 pruebas focalizadas en PostgreSQL y 85 en SQLite, con siete pruebas de concurrencia reservadas a PostgreSQL. Se verificaron las 180 unidades canónicas del escenario sintético, el alcance parcial, el borrador editado, la validación de stock local, la ausencia de escrituras en la consulta y las cinco pantallas. La cobertura adicional comprueba los subtotales de varios almacenes, las empresas desactivadas y el aviso de equivalencias pendientes. Pasaron las 36 pruebas JavaScript, incluidos el descarte de respuestas tardías, la invalidación de un resultado ya presentado y la conservación del estado POS ante un error.

| Suite completa | Descubiertas | Ejecutadas | Omitidas | Fallos | Errores |
| --- | ---: | ---: | ---: | ---: | ---: |
| SQLite | 906 | 889 | 17 | 69 | 24 |
| PostgreSQL | 906 | 906 | 0 | 66 | 30 |

La comparación por identificador, clasificación y causa con M6 no encontró incidencias nuevas. El filtro diario de cierres POS y la reversión al anular una venta pasaron en la suite de esta revisión y volvieron a fallar en ambos motores al reproducir el horario de M6, cuando el día UTC difería del día de Lima. `manage.py check`, `makemigrations --check --dry-run` y `git diff --check` pasaron.
