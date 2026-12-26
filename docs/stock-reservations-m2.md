# M2 · Reservas firmes de inventario

Fecha: 2026-12-24. M1 aprobado; alcance exclusivo M2. No se habilita DEFERRED ni se inicia M3.

**Actualización posterior:** La emisión diferida se incorporó en M3 y se habilitó en Ventas en M5. El seguimiento por despacho y la política de retorno físico están documentados en [M5a y M5b](sales-delivery-tracking-m5b.md).

## Validación previa y línea base

Antes de implementar se revisaron el código de entrega inmediata, las relaciones `SalesDeliveryLine → MovementDetail`, el repositorio y el grafo de migraciones. Se repitieron las **26 pruebas específicas de M1 en PostgreSQL: todas correctas**. Se verificó la restricción `sales_m1_immediate_delivery_only`; permanece en el modelo, en los servicios, en los formularios y en el serializer POS.

La referencia de 804 pruebas de M1 tenía 100 fallos y 227 errores. Para no depender de resultados anteriores, se creó una copia local inmutable del estado recibido (`.venv/m2-baseline`) y se ejecutaron nuevamente los cuatro dominios: **806 pruebas, 100 fallos, 227 errores, ninguna omitida**. Las dos pruebas finales de concurrencia/migración histórica de M1 explican la diferencia de cantidad respecto de 804.

Se utilizaron exclusivamente PostgreSQL 18 local, host `127.0.0.1`, puerto `55439`, clúster descartable `.venv/delivery-pg` y bases `test_apudig_m2_*`. No se aplicaron migraciones a la base persistente de la aplicación ni a producción. No se leyeron ni modificaron datos reales de clientes.

## Modelo y autoridades

Se añade `inventory.StockReservation`, con UUID, línea comercial protegida, almacén protegido, cantidades base asignada/consumida/liberada, fechas y creador. Empresa, sucursal, producto y unidad se obtienen de las relaciones originales. La validación exige el almacén de la venta, la misma sucursal y empresa, y producto inventariable al asignar. El cambio de sucursal de un almacén con historial de reservas se rechaza en su validación de modelo.

Fórmulas únicas:

```text
active_quantity = allocated_quantity - consumed_quantity - released_quantity
committed = SUM(active_quantity positiva por producto/almacén)
available = physical - committed
```

El estado se deriva de cantidades: ACTIVE, CONSUMED, RELEASED o CLOSED (cierre con consumo y liberación combinados). No hay saldo reservado en `StockByWarehouse` ni columna mutable de estado.

Restricciones PostgreSQL: asignada positiva; consumida/liberada no negativas; suma de ambas no mayor que asignada; unicidad línea/almacén; claves foráneas protegidas. Los servicios y `clean()` validan contexto, inventariabilidad y límites comerciales, que no pueden expresarse mediante un CHECK entre tablas.

`StockReservation.save`, `delete` y las mutaciones de su queryset requieren el contexto privado de los servicios. El modelo no está registrado en administración ni tiene endpoints/formularios. Los administradores de saldos y movimientos pasan a consulta para impedir edición directa que evada la aplicación transaccional. Documentos y líneas con historial de reservas no se editan por administración; los servicios de borradores impiden reemplazar o eliminar esas líneas. Se mantienen los registros cerrados para auditoría.

La protección es de aplicación y de integridad SQL básica; SQL privilegiado o el uso deliberado de managers privados fuera de los servicios no son procedimientos operativos soportados. No se incorpora una excepción genérica para forzar stock reservado.

## Infraestructura interna

Servicios en `apps/inventory/reservation_services.py`:

| Servicio | Responsabilidad |
| --- | --- |
| `stock_availability` / `with_stock_availability` | Leer físico y compromiso firme en una misma consulta de saldos. |
| `active_reservations` / `reserved_quantity` | Fuente central de saldos activos. |
| `allocate_document` | Asignación completa y atómica de las líneas físicas de un documento nuevo preparado internamente. |
| `release_reservations` | Liberación parcial/total explícita, sin movimiento físico ni cancelación comercial. |
| `confirm_reserved_exit` | Consumir reservas propias y confirmar exactamente su salida física en una transacción. |
| `validate_stock_projection` | Comprobación única de precisión, cobertura de reservas y política negativa al aplicar stock. |

