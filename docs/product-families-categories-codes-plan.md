# Familias, categorías y códigos internos: arquitectura vigente

Actualizado: 2026-12-03. Alcance exclusivo: Django `apudig_mvp`.

M0, M1 y M2 implementados. M3 implementado con la alternativa A del complemento:
configuración en Category y máximo numérico calculado desde Product. La generación
automática queda deshabilitada por defecto. No hay activación de datos de clientes,
conciliación definitiva de M4 ni despliegue. Las reglas que siguen sustituyen las
propuestas anteriores de contador de productos irreversible, rechazo de huecos,
y obligatoriedad de ProductCodeSequence. No se implementa ProductCodeAllocation.

## Auditoría histórica de M0

La siguiente evidencia describe exclusivamente `7d4642e`, antes de M1/M2/M3;
no describe el esquema actual. Se preserva para trazabilidad.

## 1. Diagnóstico confirmado

| Pregunta | Resultado comprobado en el repositorio |
| --- | --- |
| ¿Existen categorías? | Sí: `Category`, tabla `categories`, UUID, `code`, `name`, `active`, `company` y fechas. |
| ¿Existen familias o subcategorías de productos? | No se encontraron modelos ni relaciones de ese tipo en las fuentes y migraciones revisadas. `Category` es plana. |
| ¿Cómo se clasifica un producto? | `Product.category` es una FK opcional a `Category`, con `SET_NULL` y relación inversa `products`. |
| ¿Son globales las categorías? | El diseño actual las asocia a empresa, pero `company` permite NULL. No hay aislamiento automático en el manager. |
| ¿Cuál es el código interno? | `Product.sku`, `CharField(max_length=100)`, obligatorio en el formulario actual. `barcode` y `ProductSupplier.supplier_code` tienen propósitos distintos. |
| ¿Qué unicidad existe? | `Category`: `(company, code)`; `Product`: `(company, sku)`. Los nombres de categorías no son únicos. No hay unicidad global de SKU en el modelo actual. |
| ¿Hay generación de códigos? | Sí: el alta rápida MVT genera `P-` más ocho caracteres de UUID si falta SKU. La importación puede generar códigos de categoría desde el nombre. No se encontró un generador de SKU por familia/categoría. |
| ¿Cómo se crean o editan productos? | Formulario MVT, alta rápida JSON, alta de producto del POS, importación y Django admin; además hay productos técnicos creados por servicios de ventas/POS. |
| ¿Cómo se importan? | CSV o Excel con `openpyxl`, por empresa y SKU; crea o actualiza productos y puede crear categoría, marca y unidad. Hay simulación con rollback. |
| ¿Qué depende de ello? | Inventario, reportes, listas de precios, catálogo/API, POS, compras, ventas y configuración de usuarios. |

### 1.1 Modelos y evolución

- [`apps/inventory/models.py`](../apps/inventory/models.py): `Category`,
  `Product`, `ProductSupplier`, `ProductUnit`, precios, stock y movimientos.
  `Product` y `Category` no implementan actualmente validación propia de
  pertenencia entre empresas ni un servicio común de alta/codificación.
- [`0001_initial.py`](../apps/inventory/migrations/0001_initial.py): categorías
  planas; originalmente `Category.code` y `Product.sku` eran únicos globalmente.
- [`0003_initial.py`](../apps/inventory/migrations/0003_initial.py): incorpora la
  FK opcional de producto a categoría.
- [`0007_company_scoped_masters.py`](../apps/inventory/migrations/0007_company_scoped_masters.py):
  añade empresa nullable a categorías, marcas, listas y productos; cambia la
  unicidad a empresa/código. Su migración de datos asigna registros a la primera
  empresa por fecha de creación; si no existe empresa, no los asigna. Esto es
  comportamiento histórico del código, no evidencia de la propiedad real de los datos.
- [`0013_productsupplier.py`](../apps/inventory/migrations/0013_productsupplier.py):
  identificación comercial por proveedor, separada del SKU interno.
