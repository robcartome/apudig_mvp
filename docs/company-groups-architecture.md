# Arquitectura propuesta para grupos empresariales

La ampliación de [navegación por empresa y grupo](group-navigation.md) integra el sidebar y selector superior, mantiene las rutas y tablas operativas y añade consultas grupales de ventas y movimientos con permisos explícitos. Los importes de ventas tienen una capacidad independiente por sucursal.

## Alcance construido en M7

La ficha, el listado, cotizaciones, ventas y POS web pueden abrir el panel compartido **Consultar stock del grupo**. La vista operativa usa los selectores de almacenes, cantidades y equivalencias de M4. Mantiene la sesión y el almacén local como autoridad transaccional. La comparación puede excluir el borrador que el usuario está editando y muestra la cantidad actual por separado de los compromisos persistidos. El componente descarta el resultado cuando cambia la selección y espera una actualización solicitada por el usuario. Los subtotales identifican las filas pendientes de equivalencia. [Funcionamiento, permisos y pruebas visuales](group-stock-sales-pos.md)

## Alcance construido en M6

El historial del grupo parte de las líneas registradas de compras operativas y documentarias. La comparación usa los datos congelados de la línea y el evento histórico del vínculo auditado en M2. `ProductReferencePrice` guarda la publicación, la procedencia y la copia del cálculo con una sola referencia abierta por producto destino. La visibilidad exige los permisos de precios del origen y el producto destino se publica mediante un permiso de empresa. [Criterios y prueba manual de M6](group-purchase-prices.md)

## Alcance construido en M5b

El registro centralizado selecciona explícitamente la compradora y su sucursal y confirma la operación en su contexto de datos. `PurchaseDocument` conserva su titularidad y distingue compras operativas de comprobantes documentarios. La identidad fiscal normalizada y el identificador de formulario protegen los reenvíos y duplicados sin cambiar históricos. Los originales tienen metadatos propios, un volumen privado y permisos independientes, incluido el control de importes y pagos para las descargas desde grupo. [Registro centralizado](group-purchase-registration.md) · [originales](purchase-attachments.md)

## Alcance construido en M5a

**Compras consolidadas** usa `PurchaseDocument` y sus relaciones bajo el par empresa–sucursal autorizado. El ámbito combina la membresía activa de grupo con los permisos explícitos de compra local y consolidada. Los permisos de importes, pagos y PDF se verifican aparte para cada comprobante. La URL de detalle de grupo conserva el contexto de sesión y el Excel aplica los filtros del listado antes de paginar. Los estados y los subtotales por moneda provienen de documentos únicos. [Guía de M5a](group-purchases.md) · [selectores](../apps/purchases/group_purchase_selectors.py)

## Alcance construido en M4

**Stock consolidado** está disponible en el espacio del grupo y en la ficha de un maestro con productos en el ámbito autorizado. La vista y el Excel usan el permiso explícito `read.company_groups.stock` en roles de empresa o sucursal, con membresía activa de grupo. Un rol de sucursal solo habilita sus almacenes activos. La concesión de empresa requiere acceso sin sucursal y un rol de empresa con el permiso. La creación del permiso no modifica roles. [Selector](../apps/inventory/group_stock_selectors.py) · [vista y exportación](../apps/inventory/views/group_stock.py)

El reporte lee las existencias físicas y las cantidades de ventas en borrador configuradas para descontar inventario en una sola consulta por lote. El disponible estimado es el físico menos esa cantidad comprometida. El subtotal canónico solo incluye filas con factor positivo y evidencia registrada. Las cantidades locales se muestran aunque falte equivalencia. Se excluyen registros cuya empresa o sucursal no coincide con la de su almacén. [Stock consolidado](../apps/inventory/group_stock_selectors.py) · [estimación operativa reutilizada](../apps/inventory/selectors.py)