La asignación recibe explícitamente documento, empresa, sucursal, usuario, UUID de operación y motivo. Valida pertenencia de sucursal y `authorize.sales.documents` con los mecanismos actuales. Un rol con permiso de empresa no sustituye la membresía de sucursal. No se debilitaron los controles de contexto para hacer pasar fixtures.

**Crear/editar un borrador no asigna reservas.** La infraestructura interna puede prepararlo explícitamente en una transacción controlada para pruebas e integración futura; ningún punto de entrada de Ventas/POS llama al asignador. Un documento preparado de esa forma queda bloqueado para emisión inmediata y cancelación implícita mientras haya reservas activas. Si el ensayo interno ya produjo una salida, tampoco se cancela como si fuera un borrador vacío: requiere conciliación. La integración que asigne al confirmar una venta DEFERRED corresponde a M3, dentro de la misma transacción comercial y antes de publicar el estado emitido. No se ofrece este estado intermedio como flujo operativo independiente.

No se admiten históricos, documentos ya entregados, notas financieras, reservas parcialmente cubiertas ni reservas negativas. La primera asignación cubre todas las líneas elegibles o revierte todo. Una segunda asignación con otra clave se rechaza para evitar duplicar capacidad; una reasignación posterior al cierre necesita diseño específico en M3.

La liberación no cambia estado, cantidades vendidas ni obligación de entrega. No genera entradas o salidas. No se ha implementado la anulación completa de ventas diferidas.

El consumo no es una operación suelta: requiere un movimiento nuevo EXIT/SALE del mismo documento, almacén y sucursal. Valida cada reserva contra su línea y exige que el consumo sumado por producto coincida exactamente con los detalles físicos. Así varias líneas comerciales pueden seguir compartiendo el detalle agregado de M1. Solo se descuenta la reserva explícitamente autorizada; las restantes continúan protegidas. La salida y el consumo se confirman o revierten juntos. Un movimiento previamente confirmado no admite un segundo consumo.

## Idempotencia y auditoría

Cada operación exige UUID y motivo. Bajo bloqueo del documento se utiliza un UUID determinista en `AuditLog` para identificar documento/solicitud. Repetir la misma solicitud no modifica cantidades ni movimientos; cambiar acción, cantidades, motivo o movimiento con la misma clave falla. Una repetición de asignación devuelve las mismas reservas con sus saldos actuales, sin recrearlas aunque ya se hayan liberado.

La auditoría registra acción, documento, reserva, cantidades anteriores/nuevas (asignada, consumida, liberada y activa), delta, usuario, fecha automática, motivo y movimiento cuando existe. Un fallo de auditoría revierte también la operación. No se elimina historia confirmada ni se reabre una reserva por devolución.

El UUID del actor se conserva también en los metadatos para mantener su referencia histórica si la cuenta se elimina conforme al comportamiento SET_NULL existente. El creador nullable no impide que otro usuario autorizado libere posteriormente la reserva; esta condición está cubierta por una prueba específica.

## Aplicación y matriz de protección

La validación definitiva ocurre en `confirm_movement` y los escritores comunes de saldo, no al registrar un borrador. Se agrupan productos repetidos antes de aplicar sus deltas para evitar validaciones parciales y redondeos intermedios.

