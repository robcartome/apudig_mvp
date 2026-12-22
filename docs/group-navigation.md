# Navegación por empresa y grupo empresarial

## Compras, comparación y trazabilidad

- En el contexto de grupo, abre **Compras → Compras grupales** para ver los comprobantes y totales por moneda. **Comparar precios de compra** lleva al historial por maestro y a la última compra de cada empresa. El precio original conserva la moneda y la unidad del comprobante. La columna comparable usa la equivalencia histórica verificada.
- En **Detalles del producto**, los desplegables muestran el precio base de venta de otras empresas con permiso de lectura de productos y hasta tres líneas de compra recientes por empresa administrativa autorizada. Desde ahí se puede abrir el historial completo del maestro.
- En **Inventario → Trazabilidad de productos del grupo**, filtra por maestro, empresa, sucursal, fechas u origen. La búsqueda por SKU local también encuentra artículos sin maestro. Cada tabla pagina sus líneas por separado. Las compras abren el detalle grupal y las ventas y movimientos abren el detalle local cuando el usuario puede seleccionar su sucursal.
- En **Compras grupales → Rastrear compras por producto**, el reporte abre filtrado a compras. Cada fila muestra la empresa compradora, sucursal, proveedor, tipo de comprobante, serie y número. El filtro inicial usa el mes calendario del sitio. Para consultar otro período, completa ambas fechas. El servidor entrega hasta 25 líneas por origen y página, y busca el SKU o nombre local o maestro sin enviar el catálogo completo al navegador.

