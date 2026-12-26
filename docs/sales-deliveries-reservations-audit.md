# M0 · Entregas de ventas y reservas de inventario

Diagnóstico histórico del 2026-12-23. El resultado de la revisión de M0 a M5 y el alcance vigente figuran en [M5a y M5b](sales-delivery-tracking-m5b.md).

## Aprobación de M1 y alcance vigente M2 — 2026-12-24

Se autoriza infraestructura central de reservas, cambio coordinado de compromisos de borradores a reservas firmes y protección de todos los egresos. Se aprueba la precisión de M1 y se exige evaluar saldos despachables por línea. No se autorizan M3, DEFERRED operativo, reservas manuales, entregas parciales ni nuevas pantallas de entregas. La nueva migración es aditiva; no se modifica la 0021 de M1 ni se generan reservas históricas. El resultado y sus límites están en [Reservas firmes M2](stock-reservations-m2.md). Esta aprobación sustituye el límite anterior de M1; los apartados siguientes se conservan como historial.

## Aprobación de M0 y alcance M1 — historial

M0 aprobado. El encargo posterior delimita **exclusivamente M1**; esta sección prevalece sobre la activación conjunta propuesta al final del diagnóstico. La implementación amplia preparada anteriormente se ajusta a este límite antes de presentar M1. No se autoriza avanzar automáticamente a M2.

Decisiones aprobadas:

- Solo IMMEDIATE y DEFERRED como modalidades conceptuales; IMMEDIATE predeterminada. La parcialidad se deriva de cantidades y los estados documental, financiero y logístico se mantienen independientes mediante un selector centralizado.
- En M1 solo se habilita entrega inmediata interna. DEFERRED queda rechazado; no hay nuevos formularios, menú de entregas ni despachos manuales/parciales.
- SalesDelivery y SalesDeliveryLine son estructuras de M1; StockReservation y la reserva completa al confirmar DEFERRED corresponden a M2. El patrón de recepciones de compra orienta el diseño, sin compartir entidades de ambos dominios.
- Los borradores representan demanda tentativa en el diseño objetivo. **M1 conserva el cálculo vigente de compromisos y disponibilidad**; su transición coordinada local/grupal, la visualización separada de demanda y la protección integral de reservas pertenecen a M2.
- No habrá saldo reservado persistido adicional en StockByWarehouse, reservas negativas ni reservas parciales iniciales. Las futuras reservas requieren disponibilidad completa y pertenecen a su empresa/almacén.
- La política existente de negativos se conserva. En M2 todo egreso deberá respetar reservas ajenas; un ajuste por faltante que las afecte exigirá operación explícita, autorización y auditoría, sin liberación silenciosa.
- Cancelación de pendiente, liberación de reserva y devolución física son operaciones distintas. La futura cancelación por línea será explícita. Devolver no reabre automáticamente entrega ni reserva; M1 solo adapta la compatibilidad imprescindible de inmediatas.
- Cantidades Decimal, conversiones congeladas y política explícita entre base de seis decimales y físico de tres; no se aceptan nuevos redondeos silenciosos. Las pruebas deben cubrir fracciones, conversiones y acumulados.
- Servicios y líneas libres no inventariables no mueven stock. Un documento con inventario desactivado no se declara automáticamente sin obligación logística: deben distinguirse consolidaciones, excepciones y ambigüedades.
- Los históricos se clasifican por evidencia, sin backfill ni reconfirmación de movimientos; casos ambiguos bloqueados para nuevos despachos. La auditoría inicial es de lectura.
- POS mantiene únicamente inmediata. Pagos, transferencias, caja, notas fiscales y reportes conservan sus reglas. Una factura consolidada no genera otra entrega física.
- La entrega utiliza el código operativo del movimiento y una futura constancia interna; no se crea serie independiente ni GRE.

El resultado de M1, sus migraciones, línea base nueva y pruebas se documentan en [Implementación M1](sales-deliveries-reservations.md). Los apartados siguientes conservan el diagnóstico y la propuesta de largo plazo; no constituyen autorización para activar M2–M7.

## Alcance y evidencia

Auditoría estática del monolito Django MVT `apudig_mvp`. No se consultaron datos de negocio, no se ejecutaron migraciones ni se modificó una base de datos. Las conclusiones describen el código disponible; no certifican el estado de los documentos reales. No se ejecutó la suite: este hito modifica únicamente documentación. Las cifras de pruebas mencionadas en otros documentos pertenecen a revisiones anteriores y no son resultados de M0.

