# M1 · Emisión y entrega inmediata

Registro histórico de M1, junto con el [diagnóstico M0](sales-deliveries-reservations-audit.md) y los hitos posteriores enlazados a continuación.

**Actualización de alcance:** La implementación de reservas se documenta en [Reservas firmes M2](stock-reservations-m2.md). La emisión diferida y la entrega completa mediante servicios internos se documentan en [M3](sales-deliveries-m3.md). Los formularios y el POS todavía no ofrecen DEFERRED. Los documentos posteriores prevalecen sobre las limitaciones históricas descritas en el registro de M1.

## Alcance y ajuste del trabajo anterior

La instrucción detallada de aprobación limita la implementación a la separación interna entre emisión y entrega inmediata. Se retiró el trabajo anticipado de reservas, DEFERRED operativo, entregas manuales/parciales, reprogramación, pantallas y menú. Una copia de los cambios anteriores se conserva localmente en `.venv/m1-before.zip`, sin activarlos ni incluirlos en el alcance de M1.

**M1 no modifica los compromisos de borradores, la disponibilidad local/grupal ni los servicios generales de inventario.** La transición de esos cálculos y la protección integral de reservas corresponden a M2. No existe modelo `StockReservation`, ni migración de inventario nueva, ni saldo reservado añadido a `StockByWarehouse` en este cambio.

POS mantiene únicamente inmediata. Se conservan los formularios, templates, menú, reportes y contratos financieros existentes. No se modifica Next.js ni se expone una API de entregas.

## Validación previa nueva

Antes de modificar código para este encargo se completaron dos ejecuciones nuevas de Ventas, POS, Inventario y Compras en PostgreSQL 18 descartable:

| Línea base | Ejecutadas | Fallos | Errores | Omitidas |
| --- | ---: | ---: | ---: | ---: |
| Estado recibido, con el trabajo amplio del turno anterior | 805 | 99 | 227 | 0 |
| Código `HEAD`, referencia del comportamiento anterior a entregas | 780 | 100 | 227 | 0 |

No se reutilizaron cifras de las revisiones anteriores. Los resultados nuevos están en `.venv/m1-before-results.json`, `.venv/m1-head-results.json` y sus logs `m1-before-pg.log`/`m1-head-pg.log`. La referencia `HEAD` se ejecutó desde una extracción local, sin cambiar la rama ni el índice del repositorio.

Se inspeccionó el grafo de migraciones y, exclusivamente en modo lectura, la tabla `django_migrations` del SQLite local. No tenía aplicadas las migraciones logísticas preparadas anteriormente. Las migraciones amplias retiradas solo se habían usado en bases descartables durante este trabajo. No se ejecutó `migrate` sobre la base persistente de la aplicación, no se usaron bases de producción y no se modificaron datos reales.

La validación utiliza `config.settings_test_postgres`, host `127.0.0.1`, puerto `55439`, clúster local `.venv/delivery-pg` y bases `test_apudig_m1_*`. El runner local usa almacenamiento estático sencillo y hash de contraseña rápido únicamente en el proceso de pruebas; el comando estándar del módulo nuevo también se ejecuta por separado. No se usan credenciales de base de datos de la aplicación.

## Flujo de una venta inmediata

1. `create_sales_document_draft` conserva el registro comercial y correlativo habituales y marca el nuevo documento como gestionado por M1.
2. `issue_sales_document`, dentro de `transaction.atomic`, bloquea el documento y la serie, conserva las validaciones documentales y rechaza modalidades diferentes de IMMEDIATE.
3. Se comprueba que el borrador no contenga ya evidencia de salida/entrega. Se fija por línea si el producto requiere entrega física. La unidad, factor y cantidad base congelados de la venta se conservan.
4. El documento pasa a ISSUED dentro de la transacción aún no confirmada y se invoca el único servicio de ejecución física: `deliver_immediate_sale`.
5. Si hay inventario habilitado y líneas físicas elegibles, el servicio valida contexto, cantidades y stock, registra **un movimiento de salida**, lo confirma, crea **una entrega confirmada** y vincula cada línea física comercial con su detalle de movimiento.
6. Se completa la auditoría de entrega/emisión y la transacción comercial. Un error incluso después de aplicar stock revierte la emisión, el movimiento, el saldo y la entrega. No se registra ningún pago desde el servicio de entrega.

No se exige otro paso al vendedor. El código de operación de `Movement` identifica la entrega; no se añade numeración independiente ni constancia visible en M1.

