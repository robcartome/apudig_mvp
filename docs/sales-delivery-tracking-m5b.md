# M5a y M5b · Seguimiento logístico de ventas

Registro histórico. Consultar el [estado vigente y la configuración de transporte](sales-delivery-release-m7.md).

## Activación por empresa

En Administración → Configuración → Ventas, el administrador de la empresa puede activar **Habilitar reparto propio y transporte externo**. La migración `companies.0018` añade `sales_delivery_enabled` con valor inicial falso. Si falta la configuración operativa, se aplica el mismo valor. El ajuste cubre todas las sucursales de la empresa activa.

Las modalidades inmediata y pendiente, la reserva, el recojo parcial, la reprogramación, el historial y las constancias están disponibles con ambos valores. El interruptor controla los métodos de transporte, sus datos, filtros y nuevos intentos. Los servicios verifican la empresa del documento al crear o editar borradores, emitir y despachar. Los envíos previos conservan su historial y admiten la confirmación de recepción o retorno. Un borrador de transporte requiere cambiar a recojo o volver a activar la opción para emitir. Las capturas corresponden a una empresa con reparto habilitado.

## Validación M5a

La revisión de M0 a M5 confirmó que la emisión diferida está disponible en Ventas desde M5. POS acepta únicamente entrega inmediata. La venta congela las cantidades base y la obligación de despacho en sus líneas. La reserva pertenece a una línea y un almacén. Un despacho vincula una salida confirmada a varias líneas comerciales que pueden compartir un detalle físico. El pago se consulta por separado.

El grafo de migraciones parte de ventas 0021, que introdujo las entregas y limitó la modalidad a inmediata. Inventario 0034 depende de 0021 y protege las cantidades y la unicidad por línea y almacén. Ventas 0022 depende de 0034 y admite ambas modalidades. Ventas 0023 añade fecha prevista y observaciones. Las pruebas históricas verifican que los registros anteriores conservan sus saldos.

La bandeja M5 consultaba reservas activas. El detalle permitía entregas parciales, reprogramación auditada e impresión. La salida consumía exclusivamente las reservas propias bajo bloqueo del documento y la sucursal. La anulación parcial liberaba el saldo. La anulación completa diferida reponía automáticamente todo el inventario, incluso si la mercancía seguía fuera del almacén. Se eliminó esa reposición y se actualizaron las pruebas para exigir la conservación de las salidas. La devolución POS tiene su propio flujo de cantidades y la nota de crédito financiera se emite sin salida.

La ejecución focalizada inicial de PostgreSQL aprobó 88 pruebas. Las 41 pruebas de entrega inmediata y diferida pasaron tras corregir la anulación. La comparación amplia usa una referencia nueva de Ventas, POS, Inventario y Compras.

La referencia M5a ejecutó 863 pruebas, con 98 fallos, 226 errores y ninguna omitida. Las incidencias de ventas y POS incluyen sucursales sin tipos documentales habilitados, contextos de acceso incompletos y solicitudes que fallan antes de generar el comprobante. Las pruebas focalizadas usan permisos, sucursales y tipos válidos. La evidencia de la referencia se conserva en `.venv/m5abase.json`.

## Arquitectura M5b

La modalidad temporal se conserva en `SalesDocument.delivery_mode`. El método previsto se indica en `fulfillment_method` y cada despacho guarda el método efectivo. Una salida inmediata puede iniciar un envío. El despacho posterior permite mezclar recojo, reparto propio y transporte externo. La dirección y referencias se conservan como texto en el despacho junto con el transportista, proveedor opcional, teléfono, código y fecha prevista de recepción.

```mermaid
erDiagram
    SalesDocument ||--o{ SalesDocumentLine : contiene
    SalesDocumentLine ||--o{ StockReservation : reserva
    SalesDocument ||--o{ SalesDelivery : despacha
    SalesDelivery ||--|{ SalesDeliveryLine : detalla
    SalesDocumentLine ||--o{ SalesDeliveryLine : origen
    SalesDelivery ||--|| Movement : salida
    Movement ||--|{ MovementDetail : agrupa
    MovementDetail ||--o{ SalesDeliveryLine : respalda
    SalesDelivery ||--o{ DeliveryEvent : registra
    DeliveryEvent ||--o| Movement : retorno
```

La migración aditiva de ventas 0024 incorpora los campos y la tabla de eventos. La ausencia de eventos identifica despachos históricos por revisar. El método previsto predeterminado de la venta es recojo y el método efectivo histórico queda vacío. Los documentos históricos sin gestión logística mantienen su clasificación de revisión. Los despachos de mostrador nuevos generan la recepción presencial al confirmar la salida.

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> CANCELLED: anulación antes de salida
    PENDING --> DELIVERED: recojo
    PENDING --> IN_TRANSIT: despacho
    IN_TRANSIT --> DELIVERED: recepción
    IN_TRANSIT --> FAILED: incidencia
    FAILED --> IN_TRANSIT: reintento
    FAILED --> RETURN_PENDING: solicitar retorno
    RETURN_PENDING --> RETURNED: retorno físico
    DELIVERED --> RETURNED: devolución física