Se revisaron modelos, servicios, selectores, vistas, migraciones, pruebas existentes y documentación de ventas, inventario, POS, compras y grupos. Las referencias siguientes usan rutas y símbolos para que puedan localizarse aunque cambien los números de línea.

## 1. Arquitectura y comportamiento actual

| Área | Evidencia en el repositorio | Comportamiento observado |
| --- | --- | --- |
| Venta | `apps/sales/models.py`: `SalesDocument`, `SalesDocumentLine`, `SaleLineBase` | Documento UUID con sucursal, almacén, estado documental, fecha/hora de emisión, condición y medio de pago. No hay modalidad ni documento operativo de entrega. |
| Registro y emisión | `apps/sales/services.py`: `create_sales_document_draft`, `update_sales_document_draft`, `issue_sales_document` | Borradores editables; emisión atómica con bloqueo del documento y serie. Asigna/verifica correlativo, llama a `_register_sale_inventory_exit` y luego cambia a `ISSUED`. |
| Salida de venta | Mismo archivo: `_inventory_lines_for_document`, `_validate_stock_for_sale`, `_register_sale_inventory_exit` | Solo si `register_inventory_movement=True`; agrupa productos inventariables por producto y suma `stock_quantity`. Crea y confirma salida `SALE` con fecha `document.issue_date`. No depende de que exista pago. |
| Existencias | `apps/inventory/models.py`: `StockByWarehouse` | Saldo físico por producto/almacén, único por esa pareja. `quantity` tiene tres decimales. No hay saldo persistido de reservas. |
| Aplicación | `apps/inventory/services.py`: `register_exit`, `confirm_movement`, `_apply_existing_movement_stock`, `_update_stock_bulk` | Registrar crea borrador; confirmar aplica stock con bloqueos. Confirmar un movimiento ya confirmado devuelve el mismo movimiento. Entradas, salidas, transferencias y ajustes comparten este servicio. |
| Compromisos | `apps/inventory/selectors.py`: `stock_commitments`, `get_stock_report_enhanced` | Comprometido = suma de `stock_quantity` de líneas inventariables de ventas `DRAFT`, habilitadas para inventario y con almacén. Disponible del reporte = físico menos ese compromiso. No es una reserva asignada ni consumible. |
| Grupo | `apps/inventory/group_stock_selectors.py`: `stock_rows` y consultas operativas; `docs/group-stock-sales-pos.md` | Lee físico y compromisos en una sentencia mediante unión. Consolida con maestro/equivalencias verificadas; filas sin equivalencia quedan fuera del subtotal canónico. El stock de otra empresa es informativo. |
| Pagos | `apps/sales/payment_services.py`: `document_payment_summary`, `register_document_collection`; `apps/pos/models.py`: `SalesPayment` | Registro compartido Ventas/POS. Resumen deriva pagado, saldo y `PENDING/PARTIAL/PAID` de pagos `REGISTERED`; documento no usa su estado general para expresar pago. |
| POS | `apps/pos/services.py`: `checkout_pos_sale`, `complete_pos_transaction` | Checkout emite mediante el servicio de ventas, registra pagos y completa POS. Admite crédito; POS guarda condición y estado de pago independiente. |
| Compras | `apps/purchases/receipt_services.py`: `register_purchase_receipt`; `PurchaseReceipt/Line` | Ya existe precedente de documento físico separado, recepción parcial, cantidades acumuladas, bloqueo de líneas, auditoría y movimiento asociado. Reutilizar el patrón, sin convertir recepción de compra en entrega de venta. |

### Trazabilidad y unidades

`Movement.sales_document` es FK con `related_name="inventory_movements"`: la relación ya admite varios movimientos por venta. `SalesDocument.inventory_movement` e `inventory_movement_id` son propiedades de compatibilidad que devuelven la primera salida `SALE` original. No sirven para representar varias entregas.

`MovementDetail` no referencia la línea comercial original. La agrupación por producto de la salida pierde la correspondencia entre dos líneas del mismo producto. Para entregas parciales se necesita un vínculo explícito por línea.

Las líneas comerciales conservan unidad, factor de conversión y `stock_quantity` de seis decimales; `MovementDetail` también conserva conversión y cantidad base, aunque su cantidad comercial tiene tres decimales. `StockByWarehouse.quantity` tiene tres: hay que definir redondeo/rechazo de fracciones antes de activar entregas. Usar `Decimal`, la conversión congelada en la venta y los normalizadores existentes; cambiar una equivalencia futura no debe alterar una venta emitida.

No se localizaron señales de emisión o pago que apliquen stock en los dominios revisados. Las señales `pre_delete` de inventario protegen catálogos. Los movimientos operativos se generan explícitamente desde servicios, incluyendo devoluciones POS y recepciones de compras.

