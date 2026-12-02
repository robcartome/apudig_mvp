# Acciones de tablas de APUDIG

## Análisis y alcance

El ERP es un monolito Django con templates por dominio. `base.html` ya carga Tabler,
iconos `ti`, confirmaciones compartidas y scripts de cada módulo. Las acciones de
registro estaban implementadas con enlaces, botones y formularios independientes,
con encabezados vacíos, «Operaciones» o «Acciones». Ventas y Compras tienen vistas
previas y pagos que dependen de clases `js-*` y atributos `data-*`.

El componente de acciones conserva esa arquitectura y comparte solamente la
presentación, sin cambiar modelos, migraciones, vistas, servicios, permisos, URLs
ni dependencias. La extensión posterior del listado de productos y sus dos
nuevas rutas se documentan en `product-list.md`. Todos los
cambios pertenecen a `apudig_mvp`.

## Componente

- `apps/core/templatetags/table_actions.py`: tag con dos bloques renderizados en el
  contexto original. Las condiciones siguen junto a cada acción. Los valores
  variables conservan el escape de Django.
- `templates/components/table_actions.html`: estructura compartida. Omite el menú
  cuando el bloque secundario queda vacío después de evaluar permisos y estados.
- `static/css/components/table-actions.css`: iconos transparentes sin bordes,
  hover, foco visible, acciones destructivas rojas y blancos táctiles de 44 px.
- `static/js/components/table-actions.js`: abre un único menú, mueve sus nodos
  originales a `body` y los devuelve al cerrar; evita el recorte por tablas con
  overflow y conserva listeners, formularios y campos CSRF. Ajusta su posición al
  espacio visible, permite flechas, Inicio/Fin, Escape y Tab, y cierra al pulsar
  fuera, desplazar la tabla o cambiar el viewport. Inicializa parciales dinámicos.
- `templates/base.html`: carga centralizada de CSS y JavaScript.

Uso para nuevas tablas:

```django
{% load table_actions %}
{% table_actions %}
  {# Única acción rápida: Ver detalles, cuando exista esa operación. #}
  <a class="table-action" href="{{ detail_url }}" title="Ver" aria-label="Ver">
    <i class="ti ti-eye" aria-hidden="true"></i>
    <span class="table-action__label">Ver</span>
  </a>
{% secondary_actions %}
  {# Mantener aquí los if de permisos/estado y los formularios POST con CSRF. #}
{% endtable_actions %}
```

Cada módulo define explícitamente sus acciones; el componente no deduce permisos
ni decide operaciones de negocio. Usar `table-action--danger` para eliminar,
anular, cancelar o rechazar. Mantener `title`, `aria-label` y el texto visible del
menú. Sin JavaScript, las acciones secundarias quedan visibles y utilizables.

Solo Ver detalles queda visible como acción rápida. Editar, PDF, imprimir y
todas las demás acciones se agrupan en el menú de tres puntos, conservando sus
condiciones de estado y permisos. Las tablas sin una operación de detalle
muestran únicamente el menú. Compras y Movimientos
conservan únicamente sus operaciones existentes: no se añade un PDF que antes
no estaba disponible. Productos ahora ofrece Ver detalles como acción rápida;
Editar y Eliminar permanecen en el menú. La acción de lista de precios predeterminada se agrupa
en el menú y su columna conserva el indicador de estado.

## Templates actualizados

Todos los siguientes nombres son relativos a `templates/`:

| Dominio | Archivos y tablas |
| --- | --- |
| Ventas | `sales/document_list.html` (documentos), `quotation_list.html` (cotizaciones), `order_list.html` (órdenes), `doctype_list.html` (tipos), `series_list.html` (series), `document_detail.html` (notas de crédito relacionadas) |
| Compras | `purchases/document_list.html` (comprobantes/gastos), `order_list.html`, `accounts_payable_list.html`, `advance_list.html`, `document_detail.html` (movimientos y costos distribuidos), `order_detail.html` (recepciones), `partials/payment_summary.html` (pagos) |
| Inventario | `inventory/product_list.html`, `product_detail.html` (detalle completo/modal), `movement_list.html`, `brand_list.html`, `category_list.html`, `unit_list.html`, `warehouse_list.html`, `warehouse_location_list.html`, `pricelist_list.html`, `pricelist_detail.html` (precios guardados) |
| Contactos | `partners/customer_list.html`, `customer_detail.html` (contactos), `supplier_list.html`, `carrier_list.html` |
| Administración | `admin_panel/company_list.html` (empresas/sucursales), `company_form.html` (sucursales), `user_list.html`, `role_list.html`, `permission_list.html`, `configuracion.html` (almacenes, ubicaciones, categorías, marcas, unidades, condiciones, medios de pago, gastos y cuentas bancarias) |
| POS | `pos/register_list.html` (cajas) |
| Tesorería | `treasury/bank_reconciliation_list.html` (periodos), `treasury_fund_list.html` (fondos) |

Los formularios de líneas y las revisiones inline de Tesorería (arqueos,
depósitos, conciliaciones y reversiones con datos obligatorios) conservan su
interfaz. No son columnas simples de operaciones de registro. Los listados POS
de transacciones y sesiones mantienen los enlaces descriptivos de sus columnas;
no se agregan operaciones ni columnas nuevas.

## Verificación

Pruebas añadidas:

- `apps/core/tests/test_table_actions.py`: 12 pruebas de renderizado, escape, CSRF,
  estados, permisos, edición POS, pagos, bloqueo de movimientos y compilación de
  todos los templates, además de la regla de dejar solo Ver detalles visible.
- `apps/core/tests/test_table_actions_js.cjs`: 5 pruebas con DOM simulado para
  posicionamiento, restauración de nodos, teclado, cierre, activación nativa e
  inicialización dinámica. No sustituye una prueba visual en navegador.
- `apps/purchases/tests/test_views.py`: expectativa del encabezado actualizada de
  «Operaciones» a «ACCIONES»; la prueba de listado y vista previa pasa.

Comandos:

```powershell
.\.venv\Scripts\python.exe manage.py test apps.core.tests.test_table_actions --settings=config.settings_test --noinput
node --test apps/core/tests/test_table_actions_js.cjs
node --check static/js/components/table-actions.js
.\.venv\Scripts\python.exe manage.py check --settings=config.settings_test
.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run --settings=config.settings_test
.\.venv\Scripts\python.exe manage.py collectstatic --noinput --verbosity 0
```

`collectstatic` es necesario para actualizar el manifest de WhiteNoise al
incorporar los nuevos assets. Sus resultados generados no forman parte del cambio.

Resultado: las 12 pruebas Django del componente y las 5 pruebas JavaScript pasan; `check`,
compilación de templates, sintaxis JavaScript y revisión de migraciones pasan.

Durante la implementación inicial se ejecutó además la suite completa con `DiscoverRunner`, SQLite en memoria y
MD5 como hasher exclusivo del proceso de pruebas para acelerar los fixtures.
Se comparó con otra ejecución que usó los templates originales de `HEAD` desde
un directorio temporal, sin revertir archivos de trabajo:

- Original: 668 pruebas, 78 fallos y 25 errores.
- Con el componente: 677 pruebas, 79 fallos y 25 errores. El único caso adicional
  fue la expectativa antigua de «Operaciones». Después de actualizarla, ese caso
  se volvió a ejecutar y pasó. Los otros 103 casos fallidos coinciden con la base.
- Los fallos anteriores incluyen selección de empresa/sucursal, respuestas
  302/403/404, fixtures ausentes y mensajes con problemas de codificación. No se
  modificó esa lógica ajena al alcance. La suite global no está completamente verde.

La revisión visual de escritorio/móvil y las capturas quedan pendientes: el host
de acceso al navegador no estuvo disponible en esta sesión.