| Operación | Ruta y protección |
| --- | --- |
| Venta inmediata M1 | Servicio de entrega → confirmación de salida → proyección común. Respeta reservas ajenas aunque el físico alcance. |
| Checkout POS | Misma salida de M1; un rechazo revierte comprobante, transacción y pagos de ese checkout. |
| Salida manual | Se vuelve a evaluar al confirmar; una reserva creada después del borrador queda protegida. |
| Transferencia | El origen utiliza el mismo guard; el destino no se incrementa si falla la salida. Se conservan transferencias dentro de una sucursal, como exigía el alcance previo. |
| Anulación/devolución física de compra | `cancel_purchase_document` / `cancel_purchase_receipt` → salida inversa → guard común. La compra no se marca cancelada si no puede salir el stock. |
| Reversión de entrada | Su salida se rechaza si deja compromisos sin cobertura. |
| Ajuste negativo | Se comprueba el conteo proyectado antes de escribir detalles/saldo. No se liberan reservas. Un producto repetido en el mismo ajuste se rechaza por ambigüedad. |
| Entrada o devolución de venta | Incrementa físico sin crear/reabrir reservas. Permite reparar parcialmente un saldo negativo previo cuando no lo reduce más. |
| Cantidad negativa en un escritor existente | Si reduce el saldo, recibe el mismo control de cobertura y negativos; no es una vía alternativa. |
| Administración directa | Saldos/movimientos solo consulta, reservas sin registro administrativo y mutaciones ordinarias del modelo bloqueadas. |
| Eliminación de producto/almacén/documento | Se conservan protecciones existentes y las FK PROTECT de reservas; no se elimina un historial para liberar capacidad. |

La revisión de escritores identificó la aplicación de stock en `_update_stock_bulk` y en los ajustes de `_apply_existing_movement_stock`; ambos pasan por `validate_stock_projection`. No se localizaron otros escritores operativos de cantidad fuera de estas rutas, salvo administración directa, que quedó restringida. Los constructores de saldo de M1 y reservas solo crean cero cuando falta la fila; no representan una entrada física.

Ejemplo: físico 100, reservado 30, disponible 70. Una salida ordinaria de 80 falla. Una entrega controlada de su propia reserva de 10 produce físico 90 y reservado 20; disponible sigue en 70.

## Negativos e incidencias

Sin reservas activas se conserva la configuración de negativos de almacén/empresa. Con reservas, una reducción ordinaria no puede dejar el físico por debajo del compromiso que permanece después del consumo autorizado. Una entrada que mejora un saldo insuficiente no se bloquea por no repararlo todavía en su totalidad.

Un faltante incompatible genera `ReservationConflict`, con los UUID de reservas afectadas, y deja el movimiento en borrador. La vista existente de confirmación muestra el mensaje de incidencia. No se cambian cantidades comerciales, no se libera capacidad y no se simula una devolución.

Procedimiento propuesto de conciliación: verificar conteo y movimientos; identificar documentos afectados; obtener autorización del responsable comercial/inventario; decidir reposición física real o liberación explícita con motivo mediante servicio; conservar la obligación comercial pendiente y la auditoría; reintentar un movimiento correcto. No hay botón de bypass ni permiso genérico de excepción. Un expediente persistente de incidencias, tareas y autorizaciones diferenciadas requiere una funcionalidad posterior separada.

## Bloqueos y concurrencia

Protocolo:

1. Documento comercial/origen cuando existe. En emisión M1 se mantiene el bloqueo de serie; en compras se conservan sus bloqueos de empresa/orden.
2. Sucursal `Store` como ancla estable, también si falta la fila de stock.
3. Movimiento, cuando se confirma/edita/elimina uno existente.
4. Saldos por producto en orden determinista.
5. Reservas seleccionadas en orden determinista para su mutación.

La sucursal ya se usaba para numerar movimientos en M1. Todos los escritores operativos de saldos y las reservas respetan esa ancla. La confirmación recarga el alcance y rechaza un cambio concurrente de contexto en vez de añadir bloqueos desordenados. Las transferencias validan primero que ambos almacenes sean distintos y de la sucursal.

En compras se adelantó el ancla a la toma de movimientos originales. Las recepciones bloquean su documento/orden sin bloquear accidentalmente el almacén por un JOIN; la cancelación toma la orden antes de la sucursal. Esto evita invertir el protocolo al revertir una entrada. No se añadieron bloqueos de caja/bancos al servicio de reservas.

Se trata de serialización por sucursal, deliberadamente conservadora para el MVP. Conviene medir tiempos con documentos largos antes de M3. PostgreSQL, conexiones independientes y barreras verifican competencia real entre asignaciones, venta, transferencia y primera creación de saldo; SQLite no se considera evidencia de esos bloqueos.

## Precisión

La línea comercial y la reserva conservan seis decimales base; el físico sigue en tres. No se amplían campos de inventario.

