# B4-D7 — registro de pedidos y validación de la integración

## Pedidos del Website sin mensajería

El cliente autenticado confirma la oferta en `/cuenta/carrito` y registra un pedido con referencia en `/cuenta/solicitudes`. El backend vuelve a consultar precios y unidades, comprueba disponibilidad, consentimiento e idempotencia y guarda el resumen en `CommercialOrderRequest` con estado `PLACED`. Los pedidos registrados siguen visibles hasta su cancelación. Las solicitudes históricas `PREPARED` conservan sus datos y vencimiento. El pedido queda pendiente de atención y la disponibilidad se confirma al atenderlo.

El contrato conserva el endpoint `POST /api/v1/storefront/sites/{hostname}/account/order-requests/` con `Idempotency-Key` e identifica la selección con `offerFingerprint`. El teléfono de WhatsApp deja de ser requisito para activar pedidos. Las respuestas mantienen `whatsappUrl: null` por compatibilidad, y el payload acepta el antiguo campo opcional `shareConfirmed` sin otorgar consentimiento de mensajería. Los pedidos nuevos guardan `destination_phone` vacío y `share_confirmed=false`.

La migración `websites.0016_website_orders` permite vencimiento nulo y añade el estado `PLACED`. Aplicarla antes del backend nuevo, revisar el estado del esquema y luego desplegar el frontend compatible. Tras los primeros pedidos, para un rollback de aplicación conservar el esquema expandido. Volver a la restricción anterior de vencimiento requiere evaluar los registros nuevos.

Con un rollback al backend anterior, el historial dejaría de interpretar los pedidos `PLACED` como pedidos vigentes. La alternativa operativa es deshabilitar nuevas altas mediante la política comercial y conservar el backend que lee el nuevo estado hasta disponer de una versión compatible. El pedido queda registrado con los importes, unidades y revisión publicada del Website. El flujo no cobra, reserva existencias ni crea un documento ERP.

## Limpieza del repositorio

Se consolidaron siete copias JSON idénticas. Se conservaron los contratos, el conjunto con manifiesto SHA-256 en `d6-evidence` y la evidencia canónica de cada grupo. Los resultados nuevos del auditor local de Next.js se escriben por defecto en `../.tools/`. En Next se retiraron muestras y utilidades de autenticación simulada sin consumidores, y el servicio de marcas queda conectado a la API.

| Copias retiradas | Evidencia conservada |
| --- | --- |
| `b4c2-http-results.json` | `b4c4-admin-http.json` |
| `b4c3-http-results.json` | `b4c4-home-http.json` |
| `b4d-full-regression.json` | `d5-current-baseline.json` |
| `b4d234-session-http.json`, `d5-session-http.json` | `b4d1-http.json` |
| `d5-cart-http.json` | `b4d234-http-before.json` |
| `d5-readiness-final.json` | `readiness.json` |

## Validación del avance del 15/12/2026

Se trabajó sobre `apudig_mvp` en `websites_backend` (`012ff34`) y `ad_frontend` en `mvp_website` (`252e49e`). `manage.py check` y la detección de migraciones sin escribir pasaron. El plan de la base configurada mostró únicamente `websites.0016_website_orders` pendiente. Se probó el esquema en PostgreSQL desechable.

| Verificación | Resultado | Evidencia local |
| --- | --- | --- |
| Django en PostgreSQL 18.1 | 274/274 acotadas y 15/15 de pedidos y activación tras el ajuste final de revisión publicada. | `.tools/orders-release.json`, `.tools/orders-final-focused.json` |
| Next.js | 85/85 Node, lint y compilación de producción correctos. | `.tools/orders-final-node.log`, `.tools/orders-final-lint.log`, `.tools/orders-final-build.log` |
| Next → Django → PostgreSQL | 11/11 comprobaciones de catálogo y 6/6 grupos comerciales con fixtures aisladas. Incluyen registro, reintento, historial, cancelación, cambio de precio, desactivación y aislamiento por Website. | `.tools/orders-storefront-http.json`, `.tools/d5-http-active.json`, `.tools/d5-http-changed.json`, `.tools/d5-http-disabled.json` |
| ERP global y línea base de `012ff34` | Avance: 903 pruebas, 67 fallos y 23 errores. Base: 902 pruebas, 67 fallos y 23 errores. Coinciden los identificadores y las categorías de los 90 casos fallidos. | `.tools/orders-global.json`, `.tools/orders-baseline-012ff34.json` |

Las pruebas HTTP del catálogo se ejecutan con la política comercial apagada y los precios de la fixture original. Una ejecución durante el escenario comercial activo falló por esa precondición y el reintento con la fixture correcta pasó. Los dos fallos adicionales frente al informe histórico `d7-global.json` se reproducen en el commit base actual, en el filtro diario de cierres POS y la reversión de la salida de inventario al anular una venta.

**No apto todavía para piloto comercial.** El recorrido HTTP pasó en una base sintética. Quedan pendientes el recorrido real en navegador, verificar el catálogo y la privacidad del comercio, disponer de un flujo de atención y resolver los fallos ERP relevantes para la publicación. La base habitual no se migró y la activación de pedidos se limitó a la base de prueba. SMTP y R2 reales quedan pendientes de verificación.

## Pendientes para tickets