### Pagos, caja y bancos

`register_document_collection` exige documento cobrable, contexto empresa/sucursal y sesión de caja abierta de la misma moneda; delega en `register_sales_payment`. Este bloquea documento/sesión, valida importes, evita sobrepago y admite clave de idempotencia. `SalesPayment.paid_at` registra el momento del pago; la entrega no debe cambiarlo.

`MeansOfPayment.kind` diferencia efectivo y otros medios. Solo efectivo admite vuelto. `_register_linked_bank_movement` enlaza tesorería si el medio tiene cuenta bancaria configurada, con fecha del pago. `apps/pos/selectors.py` calcula efectivo esperado filtrando medios CASH; una transferencia no debe incrementar ese efectivo. No todos los medios tienen cuenta vinculada: no asumir movimiento bancario automático en todos los casos. Conservar la conciliación y configuración existentes.

Emitir un documento por sí solo no crea un pago. La condición contado/crédito tampoco prueba cobro. El flujo de cobro de ventas depende hoy de caja abierta incluso para medios bancarios; M0 no propone cambiar esta regla financiera.

### Anulaciones y devoluciones actuales

`void_sales_document` admite `ISSUED`, llama a `_register_sale_inventory_reversal` y marca `VOIDED`. La reversión toma la primera salida original y repone todos sus detalles con una entrada `SALE_REVERSAL`. Es correcta solo bajo el supuesto vigente de salida completa: no se puede reutilizar sin adaptar para varias entregas. `cancel_sales_document` cancela borradores sin movimiento.

`void_pos_transaction` añade restricciones de sesión abierta, NV y ausencia de consolidación fiscal, llama a anulación y cancela pagos registrados. No trasladar esta cancelación financiera al servicio de entrega.

`refund_pos_transaction` mantiene `PosReturn/PosReturnLine`, genera entrada física y contempla nota de crédito/reembolso. El máximo actual es cantidad vendida menos devoluciones completadas, no cantidad entregada. `create_credit_note` crea la nota con `register_inventory_movement=False`; una nota monetaria por sí sola no prueba devolución física.

El POS puede consolidar tickets en factura: `create_consolidated_invoice` usa `register_inventory_movement=False` para no repetir salidas. Esa factura no debe volver a reservar ni entregar lo ya despachado por sus tickets.

## 2. Brechas frente a lo solicitado

| Necesidad | Situación actual | Cambio necesario |
| --- | --- | --- |
| Emitido y pagado, sin salida | Emisión llama a salida si inventario está habilitado | Elegir IMMEDIATE/DEFERRED sin usar el interruptor de inventario como modalidad. |
| Reserva firme | Solo compromiso informativo de borradores | Reserva explícita con saldo activo, consumo y liberación. |
| Entregas múltiples | FK de movimiento admite varias, servicios asumen una | Documento/linea de entrega y servicio transaccional por cantidades. |
| Stock protegido | Validación de ventas y salidas compara físico | Validar disponibilidad y proteger reservas en todos los egresos. |
| Entrega independiente del cobro | No existe entidad de entrega | Servicio sin llamadas a cobros, caja, emisión ni totales financieros. |
| Histórico verificable | Movimiento agregado por producto, vínculo migrado | Clasificación por evidencias y conciliación; no asumir entrega universal. |
| Indicadores separados | Ventas y stock operan con sus fuentes actuales | Agregados separados de vendido, entregado, pendiente y reservado. |

La validación de inventario permite negativos por almacén o por `CompanyOperationalSettings.inventory_allow_negative_stock`. Esa excepción actualmente salta la comprobación física. No debe convertirse en permiso para consumir reservas ajenas.

## 3. Propuesta adaptada al código real

Inspiración conceptual: separar documento comercial, cobro y cumplimiento físico, con reservas y entregas parciales. No se pretende reproducir modelos ni reglas contables de Odoo/ERPNext ni afirmar equivalencia con una versión específica.

### Modelos y fuentes de verdad propuestas