- [`0018_movement_annual_operation_sequence.py`](../apps/inventory/migrations/0018_movement_annual_operation_sequence.py):
  correlativos de movimientos, no de productos. `Movement.save()` bloquea la
  sucursal con `select_for_update()` y luego calcula `Max(operation_number) + 1`
  por año/sucursal. Es un precedente transaccional, pero no conserva por sí mismo
  la historia de números de movimientos eliminados; no copiarlo como contador de SKU.
- [`0022_product_company_barcode_index.py`](../apps/inventory/migrations/0022_product_company_barcode_index.py):
  índice por empresa/código de barras no vacío; no establece unicidad del barcode.

Las migraciones hasta `0022` revisadas no añaden familias ni una jerarquía de
categorías. No corresponde renombrar la actual `Category` a familia basándose
solo en la terminología del Excel.

### 1.2 Altas y edición: puntos reales de escritura

| Entrada | Evidencia y comportamiento actual |
| --- | --- |
| `/inventory/products/new/` y `/<uuid>/edit/` | `views/masters.py:product_create/product_update`; `ProductForm.save(commit=False)` y `product.save()` en transacción, con unidades, proveedores y precios. Imágenes usan almacenamiento externo. SKU se introduce manualmente y es editable. |
| `/inventory/api/products/create/` | `views/api.py:product_quick_create`; POST JSON autenticado, valida unidad y categoría de la empresa si se proporciona; SKU omitido genera `P-XXXXXXXX`. Puede guardar `company=None` cuando no hay contexto. |
| `/api/v1/pos/products/create/` | `PosProductCreateAPIView` y `PosProductCreateRequestSerializer`; exige `create.pos.product`, empresa/sucursal, SKU manual obligatorio, lo convierte a mayúsculas y busca duplicados con `iexact`. Guarda producto, unidad y auditoría en transacción. |
| `/inventory/import/products/` | `importers.py:_import_products`; busca por `(company, sku)` y actualiza por ese identificador. No cambia el SKU del producto encontrado. |
| Django admin | `admin.py:ProductAdmin/CategoryAdmin`; formularios estándar. No se encontraron overrides para filtrar por empresa o delegar la escritura a servicios. |
| Productos técnicos | `sales/services.py:_manual_quotation_product` usa `VARIOS-COT`; `pos/services.py:_manual_pos_product` usa `VARIOS-POS`, ambos por empresa. Deben conservar su identificación y poder existir sin categoría. |

`ProductForm` filtra categoría y marca por empresa/activo cuando recibe
`company`; sin ese argumento conserva el queryset general. El contexto de
empresa se asigna en `save()`, y el campo no participa en el formulario.
Por ello no debe confiarse en la validación automática del ModelForm para
detectar la unicidad compuesta. En alta de categoría, `form.save()` no captura
`IntegrityError`; en productos la captura actual la traduce a mensajes de
proveedores (`_handle_product_supplier_integrity_error`), que no describen un
SKU duplicado. Son riesgos deducidos de estos caminos, pendientes de pruebas
de comportamiento específicas.

### 1.3 Importación masiva comprobada

[`apps/inventory/importers.py`](../apps/inventory/importers.py) y
[`templates/inventory/bulk_import.html`](../templates/inventory/bulk_import.html):

- Entidades: categorías, marcas, unidades y productos; todavía no familias.
- CSV usa `utf-8-sig` y `DictReader`; Excel lee la hoja activa, primera fila de
  encabezados, con `data_only=True` y `read_only=True`.
- La plantilla de productos incluye `sku`, `categoria_codigo`, `categoria`,
  unidad, marca, precios y otros datos; no tiene familia ni modo automático.
  Acepta alias como `codigo` y `codigo_producto` para el SKU.
- Exige SKU y nombre. `_ensure_category` usa empresa/código; sin código busca
  nombre con `iexact` y, si no existe, genera un código desde `slugify` con
  sufijo incremental. Ese bucle no es una secuencia transaccional de negocio.