`_register_sale_inventory_exit`, `_inventory_lines_for_document` y `_validate_stock_for_sale` se conservan como delegados de compatibilidad. No contienen una segunda creación de salidas. La ejecución física está en `apps/sales/delivery_services.py` y reutiliza los normalizadores y servicios de inventario actuales.

## Modelos y migración aditiva

| Modelo | Incorporación M1 |
| --- | --- |
| `SalesDocument` | `delivery_mode`, predeterminado IMMEDIATE, y `logistics_managed`, falso para filas históricas. |
| `SalesDocumentLine` | `requires_delivery`, nullable para históricos y fijado al emitir nuevas operaciones. No hay cantidades canceladas ni reservas en M1. |
| `SalesDelivery` | UUID, comprobante protegido, almacén protegido, movimiento OneToOne protegido, estado CONFIRMED, fecha efectiva, usuario y UUID de idempotencia. |
| `SalesDeliveryLine` | Entrega, línea comercial original y detalle de movimiento protegidos; cantidades comercial/base Decimal. |

Empresa, sucursal, producto, unidad y conversión se obtienen de las relaciones existentes; no se duplican como nuevas autoridades. El almacén de la entrega se conserva mediante FK protegida para impedir perder la ubicación física histórica por una eliminación posterior del almacén.

Migración: `apps/sales/migrations/0021_salesdelivery_salesdeliveryline_and_more.py`. Dependencias:

- `sales.0020_group_sales_permissions`.
- `inventory.0019_movement_sales_document`, donde ya existe la relación con el comprobante; no depende de las migraciones posteriores de familias/grupos porque M1 no necesita esos cambios.
- La dependencia intercambiable del modelo de usuario configurado.

No hay `RunPython` de backfill, eliminación de modelos existentes ni recálculo de stock/pagos. Las restricciones aseguran modo IMMEDIATE en M1, entrega confirmada, clave única por documento, movimiento único por entrega, línea comercial única por entrega y cantidades positivas. La relación documento → entregas es de uno a muchos para no fijar permanentemente una sola salida en el modelo; las operaciones parciales siguen sin habilitarse.

## Idempotencia, bloqueos y contexto

El UUID de la entrega inmediata deriva de forma determinista del UUID del comprobante. Bajo bloqueo del documento, una repetición del servicio devuelve la entrega existente, sin otra salida. Repetir emisión mantiene el rechazo anterior de documentos no DRAFT, sin nuevos efectos.

Orden relevante de la emisión: documento → serie → sucursal (`Store`) → saldos por producto → nuevo movimiento/detalles. Se toma la sucursal antes de los saldos porque `Movement.save` ya utiliza esa misma sucursal para numerar operaciones; así se evita invertir ese orden al introducir la entrega. También sirve de ancla cuando falta una fila producto/almacén. El servicio no añade bloqueos de caja, bancos ni transacciones POS; conserva el envoltorio financiero existente.

Los permisos siguen en los puntos de entrada actuales de Ventas/POS, cuyas autoridades son diferentes. No se introduce una exigencia de permiso de ventas que impida operar a un cajero POS legítimo. El servicio es interno, no tiene endpoint manual y valida que productos y almacén correspondan al comprobante; admite empresa/sucursal esperadas para verificar alcance en llamadas internas. Las vistas de emisión mantienen su control de acceso y se prueba el rechazo HTTP de un usuario sin permiso.

DEFERRED está deshabilitado en creación, edición y emisión por validación de servicio, y no puede persistirse mediante ORM por la restricción SQL de M1. El formulario no tiene selector de modalidad; un POST que intente inyectarla se rechaza. El serializer POS rechaza expresamente un payload DEFERRED sin incorporar otro campo o flujo visual.

## Cantidades y conversiones

Se agrupa por producto para conservar el movimiento actual, pero se registra una fila de entrega por cada línea comercial. Dos líneas del mismo producto pueden apuntar al mismo detalle agregado sin perder sus cantidades ni su procedencia.

La cantidad base se comprueba contra cantidad comercial × factor congelado, con la precisión base existente de seis decimales. No se consulta nuevamente la equivalencia comercial que pudiera haberse modificado en el catálogo.

El saldo físico conserva tres decimales. La cantidad **acumulada por producto en la operación** debe ser exactamente representable con tres decimales; de lo contrario se rechaza antes de aplicar stock, sin redondeo silencioso. Por ejemplo, dos líneas de 0.0005 unidades base pueden sumar una salida física exacta de 0.001; una sola línea de 0.0005 no puede descontarse sin pérdida y se rechaza. Se verifica además que el normalizador no reinterprete la cantidad base por un cambio de configuración de unidad base.