El alta manual y la copia de movimientos usan un identificador de formulario firmado, válido durante 24 horas y asociado al usuario, sucursal y operación. La transacción reutiliza el borrador de un envío previo y conserva el identificador aunque se elimine el borrador. Los POST de formularios antiguos que llegan sin identificador conservan su comportamiento. La confirmación mantiene el bloqueo previo por movimiento. [Registro manual](../apps/inventory/services.py) · [formularios](../apps/inventory/views/operations.py)

## Alcance construido en M3

El alta local reutiliza `ProductForm`, el generador de SKU y los formularios de presentaciones, proveedores y precios de la empresa activa. Se puede registrar un producto exclusivo, elegir un maestro del catálogo o crear un maestro y su primer producto local en la misma transacción. Para un maestro existente, el formulario sugiere su nombre, descripción, modelo, código de barras y unidad canónica. El usuario decide el SKU y la configuración de la empresa. Las altas empiezan con existencias en cero y equivalencia pendiente de verificación. [Alta local](../apps/inventory/views/masters.py) · [servicios](../apps/inventory/group_catalog_services.py)

Desde la ficha del maestro, el selector muestra los destinos permitidos y conserva el control de empresa y sucursal al confirmar el alta. `create.company_groups.local_products` se exige explícitamente en ese destino, junto con lectura del catálogo y autorización para gestionar productos locales. Crear la ficha maestra también exige permiso de gestión del catálogo. La confirmación bloquea la empresa y el grupo, revalida las concesiones y comprueba si ya existe un producto local asociado. El usuario puede abrirlo si está activo o reactivar explícitamente un registro inactivo sin cambiar su UUID, SKU, precios o historial. [Ámbito](../apps/inventory/group_catalog_selectors.py) · [permiso M3](../apps/inventory/migrations/0028_group_product_incorporation_permission.py)

## Alcance construido en M2

`GroupProduct` pertenece a un solo grupo. Guarda los campos canónicos, una unidad global `Unit` y un SKU opcional normalizado con NFKC, recorte de extremos y mayúsculas. La base de datos protege la unicidad del SKU no vacío por grupo y de una firma descriptiva para altas canónicas idénticas. La marca del maestro es texto propio y las categorías siguen en los productos locales. [Modelo](../apps/inventory/models.py) · [normalización](../apps/inventory/group_matching.py)

El producto local guarda un vínculo opcional, un factor decimal positivo y la evidencia. Una unidad base local equivale a `group_factor` unidades canónicas. Un factor nulo significa pendiente de verificación. La restricción parcial permite como máximo un producto activo por empresa y maestro. Los servicios validan pertenencia y estado después de bloquear las empresas, el grupo, las concesiones relevantes y los productos, con el orden de empresa y categoría de `lock_product_company`. Contrastar esta validación con la política de reactivación, cambios de unidad y retiro de empresa antes de incorporar altas M3. [Servicios](../apps/inventory/group_catalog_services.py) · [guardas de escritura](../apps/inventory/product_codes.py) · [operación de M2](group-product-catalog.md)

## Alcance construido en M1

`Company.group` admite valores nulos. `CompanyGroup` y `UserCompanyGroupAccess` tienen UUID y marcas de tiempo. Un administrador de plataforma configura grupos y membresías en **Administración → Grupos empresariales** y asigna el grupo desde la lista de usuarios. Las altas y cambios de grupos, membresías y accesos generan entradas `AuditLog` con actor y valores anteriores y nuevos, también cuando se gestionan en Django Admin. El acceso se revoca desde la misma concesión y conserva su historial. [Modelos](../apps/companies/models.py) · [administración APUDIG](../apps/users/views/company_groups.py) · [auditoría compartida](../apps/companies/services.py)

El selector de empresa presenta los grupos activos con concesión explícita y al menos un contexto operativo activo. Entrar a un grupo elimina la empresa y sucursal operativas de la sesión. El espacio de grupo solo lista empresas y sucursales autorizadas por `read.company_groups.members`, con el alcance local vigente. El administrador de empresa conserva su autoridad local y necesita una concesión de grupo para acceder al espacio. `can_manage_catalog` queda disponible para M2. [Selector](../templates/web/select_company.html) · [espacio de grupo](../templates/web/company_group.html) · [alcance](../apps/companies/selectors.py) · [middlewares](../apps/companies/middleware.py)