- `_ensure_unit` crea unidades globales. Categorías y marcas se crean por empresa.
- `get_or_create(company, sku)` crea o actualiza; filas repetidas pueden volver
  a actualizar el mismo producto. No llama `full_clean()`.
- `import_inventory_excel` engloba el archivo en `atomic()`: errores de
  validación acumulados o `dry_run=True` provocan rollback completo. Los
  contadores del resultado describen operaciones intentadas, incluso al revertir.
  Excepciones no controladas dentro del importador llegan a la vista como error
  de procesamiento. La vista permite descargar un CSV de errores de sesión.
- La importación de precios también identifica productos por empresa/SKU.
  Cambiar códigos automáticamente rompería la correspondencia con esas plantillas.

### 1.4 Multiempresa y permisos

| Área | Hallazgo confirmado | Consecuencia para el diseño |
| --- | --- | --- |
| Manager | `apps/core/managers.py:CompanyScopedManager` ofrece helpers, pero `.all()` no filtra. `get_categories/get_products` permiten omitir empresa. | Todo servicio nuevo debe exigir empresa explícita y fallar sin contexto. |
| Contexto web | `ActiveCompanyMiddleware` valida UUID, acceso a empresa y sucursal mediante `user_can_access_context`. | Reutilizar este contexto y la autorización central, sin confiar en IDs enviados por cliente. |
| MVT | Categorías/productos se buscan por empresa en mantenimiento. Detalle y estado de producto comprueban permisos explícitos; crear/editar/eliminar e importación no hacen el mismo control granular. | No equiparar autenticación y pertenencia con autorización para mantener maestros. |
| Configuración | `users/views/admin.py:configuracion` filtra categorías por empresa y exige acceso de administración; enlaza a los CRUD de inventario. | Incorporar familias allí y proteger también las URLs directas. |
| Admin Django | No hay filtros explícitos de tenant en los ModelAdmin revisados. | Restringir a administración global o aplicar contexto, querysets y servicios; no dejar una vía de escritura paralela. |
| Relaciones | FK de producto a categoría solo verifica existencia, no igualdad de empresas. | Validar `product.company == category.company == family.company` en todos los escritores. |
| Nulos | `company` nullable en producto/categoría; unicidad compuesta no garantiza códigos únicos entre filas con empresa NULL. | Inventariar y resolver nulos antes de exigir NOT NULL. |
| API v1 | Inventario/catálogo usan selectores con empresa opcional; productos públicos usan `AllowAny`; categorías requieren autenticación, pero el selector sin empresa devuelve todas. | Hay caminos de consulta transversal sin contexto. Definir publicación pública y tenant explícito; no declarar aislamiento total actual. |

El catálogo público es un comportamiento existente, con pruebas. Este informe
señala la exposición potencial y la decisión de alcance pendiente: no propone
eliminar silenciosamente el catálogo público. Las nuevas familias y secuencias
deben ser privadas y exigir empresa desde su primera versión.

### 1.5 UI, dependencias y pruebas existentes

El formulario usa Tabler/Bootstrap y Select2 remoto. La categoría se envía por
un campo oculto y se busca en `/inventory/api/categories/` (solo activos,
máximo 50; sin empresa devuelve vacío). No existe selector de familia.

