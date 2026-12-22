# Plan de implementación de grupos empresariales

La [integración de navegación grupal](group-navigation.md) organiza las herramientas existentes en sus módulos, incorpora el cambio de contexto superior y habilita listas de consulta de ventas y movimientos. Sus dos migraciones añaden permisos sin asignaciones automáticas ni cambios a tablas comerciales. La guía detalla los límites y criterios de aceptación de esta ampliación.

M0 concluyó con el [diagnóstico del repositorio](company-groups-audit.md) y la [arquitectura](company-groups-architecture.md). M1 implementó los grupos opcionales, su administración y el aislamiento operativo. M2 incorporó el catálogo maestro y la vinculación controlada en Django MVT. M3 habilitó el alta y reactivación de productos locales desde el catálogo maestro. M4 incorporó la consulta y exportación de stock consolidado. M5a añadió la [consulta y exportación de compras del grupo](group-purchases.md).

## Configuración y validación de M1

1. Aplicar `companies/0016_companygroup_company_group_usercompanygroupaccess` y `companies/0017_group_member_permission` sobre una copia autorizada. La primera es aditiva y conserva las empresas con grupo vacío. La segunda registra los códigos `read.company_groups.members` y `manage.inventory.warehouses` sin asignar roles automáticamente. [0016](../apps/companies/migrations/0016_companygroup_company_group_usercompanygroupaccess.py) · [0017](../apps/companies/migrations/0017_group_member_permission.py)
2. El inicio de **Administración** reúne los accesos a Usuarios, Empresas, Grupos empresariales y Configuración. El administrador de plataforma crea el grupo en **Grupos empresariales** y puede asignar una empresa independiente desde **Empresas → Asignar grupo** o desde el grupo. Luego abre **Usuarios**, busca a la persona y usa **Grupos** para asignar o revocar el acceso. La ficha indica si falta acceso a una empresa o sucursal. Los roles locales y los accesos operativos se gestionan en la ficha del usuario. Verificar con una cuenta de sucursal, un administrador de empresa y una cuenta sin concesión.
3. Antes de activar empresas piloto, revisar productos sin propietario, movimientos históricos inconsistentes e integraciones que usen el catálogo público heredado. Confirmar la compatibilidad de los consumidores externos con el contrato descriptivo, o migrar los consumidores autorizados a la API privada. Ningún UUID real del piloto se cargó durante la implementación.
4. Para revertir operativamente, desactivar el grupo o sus concesiones. Para una reversión de esquema respaldar las membresías, grupos y concesiones antes de ejecutar la migración inversa de `0016`, que elimina los datos nuevos de agrupación. `0017` conserva el catálogo de permisos al revertirse para preservar cualquier asignación que se haya hecho. Los datos operativos se mantienen bajo sus claves de empresa y sucursal.

### Archivos de M1

| Área | Archivos |
| --- | --- |
| Empresas y grupo | `apps/companies/{admin,middleware,models,selectors,services,urls,views}.py`, `apps/companies/migrations/0016_*`, `apps/companies/migrations/0017_*` |
| Administración y contexto MVT | `apps/users/permissions.py`, `apps/users/views/admin.py`, `templates/web/select_company.html`, `templates/web/company_group.html` |
| API V1 | `apps/api/v1/base.py`, `catalog/{serializers,views}.py`, `inventory/{serializers,views}.py`, `users/{helpers,views}.py` dentro de `apps/api/v1/` |
| Operaciones de inventario | `apps/inventory/services.py` |
| Configuración del catálogo público | `config/settings.py`, `.env.example` |
| Pruebas | `apps/companies/tests/test_company_groups.py`, `apps/inventory/tests/{test_catalog_api,test_product_list_details,test_services}.py` |
| Documentación | `docs/company-groups-{audit,architecture,implementation-plan}.md` |

### Resultados de M1