Las rutas privadas de inventario y catálogo validan el contexto operativo y filtran existencias por almacenes de sucursales autorizadas. La API de usuarios filtra los accesos operativos por compañía, sucursal y concesión vigentes antes de listar o emitir un token de selección. El permiso `manage.inventory.warehouses` protege la escritura de almacenes y conserva la autoridad de administradores en su ámbito. [Base API](../apps/api/v1/base.py) · [inventario API](../apps/api/v1/inventory/views.py) · [roles](../apps/users/permissions.py) · [usuarios API](../apps/api/v1/users/views.py)

El catálogo público V1 tiene un contrato descriptivo. Solo devuelve productos activos de empresas activas listadas por UUID en `APUDIG_PUBLIC_CATALOG_COMPANY_IDS`, que empieza vacía. Indexa nombre y SKU para búsqueda y devuelve identidad, descripción, unidad, marca, categoría e imágenes. Los precios, listas, códigos de proveedor y existencias quedan en la API privada. La publicación habilita todos los productos activos elegibles de la empresa. Se debe confirmar el uso externo y revisar los datos descriptivos antes de incorporarla a la lista. [Configuración](../.env.example) · [catálogo API](../apps/api/v1/catalog/views.py) · [serializadores](../apps/api/v1/catalog/serializers.py)

El servicio de movimientos valida producto, sucursal, almacenes, ubicaciones y documentos de origen al crear, editar o aplicar un borrador. Los productos históricos sin empresa conservan el comportamiento legado para empresas independientes. La operación de una empresa agrupada exige productos con propietario identificado. [Servicios](../apps/inventory/services.py)

## Decisión recomendada

Mantener una base PostgreSQL y agregar un espacio de grupo con rutas MVT propias. El selector permite alternar entre empresa y grupo. Las pantallas de grupo consultan un alcance autorizado y las operaciones eligen explícitamente una única empresa y sucursal. Este enfoque aísla el cambio del POS, los JWT existentes y los flujos que ya consumen `active_company_id` y `active_store_id`. Queda disponible para empresas independientes el recorrido MVT actual.

La variante más sencilla y segura para el primer incremento consiste en añadir la FK opcional, un único modelo de acceso al grupo y su espacio de consulta, reutilizando los permisos por empresa. Un rol de grupo que concediera acceso a todas las empresas tendría menos pasos de configuración, pero perdería la granularidad por sucursal y exigiría replicar parte del sistema vigente. Una tabla genérica de membresías múltiples o un catálogo transaccional común aporta complejidad que el caso Tolentino no requiere.

## Modelos y relaciones

```mermaid
erDiagram
    COMPANY_GROUP o|--o{ COMPANY : agrupa
    COMPANY_GROUP ||--o{ USER_COMPANY_GROUP_ACCESS : autoriza
    USER ||--o{ USER_COMPANY_GROUP_ACCESS : recibe
    USER ||--o{ USER_COMPANY_ACCESS : selecciona
    COMPANY ||--o{ USER_COMPANY_ACCESS : delimita
    COMPANY ||--o{ STORE : opera
    STORE ||--o{ WAREHOUSE : contiene
    COMPANY_GROUP ||--o{ GROUP_PRODUCT : define
    GROUP_PRODUCT o|--o{ PRODUCT : identifica
    UNIT ||--o{ GROUP_PRODUCT : canonica
    COMPANY o|--o{ PRODUCT : posee
    PRODUCT ||--o{ PRODUCT_UNIT : convierte
    PRODUCT ||--o{ STOCK_BY_WAREHOUSE : mantiene
    WAREHOUSE ||--o{ STOCK_BY_WAREHOUSE : aloja
    COMPANY ||--o{ PURCHASE_DOCUMENT : compra
    STORE ||--o{ PURCHASE_DOCUMENT : registra
    PURCHASE_DOCUMENT ||--o{ PURCHASE_DOCUMENT_LINE : detalla
    PURCHASE_DOCUMENT ||--o{ PURCHASE_ATTACHMENT : acredita
    PRODUCT o|--o{ PURCHASE_DOCUMENT_LINE : identifica
    PURCHASE_DOCUMENT_LINE ||--o{ PRODUCT_REFERENCE_PRICE : origina
    PRODUCT ||--o{ PRODUCT_REFERENCE_PRICE : recibe
```

