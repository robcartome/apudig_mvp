# B4-D6 — checklist operativo, QA, activación y rollback propuestos

29/11/2026, America/Lima. Diseño operativo, **no autorización de ejecución**. Complementa [informe 28](28-auditoria-b4-d6.md). Evidencia vigente: d6-evidence/operational.json, readiness.json, cors-wire.json y visual-status.json. No se migró, desplegó, configuró proveedor ni habilitó comercio/registro habitual.

## Puertas de aceptación

Cada punto requiere responsable, entorno, fecha y evidencia saneada. Una casilla representa trabajo pendiente hasta adjuntar esa evidencia.

### Identidad, datos y esquema

- [ ] Operador identifica Website/Company existentes de Ferretería Tolentino, dominio, titular y entorno del piloto. La base local solo presenta MI EMPRESA S.A.C./demo.localhost; no asumir equivalencia.
- [ ] Respaldo privado y restauración ensayada en integración; inventario de procesos, versiones y responsables.
- [ ] Revisar migrate --plan y showmigrations; conciliar django_migrations/tablas/constraints. Obtener autorización específica antes de migrar la base indicada. Nunca --fake para ocultar divergencias.
- [ ] Aplicar y validar 0011–0015 solo después de esa autorización; conservar comercio y registro cerrados.
- [ ] ADMIN valida lista pública propia, ProductPrice activos, moneda, impuestos y unidades/conversiones. Contrastar ejemplos conocidos, incluidos cero, sin precio, precio modificado y falta de disponibilidad. No copiar importes privados/de compra.
- [ ] ADMIN verifica almacenes/sucursal activos y publicación/destacados; CMS publica identidad, contacto, WhatsApp, imágenes y SEO aprobados. Verificar destino sin enviar mensajes a terceros no autorizados.

### SMTP y registro

- [ ] Proveedor y remitente aprobados; SPF/DKIM/DMARC y límites de envío revisados por operador. Configurar secretos en almacén privado; no incluirlos en informe/repositorio.
- [ ] WEBSITE_EMAIL_BACKEND=smtp, FROM/HOST/PORT y TLS xor SSL válidos; credenciales/relay según proveedor. provider_ready solo verifica forma/configuración: no conectividad ni entregabilidad.
- [ ] Worker send_website_emails supervisado, reintentos/claims/cooldown/cola y alertas; dry-run antes de cualquier --send autorizado.
- [ ] Entrega a buzones de prueba autorizados, spam/rebote, error/reintento, token caducado/usado, recuperación y revocación de sesión anterior. No sustituir esta aceptación por locmem.
- [ ] WEBSITE_REGISTRATION_ENABLED permanece0 hasta aceptación independiente; altas existentes/duplicadas y vínculo Customer se revisan sin adjudicación por coincidencia.
- [ ] purge_website_registrations en dry-run; política aprobada antes de autorizar --execute. No borrar historial comercial para limpiar un piloto.

### R2/CDN

- [ ] Cuenta/endpoint, bucket, permisos mínimos, credenciales privadas y base URL correctos; prefijo persistente por Website y ownership A/B.
- [ ] Probar con recursos de integración autorizados: logo, banner desktop/mobile, producto y thumbnail/WebP; MIME/tamaño, alt y URL CDN anónima.
- [ ] Fallo de almacenamiento y fallo DB: validar limpieza de intento sin borrar objetos previos/productivos. No inferir persistencia real de un data URL o una simulación de boto3.
- [ ] Acreditar claves históricas, deduplicación y permisos; alertas/cuotas y procedimiento de recuperación.

### Privacidad y seguridad

- [ ] Responsable aprueba aviso versionado, finalidad WhatsApp, consentimiento, conservación de altas pendientes y de cuenta/solicitudes/auditoría. Configuración técnica no constituye aprobación legal.
- [ ] Relación User–Customer y aprobación mayorista verificadas con cuentas autorizadas; cambios/revocación inmediatos, sin permisos laborales implícitos.
- [ ] Corregir H01 en entrega separada: CORS permite Idempotency-Key para orígenes explícitos; preflight negativo para origen no autorizado. Validar POST real con navegador.
- [ ] HTTPS, DEBUG=false, ALLOWED_HOSTS y CORS explícitos en el entorno objetivo; cookies cuando correspondan; proxy sanea forwarded headers, CIDRs confiables según topología, acceso directo restringido.
- [ ] Revisar XSS/CSP y dependencias con lockfiles reales. Tokens comerciales en almacenamiento local requieren tratamiento de riesgo XSS; no migrar auth a otra arquitectura dentro de D6.
- [ ] Cuotas compartidas activas, índices/constraints, edge/WAF y alertas para409/429/503. Ventanas fijas permiten ráfagas en bordes.
- [ ] Logs sin Bearer/contraseñas/tokens, contenidos de correo ni contactos personales; control de acceso a auditoría y evidencias.
- [ ] Medir consultas/latencia bajo carga del piloto. Una prueba acotada de rendimiento no acredita capacidad productiva.

## QA visual y funcional pendiente

Intento D6: inventario con browsers=[], error `The browser access host is unavailable`; selección nativa Chrome devolvió `Computer Use app approval timed out`. No se capturaron pantallas del producto ni se introdujeron datos en Chrome. No hay validación visual D6 aprobada. No se visitaron las otras aplicaciones abiertas.