| Verificación | Resultado |
| --- | --- |
| `manage.py test apps.companies.tests.test_company_groups --settings=config.settings_test --noinput` | 10 pruebas correctas con la configuración estándar del proyecto y estáticos aislados dentro de la clase de pruebas. Cubre grupo opcional, permisos independientes, cambio de contexto, exportación operativa vacía desde grupo, revocación, desactivación y auditoría. |
| Suites dirigidas de empresas, usuarios, catálogo, productos y servicios locales | 139 correctas en SQLite. 151 correctas en PostgreSQL 18.1 desechable, incluidas las 12 de concurrencia de códigos, categorías, ventas e inventario POS. |
| Suites completas con los ajustes en memoria de M0 | SQLite: 825 descubiertas, 815 contabilizadas, 10 omisiones, 70 fallos y 25 errores. PostgreSQL: 825 ejecutadas, 68 fallos y 31 errores. |
| Comparación con M0 | Cinco casos de catálogo quedaron actualizados al contrato V1 y pasan. SQLite conserva 95 incidencias por identificador. PostgreSQL conserva 98 y mostró además un fallo de arqueo que se reprodujo tanto en `a70de29` como en M1 al simular el cambio de minuto entre el envío del formulario y el registro. [Caso de prueba](../apps/treasury/tests/test_cash_safe_counts.py) · [corte de arqueo](../apps/treasury/services.py) |
| Migraciones e integridad | `manage.py check`, `makemigrations --check --dry-run` y `git diff --check` correctos. Un ensayo en SQLite en memoria aplicó y revirtió M1 sobre una empresa sintética, conservando UUID y RUC. PostgreSQL aplicó las migraciones en cada base de pruebas desechable. |
| JavaScript | 31 pruebas correctas. |

Los criterios de M1 se verificaron con datos de prueba. El espacio de grupo exige una concesión explícita y permisos en la empresa y sucursal, y mantiene aisladas las empresas independientes. Una transferencia interempresa se rechaza antes de aplicar existencias. La activación del piloto depende de revisar datos y consumidores externos en una copia autorizada. Las suites completas aún contienen incidencias anteriores a M1 y se deben conservar como referencia para la siguiente fase.

## Secuencia y criterios de aceptación

| Fase | Entrega | Criterio de aceptación |
| --- | --- | --- |
| M1a · Fundamentos | `CompanyGroup`, FK opcional, acceso explícito, administración de plataforma, selector MVT, política estricta por acción y auditoría. Añadir primero el esquema compatible y luego las rutas. | Sin asignaciones, las empresas siguen operando como hoy. Miembros de grupos distintos, empresas independientes y usuarios sin permiso quedan fuera. Desactivar grupo, empresa, sucursal o concesión invalida el ámbito en la siguiente petición. |
| M1b · Aislamiento previo al piloto | Verificar contratos y consumidores de las APIs existentes, fijar el alcance de los catálogos públicos, revisar los endpoints privados, y añadir la validación compartida de empresa/sucursal/almacén/producto en servicios de movimientos. Comparar con la base de pruebas de M0. | Los endpoints de operación, búsqueda, detalle, exportación y modificación rechazan objetos fuera de alcance. Una inconsistencia de movimiento no modifica existencias. Mantener el contrato público expresamente aprobado, con una lista de datos publicables. La activación del piloto depende de esta fase. |
| M2 · Maestro y vinculación | Maestro opcional, enlace y equivalencia auditados, coincidencias y conflictos en pantalla de revisión. Primero confirmar individualmente. Activar la confirmación por lotes tras validar la calidad del piloto. | Un mismo SKU puede producir candidatos distintos. Un mismo producto con SKU distintos puede vincularse previa confirmación. Conservar UUID e historia. Rechazar grupos cruzados y vínculos activos duplicados. |
| M3 · Altas e incorporación | Integrar decisiones en `ProductForm` y la vista de alta. Buscar, crear maestro cuando corresponda, incorporar en el destino o conservar producto exclusivo. Reutilizar el generador y permisos locales. | Los escenarios A–E quedan cubiertos. Reintentos y altas concurrentes resuelven el UUID local correcto. Respetar reactivación, conflictos de SKU y productos ya operados. Existencias iniciales cero, precios/costos configurados localmente. |
| M4 · Stock de grupo | Consulta y exportación sobre `StockByWarehouse`, por maestro, SKU local, nombre y códigos, con equivalencias y permisos por sucursal. Mostrar el detalle por almacén. Incorporar protección frente a reenvío en altas manuales de movimientos mediante una clave de solicitud local donde las pruebas muestren duplicados. | El ejemplo Tolentino suma 515 unidades con los cuatro almacenes autorizados. Una vista parcial suma solo los almacenes concedidos. Varias unidades o códigos relacionados no multiplican filas. Unidades incompatibles quedan visibles fuera del subtotal. Entradas/salidas siguen aplicándose a la empresa correspondiente y una confirmación repetida aplica stock una vez. |
| M5a · Compras de grupo en lectura | Listado separado con el mismo alcance para filtros, paginación y detalle. Filtros por compradora, proveedor, producto/maestro/SKU, fecha, serie/número y estados de documento y pago. | Cada lista local devuelve su actividad. El consolidado devuelve solo documentos autorizados y ninguna repetición por líneas o recibos. Las referencias a comprobantes ajenos no se resuelven fuera de alcance. |
| M5b · Registro centralizado y adjuntos | Elegir compradora y sucursal explícitas. Reutilizar formularios y servicios locales con líneas libres y conciliación de entradas. Añadir adjuntos privados y comprobación de RUC receptor. | Una factura se guarda una vez en su empresa real. Un reenvío o duplicado concurrente no duplica comprobante, stock, archivos o pasivos. Una recepción previa o parcial se conserva y solo se concilia lo permitido. Permisos independientes para registro, adjuntos y finanzas. |
| M6 · Historial y referencias | Primero consulta comparativa, luego publicación explícita de referencias persistentes con procedencia por línea. Aprovechar el reporte de cinco cambios. | Importes originales visibles junto con importes comparables en unidades, moneda e impuestos coherentes. Documentos accesibles según permiso. Publicar, revocar o sustituir una referencia deja trazabilidad y conserva los costos y precios transaccionales locales. |
| M7 · Venta, cotización y POS | Consulta informativa de stock de grupo bajo demanda. Empezar por ficha de producto y validar desempeño antes de integrar los demás accesos. | Un usuario autorizado distingue stock local del grupal. La venta conserva empresa, producto, precio, almacén, caja y cliente locales. El flujo habitual conserva su presupuesto de consultas y los contratos de POS. |
| M8 · Operaciones interempresa | Diseño conceptual, con aprobación independiente. | Acordar documentación comercial, tributación, valoración, devoluciones y conciliación antes de cualquier implementación. |
| M9 · Reportes gerenciales | Diseñar consolidación de ventas, compras, inventarios e indicadores. | Definir permisos, moneda, impuestos y tratamiento de operaciones interempresa antes de publicar totales. |

