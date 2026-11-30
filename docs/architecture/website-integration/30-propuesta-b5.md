# B5 — gestión y trazabilidad de solicitudes comerciales

29/11/2026. **Propuesta de arquitectura y contratos; ninguna funcionalidad B5 implementada ni migración generada.** No condiciona la auditoría B4-D6 a añadir checkout/pagos. Requiere cerrar bloqueantes del [informe28](28-auditoria-b4-d6.md) antes de anunciar recepción/aceptación comercial en un piloto.

## Punto de partida y responsabilidades

Fuentes existentes: `apps/websites/models.py:CommercialOrderRequest`, `order_requests.py`, `apps/api/v1/commercial_accounts/orders.py`; `apps/sales/models.py:SalesQuotation` y `apps/sales/services.py:create_quotation`; `apps/core/models.py:AuditLog`; `apps/notifications/{models,services,selectors}.py`. D5 solo tiene PREPARED/CANCELLED y EXPIRED derivado al leer; no hay bandeja administrativa, recepción/aceptación ni conversión. La apertura de wa.me no puede utilizarse como acuse de recibo.

Next conserva `/cuenta/solicitudes` para el titular y el editor Website actual para CMS. La operación comercial/ERP de B5 debe vivir preferentemente en **Django**, consistente con la separación actual Next web/catálogos y Django ERP. Propuesta de ruta HTML `/websites/<website_id>/solicitudes/`, dentro del layout/menús existentes de Django; requiere revisión final de navegación antes de implementarla. No crear CMS, identidad, inventario, maestro de clientes, motor de precios, sistema de notificaciones ni autenticación paralelos. Los endpoints DRF permiten reutilizar contratos si posteriormente se autoriza una pantalla Next; no mantener dos bandejas independientes.

## Modelo y estados propuestos

Extender el `CommercialOrderRequest` existente con campos aditivos: `version` para concurrencia; `received_at/by`, `decided_at/by`, `decision_reason`; vínculo protegido opcional a `SalesQuotation` y fecha/actor de conversión. No reescribir `offer`, `privacy_notice`, `destination_phone`, `editorial_revision` ni `share_confirmed` históricos. No borrar cuentas/clientes al cambiar estados.

| Estado origen | Acción explícita | Estado resultante | Condición |
| --- | --- | --- | --- |
| PREPARED vigente | Registrar recepción | RECEIVED | Operador autorizado; recepción consciente, nunca por GET/WhatsApp |
| PREPARED vigente | Cancelar por titular | CANCELLED | Contrato D5 conservado mientras no esté recibida |
| PREPARED vencida | Leer | EXPIRED derivado | Sin escritura GET; recepción tardía exige nueva solicitud, no aceptación silenciosa |
| RECEIVED | Aceptar | ACCEPTED | Revisión humana y oferta vigente/reconciliada con confirmación correspondiente |
| RECEIVED | Rechazar | REJECTED | Motivo codificado y mensaje público saneado |
| ACCEPTED | Convertir expresamente | ACCEPTED + vínculo cotización | Crear una sola cotización ERP en borrador, sin venta/cobro/reserva |

Mantener conversión como vínculo separado evita confundir estado comercial y ciclo del documento ERP. `ACCEPTED` significa aceptar tramitar la solicitud según política aprobada; no prometer entrega, reserva ni venta emitida. El texto debe aprobarse con negocio antes de implementar.

La expiración de15min de D5 aplica a PREPARED y a su oferta/enlace. En B5 una solicitud ya RECEIVED requiere plazo operacional propio y oferta revalidada antes de aceptar/convertir: no extender automáticamente la validez de un precio. Una ACCEPTED puede requerir nueva revisión de precio antes de conversión. Cambios de unidades/precio/impuestos no deben sobrescribir el snapshot original. Primera versión: conflicto409, registrar revisión y obtener confirmación explícita antes de continuar; diseñar contrato de reconfirmación con negocio antes de habilitar esa rama.

Para cancelación tras recepción proponer409 y contacto con empresa; no ampliar unilateralmente el POST D5 para cancelar una cotización aceptada. Compatibilidad frontend: agregar estado público legible y tolerancia a valores conocidos nuevos; desplegar lectura compatible antes de habilitar escrituras B5. Historial existente conserva PREPARED/CANCELLED/EXPIRED y ownership.

## Permisos y aislamiento