| Dependencia | Archivos relevantes | Impacto esperado |
| --- | --- | --- |
| Maestros y navegación | `forms.py`, `views/masters.py`, `urls.py`, `views/__init__.py`, `templates/inventory/category_*.html`, `product_form.html`, `product_list.html`, `partials/product_detail.html`, `admin_panel.html`, `templates/components/sidebar.html` | Añadir familia y modo de código; conservar rutas e identificadores actuales. |
| Búsquedas/selectores | `selectors.py`, `views/api.py`, `static/js/inventory/product-form.js`, `static/js/components/product-picker.js`, `static/js/plugins/select2.js`, `static/js/api.js` | Filtro familia/categoría y alta rápida; seguir devolviendo SKU. |
| Stock y reportes | `views/operations.py`, `views/reports.py`, `views/pricelists.py`, `selectors.py`, templates de reportes | Usan categoría y SKU como filtros, búsqueda y presentación. Familia puede ser dato/filtro aditivo. |
| API/catalogación | `apps/api/v1/inventory/{views,serializers,urls}.py`, `catalog/{views,serializers}.py`, `pos/{views,serializers,urls}.py` | Mantener `sku`, UUID de categoría y respuestas actuales; añadir familia solo de forma compatible. |
| Ventas | `apps/sales/{models,forms,services,quotation_pdf}.py`, vistas/templates de documentos y cotizaciones | FK de producto y códigos de línea históricos (`product_code`); no reescribir snapshots ni producto técnico. |
| Compras | `apps/purchases/{models,forms,selectors,services,views}.py` | FK de producto, selectores y recepción/precios. `PurchaseCategory` es categoría de gasto, no familia de inventario. |
| POS | `apps/pos/{models,services,views}.py`, `apps/api/v1/pos/`, `static/js/pos*.js` | Búsqueda/categoría/SKU y productos técnicos. No imponer categoría a líneas libres. |
| Datos iniciales/configuración | `apps/core/management/commands/seed.py`, `apps/users/views/admin.py`, `templates/admin_panel/configuracion.html` | Seed de categorías por empresa y acceso al mantenimiento. |

Pruebas leídas: `test_views.py` cubre CRUD de categoría, rechazo de otra empresa
y búsquedas sin empresa; `test_catalog_api.py` cubre catálogo público/privado;
`test_product_list_details.py` cubre detalle, estado y aislamiento;
`test_product_suppliers.py` cubre proveedores/alta atómica;
`test_product_images.py` cubre imágenes y edición;
`test_operations.py` cubre categoría/SKU en reportes y pickers.
También hay pruebas de administración y seed en `apps/users/tests/` y
`apps/core/tests/`, y del alta POS en `apps/pos/tests/test_api.py`.
No se encontraron pruebas que invoquen `import_inventory_excel` ni la nueva
secuencia solicitada. Esto no equivale a ausencia de cualquier cobertura indirecta.

## 2. Problemas y riesgos prioritarios

1. **Aislamiento incompleto:** empresa opcional, relaciones cruzadas posibles
   por ORM/admin y consultas sin tenant. Corregir los caminos afectados antes de
   activar numeración; tratar la política del catálogo público por separado.
2. **Varios escritores:** resolver solo `ProductForm` dejaría POS, importaciones
   y admin sin sincronizar contadores. Los productos técnicos son una excepción
   explícita de clasificación, no una razón para generarles códigos nuevos.
3. **Identidad y clasificación mezcladas:** recalcular SKU al cambiar categoría
   rompería Excel y referencias comerciales. El SKU se conserva por defecto.
4. **Pérdida de historia:** `MAX(sku)` y la eliminación de una categoría/contador
   permiten reutilizar números. Hace falta un contador durable y proteger su ciclo de vida.
5. **Concurrencia:** comprobar existencia antes de guardar no evita dos altas
   simultáneas. Bloqueo y unicidad de base de datos deben cooperar.
6. **Datos heredados desconocidos:** no se conoce la distribución real, nulos,
   mayúsculas/minúsculas, códigos eliminados ni categorías que representan familias.
7. **Capacidad limitada:** 99 categorías por familia y 999 correlativos por categoría
   si se reservan `00` y `000`. No extender longitud ni reiniciar silenciosamente.
8. **Normalización inconsistente:** POS normaliza a mayúsculas y usa `iexact`;
   otros caminos no. Un cambio global de unicidad sin diagnóstico puede bloquear
   despliegue o confundir productos existentes.


## Arquitectura implementada y reglas definitivas

`Company → ProductFamily → Category → Product`. Product conserva su UUID y SKU;
la familia se obtiene de su categoría, sin FK redundante.