1. Ampliar `SalesDocument` con `delivery_mode` (`IMMEDIATE` predeterminado para nuevas ventas, `DEFERRED`) y `expected_delivery_date` opcional. Mantener estado documental y `document_payment_summary`. La entrega parcial será un estado derivado, no una tercera modalidad.
2. Añadir `SalesDelivery` en ventas: UUID, documento protegido, almacén protegido, fecha/hora efectiva, receptor, responsable, observaciones, estado operativo DRAFT/CONFIRMED/CANCELLED, clave idempotente y movimiento OneToOne nullable hasta confirmar. Reutilizar inicialmente el código operativo de `Movement` como constancia; un correlativo propio solo si se aprueba su necesidad. Empresa y sucursal se obtienen del documento y almacén; evitar tres autoridades independientes del contexto.
3. Añadir `SalesDeliveryLine`: entrega, línea de venta protegida, cantidad comercial y base con conversión congelada, referencia al detalle de movimiento. Una línea comercial por entrega, sin duplicados; un detalle por línea de entrega permite trazabilidad incluso si se repite producto. Producto y unidad derivan de la línea original; snapshots adicionales solo para necesidad histórica explícita.
4. Añadir `StockReservation` en inventario: UUID, línea de venta protegida, almacén protegido, cantidad base asignada, consumida y liberada; auditoría de actor/fecha y motivo en `AuditLog`. Saldo activo = asignada − consumida − liberada. Empresa/sucursal derivan de relaciones protegidas y se validan explícitamente. No se encontró entidad existente que represente esta asignación. No agregar otro campo reservado a `StockByWarehouse`.

Una reserva por línea y almacén permite asignaciones adicionales al mismo registro bajo bloqueo; no moverla de almacén: liberar y asignar otra. Estado de reserva derivado de sus cantidades. Toda modificación debe auditar el delta y el motivo. Si se necesita historial consultable sin reconstruir auditoría, evaluar eventos de reserva como ampliación posterior.

`delivery_status` se calcula en un selector único, sin campo mutable inicialmente: NOT_REQUIRED si no hay líneas físicas elegibles; PENDING si hay pendientes sin entregas; PARTIAL si hay entregas y saldo; DELIVERED si se cumplió todo; CANCELLED si se canceló el saldo completo sin ninguna entrega. Una venta anulada parcialmente entregada debe mostrar además saldo cancelado e historial: no esconder entregas detrás de CANCELLED. Se propone registrar cancelación del pendiente por línea (cantidad, motivo, usuario/fecha), separada de la liberación de reserva: liberar no cancela la obligación de entregar. Resolver esta decisión antes de M1.

Por línea: pendiente = vendida − entregada acumulada − pendiente cancelada; reservado activo es independiente y puede ser menor que pendiente. Las devoluciones no restan de entregado acumulado ni reabren obligación: se muestran aparte. Reposición requiere operación explícita futura.

Servicios y líneas libres/no inventariables: inicialmente NOT_REQUIRED para logística de almacén; no reservar ni mover stock. Documento mixto calcula estado solo sobre líneas elegibles. Una venta con `register_inventory_movement=False` no debe clasificarse automáticamente como servicio: puede ser consolidación o una excepción histórica; bloquear activación logística hasta clasificar su motivo.

### Relaciones propuestas

```mermaid
erDiagram
    Company ||--o{ Store : contiene
    Store ||--o{ Warehouse : contiene
    Store ||--o{ SalesDocument : emite
    SalesDocument ||--|{ SalesDocumentLine : contiene
    SalesDocument ||--o{ SalesPayment : cobra
    SalesDocument ||--o{ SalesDelivery : cumple
    SalesDelivery ||--|{ SalesDeliveryLine : contiene
    SalesDocumentLine ||--o{ SalesDeliveryLine : entrega
    SalesDocumentLine ||--o{ StockReservation : asigna
    Warehouse ||--o{ StockReservation : reserva
    Warehouse ||--o{ StockByWarehouse : saldo
    Product ||--o{ StockByWarehouse : fisico
    SalesDelivery ||--o| Movement : confirma
    SalesDocument ||--o{ Movement : trazabilidad
    Movement ||--|{ MovementDetail : aplica
    MovementDetail ||--o| SalesDeliveryLine : respalda
```

`SalesDelivery`, `SalesDeliveryLine` y `StockReservation` son propuestas nuevas; las demás entidades existen. El producto de una reserva se obtiene de su línea comercial.

### Disponibilidad y transición de los compromisos actuales

Fuente propuesta: físico = `StockByWarehouse.quantity`; comprometido firme = suma de saldos de reservas; disponible = físico − comprometido firme. Los borradores actuales expresan demanda tentativa sin garantía. Recomendación: mostrarlos aparte como demanda en borradores y, si se conserva, disponibilidad estimada tras borradores. No sumarlos otra vez al compromiso firme de una venta emitida.

Esto cambia deliberadamente el significado actual del reporte: debe aprobarse y actualizarse en el mismo despliegue en `stock_commitments`, reporte local y consultas grupales. Alternativa si se exige reserva firme en borrador: asignación explícita con vencimiento y liberación al editar/cancelar, de mayor alcance; no recomendada para la primera versión.