- Usar JWT/contexto laboral vigente para APIs administrativas y sesión Django con CSRF para HTML. Nunca aceptar JWT comercial como permiso administrativo.
- Permisos propuestos `read.websites.requests`, `receive.websites.requests`, `decide.websites.requests`, `convert.websites.requests`; nombres sujetos al catálogo de permisos existente. ADMIN/superusuario según política actual; delegación explícita por Company/Store. CMS puro no recibe estos permisos por publicar contenido.
- Resolver Website por UUID y Company activa/membresía actual; construir queryset scoped antes de buscar la solicitud. UUID ajeno404; sesión ausente401; falta de permiso403. Revalidar en cada acción y en cambio de empresa/sucursal.
- Solicitudes D5 tienen Website/Company pero **no sucursal de atención explícita**. No derivarla de cualquier almacén ni del contexto que casualmente esté seleccionado. Antes de B5 aprobar Store de atención del Website mediante configuración existente ampliada, o selección explícita autorizada al recibir; validarla contra Company y alcance del operador. Hasta entonces no notificar ni convertir.
- Minorista/mayorista/titular: APIs propias existentes, sin bandeja/PII de otros. Proyección administrativa mínima, contactos solo si finalidad/permiso lo requieren; notas internas nunca en DTO público.
- Revocación de membresía, cambio Customer o inactivación Company invalida operación vigente; el historial no elimina evidencia. Definir con negocio si operar historial recibido continúa permitido con comercio desautorizado: propuesta sí para atención/cancelación humana autorizada, nuevas solicitudes no.

## Contratos DRF propuestos

Base `/api/v1/`; slash final; JSON; privado no-store/Vary Authorization; sin importar IDs ajenos al scope. Son rutas nuevas diseñadas, **no disponibles hoy**.

| Método / ruta | Función / cuerpo |
| --- | --- |
| GET `/websites/{websiteId}/order-requests/` | Bandeja paginada limit/offset, estado y rango de fechas; orden estable por fecha/UUID. Sin búsqueda global de clientes |
| GET `/websites/{websiteId}/order-requests/{id}/` | Detalle administrativo scoped, ETag de versión, snapshot original, estado, acciones permitidas y vínculo ERP si autorizado |
| POST `.../{id}/receive/` | `{storeId}` si aún no fue asignado, con ETag/If-Match e Idempotency-Key |
| POST `.../{id}/decision/` | `{decision:"ACCEPT"\|"REJECT", reasonCode, publicMessage?}`; DTO estricto, motivo requerido al rechazar |
| POST `.../{id}/quotation/` | `{storeId, seriesId, reviewedOfferFingerprint}`; confirmar/revalidar reglas y crear borrador explícito |
| GET `.../{id}/events/` | Proyección paginada/saneada desde auditoría existente; permiso administrativo, sin secretos ni nota interna al cliente |

Respuesta de detalle/acción: `websiteId`, `id`, `reference`, `status`, `version`, `createdAt`, `receivedAt`, `decidedAt`, `offer` histórico, `reviewRequired`, `allowedActions`, `quotation` mínima. ETag separado de ETag CMS/catálogo. No exponer costo/proveedores/listas internas en DTO público. Motivos y mensajes con límites y validación, sin HTML arbitrario.

Resultados propuestos: 200 consulta/transición o replay,201 primera conversión,400 DTO inválido,401/403/404 scope,409 transición/expiración/oferta/serie/Customer/idempotencia conflictiva,412 versión obsoleta,428 If-Match ausente,503 esquema no disponible. CORS debe permitir If-Match e Idempotency-Key solo con orígenes autorizados. Exportar OpenAPI acotado y probar preflight desde navegador.

Concurrencia: `transaction.atomic`, bloqueo de solicitud y recursos ERP en orden consistente, relectura de grants/estado, compare-and-swap por versión, auditoría dentro de transacción. Reintento con la misma clave/cuerpo devuelve el resultado persistido, aunque el If-Match original ya sea antiguo; validar ownership antes de buscar replay. Misma clave con cuerpo distinto409. Una conversión existente no crea otro documento aunque llegue con otra clave: constraint/vínculo protegido más bloqueo. No usar caché local como garantía de idempotencia. Definir registro persistente mínimo de acciones/replays; reutilizar la protección existente cuando sea semánticamente equivalente, no reutilizar la clave de preparación para una acción distinta.

## Conversión a cotización ERP

Reutilizar `create_quotation` y `SalesQuotation`, numeración, normalización de líneas/unidades, impuestos y auditoría existentes. Incorporar un servicio de orquestación en dominio Website que valide Website/Company, cuenta/Customer, Store y serie antes de llamar al servicio de ventas; no copiar la lógica de cálculo a React ni llamar una vista HTML como API interna.

