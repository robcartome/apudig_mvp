# Revisión de cobertura de entregas y logística

La revisión posterior a M7 encontró cuatro brechas operativas reproducibles. Las cuatro se corrigieron y se verificaron con ventas sintéticas. Sigue vigente el **NO-GO** para producción por los controles de salida pendientes. Los hallazgos a continuación describen la versión anterior.

## Correcciones y operación

1. Cuando el transporte está desactivado y la venta tenía reparto previsto, la persona autorizada debe confirmar expresamente el recojo en tienda. Los despachos previos conservan sus estados. Una solicitud sin confirmación mantiene el bloqueo.
2. La bandeja determina si hubo despacho con el historial completo. Los filtros de fecha, atraso y método se aplican a la obligación pendiente o al envío según corresponda.
3. El reporte de incidencias identifica la anulación en tránsito. `sync_notifications` genera un aviso por envío, independiente del vencimiento. El fallo y el retorno siguen su flujo habitual. Solo el retorno físico confirmado genera la entrada.
4. El reporte de incidencias muestra el faltante en unidad base. En el detalle, **Recuperar reserva** exige permiso de lectura y autorización de ventas, acceso a la sucursal y motivo. El servicio comprueba la asignación original, el consumo, la cobertura disponible y el almacén. Recupera únicamente el saldo liberado, registra valores anteriores y posteriores en `AuditLog` y conserva el mismo registro. Los casos sin asignación original o con inconsistencias requieren revisión. La recuperación conserva el físico, los pagos y los movimientos.

La recuperación usa una transacción y los bloqueos de documento, sucursal, reserva y stock. La repetición de la clave con el mismo motivo es idempotente. Cambiar el motivo con la misma clave produce un rechazo. Una anulación concurrente deja el saldo comprometido en cero. La operación carece de cambios de esquema.

## Cobertura

| Área | Evidencia |
| --- | --- |
| Emisión, caja y almacén | Ventas inmediatas y diferidas, pagos parciales y transferencia, reserva completa, despacho por línea y consumo de reserva. El POS admite entrega inmediata con recojo. |
| Seguimiento | Recojo, reparto propio, transporte externo, recepción, fallo, reprogramación, reintento y retorno completo. La recepción requiere evidencia y los reintentos conservan la salida. |
| Inventario y acceso | Compromisos por almacén, aislamiento por empresa y sucursal, consolidación por equivalencia verificada y permisos. |
| Control | Bandeja, detalle, constancia, cinco vistas de reporte, Excel, comando de avisos y auditoría de lectura. |

## Hallazgos originales reproducidos

### 1. Recojo bloqueado después de desactivar el transporte · Alta

Emitir una venta diferida de 10 con transporte externo. Despachar 4 y desactivar `sales_delivery_enabled`. En el detalle, confirmar las 6 restantes. El formulario oculta el método y el servicio usa el transporte original. La solicitud se rechaza y quedan 6 reservadas. El servicio sí acepta el recojo explícito de las 6. El stock pasa de 96 físicos, 6 comprometidos y 90 disponibles a 90, 0 y 90.

Intervienen `templates/sales/partials/delivery.html`, `apps/sales/views/documents.py` y `apps/sales/delivery_services.py`. La prueba de aceptación debe permitir elegir recojo explícitamente sin habilitar nuevos envíos ni cambiar el historial. Mantener la validación de transporte en el servidor.

### 2. Fecha prevista cambia el estado del filtro · Media

Emitir 10 unidades con fecha prevista de despacho dentro de dos días. Entregar 4 mediante recojo. El resumen indica parcial. En Ventas → Entregas seleccionar esa misma fecha y filtrar por estado. El documento aparece en Pendiente de despacho y desaparece de Despacho parcial.

En `apps/sales/delivery_selectors.py`, `pending_deliveries` filtra los envíos por fecha prevista de recepción antes de comprobar si existe un despacho. El recojo carece de esa fecha. La aceptación debe determinar el estado con todo el historial y aplicar la fecha pertinente a cada obligación. Repetir con atraso y método de entrega.

### 3. Anulación con mercadería en tránsito · Alta

Despachar 10 por transporte externo y anular la venta antes de confirmar la recepción. El envío permanece en tránsito. La auditoría identifica `VOID_IN_TRANSIT` y la bandeja conserva el envío. El reporte de incidencias devuelve cero filas y la sincronización genera cero avisos si falta la fecha prevista. La recepción queda bloqueada. El flujo de fallo y retorno sigue disponible.

