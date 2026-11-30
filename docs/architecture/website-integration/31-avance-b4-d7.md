# B4-D7 — avance: cabecera CORS comercial

Se añade `idempotency-key` a CORS_ALLOW_HEADERS junto a `if-match`, conservando los orígenes explícitos y el alcance de rutas existente. Una prueba de preflight verifica autorización del origen permitido y ausencia de autorización para un origen ajeno. No se cambió la lógica de idempotencia.

Verificación: suite `apps.websites.tests.test_editorial` en PostgreSQL desechable, 29 pruebas correctas, sin fallos ni errores; evidencia local `.tools/d7-cors.json`. `git diff --check` correcto. Esto verifica preflight mediante Django Test Client; no acredita POST cross-origin desde navegador, recorrido completo ni servicios externos.

Pendiente para D7: ejecutar y corregir regresiones, investigar tesorería, validar íntegramente cuentas/precios/carrito y flujo de extremo a extremo, SMTP y R2 reales autorizados, QA en navegador, configuración y guía integral. El resultado sigue siendo **MVP funcional parcial con defectos o validaciones pendientes**. La base habitual y sus migraciones no se modificaron; no se activó comercio/registro ni se enviaron mensajes.

## Continuación: integración y tesorería

La descarga de adjuntos cierra una respuesta HTTP y dispara `request_finished`; durante la transacción envolvente de `TestCase` se cerraba la conexión PostgreSQL, afectando las pruebas posteriores. Se cambia la clase de tesorería a `TransactionTestCase`, que admite correctamente ese ciclo de conexión, conserva la descarga, el cierre y todas las aserciones. La clase completa pasó **11/11** en PostgreSQL desechable. Es un cambio en el aislamiento de pruebas, no una corrección funcional del ERP.

Resultados posteriores: **265/265** pruebas PostgreSQL acotadas (`apps.websites`, seguridad/API de catálogo e imágenes); **85/85** Node, lint y build correctos. En base sintética `test_apudig_b4c_http`, Next y Django reales: 4 grupos HTTP con comercio habilitado en fixture, 1 con precio cambiado y 1 con desactivación, todos correctos. La prueba comprueba solicitud idempotente y aislamiento; no utiliza SMTP/R2 reales ni envía WhatsApp. El preflight HTTP devuelve ahora `idempotency-key` entre las cabeceras permitidas para el origen autorizado; una prueba Django comprueba además origen rechazado. Los clientes Node no aplican CORS: la prueba real de navegador sigue pendiente.

La ejecución HTTP usó una activación exclusivamente sintética y efímera en la base de integración. El helper eliminó su base y contexto al terminar; se detuvieron los servidores temporales y se restauró el build habitual. No se modificaron base habitual, credenciales ni configuraciones externas. Las evidencias locales son `.tools/d7-scoped.json`, `d7-treasury.json`, `d7-node.log`, `d7-commerce-*.log`; los JSON `d5-http-*.json` en `.tools` son generados por los scripts heredados de integración.

La sonda histórica `d6_transport_probe.mjs` tenía una conclusión de texto fija que seguía indicando fallo incluso cuando ya no faltaban cabeceras. Se corrigió para describir condicionalmente el resultado; el informe y evidencias D6 originales conservan la situación histórica.

Suite ERP global posterior: **894 pruebas, 66 fallos y 22 errores**, 88 identificadores fallidos; contra D6 (893, 66/30) no hay identificadores fallidos nuevos y desaparecen los ocho errores de la clase de tesorería. La prueba adicional es el preflight CORS. Distribución de los 88: inventario39, clientes/partners15, POS3, compras5, ventas26. La suite global sigue sin aprobarse; la cobertura comercial acotada correcta no demuestra que esos fallos no afecten indirectamente productos, stock, clientes o cotizaciones. Se requiere clasificación y diagnóstico por caso antes de cerrar D7. Evidencia `.tools/d7-global.json` y `.tools/d7-global.log`.

Se añadió [guía de integración](32-guia-integracion-b4-d7.md). El inventario del navegador de esta continuación volvió a indicar `The browser access host is unavailable`; no se ejecutó el recorrido visual. SMTP y R2 reales siguen pendientes de proveedor/recursos/autorización; se solicitó identificar recursos sin pedir secretos por chat. No se declara completado el MVP ni la aceptación de piloto.