### Aceptación de M2

El catálogo maestro, la revisión de candidatos, las confirmaciones contra maestros nuevos o existentes, las correcciones y el historial están disponibles en el contexto MVT de grupo. Las pruebas cubren permisos parciales y revocados, UUID ajenos, duplicidad, reactivación, diferencias de presentación y conservación del SKU, costo, stock y relaciones históricas. Se ensayó el retiro de empresa después de desvincular. Queda pendiente el piloto con RUC y datos productivos revisados en una copia autorizada. [Prueba manual, archivos y resultados](group-product-catalog.md)

### Configuración y prueba manual de M3

1. Aplicar `inventory/0028_group_product_incorporation_permission` en la base correspondiente y conceder `create.company_groups.local_products` al rol en la empresa o sucursal de destino. El operador también necesita la concesión de grupo, lectura de catálogo y autorización local de mantenimiento de productos. Otorgar gestión del catálogo y `can_manage_catalog` a quienes deban crear maestros. [Migración](../apps/inventory/migrations/0028_group_product_incorporation_permission.py)
2. Desde la empresa activa, abrir **Productos → Nuevo producto → Buscar en el catálogo del grupo**. También se puede entrar por **Catálogo maestro → ficha del maestro → Elegir empresa para incorporar**. Revisar el destino, elegir un SKU manual o automático y registrar las unidades y precios locales. La prueba debe confirmar que las otras empresas conservan su stock y sus datos.
3. Repetir la selección del mismo maestro. Si el producto local está activo, abrir su ficha desde el aviso. Si está inactivo, seleccionar el registro y pulsar **Reactivar**. Comparar UUID y SKU antes y después. Los formularios enviados en paralelo resuelven un único producto local. La reactivación se registra con la auditoría del vínculo.
4. En el alta normal, marcar **Crear también un maestro de grupo** cuando proceda. El maestro se crea y vincula en la misma transacción, con la descripción y unidad base seleccionadas en el alta. Sin esa opción, un alta iniciada fuera del selector de maestros crea un producto exclusivo. Para una empresa independiente, realizar el alta por su flujo habitual.