| Fase | Cambio propuesto | Invariante |
| --- | --- | --- |
| M1 | `companies.CompanyGroup` con UUID, `name`, `is_active` y marcas de tiempo mediante `TimeStampedModel`. `Company.group` nullable e indexada con `PROTECT`. El código de grupo puede esperar a que exista un consumidor. | Una empresa pertenece como máximo a un grupo. Todas las transacciones conservan su propietario y UUID actuales. |
| M1 | `companies.UserCompanyGroupAccess` con UUID, usuario, grupo, estado activo, permiso administrativo explícito sobre catálogo y marcas de tiempo. Unicidad usuario/grupo. Usar `AuditLog` con actor, valores previos y nuevos para cambios, revocaciones y membresías. | Acceder al grupo nunca concede acceso operativo local. Administración de membresías y otorgamiento de acceso de grupo reservados inicialmente al administrador de plataforma. |
| M2 | `inventory.GroupProduct` con UUID, grupo, estado, nombre, descripción, marca textual, modelo, características/medida, código de fabricante, código de barras, SKU maestro opcional y `Unit` canónica. Incorporar imágenes si el almacenamiento garantiza el alcance acordado. SKU maestro no vacío único por grupo, normalizado. Código de barras y de fabricante indexables como señales de coincidencia. | El maestro representa identidad y especificación canónica. El código de barras por sí solo no certifica identidad ni presentación. |
| M2 | `Product.group_product` nullable con `PROTECT`, índice para búsquedas y unicidad parcial `(company, group_product)` para productos activos vinculados. Equivalencia positiva y opcional de unidad base del producto a unidad maestra, revisada en el mismo servicio de vinculación. | Un vínculo válido exige empresa real, grupos coincidentes y maestro activo al vincular. Validar también reactivación y cambios de empresa, unidad o equivalencia. |
| M5 | `purchases.PurchaseAttachment` con UUID, FK al comprobante, tipo, clave privada, nombre original, tamaño, hash y actor/fecha. RUC receptor y estado de comprobación como datos locales opcionales al incorporar documentos originales. | El acceso al archivo deriva del comprobante y su filial. El hash sirve para detectar reenvíos de archivos, la identidad fiscal del comprobante se valida aparte. |
| M6 | `ProductReferencePrice` como registro histórico por producto destino y línea de compra origen, con actor, fecha, importe, moneda, unidad, criterio tributario, factor y tipo de cambio aplicados. Una publicación puede sustituir la referencia vigente dejando la anterior auditable. | Validar los permisos en origen y destino, la identidad maestra común y la vigencia del comprobante. Mantener un solo valor vigente por criterio acordado y publicar en transacción. |

Las FK y la unicidad parcial actúan en la base de datos. La pertenencia común cruza tablas. Aplicarla en un servicio transaccional y proteger las rutas de escritura de `Product`, `Company`, admin, importación, API y operaciones masivas. Mantener un orden común de bloqueo compatible con `lock_product_company` y el guardado de productos. Bloquear las empresas implicadas en orden estable antes de modificar sus vínculos; revalidar el estado tras el bloqueo. Evaluar un trigger PostgreSQL solo si se identifican escritores que precisen omitir el servicio. Un cambio de agrupación con vínculos activos o históricos exige cierre controlado de los vínculos y auditoría antes de reasignar la empresa. Desactivar conserva filas e historial y excluye de inmediato el ámbito de grupo.

## Contexto y matriz de permisos