Como referencias de diseño, el [reporte de gastos de compras de Odoo](https://www.odoo.com/documentation/19.0/applications/inventory_and_mrp/purchase/advanced/procurement_expenses_report.html) usa el mes actual para las órdenes confirmadas en su vista inicial y permite ajustar el período. El [Stock Ledger de ERPNext](https://docs.frappe.io/erpnext/stock-ledger) enlaza cada operación con su comprobante de origen.

La lista de compras grupales y la consulta de sus precios requieren rol ADMIN o SUPERUSER en la empresa o sucursal consultada y los permisos grupales correspondientes. Un superusuario de Django puede consultar las compras de las empresas activas del grupo para el que tenga una concesión activa. El historial exige permiso de importes para los roles. La trazabilidad aplica los alcances de compras, ventas y movimientos por separado. Un maestro agrupa por los vínculos vigentes y el reporte conserva las cantidades y unidades originales.

## Decisión y referencias

APUDIG mantiene listas operativas por empresa y rutas explícitas de consulta grupal. Ambas usan el sidebar y encabezado principales, componentes de tabla Tabler, filtros y paginación. Cada módulo incorpora su sección de grupo. El selector superior distingue claramente el contexto activo y permite cambiar mediante POST con CSRF.

La documentación de [Odoo sobre multiempresa](https://www.odoo.com/documentation/18.0/applications/general/multi_company.html) describe un selector superior para elegir empresas autorizadas y diferenciar el entorno activo. [ERPNext](https://docs.frappe.io/erpnext/company-setup) organiza entidades legales con una compañía padre para navegación y reportes; sus [estados consolidados](https://docs.frappe.io/erpnext/consolidated-financial-statements) reúnen resultados de empresas del grupo. Son referencias de navegación y alcance. APUDIG conserva su esquema actual de grupos opcionales y productos locales vinculados a un maestro.

Se evita un menú global que acumule todas las operaciones del grupo. Compras, ventas, inventario y artículos conservan sus ubicaciones habituales. El contexto grupal muestra sólo los módulos y acciones autorizados y cuenta con un resumen de accesos. La cabecera incluye la indicación **Vista grupal**, nombre del grupo y explicación del alcance autorizado.

## Mapa de navegación

| Módulo | Consulta grupal | Ruta |
| --- | --- | --- |
| Compras | Compras grupales y documentación asociada | `/purchases/grupo/` y sus rutas existentes |
| Compras | Historial de precios del grupo | Ruta existente `purchases:group_price_history` |
| Ventas | Ventas grupales | `/sales/grupo/documentos/` |
| Inventario | Stock del grupo | `/inventory/grupo/stock/` |
| Inventario | Movimientos grupales | `/inventory/grupo/movimientos/` |
| Artículos | Productos maestros | `/inventory/grupo/catalogo/` |
| Artículos | Productos locales pendientes | `/inventory/grupo/productos/pendientes/` |
| Artículos | Publicar productos existentes | `/inventory/grupo/catalogo/carga-masiva/` |

En contexto de empresa, las opciones del grupo al que pertenece aparecen en los módulos correspondientes si existe autorización. Esas opciones cambian al grupo mediante POST y abren la consulta elegida. Las demás empresas o grupos autorizados se eligen desde el selector superior. Al volver de un grupo a una empresa se abre su dashboard; al cambiar entre empresas se conserva la ruta local solicitada según el mecanismo existente.

Las vistas grupales de catálogo, stock, compras, precios, registro y originales usan ahora `base.html`. El selector inicial `/companies/select/` conserva su plantilla de autenticación para facilitar la elección inicial. Los controles del sidebar distinguen los modos y evitan ofrecer acciones locales sin una empresa activa.

## Listas y reutilización

Las listas de ventas y movimientos son consultas paginadas de las tablas operativas existentes. No crean copias de documentos, movimientos ni productos. La columna de empresa/sucursal hace explícito el origen. Comparten el contenedor de filtros y paginación `components/group_list.html`, con tablas parciales en los dominios correspondientes. La tabla de compras conserva sus columnas y reglas específicas de importes, pagos y documentación.

Los filtros por empresa y sucursal sólo aceptan opciones autorizadas; se comprueba su relación. Fechas inválidas, intervalos invertidos y estados desconocidos producen HTTP 400. La paginación conserva filtros y tiene 25 registros por página. La nueva lista de ventas muestra referencias, cliente, estado y moneda; los importes se autorizan por sucursal. No se agregan monedas ni se aplican operaciones de edición desde estas dos listas nuevas.

Para movimientos, todas las referencias de almacén deben pertenecer a sucursales autorizadas. Una transferencia con referencias fuera del alcance se excluye de la consulta para evitar revelar almacenes ajenos. Registros históricos sin sucursal tampoco se incluyen. Las listas operativas habituales conservan sus rutas y flujos de escritura.

## Permisos y migraciones

Las capacidades existentes de catálogo, compras, stock y precios conservan sus selectores y permisos. La navegación usa esos mismos selectores, por lo que ocultar una opción acompaña a la comprobación de acceso en el servidor.

| Permiso nuevo | Alcance |
| --- | --- |
| `read.company_groups.sales` | Consultar ventas del grupo; exige además `read.sales.documents` en cada sucursal o contexto de empresa. |
| `read.company_groups.sales_amounts` | Ver los importes de las ventas autorizadas en la sucursal correspondiente. |
| `read.company_groups.movements` | Consultar movimientos del grupo en las sucursales autorizadas. El flujo local de movimientos usa autenticación y contexto de sucursal; la consulta grupal añade este permiso explícito. |

Se requiere una concesión activa del grupo y al menos un contexto local activo. Ser administrador de plataforma o de empresa no concede automáticamente estas capacidades. Las URLs directas y las consultas comprueban el alcance; una concesión revocada elimina el contexto activo. Las listas responden sólo a GET/HEAD y usan `never_cache`. El cambio de grupo acepta destinos de una lista cerrada de nombres de ruta, sin redirecciones externas.

Migraciones incrementales `sales/0020_group_sales_permissions` e `inventory/0033_group_movement_permission`. Crean sólo códigos de permisos, sin asignarlos a roles ni modificar tablas comerciales. La reversión conserva los códigos para proteger asignaciones existentes, siguiendo el patrón del catálogo. Aplicar con `python manage.py migrate` en el entorno correspondiente y asignar permisos mediante **Administración → Roles → Permisos**. La concesión de grupo se mantiene en **Administración → Usuarios → Grupos**.

## Archivos principales

- Navegación y contexto en `apps/companies/group_navigation.py`, `selectors.py`, `views.py` y `config/settings.py`.
- Filtros comunes en `apps/companies/group_list_forms.py`; selectores y vistas de consulta en `apps/sales/group_selectors.py`, `views/group_documents.py`, `apps/inventory/group_movement_selectors.py` y `views/group_movements.py`.
- Rutas en `apps/sales/urls.py` y `apps/inventory/urls.py`; permisos en las dos migraciones indicadas.
- Diseño principal en `templates/base.html`, `components/{sidebar,group_sidebar,group_module_links,work_context_switcher,group_list}.html` y `static/css/components/work-context.css`.
- Plantillas de grupo existentes en `templates/inventory/group_catalog/base.html`, `inventory/group_stock.html`, `web/company_group.html`, `web/select_company.html` y `purchases/{group_*,purchase_originals}.html`.
- Regresiones en `apps/companies/tests/test_group_navigation.py`. Las comprobaciones previas de miembros y destino de incorporación se acotan ahora a sus listas de contexto; el selector superior muestra legítimamente otros contextos autorizados. Las comprobaciones de rechazo de destinos externos al grupo y de revocación se mantienen.

## Aceptación y revisión visual

### Aviso de contexto incompatible

Si hay una empresa activa y se abre una ruta grupal válida, se muestra una página informativa que indica seleccionar un grupo autorizado. Si hay un grupo activo y se abre una vista empresarial, el aviso indica elegir empresa y sucursal. Se mantienen el sidebar, el contexto superior y botones para seleccionar el contexto o volver al actual. La visita no cambia la sesión automáticamente. Si no hay opciones disponibles, se explica qué accesos solicitar al administrador.

`WorkContextNoticeMiddleware`, registrado después de `ActiveCompanyMiddleware`, comprueba rutas resueltas de los módulos empresariales y del espacio de grupo. El aviso responde HTTP 200 para GET/HEAD y evita caché. Una petición de escritura en el contexto equivocado responde HTTP 409 con un aviso de que no se procesó; el formulario debe abrirse nuevamente en el contexto adecuado. No se reenvían datos ni se reproducen solicitudes al cambiar de contexto.

Las APIs y las solicitudes AJAX conservan sus contratos. Las rutas inexistentes, los registros que faltan y las denegaciones de permisos dentro del contexto correcto siguen a cargo de la vista y conservan sus respuestas. Este cambio no sustituye la autorización ni convierte cualquier 404 en un aviso.

Implementación en `apps/companies/middleware.py`, `config/settings.py` y `templates/web/work_context_notice.html`, con regresiones en `apps/companies/tests/test_work_context_notice.py`. No requiere migraciones nuevas. La comprobación anterior de exportación empresarial desde un grupo valida ahora el aviso informativo y la ausencia de datos del producto, en lugar de un archivo vacío.

Se añadieron 10 regresiones sobre navegación cruzada, formularios sin efectos, ausencia de permisos, registros inexistentes, revocación, APIs/AJAX y falta de grupos disponibles. Las 12 comprobaciones focalizadas, incluyendo los recorridos existentes de compras y catálogo, pasaron en SQLite y PostgreSQL. La prueba de compras en contexto de empresa verifica ahora el aviso sin filas grupales, conservando la comprobación de aislamiento de sus listas locales.

La verificación completa final descubrió 950 pruebas. En SQLite el runner contabilizó 933 y 17 omisiones de concurrencia, con 69 fallos y 24 errores previos; PostgreSQL ejecutó 950, con 66 fallos y 30 errores previos. La comparación con la revisión de navegación conserva los mismos identificadores y clasificación de fallos y errores, sin casos nuevos ni retirados. `manage.py check`, `makemigrations --check --dry-run` y `git diff --check` correctos. Informes finales en `.venv/apudig-context-notice-{verifiedfocus,verifiedfull}-{sqlite3,postgresql}.{txt,log}`. Se usaron bases de pruebas y un clúster PostgreSQL desechable; no se modificaron datos de producción.

### Recorrido de revisión

1. Entrar en una empresa autorizada y comprobar la separación de opciones locales y grupales dentro del módulo.
2. Abrir una opción grupal y comprobar el sidebar, contexto superior, aviso de alcance y módulo expandido correcto.
3. Cambiar entre grupos y empresas desde el selector y comprobar que las consultas locales reciben una sola empresa activa.
4. Abrir ventas y movimientos grupales; verificar filtros, estados vacíos, paginación y origen de cada fila.
5. Quitar permisos por sucursal o grupo y comprobar tanto la desaparición del menú como el rechazo de las URLs directas.
6. Comprobar importes de ventas con y sin permiso y excluir transferencias que refieran almacenes fuera del alcance.
7. Revisar el selector, sidebar y tablas en escritorio y móvil, incluyendo nombres largos y navegación por teclado.

Quedan fuera de esta ampliación nuevas listas consolidadas de cotizaciones y pedidos, exportaciones y detalle de las dos nuevas consultas, así como totales entre monedas o eliminaciones contables. Estas capacidades requieren sus reglas y permisos propios. Las incidencias previas de pruebas deben seguirse por separado y la revisión visual con usuarios reales sigue siendo necesaria antes del piloto.

## Resultados de verificación del 21 de diciembre de 2026

Se añadieron 16 pruebas para navegación, cambios de contexto, permisos locales y grupales, aislamiento, filtros, paginación, lectura exclusiva y visibilidad de importes por sucursal.

| Verificación | Resultado |
| --- | --- |
| Dirigidas en SQLite | 102 descubiertas, 98 contabilizadas por el runner y 4 omisiones de concurrencia, sin fallos ni errores. |
| Dirigidas en PostgreSQL 18.1 | 102 correctas. |
| Dos comprobaciones posteriores en ambos motores | Ambas correctas. Verifican permisos de importes por sucursal y creación de permisos sin asignaciones automáticas. |
| Suite completa principal en SQLite | 938 descubiertas, 921 contabilizadas por el runner y 17 omisiones. 69 fallos y 24 errores previos. |
| Suite completa principal en PostgreSQL 18.1 | 938 ejecutadas. 66 fallos y 30 errores previos. |
| Comparación con la carga de productos existentes | Mismos identificadores y clasificación de fallos y errores en ambos motores. Ninguno nuevo ni retirado. |
| Chequeos | `manage.py check`, `makemigrations --check --dry-run` y `git diff --check` correctos. Las migraciones nuevas se aplicaron al preparar las bases de pruebas. |

La suite completa principal se ejecutó antes de añadir las dos comprobaciones adicionales, que se ejecutaron separadamente. Se usaron perfiles de prueba, almacenamiento estático simple y contraseñas de prueba. Los reportes están en `.venv/apudig-group-navigation-{focus,extra,full}-{sqlite3,postgresql}.{txt,log}`, excluidos de Git. PostgreSQL se ejecutó en un clúster local desechable. No se aplicaron estas migraciones a la base de producción ni se asignaron permisos a usuarios reales.

La integración de navegador automatizado no estuvo disponible durante la sesión. Se validaron respuestas HTTP y plantillas renderizadas; la revisión visual de escritorio, móvil y teclado queda pendiente en el entorno de uso.
