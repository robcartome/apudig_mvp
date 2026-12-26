# M7 · Entregas, reservas y seguimiento

La [revisión posterior a M7](sales-delivery-review.md) documenta las correcciones de recojo, clasificación de parciales, anulación en tránsito y recuperación de reservas liberadas. Consultar allí los resultados actualizados.

## Decisión de salida

**NO-GO para producción.** M6 aprobado localmente. M7 incluye auditoría, validación sintética y procedimiento de salida. Quedan pendientes PostgreSQL 17, restauración representativa, staging, piloto y evaluación de los fallos preexistentes de alto impacto. El esquema desplegado y la configuración efectiva de los procesos de producción requieren verificación por el operador autorizado.

## Estado y arquitectura

| Hito | Resultado |
| --- | --- |
| M0 | [Diagnóstico](sales-deliveries-reservations-audit.md) de la salida ligada a emisión. |
| M1 | [Emisión inmediata](sales-deliveries-reservations.md) con una entrega por salida. |
| M2 | [Reserva firme](stock-reservations-m2.md) y disponibilidad por almacén. |
| M3 | [Venta diferida](sales-deliveries-m3.md), reserva al emitir y salida al despachar. |
| M4 | Despachos parciales por línea y control de saldo. |
| M5 | Bandeja, detalle, historial, constancia y reprogramación. |
| M5a y M5b | [Seguimiento](sales-delivery-tracking-m5b.md) por despacho, recepción, reintento y retorno completo. |
| M6 | [Control de entregas](sales-delivery-reports-m6.md), Excel y avisos. |
| M7 | Auditoría ampliada y pruebas locales. Validación de salida pendiente. |

Este documento actualiza los estados y límites de los registros históricos. La emisión, el pago, el despacho y la recepción tienen evidencia independiente. El resumen de despacho refleja cantidades. El último evento describe el estado del envío. La venta consolidada conserva las obligaciones en los documentos de origen.

```mermaid
erDiagram
    SalesDocument ||--o{ SalesDocumentLine : vende
    SalesDocument ||--o{ SalesPayment : cobra
    SalesDocument ||--o{ SalesDelivery : despacha
    SalesDocumentLine ||--o{ StockReservation : compromete
    SalesDocumentLine ||--o{ SalesDeliveryLine : distribuye
    SalesDelivery ||--|{ SalesDeliveryLine : contiene
    SalesDelivery ||--o{ DeliveryEvent : registra
    SalesDelivery ||--|| Movement : salida
    Movement ||--|{ MovementDetail : detalla
    MovementDetail ||--o{ SalesDeliveryLine : respalda
    DeliveryEvent ||--o| Movement : retorno
    Warehouse ||--o{ StockByWarehouse : saldo
    Warehouse ||--o{ StockReservation : compromete
```

El servicio de ventas emite y coordina la reserva o la salida. `inventory.reservation_services` calcula comprometido como reservado menos consumido y liberado. Disponible equivale a físico menos comprometido. La lectura grupal consolida equivalencias verificadas. El SKU coincidente por sí solo carece de efecto sobre las reservas. La reserva completa exige cobertura. Las operaciones usan cantidades decimales y la conversión fijada en la línea. La salida puede agrupar líneas de un mismo producto en un detalle de movimiento.

`delivery_services` valida contexto, saldo y clave de operación dentro de una transacción. Las escrituras concurrentes se serializan con bloqueos de documento y de saldo de almacén. `tracking_services` registra los eventos y la entrada inversa. `delivery_selectors` calcula el resumen y consulta la historia. `delivery_reports` precarga relaciones y agrega por línea y despacho. Los servicios de pago y caja mantienen su propia fecha y medio.

## Guía operativa

1. **Venta.** Elegir entrega inmediata para salida al emitir. Para recojo posterior elegir diferida, almacén y fecha prevista. Registrar el pago real o crédito. Consultar el saldo de entrega en el detalle. La transferencia se registra como pago bancario.
2. **Almacén.** En Ventas → Entregas verificar sucursal, almacén, unidad, cantidades y cobertura. Seleccionar solo lo que sale. Confirmar una vez y revisar la constancia. Si falta cobertura, detener el despacho y revisar la reserva. Una reprogramación cambia la fecha prevista.
3. **Seguimiento.** En recojo presencial se registra la recepción al despachar. En reparto propio o externo registrar transportista, destino y seguimiento. Confirmar la recepción con persona, medio y fecha efectiva. Ante fallo, registrar el motivo y reprogramar el mismo envío. El reintento conserva la salida original.
4. **Retorno.** Solicitar el retorno y confirmar la recepción completa en el almacén solo tras verificar la mercadería. La entrada queda vinculada a la salida. Si la venta sigue vigente, revisar la incidencia comercial con el responsable autorizado. Mantener el expediente abierto hasta resolverlo por el flujo comercial aplicable. El retorno por sí solo conserva los pagos y la historia.
5. **Anulación.** Liberar saldo activo. Las salidas efectivas requieren evidencia de devolución. El POS conserva sus reglas de devolución. Una incidencia que requiera reposición se deriva a revisión manual. Evitar emitir otra venta, recrear la reserva o repetir movimientos para cerrar la incidencia.