En sesión, guardar un modo explícito y un UUID de grupo para rutas de grupo. Revalidar en cada petición autenticación, acceso explícito y actividad del grupo. Las rutas operativas mantienen su propio contexto autorizado. Si se conserva la última empresa como preferencia de navegación, una petición de grupo no puede usarla implícitamente como destino de escritura. Los tokens de empresa conservan su significado y requieren revalidación local en la API. Cualquier API de grupo tendrá autorización y ámbito explícitos propios.

El alcance de una función es la intersección de las empresas activas del grupo, las empresas a las que el usuario tiene acceso y las sucursales activas autorizadas con el permiso local correspondiente. Para objetos ligados a sucursal, generar pares `(company_id, store_id)` y aplicarlos juntos. La administración de catálogo de grupo puede leer su ficha canónica por concesión expresa. Toda evidencia proveniente de registros locales requiere permisos en su empresa de origen. Un permiso de sucursal conserva su alcance al usarlo sobre un selector de grupo.

| Acción | Requisito de grupo | Requisito local por empresa y sucursal cuando aplique |
| --- | --- | --- |
| Ver o seleccionar el grupo | Acceso activo explícito | Al menos un contexto operativo autorizado para entrar al espacio. |
| Stock consolidado y búsqueda por SKU local | Acceso activo | Acceso operativo y permiso explícito `read.company_groups.stock` en el ámbito de empresa o sucursal. |
| Compras y detalle de comprobante | Acceso activo | `read.company_groups.purchases` y `read.purchases.documents` en la empresa y sucursal del comprobante. |
| Importes, pagos y PDF de compras | Acceso activo | Permisos independientes de importes, pagos y PDF, junto con los dos permisos de lectura. Los originales de proveedor corresponden a M5b. |
| Ver histórico, precios o costos de otras empresas | Acceso activo | Permiso de lectura de histórico/precios por empresa de origen. Costos de inventario requieren su propia concesión. |
| Crear/editar catálogo maestro | Administración de catálogo concedida | La ficha canónica se edita en el grupo. Copiar datos locales exige lectura del origen. |
| Vincular productos existentes | Administración de catálogo concedida | Gestión de productos en cada empresa afectada. |
| Incorporar un producto en otra empresa | Acceso activo y lectura del maestro habilitada | Permiso explícito de incorporación y gestión de productos de la empresa destino. |
| Registrar compra centralizada | Acceso activo | Permiso de registro centralizado y permisos locales de creación/registro en empresa y sucursal compradora. Adjuntar, conciliar o pagar se autoriza por separado. |
| Publicar precio referencial | Acceso activo | Lectura del precio origen y permiso explícito de publicar referencias en destino. Lectura posterior de detalles de procedencia sometida a los permisos vigentes. |
| Ver ventas consolidadas | Acceso activo | Permiso explícito de ventas consolidadas y lectura de ventas por sucursal. Reservado para M9. |

Las capacidades de la tabla representan reglas, no nombres definitivos de permisos. Registrar los códigos explícitos en el catálogo existente y evaluar roles sin el fallback permisivo de módulos sin configurar. Probar que el administrador de empresa no obtiene autoridad sobre el grupo y que una asignación de grupo nunca amplía derechos de una sucursal. Para objetos fuera del alcance usar 404 y para acciones globales denegadas usar 403 según el contrato de la vista. Aplicar la misma política para listados, conteos, filtros, paginación, sugerencias, exportaciones, descargas y tareas en segundo plano. Revalidar en el POST y, para escrituras concurrentes, dentro de la transacción correspondiente.

## Catálogo, vinculación e incorporación