Reserva DEFERRED recomendada: completa o rechazo atómico si falta disponible. Sin reservas negativas aunque se permita físico negativo. Como alternativa aprobable, reserva parcial explícita con pendiente sin reservar visible; nunca declarar cubierto lo faltante. No incluir esa alternativa silenciosamente en el primer incremento.

Una entrega consume su propia reserva; comprobar disponibilidad descontando compromisos ajenos y dando crédito únicamente a la reserva propia que consume. Con política negativa habilitada, una venta inmediata puede mantener la excepción existente, pero no reducir por debajo de los compromisos ajenos cuando existan. Ajustes que revelen faltante físico necesitan diagnóstico de reservas afectadas y autorización explícita; no liberar reservas silenciosamente. Transferencias, salidas manuales y devoluciones de compra también deben respetar el compromiso firme. Las entradas de compra mantienen su flujo actual.

Ejemplo esperado: 500/0/500 → reservar 100: 500/100/400 → entregar 30: 470/70/400 → entregar 40: 430/30/400 → entregar 30: 400/0/400 (físico/comprometido/disponible).

### Flujo, permisos e integridad

- IMMEDIATE: emisión y entrega automática en la misma transacción; un único movimiento generado por el nuevo servicio. Retirar la llamada paralela a la salida antigua. No agregar paso al vendedor ni registrar reserva duradera para una operación instantánea.
- DEFERRED: emitir y asignar reserva en una transacción, sin movimiento físico. Pago antes/después mediante servicios actuales. Fecha prevista reprogramable con auditoría, sin tocar fecha de pago/emisión.
- Entrega: comprobar contexto y permiso, bloquear documento/líneas/reservas/saldos, validar cantidades finitas positivas y pendientes, crear líneas y salida, confirmar una sola vez, consumir reservas y auditar. Fecha efectiva propia; sin nuevo comprobante ni pago.
- Orden de bloqueo global documentado: respetar primero bloqueos POS/sesión de los flujos existentes; armonizar documento, serie/sucursal usada por numeración de movimientos, líneas, saldos ordenados por producto/almacén y reservas. Analizar el bloqueo de `Store` en `Movement.save` antes de fijar orden definitivo: agregar bloqueos aislados puede producir interbloqueos.
- Para saldos inexistentes usar un ancla estable y unicidad producto/almacén; `select_for_update` sobre una consulta vacía no bloquea futuras inserciones. Todos los escritores de stock deben compartir el protocolo.
- Restricciones: cantidades positivas en entrega, reserva no negativa y consumida + liberada ≤ asignada; unicidad entrega/línea, reserva/línea/almacén y clave idempotente por contexto; movimiento único por entrega. Sumatorios entre filas y pertenencia multiempresa requieren servicio/bloqueo, no un CHECK entre tablas.
- Repetir confirmación con misma clave y contenido devuelve resultado; clave reutilizada con contenido diferente falla. La emisión actual rechaza documentos no DRAFT; conservar rechazo seguro o devolver resultado validado, sin generar nuevas salidas. CSRF, POST, token de formulario y patrón POST/redirect/GET en MVT.
- Nuevos permisos de lectura/registro/confirmación/cancelación logística según convenciones del seed; consultar `user_can_access_context` y `user_has_company_permission` en empresa y sucursal, y volver a validar en servicio. Un manager con alcance no sustituye validaciones explícitas del actor y relaciones.
- No asignar stock por SKU ni por disponibilidad de grupo. Consolidar reservas solo con vínculos a maestro y factores verificados, aplicando permisos existentes. Conservar exclusión de borrador firmado sin excluir reservas ajenas.

## 4. Interfaz, informes e integraciones

Reutilizar `templates/sales/document_form.html`, formulario existente y selector de almacén. Modalidad inmediata predeterminada; pendiente revela fecha prevista y observaciones. Recojo/despacho queda opcional hasta confirmar necesidad, sin introducir logística externa.

En listado/detalle mostrar estados documental, pago y entrega por separado, cantidades vendida/entregada/pendiente/reservada y cancelada cuando aplique. Historial con responsable, fecha y enlaces a movimientos. Reutilizar `apps/core/templatetags/table_actions.py` y `templates/components/table_actions.html` según [table-actions.md](table-actions.md); acciones condicionadas por permiso/estado y validación servidor.

Ventas → Entregas: pendientes e historial; filtros por empresa autorizada, sucursal, almacén, cliente, comprobante, estado, fecha de venta/prevista y atraso. Columnas de comprobante, cliente, ambas fechas, almacén, estado de pago/entrega y acciones. Constancia interna imprimible, sin presentarla como GRE SUNAT. Atraso = fecha prevista anterior a fecha local y pendiente positivo vigente.