| Entidad | Implementación |
| --- | --- |
| ProductFamily | UUID, empresa obligatoria, dos caracteres ASCII `[A-Z0-9]`, nombre, estado y contador durable de categorías 0–99. Unicidad empresa/código. |
| Category | Tabla y código originales conservados; familia nullable y correlativo 01–99 nullable. Prefijo derivado de cuatro caracteres. `product_codes_enabled=False` y `product_code_limit=999` por defecto. Ampliación administrativa explícita a 9999. |
| Product | Campo SKU de hasta 100 caracteres y unicidad exacta por empresa. Sin nuevos segmentos ni contador persistido. |

La numeración de categorías de M2 conserva rangos consumidos; la regla nueva de
recálculo se aplica al sufijo de productos. Una categoría numerada y su familia
no se borran ni cambian de identidad; se permite editar nombres y estados.
Categorías heredadas conservan su código separado de `numbering_prefix`.

### Decisión A y máximo numérico

ProductCodeSequence no existía al iniciar M3. Se elige calcular el máximo desde
Product para evitar mantener un contador duplicado que habría que recalcular
tras cada borrado o cambio de SKU. `product_code_suggestion(category)` busca todos
los SKU de esa empresa con el prefijo, incluidos inactivos y reclasificados,
valida el formato numérico exacto y compara sufijos como enteros. Se reconocen
también variantes heredadas de case sin modificar su escritura; una nueva
asignación con un prefijo registrado no puede duplicarlas por case. No usa MAX del texto ni
cantidad de productos ni orden cronológico.

El formato es `f"{prefix}{number:03d}"`: HE01001, HE01999, HE011000. Familia de dos
caracteres alfanuméricos, categoría de dos dígitos y mínimo tres dígitos de sufijo.
El cero no es asignable. No se admiten sufijos con ceros adicionales como 0001.
El límite inicial 999 solo cambia a 9999 por una decisión administrativa explícita.
Se muestra alerta al alcanzar el 90% de capacidad; no se amplía automáticamente.

- Automático: máximo existente + 1; sin códigos válidos, comienza en 1 solo si la
  categoría tiene numeración configurada, está habilitada y familia/categoría
  están activas. La reserva definitiva ocurre al guardar, nunca en GET.
- Manual estructurado registrado: permite huecos inferiores y números superiores
  disponibles; consulta también productos inactivos. Debe corresponder a la
  categoría seleccionada y al límite autorizado. Se normaliza a mayúsculas solo
  el SKU cuyo prefijo ya está registrado. Un código duplicado se rechaza.
- Manual libre: conserva spelling y comparación exacta de unicidad existentes.
  Un SKU con apariencia estructurada y prefijo desconocido se conserva como
  manual libre; queda visible en el diagnóstico y debe revisarse antes de
  habilitar posteriormente ese prefijo. No se habilitan categorías en migraciones.
- Edición: conserva SKU por defecto, incluso al reclasificar o desactivar. Solo
  productos sin operaciones pueden cambiarlo explícitamente. Al cambiarlo o
  borrarlo físicamente, la siguiente consulta vuelve a calcular el máximo real.
- Ejemplo: existen 10 y 50; borrar 50 sin operaciones produce siguiente 11.
  Si 50 sigue existiendo inactivo o reclasificado, siguiente 51. Introducir 1 en
  un hueco libre no modifica el máximo 50. No se alteran documentos históricos.
- Los códigos técnicos VARIOS-COT y VARIOS-POS mantienen sus servicios existentes;
  las entradas públicas de productos e importación los reservan para esos flujos.

### Transacciones y escritores

`apps/inventory/product_codes.py`, reexportado por `services.py`, centraliza
`save_product`, `delete_product`, `can_delete_product`, sugerencias y validación.
Product.save delega en el servicio para integrar formulario MVT, JSON rápido, POS,
importador, Django admin y productos técnicos sin reconstruir cada escritor.

