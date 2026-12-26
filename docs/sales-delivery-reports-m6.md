# M6 · Control de entregas

La [revisión posterior a M7](sales-delivery-review.md) agrega incidencias por ventas anuladas en tránsito y saldos sin cobertura. El aviso por anulación en tránsito se genera incluso sin fecha prevista.

El reporte se abre desde Reportes → Control de entregas o desde Ventas → Entregas. Usa la empresa y sucursal activas, con acceso de lectura de documentos de ventas. El usuario cambia de contexto mediante el selector habitual. El almacén pertenece a esa sucursal. La exportación Excel usa los mismos filtros y conserva códigos de texto. Las cantidades se muestran por línea y unidad, sin totales entre productos.

| Vista | Fuente y significado |
| --- | --- |
| Pendientes | Líneas físicas de ventas vigentes con saldo vendido menos despachado. El saldo reservado se muestra aparte. |
| Reservados | Saldo activo de StockReservation en unidades base, con físico, comprometido y disponible del almacén. |
| En tránsito | Líneas de despachos abiertos, distinguiendo tránsito, incidencia y retorno solicitado. |
| Recepciones | Evento real DELIVERED. El recibido histórico se conserva tras un retorno. La cantidad en poder del cliente descuenta retornos físicos y devoluciones POS. |
| Incidencias y retornos | Último estado de cada envío, motivo y casos por revisar. Un retorno de venta vigente requiere resolución comercial. |

Los indicadores cuentan documentos pendientes, despachos en tránsito, recepciones confirmadas, despachos fallidos y retornos por resolver. El atraso cuenta documentos con despacho vencido y envíos con recepción vencida. Una misma venta puede tener ambas obligaciones. Los filtros sin fechas incluyen meses anteriores. Emisión corresponde al comprobante, salida al movimiento y recepción al evento. La fecha prevista corresponde al despacho de la venta o a la recepción del envío. Las fechas usan la zona activa de Django, configurada en America/Lima.

Las consultas precargan relaciones por lotes. El resumen comercial de pagos y las líneas físicas se procesan por separado. Las facturas consolidadas quedan fuera del cálculo logístico. El reporte usa la sucursal actual y no consolida unidades entre empresas. El stock grupal utiliza las equivalencias verificadas de inventario.

## Alertas

El comando existente `python manage.py sync_notifications --company UUID --store UUID` sincroniza compras y entregas. Se puede ejecutar sin argumentos para todas las sucursales activas. La migración notifications.0002 amplía las opciones de tipo. La ejecución identifica despacho vencido, recepción vencida, fallo, retorno solicitado y retorno sin resolución comercial. Sin fecha no se calcula vencimiento. Cada aviso conserva una clave por origen, situación y contexto. La siguiente sincronización resuelve los casos cerrados y reactiva los recurrentes. El acceso se verifica al asignar destinatarios y al consultar o marcar avisos. La aplicación requiere programar el comando con el mecanismo de ejecución existente.

La desactivación de reparto bloquea nuevos transportes y reintentos. El historial sigue accesible y se permite registrar incidencias, recepción y retorno de envíos previos. Para un nuevo intento se requiere reactivar el transporte. Si no corresponde, el responsable puede solicitar el retorno y confirmar la entrada real. Las reservas y el recojo siguen disponibles.

## Validación

La línea base focalizada de PostgreSQL 18 aprobó 105 pruebas. La ejecución ampliada incluyó 966 pruebas con 98 fallos y 246 errores. Se añadieron a la referencia anterior los módulos de empresas, administración y notificaciones. Los 19 errores de compras en notificaciones se debieron a la falta de habilitación de tipos por sucursal en los datos de prueba. Se agregó la habilitación en el fixture. La prueba histórica de reservas detectó una migración de notificaciones creada durante la ejecución inicial. Se verificó nuevamente con el grafo completo. La batería de 131 casos aprobó ambas correcciones.

La evidencia local se conserva en `.venv/m6focus.json`, `.venv/m6base.json`, `.venv/m6check.json` y `.venv/m6accept.json`. Las verificaciones usan bases de pruebas descartables.

La aceptación M6 aprobó 62 de 62 casos. La verificación final M7 aprobó 137 de 137, incluidos los de M6. Consultar el [cierre y los límites de validación](sales-delivery-release-m7.md).