La migración solo registra el permiso y conserva sus asignaciones al revertirse. El esquema de M2 ya contiene los datos de vinculación. La verificación posterior de una equivalencia sigue disponible desde la ficha del vínculo de M2. Para el piloto, revisar los permisos de destino y los SKU sugeridos antes de incorporar productos reales. [Pruebas de M3](../apps/inventory/tests/test_group_incorporation.py)

| Verificación de M3 | Resultado |
| --- | --- |
| Pruebas dirigidas | SQLite, 82 correctas y 11 omitidas. PostgreSQL 18.1, 93 correctas, incluida la incorporación concurrente. |
| Suite completa de SQLite | 861 casos descubiertos, 847 contabilizados y 14 omisiones. Los 70 fallos y 25 errores coinciden por identificador y clasificación con M2. |
| Suite completa de PostgreSQL | 861 ejecutadas. Los 67 fallos y 31 errores coinciden por identificador y clasificación con M2. |
| Migración y chequeos | `0028` aplicada en los perfiles de pruebas y reversión ensayada en SQLite en memoria. `check`, `makemigrations --check --dry-run` y `git diff --check` correctos. 31 pruebas JavaScript correctas. |

Las suites completas usaron los mismos ajustes en memoria de M0 a M2. La regresión detectada en la convención de acciones de la lista de usuarios se corrigió conservando el botón **Grupos** visible junto al menú. Las pruebas finales de tablas y las suites completas se volvieron a ejecutar con esa corrección.

M5a se puede preparar tras M1b en paralelo con el diseño de M2–M4. Inicialmente puede filtrar por producto/SKU local. El filtro por maestro incorpora la dependencia de M2. M5b reutiliza M3 para incorporar un producto ausente en la compradora. Esta división permite validar una consulta útil antes de habilitar escrituras de grupo.

### Configuración y aceptación de M4

1. Aplicar `python manage.py migrate`. En inventario, `0029_manualmovementsubmission` crea el registro de identificadores de altas manuales y `0030_group_stock_permission` registra el permiso de lectura. Ambas migraciones son incrementales y conservan los movimientos y existencias previos.
2. En **Administración → Usuarios → Grupos**, asignar el grupo al usuario. En **Roles → Permisos**, asignar `read.company_groups.stock` al rol aplicable. Verificar las asignaciones de empresa o sucursal en la ficha de usuario. Para una concesión parcial, usar un rol de sucursal y las sucursales permitidas.
3. Abrir el selector de contexto, elegir el grupo y pulsar **Stock consolidado**. Probar búsqueda por nombre, SKU maestro o local, código de barras, fabricante o código de proveedor. Filtrar por empresa, sucursal o almacén. El Excel incluye resumen y detalle por almacén para toda la selección filtrada.
4. Verificar 515 unidades canónicas en cuatro almacenes autorizados con el conjunto de prueba de Tolentino. Comprobar un subtotal menor con un rol de sucursal y comprobar que el Excel y los filtros respeten ese alcance. Comparar cantidades físicas, comprometidas y disponibles con las fuentes locales. Revisar equivalencias pendientes antes de usar el subtotal como total del grupo.

Las pruebas de grupos, administración, catálogo, incorporación, stock y movimientos manuales descubrieron 54 casos. Pasaron los 54 en PostgreSQL y 49 en SQLite, con cinco casos de concurrencia reservados a PostgreSQL. Se verificaron los 515 del ejemplo, el subtotal por sucursal, el descarte de almacenes y empresas inactivos, el Excel acotado, los compromisos del borrador y las cantidades locales pendientes de equivalencia. Las pruebas operativas verificaron entradas, salidas, ajustes y transferencias locales, el rechazo de una transferencia interempresa y la aplicación única del movimiento bajo reenvíos y confirmaciones simultáneos. `check` y `makemigrations --check --dry-run` terminaron sin observaciones.

