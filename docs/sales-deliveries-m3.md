# M3 · Emisión diferida y entrega completa

Registro histórico. Consultar el [flujo vigente de entregas parciales y retornos](sales-delivery-release-m7.md).

## Actualización M4

El servicio `deliver_deferred_sale` acepta `quantities` como mapa de UUID de línea a cantidad en la unidad vendida. Al omitirlo se despacha el saldo completo. El documento se bloquea antes de consultar el historial y las reservas. Cada despacho genera una salida y consume sus reservas dentro de la misma transacción. La clave repetida devuelve la entrega anterior y se rechaza si cambian las cantidades explícitas.

La conversión utiliza el factor congelado. Cada parcial debe admitir tres decimales exactos en unidad base y dejar saldo físico cuando queda cantidad comercial. El último despacho consume el remanente base. `delivery_summary` expone pendientes comerciales, pendientes base y reservas base. `delivery_history` consulta entregas, usuarios, productos y movimientos.

La revisión M5a corrigió la anulación de ventas diferidas completas. Tanto en despachos parciales como completos se conservan las salidas y se libera el saldo reservado. El retorno físico exige confirmación por despacho. Véase [M5a y M5b](sales-delivery-tracking-m5b.md).

## Registro histórico M3

Fecha: 2026-12-25. M3 integra los servicios comerciales de M1 con las reservas firmes de M2. La selección en formularios, los despachos manuales y las entregas parciales quedan para los hitos siguientes; no se expone una ruta HTTP nueva ni se modifica Next.js.

## Flujo interno

`create_sales_document_draft` y `update_sales_document_draft` aceptan `IMMEDIATE` y `DEFERRED`; el formulario existente y el serializer POS mantienen el bloqueo de `DEFERRED`. El servicio POS también rechaza incorporar un documento diferido, y se impide transformar o emitir como diferido un documento ya asociado a POS. El servicio de cobro independiente sí puede registrar pagos de una venta diferida. Al emitir una venta diferida NV, 01 o 03 con inventario habilitado, `issue_sales_document` congela las líneas físicas y asigna todas las reservas antes de publicar `ISSUED`, dentro de la misma transacción. Sin disponibilidad suficiente, autorización o precisión válida, toda la emisión se revierte. La venta sin líneas inventariables no necesita reserva ni entrega.

La salida posterior se realiza mediante `deliver_deferred_sale(document_id, company_id, store_id, delivered_by, idempotency_key)`. Exige usuario autorizado, contexto de empresa y sucursal, comprobante emitido o en estados SUNAT vigentes, ausencia de movimientos o entregas previos y cobertura íntegra de todas las líneas físicas. Crea un solo movimiento de venta con la fecha efectiva de despacho, consume las reservas propias mediante el servicio de M2 y registra `SalesDelivery` con sus líneas y auditoría en una sola transacción. Repetir la misma clave devuelve la misma entrega; una segunda clave no genera otra salida. Líneas del mismo producto comparten el detalle físico agregado.

Físico, comprometido y disponible se mantienen como en M2. Una venta de 100 sobre 500 queda en 500/100/400; al entregarla por completo queda en 400/0/400. El servicio no cobra, no registra ingresos y no emite otro comprobante. La entrega parcial deliberadamente no se admite en M3.

La anulación de una venta diferida sin entrega libera sus reservas con auditoría y sin movimiento inverso. Una venta entregada sigue el mecanismo anterior de reversión física. La presencia de movimientos no conciliados, o de reservas junto con movimientos o entregas, impide la anulación automática y requiere revisión. La devolución no crea reservas nuevas.

El servicio de anulación existente solo admite `ISSUED`. Los estados fiscales rechazados u otros cambios externos de estado no liberan automáticamente reservas: deben permanecer bloqueados para despacho y conciliarse mediante un flujo autorizado antes de habilitar una integración fiscal que produzca esos estados.

## Esquema y compatibilidad

La migración aditiva `sales.0022_remove_salesdocument_sales_m1_immediate_delivery_only_and_more` depende de `inventory.0034_stockreservation` y reemplaza la restricción que admitía solo `IMMEDIATE` por una que admite exclusivamente ambos valores. No modifica documentos históricos ni saldos y no ejecuta backfill. No puede revertirse a la restricción anterior mientras existan documentos `DEFERRED`; una reversión requiere conciliación y un plan explícito para esos documentos. No se aplicó a bases persistentes o de producción.

Los registros anteriores conservan su modalidad inmediata y los históricos no gestionados conservan el estado de revisión. El formulario y POS siguen sin ofrecer el flujo diferido; la integración de acceso, permisos específicos, fecha prevista, listado e historial de usuario corresponde a M5. M4 debe diseñar cantidades parciales, reintentos y anulación de saldos pendientes antes de exponer ese comportamiento.

## Validación

La batería enfocada de M1, M2 y M3 aprobó 75 pruebas con PostgreSQL. Después se repitieron 13 pruebas específicas de M3, incluidas la venta aceptada por SUNAT, la anulación tras la entrega y la línea sin inventario; todas pasaron. Cubren emisión sin salida ni cobro, insuficiencia con rollback, entrega completa, reenvío, auditoría y rollback, líneas repetidas, anulación, aislamiento de empresa, autorización, pago por transferencia sin duplicación y confirmaciones concurrentes con conexiones independientes.

En la primera regresión amplia se detectó un error nuevo en la prueba histórica de familias: su lista de objetivos combinaba la última migración de ventas, que ahora exige inventario 0034, con un inventario anterior a 0023. Se ajustaron los objetivos de la prueba para retroceder también ventas a 0021, preservando sus comprobaciones de códigos, SKU y datos existentes. El mismo ajuste de grafo se aplicó a la prueba histórica de reservas. No se modificaron migraciones anteriores ni se alteraron datos persistentes.

La repetición conjunta de las tres pruebas históricas y los 14 casos actuales de M3 pasó: 17 pruebas en PostgreSQL. También pasó la carrera POS existente en una ejecución focalizada adicional.

Tras permitir documentos formados exclusivamente por servicios sin almacén ni movimiento de inventario, se repitieron los 14 casos actuales de M3: todos pasaron. `check` y `makemigrations --check --dry-run` no detectaron problemas.

La regresión repetida de Ventas, POS, Inventario y Compras ejecutó 859 pruebas: 98 fallos y 226 errores, sin identificadores ni causas nuevas frente a los 845 casos de referencia M2, que presentaban las mismas 324 incidencias. Esa regresión comenzó antes del último ajuste del caso sin inventario; dicho ajuste se verificó después con los 14 casos específicos de M3. La evidencia local se encuentra en `.venv/m3-verified-results.json`, `.venv/m3-comparison.json`, `.venv/m3-history-pg.log` y `.venv/m3-service-pg.log`. El repositorio completo sigue sin estar verde por las incidencias previas documentadas en M2.

Las pruebas usaron bases descartables de PostgreSQL local y el clúster de pruebas quedó detenido. No se ejecutaron migraciones sobre bases persistentes o de producción.