El despacho pasa de pendiente a parcial y completo según el saldo. Un envío pasa de tránsito a recepción confirmada o fallo. Desde fallo puede volver a tránsito o pasar a retorno solicitado y retornado. Una recepción puede conservarse como evidencia histórica después de la devolución. El estado comercial determina si queda una obligación por resolver.

El ajuste `CompanyOperationalSettings.sales_delivery_enabled` vale falso por defecto. Controla reparto propio y externo, incluidos nuevos reintentos. El recojo, la entrega diferida y las reservas están disponibles siempre. Con el ajuste apagado se pueden consultar y resolver los envíos existentes mediante recepción, incidencia o retorno. Para reintentar, reactivar el transporte con autorización.

## Control y auditoría

### Archivos de M6 y M7

- Ventas. `apps/sales/delivery_reports.py`, `delivery_selectors.py`, `notification_providers.py`, `views/reports.py`, `views/documents.py`, `urls.py` y `management/commands/audit_sales_deliveries.py`.
- Avisos. `apps/core/context_processors.py`, `apps/notifications/models.py`, `selectors.py`, `services.py`, `views.py`, `management/commands/sync_notifications.py` y la migración 0002.
- Interfaz. `templates/components/sidebar.html`, `templates/sales/document_list.html`, `templates/sales/delivery_report.html`, `templates/notifications/list.html` y `templates/notifications/partials/dropdown_items.html`.
- Pruebas. `apps/sales/tests/test_delivery_reports.py`, `test_tracking.py`, `test_deferred_delivery.py`, `apps/inventory/tests/test_reservations.py` y el fixture de `apps/notifications/tests/test_purchase_notifications.py`.
- Documentación. M6 y M7, registro CSV, resultados de pruebas, capturas en `docs/images/m7/` y referencias en los documentos de ventas y notificaciones.

### Operación

El reporte de M6 distingue fecha de emisión, previsión, salida y recepción. El intervalo vacío incluye meses anteriores. El Excel respeta los filtros de la sucursal activa. Los indicadores deduplican documentos o despachos según su etiqueta. Las alertas se actualizan con `sync_notifications` usando la zona de Django, America/Lima. Programar el comando existente y verificar su frecuencia. La bandeja y avisos requieren acceso a la empresa y sucursal. El permiso de lectura de documentos de venta habilita el reporte.

En una copia aislada ejecutar `python manage.py audit_sales_deliveries --company UUID` por empresa y guardar JSON por línea bajo acceso restringido. El comando consulta saldos y contrasta líneas, reserva, consumo, eventos, movimientos, devoluciones y contexto de caja. Revisar `UNDERCOVERED_STOCK`, `UNCOVERED_PENDING`, `RETURN_UNRESOLVED`, `UNLINKED_EXIT`, `VOID_IN_TRANSIT` y demás marcas de revisión. Las referencias obligatorias protegen contra huérfanos en un esquema íntegro. Verificar las FK y los índices de unicidad en la copia. La auditoría es de lectura y el control de pagos se limita al contexto de caja. Conciliar importes con el reporte financiero.

Para ventas anteriores, contrastar cantidades por producto, movimientos inversos, fechas y documentos fuente. Una salida coincidente aporta evidencia física. La recepción exige evento. Las líneas repetidas, movimientos múltiples y documentos sin evidencia requieren revisión individual. Conservar los saldos y separar los casos ambiguos del piloto.

## Verificación local

PostgreSQL 18 aislado, datos sintéticos, bases descartables. La batería focalizada incluye pruebas transaccionales con conexiones independientes y barrera. Los conjuntos se solapan.