Las suites completas descubrieron 869 casos por motor. SQLite contabilizó 854 ejecutados, 15 omisiones, 70 fallos y 25 errores. PostgreSQL ejecutó los 869, con 67 fallos y 31 errores. Los casos con fallo o error conservan el mismo identificador y clasificación de la línea base de M3 en ambos motores.

El piloto requiere confirmar RUC y accesos, revisar los consumidores de la API v1 y decidir el tratamiento de datos huérfanos en una copia autorizada.

### Configuración y aceptación de M5a

M5a añadió un listado y detalle MVT de solo lectura, búsqueda por maestro y SKU local, exportación de toda la selección y representación privada en PDF. `purchases/0018_group_purchase_permissions` registra permisos explícitos de lectura consolidada, importes, pagos y PDF. Los subtotales incluyen únicamente los comprobantes registrados ordinarios con importes autorizados por moneda. El próximo bloque es M5b, registro centralizado y adjuntos. [Instrucciones, límites y pruebas de M5a](group-purchases.md)

### Configuración y aceptación de M5b

Las migraciones `purchases/0019` y `purchases/0020` incorporan la modalidad, el receptor, la clave fiscal, los originales y sus permisos. M5b añade la escritura centralizada con propiedad local y conserva la consulta de M5a. La configuración, los criterios de aceptación y la prueba manual están en la [guía de registro](group-purchase-registration.md) y el [manual de originales privados](purchase-attachments.md).

### Configuración y aceptación de M6

El espacio del grupo incluye **Historial de precios** con consulta por maestro, últimos cinco cambios efectivos y publicación de referencias mediante permisos explícitos. `inventory/0031` crea el registro de referencias y `0032` registra dos permisos. La publicación conserva los importes originales y desvincula la referencia de los valores transaccionales del destino. [Reglas, permisos y prueba manual](group-purchase-prices.md)

### Configuración y aceptación de M7

**Consultar stock del grupo** se integra bajo demanda en la ficha, el listado, cotizaciones, ventas y POS web. Mantiene el contexto local y reutiliza el permiso y los selectores de M4. La revisión adicional comprobó que los subtotales indiquen equivalencias pendientes y que un cambio de selección descarte los resultados presentados sin iniciar consultas automáticas. La documentación explica la prueba visual, la separación de unidades y el tratamiento del borrador en edición. [Guía de M7](group-stock-sales-pos.md)

## Estrategia de migración y protección de datos