El servicio abre atomic y toma primero una fila estable de Company, después las
categorías numeradas de esa empresa en orden UUID y después el producto existente.
Este bloqueo conservador serializa también categorías de una misma empresa:
es una decisión de simplicidad, no una promesa de máximo rendimiento. Empresas
independientes usan filas distintas. No existe estado de contador que sincronizar.
La unicidad de base de datos permanece como defensa final contra colisiones.

Las escrituras masivas por bulk_create guardan cada producto con el mismo servicio
y atomicidad de lote; no aceptan ignorar conflictos ni upsert sin validación.
QuerySet.update/bulk_update de SKU o empresa se rechazan: deben usar save. Las
actualizaciones de otros campos se conservan. SQL externo y métodos privados del
ORM están fuera de este protocolo; no se añadieron triggers.

El guardado del producto sigue dentro de las transacciones exteriores de unidades,
proveedores y precios. Los errores de dominio se muestran en el formulario y los
errores de base de datos revierten su savepoint. Las imágenes se procesan antes
del guardado de identidad, sin introducir I/O de imágenes dentro del bloqueo nuevo.
La limpieza de archivos remotos al borrar continúa con la política existente de
almacenamiento; no se hizo un saneamiento masivo de recursos.

JSON rápido conserva P-XXXXXXXX si falta SKU y exige empresa y permiso de gestión;
POS conserva su contrato manual y permiso create.pos.product, convirtiendo errores
de dominio mediante su manejador existente. Importación mantiene encabezados y
upsert por SKU; sus guardados validan prefijos registrados. No se añadieron plantillas,
importación automática, mapeos ni conciliación masiva de M4.

## Auditoría y protección de eliminación

Relaciones verificadas en el registro de modelos, no inferidas de nombres:

| Relación directa con Product | Política y significado |
| --- | --- |
| inventory.MovementDetail | PROTECT. Incluye entradas, salidas, transferencias, ajustes y reversión. |
| purchases.PurchaseOrderLine | PROTECT. Órdenes de compra. |
| purchases.PurchaseDocumentLine | PROTECT. Documentos de compra. |
| sales.SalesQuotationLine | PROTECT. Cotizaciones. |
| sales.SaleOrderLine | PROTECT. Pedidos. |
| sales.SalesDocumentLine | PROTECT. Documentos de venta y líneas de venta POS. |
| pos.PosReturnLine | PROTECT. Devoluciones POS. |
| inventory.StockByWarehouse | CASCADE existente; guardia transaccional bloquea si cualquier cantidad es distinta de cero, incluidos negativos. Cero no bloquea. |
| ProductUnit, ProductPrice, ProductSupplier, StoreProductConfig | CASCADE; configuración dependiente del maestro, no prueba de uso operativo. |
| Claves de imágenes | Campos del producto, sin FK operativa. No bloquean eliminación. |

La operación se considera aunque esté anulada, inactiva, en borrador o revertida:
la comprobación no filtra estados. Se conservan las FKs PROTECT existentes. El
mecanismo consulta esas relaciones desde la metadata para compartir la misma
política entre comprobación y anotaciones del listado.

`can_delete_product` devuelve permiso y motivo. `delete_product` exige empresa
correcta y bloquea producto. Una señal pre_delete aplica la guardia también a
Model.delete, QuerySet.delete, cascadas y admin. Bloquea además las filas de stock
y comprueba sus cantidades antes de permitir la eliminación. Las FKs y el bloqueo
del producto aseguran que una operación concurrente no quede huérfana: puede
rechazarse la operación o el borrado, pero no se elimina historia confirmada.

No se encontraron endpoints dedicados a borrar productos en las API actuales.
El camino MVT usa el servicio y permisos de gestión; las demás escrituras usan
el servicio común. Django admin de producto se reserva a superusuarios, deshabilita
borrado masivo y deja SKU/empresa de productos utilizados como solo lectura.
La señal mantiene la defensa incluso si se invoca borrado ORM fuera de la vista.