| Ejecución | Total | Aprobadas | Fallos | Errores |
| --- | ---: | ---: | ---: | ---: |
| M5b histórica | 876 | 552 | 98 | 226 |
| Línea base focalizada | 105 | 105 | 0 | 0 |
| Base ampliada M6 | 966 | 622 | 98 | 246 |
| Aceptación M6 | 62 | 62 | 0 | 0 |
| Focalizada M7 | 136 | 136 | 0 | 0 |
| Focalizada con competencia POS y reserva | 137 | 137 | 0 | 0 |
| Regresión M7 | 977 | 653 | 98 | 226 |
| Avisos, reportes y medición local | 31 | 31 | 0 | 0 |
| JavaScript | 18 | 17 | 1 | 0 |

La regresión amplia precede a la incorporación de la prueba concurrente de POS y a las aserciones adicionales de la batería focalizada. La última ejecución focalizada aprobó los 137 casos en 101.152 segundos, con la reprogramación y las tres empresas. Ver [evidencia de ejecución](sales-delivery-test-results-m7.txt).

La regresión incluye ventas, compras, POS, inventario, empresas, notificaciones y administración de empresas. Los mismos 324 identificadores fallaron en M5b. La diferencia de texto en una aserción del reporte de stock corresponde a UUID de prueba variables. La base ampliada añadió 19 errores de preparación de compras y uno por cambio del grafo durante la ejecución. Se habilitó el tipo de compra por sucursal en el fixture de notificaciones y se repitió la prueba histórica con el grafo estable. Los cambios de producción incluyen la cobertura de pendientes sin reserva, el acceso a avisos según contexto y la presentación de fechas opcionales.

El [registro de incidencias](sales-delivery-regression-m7.csv) clasifica cada caso por síntoma y riesgo potencial. Hay 215 casos de habilitación documental, 42 de acceso o redirección, 27 de resultados distintos, 26 de objetos ausentes y 14 excepciones de clave, atributo, tipo o índice. La prioridad preliminar es alta en 178 y media en 146. Se priorizan POS, inventario, acceso y persistencia. Confirmar las causas con datos habilitados y validar cada flujo afectado antes de aprobar. El fallo JS preexistente del carrito POS usa un simulador sin `querySelectorAll`. La prueba espera una acción grupal que el manejador actual tampoco expone. Verificar el flujo real en staging.

### Escenarios y límites

| Caso | Evidencia |
| --- | --- |
| A | Emisión inmediata, pago y crédito. Una salida y recepción presencial. |
| B | Recojo pagado en dos abonos. Físico, comprometido y disponible pasan de 100/10/90 a 90/0/90. |
| C | Venta de 100 sobre 500, parciales de 30, 40 y 30, tres salidas y saldo final de 400. |
| D | Transferencia, envío externo y recepción idempotente. Un pago, una salida, cero efectivo. |
| E | Fallo, reprogramación, reintento y recepción del mismo despacho. Se verificó una sola salida. |
| F | Retorno solicitado y confirmado, una entrada y obligación pendiente visible. |
| G | Recojo de 30, tránsito de 40 y 30 pendientes. Reportes y conteo de despachos. |
| H | Dos empresas del grupo y una externa con el mismo SKU. Reservas locales independientes. El consolidado del grupo mantuvo 400 físicos, 80 comprometidos y 320 disponibles. Acceso y despacho fuera de contexto se verificaron por separado. |
| I | Caja, transferencia, crédito, abonos, consolidación, anulaciones y devoluciones soportadas. Revisar las incidencias comerciales de la regresión. |

Las pruebas cubren competencia por el último saldo, transferencias, confirmación simultánea, anulación frente a despacho y recepción frente a retorno solicitado. La competencia entre una reserva de 499 y una venta POS de dos unidades sobre 500 permitió solo una operación. También se verificaron repetición de claves, cantidades inválidas, restricciones y CSRF. La medición local de `report_rows` con una línea y luego 21 en dos documentos dio 14 consultas en ambos casos y 36–53 ms en una muestra. La paginación posterior a la construcción de filas puede consumir memoria con historiales grandes. Medir volumen, latencias de cola y bloqueos por sucursal antes del piloto.

### Reproducción

Configurar un clúster descartable local para `config.settings_test_postgres` en 127.0.0.1:55439. Comprobar el destino y usar una base de pruebas exclusiva. El ejecutor local usó el hash MD5 solo para acelerar pruebas y almacenamiento estático simple. Los resultados se guardaron en `.venv/m6base.json`, `.venv/m6accept.json`, `.venv/m7focus.json`, `.venv/m7final.json` y `.venv/m7perf.log`. Para comparar, extraer identificadores de pruebas, separar errores y fallos y excluir identificadores aleatorios del texto.