Revisar `apps/sales/delivery_reports.py`, `notification_providers.py` y `management/commands/audit_sales_deliveries.py`. La aceptación debe identificar la incidencia desde la anulación, conservar la salida y exigir evidencia física para cualquier entrada. La ausencia de fecha debe impedir alertas de vencimiento.

### 4. Obligación sin cobertura y sin vía de recuperación · Alta

Emitir 10 unidades diferidas. Simular una liberación autorizada de las 10 mediante `release_reservations`. El reporte de pendientes muestra una línea y el de incidencias devuelve cero. El detalle bloquea el despacho. La auditoría reconoce `UNCOVERED_PENDING`. El servicio de asignación exige un borrador y rechaza una segunda asignación.

Revisar `apps/inventory/reservation_services.py`, `apps/sales/delivery_selectors.py` y `delivery_reports.py`. La aceptación debe identificar la falta de cobertura y definir una conciliación autorizada con trazabilidad y validación de stock. Mientras se define, conservar el bloqueo de despacho. Evitar emitir otra venta o crear movimientos para compensar.

## Validación y límites

La batería focalizada de PostgreSQL 18 aprobó 142 de 142 pruebas. Incluye cinco casos adicionales y la ampliación de la prueba de reserva liberada. La verificación HTTP de SQLite aprobó 15 de 15. Django y el control de migraciones pasaron. Los conjuntos se solapan. Las pruebas de corrección están en `apps/sales/tests/test_delivery_reports.py` y `apps/sales/tests/test_tracking.py`.

La regresión ampliada se inició antes de incorporar los cinco casos adicionales. Ejecutó 978 pruebas, con 654 aprobadas, 98 fallos y 226 errores. Coinciden los identificadores de fallos y errores de M7. La diferencia de texto en el reporte de stock corresponde a UUID variables. JavaScript aprobó 17 de 18, con el mismo fallo del simulador POS. Ver [evidencia](sales-delivery-test-results-m7.txt) y [clasificación de incidencias](sales-delivery-regression-m7.csv).

El ensayo de restauración local usó `pg_dump -Fc` y `pg_restore --exit-on-error` con una copia sintética de PostgreSQL 18. Se verificaron los registros de once tablas y el número de migraciones. El ensayo inicial comparó representaciones de zona horaria y JSON de clientes distintos. La comparación final usó el mismo controlador y UTC en ambas conexiones. La venta pagada por transferencia conservó dos despachos y una reserva, con 93 físicos, 3 comprometidos y 90 disponibles. Se eliminaron las bases y el volcado sintéticos y se detuvo el clúster.

### Condiciones para autorizar producción

1. Repetir restauración y migraciones desde el esquema desplegado en una copia autorizada de PostgreSQL 17. Conciliar saldos, documentos, cobros, reservas y eventos.
2. Verificar los 178 casos de riesgo potencial alto, en particular los de inventario, POS y permisos. Confirmar las causas y resolver los bloqueantes. Revisar el fallo del simulador JS contra el carrito real.
3. Validar en staging los cuatro escenarios corregidos y el piloto descrito en M7. Comprobar la frecuencia de `sync_notifications`, el retiro de avisos resueltos y la actualización coordinada de todos los procesos.
4. Exigir aprobación de operaciones, soporte y responsable de despliegue tras verificar el plan de recuperación. El ensayo local se limita a datos sintéticos.

### Evidencia anterior a la corrección

Se ejecutaron 41 pruebas existentes y cuatro comprobaciones exploratorias en SQLite en memoria. Las 45 terminaron correctamente. Las exploratorias registran el comportamiento observado, incluidos los defectos. Los escenarios anteriores permiten repetirlas con `TrackingFixtures`. La ejecución de las pruebas existentes se reproduce con

```sh
python manage.py test --settings=config.settings_test apps.sales.tests.test_delivery_reports apps.sales.tests.test_tracking.TrackingTests apps.sales.tests.test_deferred_delivery.DeferredDeliveryTests
```

El ejecutor local usó almacenamiento estático simple y MD5 para acelerar pruebas. La revisión complementa la [validación M7](sales-delivery-release-m7.md). Quedan pendientes PostgreSQL 17, restauración, staging, piloto, verificación de incidencias preexistentes y programación operativa de `sync_notifications`. Los retornos parciales y la reposición automática permanecen fuera del alcance aprobado.