SKU y empresa de productos utilizados no pueden cambiar mediante save, formularios
ni admin. La desactivación sigue permitida. Las consultas históricas y las rutas
de reversión/devolución continúan usando relaciones originales sin exigir producto
activo; no se introdujo un filtro global de activos que rompa esos flujos.

El listado utiliza anotaciones Exists para uso operativo y stock, sin consultas
adicionales por fila para decidir el borrado. Ver y editar son acciones rápidas;
eliminar/desactivar quedan en el menú secundario. El borrado bloqueado muestra
su motivo y el servidor vuelve a comprobarlo al ejecutar.

## Formularios, navegación y activación

M1/M2 mantienen CRUD de familias, búsquedas y paginación, familia auxiliar en
ProductForm, selección dependiente de categorías y compatibilidad con categorías
heredadas o inactivas actuales. Navegación en sidebar, configuración e inventario.

M3 agrega modo automático/manual y botón recuperar sugerencia. En automático el
SKU es de solo lectura; el servidor ignora la sugerencia del cliente y asigna al
guardar. Manual ofrece la sugerencia sin sobrescribir lo escrito por el usuario.
En edición se conserva el código. Sin JavaScript se puede seleccionar el modo y
el servidor valida igualmente. GET de sugerencia exige contexto/permiso de gestión,
filtra por empresa y devuelve mayor código, siguiente, capacidad y estado.

Un usuario con permiso de gestión de productos puede habilitar product_codes_enabled
en el mantenimiento de una categoría numerada. La casilla aparece marcada por
defecto al crear una categoría nueva; las categorías existentes conservan su estado
hasta que se editen. La ampliación de product_code_limit se mantiene en admin. Esa acción significa confirmar la revisión
previa de sus datos; esta entrega no confirma conciliación real de ningún cliente.
Las migraciones dejan todas las categorías existentes deshabilitadas.

## Migraciones y archivos

- 0023: familia y numeración de categoría, aditiva, sin recodificar datos.
- 0024: familia alfanumérica de dos caracteres, sin normalizar registros.
- 0025: configuración de SKU en Category, límite y habilitación desactivada.
- Inventario: models.py, product_codes.py, services.py, selectors.py, forms.py,
  admin.py, urls.py, views/masters.py, views/api.py e importers.py.
- POS: apps/api/v1/pos/views.py, reserva explícita de códigos técnicos.
- UI: templates/inventory/product_form.html, product_list.html y
  static/js/inventory/product-form.js, conservando componentes existentes.
- Diagnóstico: management/commands/audit_product_classification.py.
- Pruebas: test_product_codes.py, test_product_code_concurrency.py y actualización
  de apps/core/tests/test_table_actions.py al requisito de dos acciones rápidas.

## Diagnóstico para M4

`python manage.py audit_product_classification [--company UUID]` es de solo lectura.
Incluye nulos de empresa, relaciones cruzadas, categorías sin familia, candidatos
estructurados, máximo/siguiente por categoría (activos, inactivos y reclasificados),
prefijos desconocidos, códigos no canónicos y grupos de colisión por mayúsculas. Son indicios para revisar,
no una asignación automática de familias ni autorización de una secuencia.
No se ejecutó contra producción. Las pruebas usan únicamente bases desechables.

## Validación manual en copia local

1. Aplicar migraciones en una copia de prueba; crear familia HE y categoría HE01.
2. Verificar que automático falla hasta revisar datos y habilitar la categoría
   explícitamente en el formulario de mantenimiento de la categoría. No hacerlo en datos de clientes sin M4.
3. Crear automático: HE01001. Manual HE01050 y HE01010. Comprobar siguiente 51.
4. Eliminar 50 sin operaciones: siguiente 11. Desactivar 10 no reduce el máximo.
5. Crear compra, venta o movimiento con un producto. Probar borrar desde listado,
   URL directa y ORM: debe protegerlo; desactivar permanece disponible. Intentar
   cambiar su SKU debe fallar; reclasificar conserva código.