```sh
python manage.py check --settings=config.settings_test
python manage.py makemigrations --check --dry-run --settings=config.settings_test
python manage.py test --settings=config.settings_test_postgres apps.sales.tests.test_tracking apps.sales.tests.test_deferred_delivery apps.sales.tests.test_deliveries apps.inventory.tests.test_reservations apps.pos.tests.test_inventory_concurrency apps.inventory.tests.test_group_stock apps.inventory.tests.test_family_migration apps.sales.tests.test_delivery_reports apps.notifications apps.users.tests.test_company_administration.CompanyAdministrationAuthorizationTest.test_company_admin_can_enable_shipping_for_active_company
python manage.py test --settings=config.settings_test_postgres apps.sales apps.pos apps.inventory apps.purchases apps.companies apps.notifications apps.users.tests.test_company_administration
node --test apps/notifications/tests/test_notifications_js.cjs apps/inventory/tests/test_group_stock_lookup_js.cjs
node --check static/js/sales/document-lines.js
node --check static/js/sales/delivery-tracking.js
```

### Revisión visual

Chrome local mostró HTML generado por Django con datos sintéticos y recursos locales. Se revisaron escritorio y un área móvil de 390 píxeles. El detalle muestra el bloque de despacho. Las tablas anchas usan desplazamiento horizontal. Se corrigió el rótulo de vencimiento sin fecha. Las capturas estáticas dejan pendiente la interacción completa, los formularios desplegables, el modal, el ajuste de empresa y la impresión en staging.

| Vista | Escritorio | Móvil |
| --- | --- | --- |
| Venta | [Vista](images/m7/venta1440.png) | [Vista](images/m7/venta390.png) |
| Bandeja | [Vista](images/m7/bandeja1440.png) | [Vista](images/m7/bandeja390.png) |
| Despacho e historial | [Vista](images/m7/detalle1440.png) | [Vista](images/m7/detalle390.png) |
| Constancia | [Vista](images/m7/constancia1440.png) | [Vista](images/m7/constancia390.png) |
| Reporte | [Vista](images/m7/reporte1440.png) | [Vista](images/m7/reporte390.png) |
| Avisos | [Vista](images/m7/avisos1440.png) | [Vista](images/m7/avisos390.png) |
| Administración | [Vista](images/m7/config1440.png) | [Vista](images/m7/config390.png) |

## Migración y ensayo

El grafo local establece `sales.0020 → sales.0021 → inventory.0034 → sales.0022 → sales.0023 → sales.0024`. Inventario requiere además 0033. Ventas 0022 y 0024 requieren empresas 0017. `companies.0018` depende de 0017 y agrega el ajuste de transporte. `notifications.0002` depende de 0001 y amplía las opciones de tipo. Es la única migración de M6. M7 carece de cambios de esquema. Ejecutar el plan completo de Django, incluidas dependencias externas a esta cadena.

Las pruebas crearon el esquema en PostgreSQL 18 y ensayaron la conservación de salidas anteriores, borradores sin reserva inventada y despachos sin recepción inferida. El ensayo de despliegue sobre una restauración representativa de PostgreSQL 17 está pendiente. La lista efectiva de pendientes se obtiene del destino autorizado.

## Procedimiento para aprobación posterior