`apps/sales/product_report.py` parte de `SalesDocumentLine`, descuenta notas por motivos explícitos y usa conversiones congeladas. Mantener esa fuente para vendidos. No unir directamente pagos × entregas × reservas: usar agregados independientes/subconsultas para evitar multiplicar filas y totales. Informes de entregado usan fecha de entrega; pendientes y reservas son saldos a fecha de consulta. Reportes históricos a fecha de corte necesitarían eventos suficientes, no solo saldos actuales.

Agregar reportes de pendientes por cliente/producto, reservas e historial. Alertas inicialmente en pantalla; notificaciones programadas solo después de definir responsable, frecuencia y mecanismo existente en `docs/notifications.md`. No incorporar contabilidad, GRE, comercio electrónico, preparación ni transporte. La entidad de entrega y sus referencias dejan punto de integración futuro. API v1 debe conservar contratos actuales con valores predeterminados; no modificar Next.js.

## 5. Anulación y devolución objetivo

Sin entrega: liberar saldo reservado y cancelar obligación pendiente, sin entrada física. Mantener flujos fiscales/financieros existentes de forma explícita.

Entrega parcial: cancelar solo pendiente y liberar reserva correspondiente; preservar entregas confirmadas. Desacoplar el automatismo de reposición de `void_sales_document` para estos documentos. Una anulación fiscal no demuestra recepción física de mercadería.

Entrega total: devolución por cantidades efectivamente entregadas menos devoluciones previas, trazada a líneas originales y, cuando corresponda, entregas. Reutilizar `PosReturn` y movimientos inversos donde aplique; definir una entrada equivalente para ventas fuera de POS sin inventar que hoy exista un flujo completo. No borrar entregas confirmadas, no reabrir reserva ni duplicar nota/reembolso. Devoluciones con varias entregas necesitan asignación auditable por línea; no revertir la primera salida completa.

## 6. Migración y compatibilidad histórica

Evidencia histórica: `billing/0005_consolidate_sales_documents.py`, `sales/0005_rename_voucher_to_sales_document.py`, `sales/0012_sales_document_issue_datetime_and_legacy_relation.py`, `inventory/0019_movement_sales_document.py` y `sales/0013_remove_salesdocument_inventory_movement.py`. La migración 0019 copia el vínculo anterior al movimiento y propaga a reversos; después se elimina la FK antigua. Un vínculo ausente no prueba ausencia de entrega.

Plan posterior, nunca ejecutado en M0:

1. Migraciones aditivas y marcador explícito de revisión logística histórica. No rellenar todos los documentos como DELIVERED ni DEFERRED. IMMEDIATE por defecto solo para nuevas operaciones.
2. Comando de auditoría en modo lectura/dry-run: clasificar por empresa/sucursal/almacén, movimientos SALE confirmados/revertidos, detalles base, reversos, devoluciones POS, documentos consolidados e interruptor de inventario. Exportar conteos y discrepancias sin datos sensibles innecesarios.
3. Conservar entregas históricas inferidas como evidencia de salida registrada, sin afirmar comprobación física independiente. Crear asociación de entrega a movimiento existente solo si cantidades y contexto concilian. Jamás llamar a emisión, confirmar movimiento existente para reconstruir ni crear reservas sobre salidas ya aplicadas.
4. Productos repetidos en líneas, conversiones incompatibles, movimientos huérfanos, falta de vínculo, varias salidas, reversiones/devoluciones inconsistentes y documentos con inventario desactivado son ambiguos. No repartir arbitrariamente una salida agregada entre líneas: revisión manual con registro de decisión. Bloquear nueva entrega de históricos sin resolución.
5. NV facturadas: mantener obligación en documento operativo de origen, factura fiscal como referencia. No duplicar entrega en ambos. Definir presentación agregada para usuario.
6. Aplicación por lotes idempotentes con manifiesto de IDs/huellas y auditoría; ensayar en copia anonimizada. Verificar físico y pagos idénticos antes/después. Prueba de reversión del backfill que elimine solo metadatos creados por lote sin operaciones posteriores.
7. Tras nuevas entregas reales, no hacer rollback eliminando historia ni retroceder a código que ignore reservas. Deshabilitar nuevas pendientes, conservar lectura y resolver por migración correctiva. Copia de seguridad y conciliación antes del despliegue aprobado; ninguna ejecución en producción está autorizada por este diagnóstico.

## 7. Archivos previstos