- La ficha maestra es la fuente de identidad compartida y descripción canónica. Las vistas de grupo muestran esa ficha. Las pantallas transaccionales muestran los datos del producto local. Al incorporar, copiar una vez la descripción autorizada que el operador acepte y solicitar marca/categoría de destino, presentación, SKU y configuración local. Un cambio en el maestro requiere una acción explícita y auditada para actualizar cualquier dato local. Las imágenes requieren una política de publicación, acceso y vida útil antes de reutilizar claves de almacenamiento.
- Proponer candidatos usando código de barras, fabricante, marca, modelo, medidas, unidad y similitud del nombre. El SKU es una señal débil entre empresas. Distinguir variantes y empaques. Un código de proveedor solo se compara con el mismo proveedor inequívocamente identificado. Toda alta o vinculación revisa los conflictos antes de confirmar. Para lotes, usar una previsualización paginada con identidad, evidencias y conflictos por fila, y revalidar permisos, versiones y relaciones al confirmar lotes acotados. Auditar vínculo previo y nuevo.
- Bloquear el destino, volver a consultar los vínculos existentes y reutilizar un producto activo enlazado. Si existe uno inactivo, ofrecer la reactivación autorizada del mismo UUID. Si hay varios inactivos históricos, exigir elección explícita antes de crear o reactivar. Para nuevas altas, el generador de la empresa puede producir el SKU o aceptar uno manual validado. El SKU maestro es una sugerencia opcional si cumple las reglas locales. Costos, precios y stock arrancan con configuración de la empresa compradora, con existencias iniciales en cero, sin crear stock en otras empresas. Los productos exclusivos mantienen el vínculo vacío.

## Inventario, compras y precios

- **Stock.** Buscar maestros por datos canónicos o por SKU, nombre y códigos de productos locales autorizados. Consultar los almacenes autorizados para los maestros encontrados con los filtros seleccionados. Los códigos y presentaciones de un producto no multiplican sus filas de existencias. Mostrar SKU local y maestro, empresa, sucursal, almacén y unidades. Calcular `cantidad_local × unidades_canónicas_por_base_local` con equivalencia verificada. Mantener visibles las líneas sin conversión. La estimación de disponibilidad actual usa ventas en borrador. Cualquier módulo futuro de reservas deberá definir su propia fuente de disponibilidad.
- **Compras.** Aplicar los filtros sobre documentos de empresas y sucursales autorizadas. Para filtrar por producto, maestro o SKU usar una subconsulta de existencia de líneas, evitando multiplicar importes o pagos. Seleccionar compradora y sucursal explícitas antes de construir los formularios y validar de nuevo al guardar. El proveedor, almacén, orden, recepción y producto deben pertenecer a la compradora. Las líneas libres siguen disponibles. Cuando haya XML o dato receptor verificado, cotejar el RUC con la compañía. Validar la identidad fiscal normalizada por compradora/emisor/tipo/serie/número. Introducir la clave adicional solo si el diagnóstico de duplicados demuestra que la vigente resulta insuficiente. Aceptar reintentos del mismo borrador con bloqueo e idempotencia.
- **Recepción y finanzas.** Desde grupo, la opción predeterminada registra el comprobante sin solicitar una entrada automática. Vincular entradas confirmadas previas y sus cantidades mediante conciliación. La creación de una recepción nueva es una operación explícita, local y autorizada. Conservar cuentas por pagar, cajas, pagos y ajustes de costo bajo la empresa compradora. En adjuntos validar tamaño y tipo, tratar XML como datos sin recursos externos, guardar en privado y autorizar también la descarga. Prever limpieza de archivos que queden huérfanos ante errores de persistencia.
- **Precios.** Mostrar originales y comparables con fecha, empresa, proveedor, documento, cantidad, presentación, moneda e impuestos. Normalizar con el factor de la línea, el tipo de cambio guardado y la equivalencia canónica aplicable a la presentación histórica. Si faltan datos, identificar el importe como no comparable. Etiquetar el criterio tributario y de descuentos, incluidos los descuentos globales excluidos si se conserva el criterio vigente. Distinguir último precio propio, referencia interempresa, costo valorizado y precio de venta. Un vínculo creado después de una compra permite consultar el historial del producto local enlazado, con su fecha de vinculación visible cuando sea relevante. Si una equivalencia cambia, no recalcular silenciosamente referencias publicadas.
- **Ventas y POS.** Mostrar disponibilidad grupal mediante una acción bajo demanda en ficha, buscador o venta/cotización/POS según el permiso. Las validaciones de disponibilidad para vender usan el almacén y el producto local. La consulta adicional solo se ejecuta cuando se solicita.