1. **Versión.** En DigitalOcean identificar rama, commit, artefacto, dependencias, configuración, versión PostgreSQL, procesos Gunicorn, Nginx, tareas y rutas de estáticos. Verificar `git status --short` y `git rev-parse HEAD`. Preparar una versión separada con entorno virtual. Registrar el punto de recuperación.
2. **Respaldo.** El operador autorizado obtiene una copia consistente y cifrada del clúster o un volcado `pg_dump -Fc` y registra el punto de recuperación temporal. Preservar archivos de medios, configuración y versiones. Validar la copia con `pg_restore --list`. Mantener secretos fuera del repositorio.
3. **Estado efectivo.** En el entorno autorizado consultar `python manage.py showmigrations --plan` y `python manage.py migrate --plan` con la versión candidata. Comparar con `django_migrations`, restricciones y tablas reales. Detenerse ante divergencias, dependencias ausentes o migraciones aplicadas fuera de orden. Evitar marcados ficticios.
4. **Restauración.** Restaurar en PostgreSQL 17 aislado usando `pg_restore --exit-on-error --dbname BASE_AISLADA COPIA` sobre una base vacía. Proteger o anonimizar los datos antes de habilitar el acceso. Desactivar integraciones y trabajos externos. Cronometrar restauración y comprobar el punto de recuperación.
5. **Staging.** Ensayar el plan completo y medir tiempos de bloqueo. Comparar por empresa y almacén documentos, pagos por medio, movimientos y detalles, saldos físicos, compromisos, accesos y excepciones de auditoría antes y después. Repetir pruebas, validar Excel, avisos, navegación móvil y piloto sintético. Confirmar ausencia de duplicaciones. Obtener aprobación explícita.
6. **Ventana.** Coordinar mantenimiento con tiendas. Cerrar escrituras en Nginx, suspender tareas, drenar solicitudes y detener todos los workers y procesos de aplicación. Comprobar que no quedan procesos antiguos ni transacciones activas. Tomar respaldo final y confirmar el plan.
7. **Migración.** Desde el entorno de la versión candidata ejecutar una sola vez `python manage.py migrate --noinput`. Verificar `python manage.py migrate --check`, saldos y auditoría. Ante fallo mantener la pausa y aplicar recuperación.
8. **Publicación.** Activar el artefacto validado, ejecutar `python manage.py collectstatic --noinput`, comprobar permisos, rutas y versiones de recursos. Validar `python manage.py check --deploy` y `nginx -t`.
9. **Arranque.** Iniciar Gunicorn y procesos compatibles con el mismo commit. Recargar Nginx según la configuración del entorno. Comprobar salud, autenticación, acceso por sucursal, estáticos, logs y versión de cada proceso antes de abrir escrituras. Restaurar únicamente las tareas verificadas.
10. **Control.** Tras autorización, verificar una operación real permitida por su flujo normal, conciliar documentos, caja y stock. Activar el reparto por empresa después del piloto. Vigilar latencias, esperas, errores, reservas sin cobertura, retornos abiertos, frecuencia y duplicados de alertas.

El piloto limitado por empresa solo controla transporte. Para introducir el resto gradualmente, aplicar primero la versión compatible a todos los escritores y restringir las operaciones diferidas mediante permisos y procedimiento operativo. Si se necesita una barrera técnica por empresa, evaluar una autorización centralizada adicional antes de la salida. Mantener la protección de reservas en todos los canales.

## Recuperación

Ante saldos divergentes, pagos repetidos, accesos cruzados o fallos de migración, detener escrituras y tareas. Preservar logs y una copia del estado afectado. Antes de reabrir, contrastar el último punto consistente y validar la restauración en aislamiento. Si ya hubo escrituras, preferir una corrección hacia adelante compatible con las reservas. Si se requiere restauración, conciliar todas las operaciones posteriores al punto elegido y obtener aprobación sobre la pérdida potencial. Recuperar juntos esquema, datos, medios y versión compatible. Repetir salud, conciliación y auditoría antes de reanudar. Evitar volver a trabajadores que ignoren los compromisos activos.

## Piloto

Usar primero empresas sintéticas. Para Ferretol o Mega Ferretero Tolentino exigir autorización expresa y elegir responsables de tienda, almacén, caja y soporte.

- [ ] Confirmar empresa, sucursal, almacén, usuarios, permisos, equivalencias y saldos de partida.
- [ ] Empresa de recojo con transporte apagado. Validar venta inmediata y diferida, crédito, reserva, retiro parcial y final.
- [ ] Empresa de reparto habilitado. Probar reparto propio y externo, transferencia, recepción, fallo y reprogramación.
- [ ] Validar un retorno completo y la incidencia pendiente. Conciliar una sola entrada y los pagos iniciales.
- [ ] Comprobar aislamiento con tercera empresa y SKU repetidos. Validar stock grupal y permisos de lectura y despacho.
- [ ] Comparar bandeja, Excel, avisos, constancia y reportes comerciales. Verificar resolución después de sincronizar.
- [ ] Registrar evidencias, responsables, incidencias y criterio de interrupción. Requerir conformidad de operaciones y soporte antes de ampliar.

## Límites y ampliaciones futuras

El retorno es completo por despacho. La reposición automática y el retorno parcial permanecen fuera del flujo. Quedan para evaluación posterior API de delivery, webhooks, GPS, almacenes virtuales, cobros por terceros, liquidaciones y comisiones, WhatsApp, GRE SUNAT, Next.js y aplicación móvil.