6. Confirmar que 999 agota capacidad. Autorizar 9999 en admin de la copia y
   comprobar 1000, sin cambiar códigos existentes.
7. Cambiar categoría en el formulario, escribir manualmente y comprobar que las
   respuestas de sugerencia no sobrescriben ese texto. Recuperar sugerencia debe
   requerir acción explícita. Guardar edición conserva SKU por defecto.
8. Probar sin JavaScript, sin empresa, sin permisos e IDs de otra empresa.
9. Verificar documentos históricos, devolución y reversión tras desactivación.

## M4 y M5 pendientes

M4: diagnóstico con datos reales, mapeos autorizados, colisiones exactas y de case,
revisión de SKU libres que parezcan estructurados, conciliación y activación por
categoría; importaciones extendidas y límites operativos de lotes. M3 no ejecuta
estos trabajos. M5: PostgreSQL 16 objetivo, regresión integral con fixtures saneados,
revisión visual interactiva, medición del bloqueo por empresa y despliegue revisado.
La validación local disponible usa PostgreSQL 18.1; no equivale a haber probado 16.


## Resultados reales de validación M3

- M1/M2 y servicios existentes al iniciar: 44 pruebas SQLite, OK.
- Pruebas enfocadas finales: 54 pruebas SQLite, OK (códigos, familias, migración,
  acciones, reporte de precios y alta POS). La prueba de configuraciones cubre
  unidades, proveedores, precios, imagen por clave, configuración por tienda y
  stock cero, sin depender de archivos remotos reales.
- PostgreSQL 18.1 local desechable: 44 pruebas, OK, combinando M1/M2/M3,
  migración y concurrencia. La última comprobación enfocada de códigos también
  cubre legado en minúsculas, sin cambiar sus SKU.
- Seis casos concurrentes M3 con conexiones independientes y barrera: automático
  frente a automático, manual frente a manual, manual frente a automático,
  alta frente a borrado del máximo, empresas independientes y registro de una
  operación frente a borrado. Las FKs evitan operaciones huérfanas.
- Reversión de venta y devolución POS con producto previamente desactivado:
  2 pruebas específicas, OK. Se reforzaron esos tests históricos existentes.
- Suite completa: 743 descubiertas, 734 ejecutadas, 9 omitidas por requerir
  PostgreSQL; 77 fallos y 24 errores. Los 101 identificadores de incidencias
  ya estaban en el baseline de 103; cero incidencias nuevas. Dos incidencias del
  baseline no se reprodujeron y no se atribuyen automáticamente como correcciones
  de M3. El detalle está en [m3-test-results.txt](m3-test-results.txt).
- Django check y makemigrations --check --dry-run con config.settings_test: OK.
  git diff --check: limpio. No se aplicaron migraciones a la base de aplicación.

Comandos principales: `manage.py test apps.inventory.tests.test_product_codes
apps.inventory.tests.test_product_code_concurrency apps.inventory.tests.test_product_families
apps.inventory.tests.test_family_migration apps.inventory.tests.test_category_concurrency
--settings=config.settings_test_postgres --noinput`; las pruebas SQLite usan
config.settings_test. La suite completa se ejecutó con call_command('test',
interactive=False), con MD5PasswordHasher solo en el proceso de pruebas para
abaratar fixtures de usuarios; la configuración de aplicación no se modificó.

La suite general sigue fallando por incidencias previas; no se declara el proyecto
listo para producción. No se realizó comprobación visual interactiva de navegador;
los templates se compilan y las respuestas HTTP y el componente de acciones tienen
pruebas. Sigue pendiente la revisión visual indicada en M5 y PostgreSQL 16 objetivo.


Al editar un producto sin operaciones, se puede solicitar explícitamente un SKU
automático al asignar una categoría habilitada. El SKU previo se conserva por
defecto; si existen operaciones el servidor rechaza el cambio de SKU.