1. Bloquear solicitud ACCEPTED y comprobar que no tiene cotización vinculada.
2. Validar Customer vigente de la misma Company y datos fiscales/comerciales requeridos; bloquear conversión si faltan. El Customer mínimo del registro puede no satisfacer emisión/cotización; no inventar documento/dirección.
3. Recalcular con los servicios de precios vigentes y la política minorista/mayorista aprobada. Si difiere la huella revisada, devolver409, conservar snapshot y pedir reconfirmación; no transferir importe del navegador como autoridad.
4. Validar Store/serie y permisos de ventas correspondientes; mapear unidades/impuestos con utilidades ERP. Crear cotización borrador, vincularla y auditar en la misma transacción.
5. Ningún movimiento/reserva de stock, pago, comprobante ni venta automática. La aprobación posterior del documento ERP sigue su propio flujo.

Aceptación de prueba: dos operadores concurrentes/reintento producen una sola cotización, mismo vínculo y numeración consistente; rollback DB no deja vínculo ni documento parcial; producto/Customer/serie A/B se rechazan antes de escribir.

## Notificaciones y auditoría

Reutilizar Notification/NotificationRecipient y servicios del módulo actual. Notification exige Store: resolver primero la decisión de sucursal anterior; no agregar un Store ficticio ni globalizar el modelo para acomodar el piloto. Añadir tipos comerciales específicos en una migración futura, con deduplicación por solicitud/acción/versión/Company/Store.

Eventos propuestos: solicitud preparada→bandeja de operadores; recibida/decidida/cotización vinculada→interfaz del titular y operadores autorizados según finalidad. Comenzar con notificación interna; email comercial y cualquier WhatsApp API requieren propuesta/consentimiento/proveedor aparte. `transaction.on_commit` para disparar sincronización; evento persistido y reconciliación idempotente para recuperar fallos, sin perder la transición si falla la entrega. No reutilizar un correo de verificación de cuenta como plantilla de marketing.

AuditLog registra acción, actor, Company/Website/solicitud, before/after de estado/versión, razón codificada, correlación e ID cotización. No guardar JWT, token de correo, texto completo de WhatsApp o copia redundante de PII. Verificar protección/conservación de AuditLog y acceso de lectores antes de declararlo evidencia inmutable. Notificaciones marcan lectura del aviso, **no recepción ni aceptación de la solicitud**.

## Plan priorizado y criterios de salida

| Hito | Prioridad / dependencia | Entrega y aceptación |
| --- | --- | --- |
| B5.0 | P0, cierre D6 | Decidir sucursal de atención, semántica de aceptación/cancelación/reconfirmación, permisos y conservación; contratos aprobados |
| B5.1 | P1, B5.0 | Bandeja/detalle de lectura en Django; tenant/Store/grants, paginación y PII; prueba A/B/roles, responsive y teclado |
| B5.2 | P1, B5.1 | Recepción y decisiones explícitas, versión/ETag, idempotencia y auditoría; carreras y reintentos; compatibilidad cuenta Next |
| B5.3 | P1, B5.2 | Conversión explícita a cotización borrador; permisos ventas, validación fiscal/unidades, transacción única y cero efectos de stock/pago |
| B5.4 | P2, Store decidido | Notificaciones internas y reconciliación; deduplicación, revocación de destinatarios, fallos post-commit |
| B5.5 | P1 antes de activar B5 | HTTP+PostgreSQL y navegador real; regresión ERP comparable, matriz A/B/ADMIN/CMS/cliente, migraciones aditivas y rollback |

Tests de contrato/transacción obligatorios para esta evolución: tenant/Company/Store ajenos, CMS sin permisos, JWT comercial denegado, cuenta suspendida, antigüedad/expiración, precio cambiado, misma clave/cuerpo distinto, doble aceptación/rechazo/conversión, ETag ausente/obsoleto, corrupción de referencia ERP, error de notificación y cancelación concurrente. QA humana debe comprobar acciones destructivas/rechazo, explicaciones de estado y que el titular distingue preparación de recepción/aceptación.

Rollback funcional: cerrar acciones B5 mediante control de capacidades futuro y mantener historial legible; preservar campos/adiciones/auditoría y cotizaciones creadas; nunca revertir esquema borrando evidencia ni anular una cotización silenciosamente. Diseñar compatibilidad de lectura antes de activar. Cada hito requiere autorización de implementación independiente; D6 no inicia B5.