Usar integración controlada con dos empresas A/B, sin datos habituales ficticios. Viewports propuestos 360×800, 768×1024 y 1440×900/1920×1080. Añadir dispositivo físico para Safari/iOS y teclado virtual. Registro/comercio habilitados para un recorrido interactivo requieren autorización específica del entorno; no están activados por este plan.

| Área | Recorrido y aceptación | Estado D6 |
| --- | --- | --- |
| Home A/B | Identidad/metadata, banners, destacados/categorías, navegación rápida sin respuestas antiguas | Pendiente visual; HTTP parcial correcto |
| Shop | Búsqueda, varias marcas/categorías, rango, chips, aplicar/cancelar, orden, paginación, back/forward | Pendiente visual |
| Detalle | Imagen/alt, unidad, precio cero/null, disponibilidad, UUID ajeno/inválido404 | Pendiente visual; HTTP parcial correcto |
| Carrito público | Agregar/repetir/quitar, cantidades inválidas, notas, recarga, panel móvil/scroll/teclado | Pendiente visual |
| Carrito de cuenta | Login, incorporación explícita, separación cuenta/Website, recálculo/conflicto sin pérdida de selección | Pendiente visual; transporte cerrado probado |
| Registro/recuperación | Aviso y consentimiento, errores, enlace de correo real, token expirado/usado, identidad existente, revisión Customer | Pendiente visual/SMTP |
| Solicitudes | Consentimiento, confirmación, doble clic/reintento, referencia, historial/cancelación, expiración, cambio de precio y opt-out | Pendiente visual/activación autorizada; dominio probado |
| WhatsApp | Abrir solo con clic explícito, destino aprobado, resumen correcto, sin afirmar recepción/venta | Pendiente; ningún mensaje enviado |
| CMS/ADMIN | Login laboral, cambio Company, guardar/publicar, dos pestañas ETag412/428 sin perder formularios, CMS sin política privada | Pendiente visual; HTTP correcto |
| Multiempresa | A no ve catálogo privado/cuenta/UUID de B; mismo usuario cambia contexto sin arrastrar permisos/carrito | Pendiente visual; aislamiento automático correcto |
| Accesibilidad | Tab/Shift+Tab/Enter/Escape, foco/retorno al cerrar, etiquetas y errores, lector de pantalla, zoom200%, reduced-motion/contraste | Pendiente |
| Carga/error | Red lenta, API indisponible, timeout/reintento, imagen fallida, no desbordamiento horizontal de página | Pendiente |

No marcar “aprobado” por SSR200, Node ni snapshots JSON. Registrar capturas saneadas, acciones, resultado y entorno de cada caso humano; incluir permisos y regresión de catálogos laborales.

## Secuencia propuesta de activación

1. Cerrar H01 y evaluar fallos ERP con evidencia diferencial. Revisar código frontend/backend compatible y aprobar QA en integración. No iniciar piloto con la sola aprobación de build.
2. Identificar destino Tolentino y completar puertas de datos, privacidad, SMTP/R2 y seguridad. Designar operador, soporte y horario; acordar tamaño del piloto y métricas/criterios de suspensión.
3. Obtener autorización explícita para respaldo/migración/despliegue del entorno identificado; ejecutar expansión de esquema con flags cerrados y comprobar constraints. Ninguna de estas acciones ocurrió en D6.
4. Desplegar versiones compatibles mediante procedimiento autorizado. Ejecutar checks/readiness READ ONLY, verificar login laboral, selección Company, catálogos y lectura pública; comerciofalse/registrofalse.
5. Obtener aceptación operativa y autorización explícita para un Website piloto. ADMIN activa commerceEnabled mediante K5/ETag actual; revisar commerceReady/blockers, P1 y prepareOrders. No existe flag Next adicional. Registro se habilita separadamente después de aceptar SMTP/privacidad/abuso.
6. Recorrido con usuarios y datos autorizados: oferta, confirmación/consentimiento, solicitud idempotente, historial/cancelación y enlace. No emitir venta, pago, reserva o aceptación implícita. Verificar que B y tokens laborales no adquieren acceso.
7. Supervisar409/429/503, errores5xx, cola/rebotes, latencia y soporte. Firma final del responsable con evidencias y límites aceptados; si un requisito falla, mantener el piloto cerrado.

## Rollback propuesto

- Desautorizar comercio por ADMIN con ETag vigente; cerrar registro y detener worker por operador. Estas acciones requieren autorización en el entorno objetivo.
- Confirmar P1/profile/oferta cerrados, POST rechazado y lectura propia/cancelación según contrato; conservar solicitudes y consentimientos.
- Volver a versión de aplicación compatible con esquema expandido. No revertir0011–0013 en una base con evidencia real; no borrar usuarios/clientes/precios para deshacer el piloto.
- Conservar backups/logs/auditoría privados y registrar incidente/causa. Restauración de base solo según plan de desastre expresamente aprobado y evaluando pérdida de datos.
- Una URL WhatsApp ya copiada no se revoca externamente; desactivar comercio impide nuevos enlaces desde APUDIG, sin prometer revocación del texto externo.
- Reabrir únicamente tras reproducción/corrección/verificación y nueva autorización operativa.