Esta es una validación explícita adicional, relevante para cantidades antiguamente susceptibles de redondeo implícito. Antes de aplicar M1 en un entorno operativo deben revisarse las presentaciones/fracciones reales. M2 deberá reutilizar la misma política para reservas y entregas acumuladas.

## Estados, anulaciones, devoluciones y consolidación

`delivery_summary` centraliza el estado logístico sin modificar el estado general del comprobante ni el resumen financiero. Los históricos quedan REVIEW_REQUIRED. Un documento físico con inventario desactivado también requiere revisión; no se declara automáticamente sin obligación. Los documentos compuestos solo consideran líneas físicas elegibles.

Las facturas consolidadas se identifican por `SalesDocumentSource`; el movimiento y entrega permanecen en sus tickets originales. Notas financieras vinculadas no crean otra entrega. El flujo existente de consolidación sigue usando inventario desactivado y no se modifica.

La anulación de una inmediata conserva la entrada inversa existente y su resultado financiero, sin eliminar la entrega confirmada. Se mantienen `void_sales_document`, su helper de reversión y `void_pos_transaction`. M1 solo genera una salida original por operación; **antes de habilitar varias entregas en M2–M4 se deberá adaptar la orquestación de anulación**, que aún conserva el contrato de reversión inmediata anterior. No se implementa cancelación de saldo parcial.

La devolución POS de una línea física M1 se limita a lo entregado acumulado menos devoluciones completadas. Las ventas históricas mantienen el cálculo anterior compatible. Se conserva la creación de nota de crédito, reembolso y movimiento inverso de POS; ninguna devolución crea otra entrega ni reabre una obligación. No se cambian las reglas contables, tributarias, de efectivo o bancos.

## Históricos y reversión

No se crean entregas sobre ventas emitidas anteriores ni se reconfirman sus movimientos. `logistics_managed=False` identifica filas previas, y el nuevo servicio rechaza despacharlas. El selector no presume entrega por el valor predeterminado IMMEDIATE.

Un borrador previo solo entra en el flujo actual por una **emisión explícita**, no por una reconstrucción automática. Si contiene evidencia de movimientos/entregas asociados, se rechaza para conciliación. Sin esa evidencia conserva la posibilidad de emisión comercial normal; la nueva operación se registra íntegramente en M1.

Comando de auditoría exclusivamente de lectura:

```powershell
python manage.py audit_sales_deliveries --company UUID_EMPRESA
```

Emite clasificaciones por documento, cantidades e identificadores de movimientos, sin datos identificativos del cliente ni opción de aplicar backfill. Coincidencia de salida no certifica recepción física y requiere revisar devoluciones. Productos repetidos, cantidades incompatibles y documentos con inventario desactivado no se resuelven arbitrariamente. No se modifica el físico ni los pagos.

No se aplicaron migraciones sobre la base persistente. Para un piloto: copia de seguridad, migrar solo el entorno autorizado y ejecutar auditoría de lectura. Si se revierte código tras nuevas inmediatas, conservar el esquema aditivo y sus registros históricos; no eliminar entregas confirmadas como mecanismo de rollback. Cualquier reversión de esquema debe ensayarse primero en una copia descartable. El backfill requiere un hito posterior y aprobación específica.

## Archivos involucrados

- Modificados: `apps/sales/models.py`, `services.py`, `forms.py`; `apps/pos/services.py`; `apps/api/v1/pos/serializers.py`.
- Nuevos: `apps/sales/delivery_services.py`, `delivery_selectors.py`, `management/commands/audit_sales_deliveries.py`, migración 0021 y `tests/test_deliveries.py`.
- Documentación: diagnóstico M0 y esta guía.
- Sin cambios finales: templates, JavaScript, navegación, queries de inventario/grupos, modelos de inventario, compras y reportes de vendidos. Tampoco se modifican pruebas existentes para ocultar fallos anteriores.

## Pruebas y aceptación

El módulo específico cubre venta inmediata, crédito, efectivo/transferencia, pagos no duplicados, reenvío, rollback posterior a la salida, producto repetido, servicios/documentos mixtos, consolidación, anulación comercial/POS, devolución y nota de crédito, históricos, permisos/empresa, modo deshabilitado, stock de borradores, conversiones congeladas, fracciones, auditoría de lectura y reportes de vendidos. Las pruebas PostgreSQL de concurrencia cubren emisión repetida y dos series diferentes compitiendo por las últimas existencias.

Comandos de comprobación:

```powershell
python manage.py check --settings=config.settings_test
python manage.py makemigrations --check --dry-run --settings=config.settings_test
python manage.py test apps.sales.tests.test_deliveries --settings=config.settings_test_postgres --noinput
python manage.py test apps.sales apps.pos apps.inventory apps.purchases --settings=config.settings_test_postgres --noinput
```

El comando estándar del módulo nuevo no requiere el runner auxiliar. Este último solo facilita la comparación reproducible de los cuatro dominios y registra identificadores/causas de incidencias en JSON.

Resultados finales:

| Verificación | Ejecutadas | Fallos | Errores | Omitidas |
| --- | ---: | ---: | ---: | ---: |
| Aceptación M1, grupos y migración de familias | 29 | 0 | 0 | 0 |
| Módulo M1 con comando estándar, incluyendo las dos pruebas finales de concurrencia y migración histórica | 26 | 0 | 0 | 0 |
| Regresión completa de los cuatro dominios con M1 | 804 | 100 | 227 | 0 |

La regresión de 804 casos se compara con los 780 de HEAD: **ningún identificador de fallo/error nuevo, ningún identificador retirado y ninguna causa terminal diferente**, normalizando UUID variables. Incluyó 24 pruebas nuevas; las dos comprobaciones adicionales finales se ejecutaron además con el módulo estándar de 26 casos. `check`, detección de migraciones faltantes y `git diff --check` pasaron.

Los resultados están en `.venv/m1-verified-results.json`, `.venv/m1-comparison.txt`, `.venv/m1-acceptance-final-results.json`, `.venv/m1-standard-verified-pg.log` y sus logs de regresión. Una primera ampliación tuvo un error en un fixture nuevo de reporte, por omitir sus fechas obligatorias; se corrigió y se repitieron aceptación y regresión. No se modificó el reporte para hacer pasar esa prueba.

Respecto del estado recibido (99 fallos), reaparece el fallo de la prueba operativa grupal que esperaba stock insuficiente sin habilitar el tipo de comprobante en su fixture original. Ya estaba presente en la referencia HEAD recién ejecutada; se retiró el arreglo de prueba anticipado con el resto del trabajo de M2, sin modificar esa funcionalidad en M1. Los demás errores existentes incluyen configuración documental y permisos. El repositorio completo **no está verde**: no se presentan estas incidencias previas como resueltas ni como autorización para desplegar.

M1 queda técnicamente completado para revisión: no se detectan regresiones atribuibles al cambio en las ejecuciones comparadas. Permanece pendiente la aprobación de este resultado y de la política explícita de precisión antes de iniciar M2. No se aplicaron migraciones en la base de la aplicación ni se ejecutaron backfills.

El clúster PostgreSQL descartable se detuvo al finalizar la validación.

## Plan actualizado M0–M7

| Hito | Estado / condición |
| --- | --- |
| M0 | Cerrado. Diagnóstico y decisiones de arquitectura revisados. |
| M1 | Cerrado. Emisión y entrega inmediata verificadas. |
| M2 | Cerrado. Reservas, demanda separada y protección de egresos verificadas. |
| M3 | Cerrado. Emisión diferida y despacho contra reserva verificados. |
| M4 | Cerrado. Parciales e historial verificados. La anulación conserva salidas y libera el saldo. |
| M5a | Validación de interfaz y flujos, con corrección de la reposición automática. |
| M5b | Seguimiento por despacho y recepción manual aprobados. [Resultados y capturas](sales-delivery-tracking-m5b.md). |
| M6 | Control de entregas, Excel y avisos. [Operación y validación](sales-delivery-reports-m6.md). |
| M7 | Auditoría y validación local. [Estado vigente, piloto y condiciones de salida](sales-delivery-release-m7.md). |

## M5 · Registro histórico de operación en ventas

La migración sales 0023 añade fecha prevista y observaciones. La venta diferida activa el control de inventario y exige almacén en el formulario. La bandeja Ventas → Entregas usa la empresa y sucursal activas, con filtros de almacén, fecha prevista, atrasos y los filtros comerciales del listado. El detalle incluye el historial y permite imprimir una constancia por despacho.

El usuario con permisos de lectura y autorización puede reprogramar una entrega pendiente o registrar cantidades por línea. Los campos vacíos se omiten. La confirmación usa una clave UUID y la reprogramación registra ambas fechas en auditoría.

Pasaron 84 pruebas en PostgreSQL descartable, incluidas las de reservas, entregas, concurrencia POS y ciclo HTTP. Se verificaron el esquema y la sintaxis JavaScript. La migración se probó en bases descartables.