En M2 cada asignación, liberación y consumo **por reserva/línea** debe ser exactamente representable con tres decimales físicos. De este modo cualquier saldo remanente es despachable sin un redondeo futuro. Esto es más restrictivo que la salida inmediata agregada de M1: dos líneas de 0.0005 pueden salir juntas como 0.001 en M1, pero no pueden reservarse individualmente en M2. Se rechazan íntegramente; no se reparten redondeos ni se oculta un remanente imposible. M3 debe mostrar esa validación antes de confirmar.

Se usa el factor congelado de la línea, no el catálogo actual. Productos repetidos generan reservas separadas y su suma se compara contra disponibilidad del mismo producto/almacén. El guard físico valida el delta acumulado antes de guardar una sola actualización por producto, evitando redondeos sucesivos.

## Lecturas, grupos y contratos

`stock_commitments` obtiene saldos de reservas y los proyecta como `committed_quantity` sobre las líneas para los consumidores existentes. `draft_stock_demand` mantiene la consulta de borradores separada. No se suman ambos como compromiso firme.

El reporte local usa físico y reservado en una misma sentencia. La consulta grupal une físico, firme y demanda en una sentencia; la exclusión firmada del borrador editado solo afecta demanda, nunca reservas. Se mantienen permisos actuales y consolidación por maestro/factor acreditado. Sin equivalencia verificada se conserva la fila local y se excluye del subtotal canónico. Un SKU idéntico en otra empresa no participa sin vínculo explícito.

Las pruebas demuestran A = 300/50/250 y B = 100/30/70; el grupo resulta 400/80/320. Esto no autoriza movimientos entre empresas ni asignaciones desde el consolidado.

| Interfaz/campo | Contrato M2 |
| --- | --- |
| Reportes local/grupal: `committed` / Comprometido | **Cambio explícito aprobado:** ahora suma reservas firmes activas, ya no borradores. |
| Reportes: `available` | Físico menos compromiso firme. |
| `draft_demand` | Dato nuevo, informativo y separado; no limita una venta. |
| API de stock por almacén: `stock` | Conserva cantidad física. Añade `committed`, `available`, `draft_demand` como cadenas decimales. |
| Detalle comercial POS: `warehouses[].quantity` | Conserva físico. Añade las tres magnitudes separadas; el diálogo las etiqueta. |
| API privada inventario: `stock_by_warehouse[].quantity` | Conserva físico. Añade `committed` y `available`; las anotaciones evitan lecturas repetidas por fila. |
| Catálogo público: `stock_total`, `stock_by_warehouse[].quantity` | Conservan contrato físico anterior y tipos existentes. No se reinterpretan como promesa de disponibilidad ni se modifica Next.js. |
| Dashboard físico, kardex y valoración | Conservan sus métricas físicas y fuentes. No se descuenta una reserva del costo o del saldo físico. |

Los campos nuevos son aditivos. Clientes que necesiten disponibilidad deben consumirla explícitamente; no se cambió silenciosamente `stock` a disponible. Las exportaciones identifican el compromiso firme y añaden demanda de borradores; no duplican productos vendidos. Se actualizó el componente existente del modal de stock y sus versiones de caché, sin crear flujos de entrega ni pantallas de reservas.

Se conserva la variable configurable `POS_STATIC_VERSION` del POS; su valor predeterminado y el ejemplo seguro de `.env.example` se actualizan a `20261224-m2`. No se modifica `.env`. Si el despliegue ya define esa variable, debe cambiarla al publicar los estáticos; no se sustituye la variable por una versión fija en el template. Las inclusiones del componente común de almacenes también actualizan su etiqueta de caché.

## Migración y despliegue posterior

Nueva migración única: `inventory.0034_stockreservation`, dependiente de `inventory.0033_group_movement_permission`, `sales.0021_salesdelivery_salesdeliveryline_and_more` y el usuario intercambiable. La 0021 aprobada de M1 se mantuvo byte por byte. No se modificaron migraciones anteriores.