| Acción | Rutas |
| --- | --- |
| Ampliar modelos y migraciones | `apps/sales/models.py`, `apps/inventory/models.py`, nuevas migraciones de ambos dominios; permisos en seed siguiendo convenciones existentes. |
| Separar servicios | `apps/sales/services.py`; nuevos `apps/sales/delivery_services.py`, `delivery_selectors.py`, `delivery_forms.py`; nuevo `apps/inventory/reservation_services.py`. |
| Proteger stock | `apps/inventory/services.py`, `selectors.py`, `group_stock_selectors.py`; revisar consultas de catálogo en `apps/api/v1/inventory/` y etiquetas de saldo para no presentar físico como disponible. |
| Integrar operación | `apps/pos/services.py`, `apps/sales/payment_services.py` solo si se precisa ajuste de integración; mantener ledger y reglas financieras. Revisar `apps/purchases/receipt_services.py` para egresos inversos. |
| MVT | `apps/sales/forms.py`, `selectors.py`, `urls.py`, `views/documents.py`; nueva `views/deliveries.py`; templates existentes de documento y nuevos de entregas/constancia; navegación donde se define Ventas, localizada al implementar. |
| Browser y API | `static/js/sales/document-lines.js`, POS solo si se habilita DEFERRED allí; `apps/api/v1/sales/`, `apps/api/v1/pos/` para compatibilidad/validación. |
| Informes | `apps/sales/reports.py`, `product_report.py`, `views/reports.py`, `group_selectors.py`; nuevos selectores/exportaciones de cumplimiento y reservas. |
| Histórico y pruebas | Nuevo comando en `apps/sales/management/commands/`; pruebas en `apps/sales/tests/`, `apps/inventory/tests/`, `apps/pos/tests/`, regresiones de compras/grupos; documentación en `docs/`. |

No se requiere modificar el frontend Next.js ni refactorizar el monolito.

## 8. Plan incremental y aceptación

| Hito | Resultado y condición de aceptación |
| --- | --- |
| M0 | Aprobar este diagnóstico y decisiones siguientes antes de código funcional. |
| M1 | Separación interna emisión/entrega con IMMEDIATE equivalente al comportamiento anterior; modelos aditivos y lectura histórica segura. No exponer todavía DEFERRED. |
| M2 | Reservas transaccionales y disponibilidad unificada local/grupal; proteger todos los egresos; acordar transición de borradores. |
| M3 | Emitir pendiente y entregar contra reserva sin nuevos pagos/salidas duplicadas. |
| M4 | Cantidades parciales, historial, cancelación de pendiente y devoluciones acotadas a entregado. |
| M5 | Formularios, listados, permisos, acciones e impresión con estados separados. |
| M6 | Reportes de cumplimiento, filtros de atrasos y alertas; vendidos y financiero invariantes. |
| M7 | PostgreSQL concurrente, suite completa, ensayo histórico/reversión, revisión visual y documentación final. |

M2–M4 y adaptaciones de anulaciones/devoluciones deben activarse conjuntamente para DEFERRED; pueden desarrollarse en incrementos internos pero no publicarse como estados operativos incompletos. M1 solo se activa si conserva equivalencia inmediata y no rompe la clasificación histórica. M5 acompaña la primera activación para que pendientes y reservas sean visibles. No usar un simple campo que omita la salida sin crear reserva.

## 9. Estrategia de pruebas

Base aislada: preferir `config.settings_test_postgres` (host loopback y puerto local explícito; no hereda credenciales de la aplicación). Verificar que el clúster sea descartable antes de ejecutar. SQLite `config.settings_test` sirve para pruebas rápidas, no acredita bloqueos concurrentes. No usar configuración de producción ni leer/imprimir `.env` para preparar la auditoría.

Pruebas por comportamiento a incorporar tras aprobación:

| Casos solicitados | Comprobaciones principales |
| --- | --- |
| 1–2: inmediata pagada/crédito | Una entrega y una salida, crédito sin pago inventado; totales sin cambios. |
| 3–4: pendiente pagada/crédito | Físico intacto, reserva completa, estados independientes y fechas de pago conservadas. |
| 5–7: parciales y saldo final | Secuencia 100 → 30/40/30, saldo reservado 70/30/0, físico 470/430/400, disponible 400. Historial por línea/movimiento. |
| 8: insuficiencia | Rechazo atómico de reserva completa; política negativa no toma reservas ajenas; sin residuos de emisión. |
| 9: concurrencia | `TransactionTestCase` PostgreSQL, conexiones independientes y sincronización: dos ventas, entrega frente a cancelación, reserva frente a transferencia, primera creación del saldo, productos en orden inverso. |
| 10–11: exceso y reenvío | Exceso pendiente falla; mismo token devuelve misma entrega; token con contenido diferente falla; doble confirmación no modifica stock. |
| 12–14: anular/devolver | Sin salida no hay entrada; parcial libera solo saldo; devolución ≤ entregado menos devuelto; no reabre reserva ni duplica reembolso. |
| 15–16: unidades y líneas | Conversión congelada, redondeo, producto repetido en dos líneas, cantidades finitas, servicios y VARIOS sin stock. |
| 17–19: alcance y grupos | Almacenes separados, UUID de otro contexto rechazado, mismo SKU sin vínculo no consolida, equivalencia pendiente no suma; permisos revocados se respetan. |
| 20: históricos | Backfill idempotente sin tocar saldos/pagos, casos ambiguos bloqueados, consolidación fiscal sin doble obligación, reversión de metadatos ensayada. |
| 21: transferencia | Pago una vez en fecha efectiva, banco según configuración, caja efectivo intacta; entregar luego no crea ingresos. |
| 22: regresiones | Ventas/POS/compras/inventario/reportes/grupos; exportar vendidos antes/después de varias entregas produce mismas cantidades comerciales. |

Reutilizar suites `test_documents`, `test_payments`, `test_document_concurrency` de ventas; `test_sales_foundation`, `test_services`, `test_group_stock`, `test_operational_group_stock` de inventario; `test_inventory_concurrency` y servicios POS. Añadir pruebas HTTP de permisos/CSRF/acciones y revisión visual con capturas cuando haya UI.

Comandos previstos, no ejecutados en M0:

```powershell
python manage.py test apps.sales apps.inventory apps.pos apps.purchases --settings=config.settings_test_postgres
python manage.py test --settings=config.settings_test_postgres
python manage.py makemigrations --check --dry-run --settings=config.settings_test
python manage.py check --settings=config.settings_test
```

Ejecutar además las pruebas JavaScript existentes afectadas con Node, siguiendo sus archivos `.cjs`. Registrar errores previos por identificador y causa; no tratar fallos históricos como autorización para ignorar regresiones nuevas.

## 10. Riesgos y decisiones pendientes de aprobación

| Riesgo | Mitigación requerida |
| --- | --- |
| Salida antigua más entrega automática | Único servicio propietario del egreso; prueba de equivalencia IMMEDIATE. |
| Doble cómputo de borrador y reserva | Sustitución coordinada del selector; demanda tentativa separada. |
| Reservas consumidas por egresos ajenos | Protección común en inventario, incluyendo manuales/transferencias y negativos. |
| Reposición indebida al anular | Cancelación del saldo separada de devolución física y fiscal. |
| Histórico falsamente entregado | Clasificación por evidencia y revisión de ambigüedades; no activar entrega por defecto. |
| Diferencia de precisión | Política de cantidades compatible con físico a tres decimales, probada antes de reservas. |
| Interbloqueos y carreras | Orden de bloqueos global, ancla para filas inexistentes, pruebas PostgreSQL. |
| Duplicación en informes o factura consolidada | Fuentes separadas y agregaciones previas; obligación en documento operativo. |
| Fuga entre empresas | Relaciones protegidas, validación de contexto/actor, equivalencias verificadas. |

Decisiones recomendadas para aprobar M1–M4:

1. Parcial como estado derivado; solo IMMEDIATE/DEFERRED como modalidades.
2. Reserva completa obligatoria para DEFERRED inicial; faltantes rechazan la operación. Reserva parcial explícita queda fuera hasta aprobación específica.
3. Reservas firmes al emitir; borradores pasan a demanda tentativa visible separadamente.
4. Nuevo documento y líneas de entrega en ventas, reserva en inventario; contexto derivado para evitar duplicación de empresa/sucursal.
5. Cancelación explícita de pendiente por línea y conservación de entregado acumulado tras devolución.
6. Definir el tratamiento de negativos con reservas ajenas y ajuste por faltante físico; se recomienda no permitir consumo ordinario de compromisos ajenos.
7. Confirmar precisión de cantidades y regla para líneas no inventariables; resolver excepciones `register_inventory_movement=False` y facturas consolidadas.
8. Histórico ambiguo bloqueado para nuevos despachos hasta conciliación. Constancia usa código del movimiento inicialmente; decidir si se exige numeración propia.
9. POS conserva inmediata por defecto; decidir si DEFERRED estará disponible allí desde la primera activación o después del piloto MVT.

La aprobación debe resolver estas reglas operativas. Hasta entonces el único entregable es este diagnóstico; no se habilita funcionalidad ni se prepara una migración ejecutable.