```

El pendiente y la cancelación antes de salida se derivan del documento y sus reservas. Después de la salida, el último evento por orden de registro determina el seguimiento. Cada evento incluye hora efectiva, hora de registro, responsable, motivo y clave de solicitud. La recepción añade receptor, canal y referencia. El historial conserva los intentos previos. La cantidad despachada se suma por línea de entrega, con la recepción acumulada y el retorno en columnas propias. El estado `DELIVERED` de `delivery_summary` conserva el significado de despacho completo. La interfaz lo muestra como Completo bajo Despacho.

## Inventario y control

La reserva reduce disponible. El despacho consume la reserva y confirma la salida. Los reintentos y la recepción únicamente registran eventos. Una devolución física completa por despacho crea una entrada enlazada por `reversal_of` y por el evento de retorno. Se comprueban el origen, el almacén y las cantidades base. El cierre comercial libera reservas pendientes y conserva las salidas. En mostrador la reversión requiere confirmación física explícita. POS conserva su operación de anulación de caja y bloquea la anulación tras una devolución previa.

Los servicios bloquean documento y sucursal antes de actuar sobre el despacho y su movimiento. Los permisos de lectura y autorización se comprueban en las vistas y la autorización de empresa y sucursal se valida de nuevo en el servicio. Las claves de solicitud y restricciones de unicidad protegen la recepción y el retorno. La confirmación directa de una reversión asociada a un despacho exige el contexto de seguimiento.

| Operación | Físico | Reservado | Disponible | Salidas |
| --- | ---: | ---: | ---: | ---: |
| Venta diferida pagada por transferencia | 100 | 10 | 90 | 0 |
| Despacho al motorizado | 90 | 0 | 90 | 1 |
| Recepción confirmada | 90 | 0 | 90 | 1 |
| Alternativa con incidencia y reintento | 90 | 0 | 90 | 1 |
| Retorno físico tras incidencia | 100 | 0 | 100 | 1 |

La operación de pago se registra una sola vez y la transferencia aporta cero al efectivo de caja. El consolidado empresarial utiliza saldos físicos y reservas de cada empresa. La mercancía en tránsito se consulta en seguimiento.

## Alcance operativo

Ventas → Entregas muestra reservas pendientes y envíos abiertos por defecto. El filtro de seguimiento permite consultar también los recibidos y retornados. El detalle ofrece historial, acciones de transición y constancias por despacho. Los filtros comerciales se aplican en la empresa y sucursal activas.

La devolución física se limita al despacho completo. Una reposición tras retorno necesita una operación futura explícita. Las evidencias adjuntas requieren almacenamiento privado y autorización por empresa y sucursal. El registro manual utiliza receptor y referencia. Las integraciones de transporte, aplicaciones, webhooks, comercio electrónico, móvil, WhatsApp y GRE pueden usar el servicio de transición con una identidad autorizada. Cobro contra entrega, comisiones y liquidaciones requieren un análisis financiero específico.

M6 requiere reportes de cantidades, incidencias, fechas y alertas. M7 requiere revisión integral de permisos, conciliación histórica, pruebas de regresión, evaluación de despliegue y ensayo en un entorno de prueba.

La programación de un nuevo intento actualiza la fecha prevista de recepción y registra la fecha anterior, la nueva, el usuario y el motivo en `AuditLog`. El estado sigue siendo fallido hasta confirmar el reintento. La bandeja admite fechas de emisión de meses anteriores y usa la fecha prevista del despacho pendiente o de la recepción según el origen de la fila.

## Capturas

Chrome renderizó las plantillas de Django con datos sintéticos de una base de pruebas. La captura de detalle muestra la sección de despacho del comprobante. El ejemplo combina 30 unidades recogidas, 40 en poder del transportista tras una incidencia y 30 pendientes.

- [Formulario de venta](images/m5b/venta.png)
- [Bandeja con filtros](images/m5b/bandeja.png)
- [Detalle e historial](images/m5b/detalle.png)
- [Constancia por despacho](images/m5b/constancia.png)

## Verificación

La ejecución focalizada de PostgreSQL aprobó 102 pruebas de ventas, reservas, migraciones, consolidación y concurrencia. Las tres comprobaciones posteriores de interfaz y capturas pasaron con los ajustes de búsqueda, programación e historial. El escenario de transferencia, la entrega mixta, el retorno y las carreras entre despacho y anulación y entre recepción y retorno se ejecutaron en bases descartables. La prueba de migración de 0023 a 0024 conserva el movimiento histórico y mantiene desconocida la recepción.

La primera regresión M5b ejecutó 876 pruebas y registró 99 fallos y 227 errores. Dos casos adicionales requirieron corrección. El evento inicial rechazaba un actor nulo en una emisión inmediata permitida por la aplicación. La prueba de consulta diaria POS usaba la fecha UTC del instante de apertura y fallaba al cambiar el día UTC antes de medianoche en Lima. Se ajustó el campo opcional del actor y la fecha local del caso de prueba. La repetición de ambos casos y las 13 pruebas específicas de M5b pasó con 15 resultados correctos.

Una comprobación HTTP adicional creó dos ventas de reparto propio desde el formulario real. La inmediata generó una salida al emitir y la diferida reservó hasta despachar. Ambas quedaron en tránsito y el saldo final fue de 80 unidades físicas, cero reservadas y 80 disponibles. La evidencia local de la prueba se conserva en `.venv/m5bsmoke.json`.

| PostgreSQL aislado | Pruebas | Fallos | Errores | Omitidas |
| --- | ---: | ---: | ---: | ---: |
| M5a, referencia | 863 | 98 | 226 | 0 |
| M5b, regresión final | 876 | 98 | 226 | 0 |

La comparación de Ventas, POS, Inventario y Compras conserva los mismos 324 identificadores y causas de incidencia. Las 13 pruebas nuevas pasaron. La evidencia local está en `.venv/m5brelease.json` y `.venv/m5b-comparison.json`. Django validó el proyecto y el grafo de migraciones. La comprobación de sintaxis de ambos JavaScript y `git diff --check` también pasaron.

El clúster de pruebas se detuvo al finalizar. Las migraciones se aplicaron únicamente a bases descartables. M5b queda presentado para aprobación previa a M6.