1. Ensayar migraciones incrementales en PostgreSQL desechable y luego en una copia autorizada. Identificar las empresas piloto por RUC exacto. Medir productos sin compañía, desajustes entre producto y almacén, inactivos con stock, SKU y códigos repetidos, variantes de presentación, comprobantes con posibles duplicados fiscales, datos de recepciones y accesos huérfanos. Reportar discrepancias con UUID y sin modificar filas.
2. Crear tablas pequeñas y FK nullable sin backfill automático. Revisar tiempo de bloqueo y tamaño de índices sobre la copia. Si el volumen exige índices concurrentes, planificar la operación PostgreSQL y su migración aparte. Validar restricciones y planes de consulta con datos representativos. Conservar los UUID y comparar conteos, sumas de stock y relaciones históricas por empresa antes y después.
3. Cargar el grupo piloto de forma explícita por RUC confirmado y asignar accesos mínimos por usuario, compañía y sucursal. Kumo y otras empresas independientes conservan grupo vacío. Vincular un conjunto pequeño de productos por decisión humana con evidencia y equivalencia aprobadas. Verificar producto, documentos, costos, pagos y balances antes de ampliar el conjunto.
4. Desactivar la entrada al grupo o revocar el acceso es la reversión operativa inicial. Mantener el esquema aditivo durante una vuelta a la versión anterior compatible. Conservar auditorías y exportar la relación de vínculos antes de cualquier reversión de datos. Tras escrituras nuevas, ensayar la reversión con respaldo y validar los conteos por propietario y el acceso a adjuntos. Los documentos, pagos y entradas válidos permanecen como operaciones locales y sus correcciones se hacen mediante los flujos locales de reversión. Coordinar cambios de BD con limpieza o retención de archivos privados.
5. Para retirar una empresa del grupo en M2, preparar el informe de vínculos y desvincular tanto activos como inactivos con motivo y usuario autorizados mientras sus permisos sigan operativos. Luego revocar el alcance y cambiar la membresía. Si la empresa ya está inactiva, efectuar la revisión en una ventana controlada con reactivación autorizada antes del retiro. Para cambiar de grupo se confirma de nuevo cualquier correspondencia de catálogo. [Procedimiento y reversión](group-product-catalog.md#retiro-de-una-empresa-y-reversión)

## Casos de prueba obligatorios

| Fase | Casos y evidencias esperadas |
| --- | --- |
| M1 | Usar un grupo con Mega, Ferretol y FT, otro grupo, Kumo, dos sucursales de una misma empresa y usuarios con permisos distintos. Cubrir sesión, JWT, roles de plataforma/empresa/sucursal, accesos revocados, UUID de otro grupo, empresa o sucursal, y manipulación de destinos en formularios, API, búsqueda, exportación y reportes. Verificar permisos independientes de ver y escribir. |
| M2–M3 | Mismo SKU y mismo artículo, SKU distintos y mismo artículo, mismo SKU y distinto artículo, cambio de medida y de presentación, exclusivos y productos sin vínculo. Probar inactivos, reactivaciones que compiten, reenvío de lote, altas concurrentes para el mismo maestro y alta automática simultánea con SKU manual. Comparar UUID, claves foráneas, líneas históricas y existencias previas. |
| M4 | Validar la suma 515 y subconjuntos por permiso. Cubrir cajas, unidades y metros, bases aparentemente iguales con presentaciones distintas, unidades incompatibles o sin factor, productos con múltiples unidades/códigos y múltiples almacenes, e inventario en empresa inactiva. Ejecutar entradas, salidas, ajustes, transferencias legítimas y rechazo de transferencias interempresa en formulario y servicio. Cubrir confirmación y reenvío concurrentes. |
| M5 | Verificar compras locales y consolidado con sus filtros, empresa y almacén receptores, RUC coincidente/discordante/ausente, proveedor ajeno, líneas libres e incorporación autorizada. Reproducir doble alta legítima en empresas distintas, duplicado fiscal en la misma empresa, archivo repetido, descarga sin acceso, recepción previa/parcial y conciliaciones concurrentes. Confirmar pasivos y pagos en la empresa real. |
| M6 | Historial registrado, cinco cambios efectivos y fechas, moneda, unidad, IGV, descuentos, original accesible por permiso y vigencia del vínculo. Probar publicación concurrente, precio de referencia sin permiso, fuente anulada o revocada, cambio de empresa de grupo y estabilidad de costo real, precio propio y venta. |
| M7–M9 | Regresión de presupuestos/cotizaciones, venta, POS, cobros, devoluciones, cierres, documentos, compras e inventario. Comprobar que un intento de venta que solo tiene saldo en otra empresa sigue sin disponibilidad local y que la consulta opcional no añade consultas al flujo sin solicitarla. Para M8–M9 definir pruebas de conciliación y reportes cuando se apruebe el alcance. |

Tras cada fase ejecutar pruebas afectadas y suite completa con `config.settings_test`, y los casos de transacción, restricciones y concurrencia con `config.settings_test_postgres` sobre un clúster local desechable. Comparar identificadores de casos y causas con la línea base de M0, no solo totales. Registrar diferencias de configuración y entorno. Repetir `manage.py check` y `makemigrations --check --dry-run` con el perfil de pruebas. Probar los flujos MVT con usuarios de distintos alcances. En la copia autorizada, validar planes de ejecución, ausencia de N+1 y el tamaño de lotes/archivos antes del piloto.

## Operaciones interempresa futuras

El flujo conceptual de M8 comienza con una solicitud con origen, destino, producto maestro y productos locales, cantidades y responsable. Tras la aprobación se reserva en el origen, se despacha con una salida local y la cantidad pendiente queda en tránsito. El destino registra recepciones parciales o totales como entradas locales, con las referencias comerciales y documentos acordados. Un identificador de operación vincula las dos partes y permite conciliar despachado, recibido, devuelto y pendiente. Cada paso usa idempotencia, permisos propios, trazabilidad y compensaciones cuando existan anulaciones o devoluciones. La transferencia ordinaria conserva su alcance actual. Las reglas fiscales, de precios interempresa y financieras requieren decisión previa independiente.