No hay `RunPython`, backfill, transformación de borradores ni escritura sobre saldos existentes. Se adapta únicamente el objetivo de la prueba histórica de M1 para retroceder también inventario antes de sales 0021: la nueva dependencia hace necesario ese orden. La prueba sigue verificando que migrar no invente entregas ni reconfirme una salida histórica. También se ejecuta la migración de familias/categorías con el grafo actual.

Orden seguro propuesto, **no ejecutado sobre la aplicación**: copia de seguridad y mantenimiento; aplicar dependencias M1 y la migración M2; desplegar todos los workers con el guard y los lectores nuevos; publicar estáticos/versiones; verificar tabla vacía y saldos intactos; ejecutar comprobaciones autorizadas. No mezclar workers antiguos que ignoren reservas con workers nuevos capaces de asignarlas.

No volver a código M1 mientras haya reservas activas. La reversión exige conciliación explícita y auditable previa, sin borrar historia. Una reversión de esquema solo se ensaya con tablas vacías en un entorno descartable. Históricos ambiguos siguen bloqueados para nuevos despachos; el comando de auditoría M1 permanece de lectura.

## Incidencias previas y validación

Clasificación de las 327 incidencias de la referencia nueva M1:

| Causa/síntoma | Cantidad | Relación y tratamiento M2 |
| --- | ---: | --- |
| Tipos documentales no habilitados por sucursal | 217 | Rechazos de política; no se elimina la allowlist. Se corrigen fixtures puntuales de reporte local/grupal y carrera POS para que alcancen el comportamiento de stock que deben verificar. |
| Respuestas HTTP 403/302 | 36 | Contexto, pertenencia o permisos de los fixtures. Se prueba además un usuario real sin superpoderes: permiso de empresa y asignación de sucursal son necesarios; no se flexibiliza autorización. |
| Objetos inexistentes consultados tras preparación/solicitudes | 26 | Síntoma de preparación/ciclo no completado; revisar el paso previo por caso, no generar datos de producción para resolverlo. |
| Otras aserciones | 34 | Vistas, precios, búsquedas y contratos anteriores; se conservan como incidencias separadas. |
| Claves/respuestas no esperadas | 14 | 8 KeyError, 4 AttributeError, 1 TypeError y 1 IndexError; principalmente flujos HTTP y fixtures. |

Por dominio: Ventas 119, Compras 109, POS 59 e Inventario 40. La lista completa con identificador y excepción está en `.venv/m2-preexisting-causes.json` y los JSON de línea base. Estos síntomas no equivalen a 327 defectos independientes de reservas. Los servicios centrales de stock no presentaban fallos de reglas en esa referencia; M2 los vuelve a probar junto con rutas nuevas y transacciones reales.

Bloqueantes abordados: fixture de stock local/grupal que no alcanzaba validación de existencias; fixture de carrera POS que rechazaba ambos comprobantes antes de competir; pertenencia de sucursal ausente en la prueba nueva de autorización; orden de bloqueos de reversiones de compras; compatibilidad de los mensajes existentes de insuficiencia/sucursal. Las correcciones de fixture conservan las aserciones de negocio y ahora ejercitan las rutas reales. No se cambiaron pruebas para aceptar una operación insegura.

Se ejecutan pruebas específicas de asignación completa, insuficiencia, liberación, consumo atómico, reserva ajena, reenvío, ventas/checkout POS, transferencia, salida manual, reversión/cancelación real de compra, ajuste/incidencia, negativos, unidades congeladas, producto repetido, precisión, aislamiento, grupos/equivalencia pendiente, demanda, históricos, permisos, administración, fallo de auditoría y DEFERRED bloqueado. Las pruebas de concurrencia usan PostgreSQL y conexiones independientes.

| Ejecución PostgreSQL | Pruebas | Fallos | Errores | Omitidas |
| --- | ---: | ---: | ---: | ---: |
| M1 repetido antes de implementar | 26 | 0 | 0 | 0 |
| Línea base nueva de cuatro dominios | 806 | 100 | 227 | 0 |
| Aceptación ampliada: reservas, M1, grupos, catálogo y migración de familias | 91 | 0 | 0 | 0 |
| Comando estándar: reservas/M1/servicios de stock/carrera POS | 74 | 0 | 0 | 0 |
| Verificación de POS/configuración de estáticos, reservas y carrera POS | 38 | 0 | 0 | 0 |
| Migración adicional: borrador existente sin reservas automáticas | 1 | 0 | 0 | 0 |
| Módulo definitivo de reservas con `manage.py test` | 39 | 0 | 0 | 0 |
| Regresión final de cuatro dominios | 845 | 98 | 226 | 0 |