| Prioridad | Ticket | Criterio de aceptación |
| --- | --- | --- |
| P0 | Preparar catálogo y privacidad del piloto | Existe un producto con precio y stock autorizado, hay un aviso vigente y el operador configura una cuenta comercial de prueba y autoriza los pedidos. |
| P0 | Validar el despliegue en entorno de ensayo | La migración parte de una copia con datos representativos. En navegador se registra, recupera y cancela un pedido, se comprueban reintentos y se validan cookies, CORS y aislamiento entre empresas. |
| P0 | Bandeja y recepción de pedidos | Un operador autorizado de la empresa consulta pedidos, registra su recepción y verifica disponibilidad con auditoría e historial. |
| P1 | Decisión comercial y cotización ERP | El operador autorizado acepta o rechaza un pedido recibido de su empresa. Un pedido aceptado puede originar una sola cotización con referencia al pedido y trazabilidad. |
| P1 | WhatsApp como canal posterior | Desde un pedido registrado se verifica el número y se pide consentimiento específico antes de compartir. Cada intento queda asociado al pedido y se prueba el manejo de errores y duplicados. |
| P1 | Registro público y recuperación | Configurar proveedor autorizado, verificar entregas y recuperación antes de abrir registro. SMTP continúa aplazado. |
| P1 | Validación real de R2/CDN | Probar subida, lectura pública y compatibilidad con claves antiguas en el entorno de ensayo. |
| P0 | Resolver la regresión global del release | Clasificar los fallos globales y resolver los que afecten clientes, inventario y ventas antes de aprobar la publicación. |
| P1 | Publicar dominio e indexación | Verificar el dominio comercial, canonical, sitemap e indexación antes de abrir el Website público definitivo. |
| P2 | Reducir evidencias históricas | Archivar logs y capturas reproducibles por entrega, manteniendo referencias válidas y un contrato API verificable. |

## Evidencia histórica de CORS

Se añade `idempotency-key` a CORS_ALLOW_HEADERS junto a `if-match`, conservando los orígenes explícitos y el alcance de rutas existente. Una prueba de preflight verifica autorización del origen permitido y ausencia de autorización para un origen ajeno. No se cambió la lógica de idempotencia.

Verificación: suite `apps.websites.tests.test_editorial` en PostgreSQL desechable, 29 pruebas correctas, sin fallos ni errores; evidencia local `.tools/d7-cors.json`. `git diff --check` correcto. Esto verifica preflight mediante Django Test Client; no acredita POST cross-origin desde navegador, recorrido completo ni servicios externos.

Pendiente para D7: ejecutar y corregir regresiones, investigar tesorería, validar íntegramente cuentas/precios/carrito y flujo de extremo a extremo, SMTP y R2 reales autorizados, QA en navegador, configuración y guía integral. El resultado sigue siendo **MVP funcional parcial con defectos o validaciones pendientes**. La base habitual y sus migraciones no se modificaron; no se activó comercio/registro ni se enviaron mensajes.

## Continuación: integración y tesorería

La descarga de adjuntos cierra una respuesta HTTP y dispara `request_finished`; durante la transacción envolvente de `TestCase` se cerraba la conexión PostgreSQL, afectando las pruebas posteriores. Se cambia la clase de tesorería a `TransactionTestCase`, que admite correctamente ese ciclo de conexión, conserva la descarga, el cierre y todas las aserciones. La clase completa pasó **11/11** en PostgreSQL desechable. Es un cambio en el aislamiento de pruebas, no una corrección funcional del ERP.

Resultados posteriores: **265/265** pruebas PostgreSQL acotadas (`apps.websites`, seguridad/API de catálogo e imágenes); **85/85** Node, lint y build correctos. En base sintética `test_apudig_b4c_http`, Next y Django reales: 4 grupos HTTP con comercio habilitado en fixture, 1 con precio cambiado y 1 con desactivación, todos correctos. La prueba comprueba solicitud idempotente y aislamiento; no utiliza SMTP/R2 reales ni envía WhatsApp. El preflight HTTP devuelve ahora `idempotency-key` entre las cabeceras permitidas para el origen autorizado; una prueba Django comprueba además origen rechazado. Los clientes Node no aplican CORS: la prueba real de navegador sigue pendiente.

La ejecución HTTP usó una activación exclusivamente sintética y efímera en la base de integración. El helper eliminó su base y contexto al terminar; se detuvieron los servidores temporales y se restauró el build habitual. No se modificaron base habitual, credenciales ni configuraciones externas. Las evidencias locales son `.tools/d7-scoped.json`, `d7-treasury.json`, `d7-node.log`, `d7-commerce-*.log`; los JSON `d5-http-*.json` en `.tools` son generados por los scripts heredados de integración.

La sonda histórica `d6_transport_probe.mjs` tenía una conclusión de texto fija que seguía indicando fallo incluso cuando ya no faltaban cabeceras. Se corrigió para describir condicionalmente el resultado; el informe y evidencias D6 originales conservan la situación histórica.

Suite ERP global posterior: **894 pruebas, 66 fallos y 22 errores**, 88 identificadores fallidos; contra D6 (893, 66/30) no hay identificadores fallidos nuevos y desaparecen los ocho errores de la clase de tesorería. La prueba adicional es el preflight CORS. Distribución de los 88: inventario39, clientes/partners15, POS3, compras5, ventas26. La suite global sigue sin aprobarse; la cobertura comercial acotada correcta no demuestra que esos fallos no afecten indirectamente productos, stock, clientes o cotizaciones. Se requiere clasificación y diagnóstico por caso antes de cerrar D7. Evidencia `.tools/d7-global.json` y `.tools/d7-global.log`.

Se añadió [guía de integración](32-guia-integracion-b4-d7_SMTP_R2-CDN-Importante.md). El inventario del navegador de esta continuación volvió a indicar `The browser access host is unavailable`; no se ejecutó el recorrido visual. SMTP y R2 reales siguen pendientes de proveedor/recursos/autorización; se solicitó identificar recursos sin pedir secretos por chat. No se declara completado el MVP ni la aceptación de piloto.