La regresión final contiene los 39 casos nuevos de reservas, incluida la migración sin backfill, la liberación tras eliminar la cuenta creadora y el rechazo de cancelar como vacío un borrador interno que ya tiene salida física. No hay identificadores nuevos de fallo/error ni causas nuevas frente a la referencia M1. Se resolvieron tres incidencias que impedían ejercitar el stock en sus fixtures: demanda de borrador en el reporte local, estimación operativa grupal y dos cajas POS sobre la última unidad.

Se normalizaron los nombres de pruebas renombradas por el cambio de semántica aprobado. En cuatro fallos antiguos de búsquedas/escáner POS cambió el texto completo de JavaScript incluido por unittest; la cadena esperada ausente y la causa siguen siendo las mismas. No se cuentan esas diferencias de cuerpo como causas nuevas. Durante el desarrollo se detectaron y corrigieron dos mensajes de compatibilidad y el uso accidental de una versión fija de estáticos: el template final conserva `pos_static_version`, y su comprobación pasa sin modificar la prueba.

`check`, `makemigrations --check --dry-run`, `git diff --check` y las verificaciones de sintaxis de ambos JavaScript modificados pasaron. La prueba Node existente de consulta grupal da 4 correctas y 1 fallo; el mismo fallo (`querySelectorAll` ausente en su doble de prueba POS) se reprodujo con el estado M1 inmutable. No se alteró esa prueba ni la lógica de búsqueda/escáner para ocultarlo.

Evidencia local, excluida del repositorio: `.venv/m2-baseline-results.json`, `m2-final-verified-results.json`, `m2-final-comparison.json`, `m2-final-verified-pg.log`, `m2-module-verified-pg.log`, `m2-complete-focus-results.json`, `m2-standard-final-pg.log`, `m2-cache-verify-pg.log`, `m2-migration-pg.log` y los logs Node actual/referencia. El runner de comparación solo cambia almacenamiento estático/hash de pruebas y nombre de la base descartable; los 74 casos estándar, la migración adicional y el módulo definitivo de 39 casos se ejecutaron también con `manage.py test`.

Todas las ejecuciones de base de datos utilizaron bases de pruebas descartables en PostgreSQL local, creadas y eliminadas por Django. El clúster exclusivo de pruebas quedó detenido al finalizar. No se aplicaron migraciones sobre la base persistente de la aplicación ni sobre producción.

Los 98 fallos y 226 errores previos restantes impiden considerar verde todo el repositorio y deben mantenerse como deuda separada. Las rutas esenciales de M2 pasan sus pruebas focalizadas; no se detectó un bloqueante nuevo de reservas. M2 queda técnicamente completo para revisión. Este resultado no implica aprobación del usuario para despliegue ni avance a M3.

## Archivos y siguientes hitos

Nuevos: modelo/migración 0034, `reservation_access.py`, `reservation_services.py`, `tests/test_reservations.py` y este documento. Modificados: servicios/modelos/administración/selectores de inventario, selectores grupales, reportes y consultas de stock; protección del historial en servicios/administración de ventas; protocolo de reversiones de compras; lecturas de API inventario/POS; componente de stock, textos/estáticos y fixtures relevantes. Los modelos de entrega M1 y la relación varias líneas → un detalle agregado se conservan.

M0 y M1 aprobados. M2 se presenta para revisión con infraestructura interna y sin activación de DEFERRED. M3 sigue pendiente de aprobación: debe integrar reserva completa y emisión diferida en una misma transacción, validar el protocolo y la política por línea, crear entrega/consumo juntos y adaptar anulaciones, sin habilitar solo una parte del flujo. M4–M7 continúan pendientes: parciales, interfaz operativa, reportes/notificaciones de entregas e integración/piloto final. No se implementan GRE, reservas manuales, reprogramaciones ni constancias en este hito.
