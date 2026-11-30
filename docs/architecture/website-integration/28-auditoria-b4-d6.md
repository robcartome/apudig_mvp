# B4-D6 — auditoría posterior al merge y preparación del piloto

Fecha: 29/11/2026, America/Lima. Primera entrega: auditoría, pruebas aisladas y documentación. **Recomendación: NO APTO PARA PILOTO comercial en el entorno habitual inspeccionado.** Sí es posible continuar validando en integración aislada. Las pruebas automatizadas no constituyen aceptación visual, operativa ni autorización de activación.

## Alcance y repositorios verificados

| Repositorio | Rama preservada | HEAD inspeccionado | Estado inicial |
| --- | --- | --- | --- |
| ad_frontend | mvp_website | c6bbb7e741897e1afd3d82e2179e7d9eb8a33544 | Limpio, sin indicador ahead/behind respecto de la referencia local origin |
| apudig_mvp | websites_backend | f77254db6aca46aad5823f79212465228ad6d5a5 | Limpio, sin indicador ahead/behind respecto de la referencia local origin |

No se hizo fetch: el estado de origin es el de las referencias locales, no una consulta remota. Git requirió `-c safe.directory=<repositorio>` por diferencia de propietario; no se modificó configuración global. Al terminar solo se añadieron evidencias, scripts de auditoría y documentos; no código de producto ni tests existentes.

Se leyeron ambos AGENTS.md, el registro frontend, integration-matrix, planes CMS/rutas y los contratos/informes D5. El informe 27 usa backend a6ac628 y frontend ce91c0c como punto de partida y habla de trabajo sin commit: posteriormente quedó incorporado en 1580697/c6bbb7e. Es una nota histórica, no el estado Git actual. Otros documentos/AGENTS aún describen Website como fuentes no recuperadas, cuentas como propuestas o comercio como false fijo; el código y las entregas 25–27 los sustituyen. No debe usarse esa documentación histórica para duplicar implementaciones.

## Evidencias

Los archivos JSON de esta entrega están en [d6-evidence](d6-evidence/). Los logs completos de ejecución permanecen en `../../../../.tools/d6-*.log` desde esta carpeta, fuera de ambos repositorios. Los informes JSON exportan resultados y presencia de configuración, no credenciales, tokens ni valores de contactos privados.

| ID | Evidencia concreta |
| --- | --- |
| E01 | `repositories.json`, `merge-files.txt`, `merge-commits.txt`; git status/rev-parse/log/diff |
| E02 | `scoped.json`: 264 pruebas PostgreSQL, cero fallos/errores |
| E03 | `current-global.json`, `premerge-parity.json`, `regression-comparison.json`: suites globales y comparación |
| E04 | `frontend-checks.json`, logs Node/lint/build: 85 Node, lint y dos compilaciones, restauración final registrada por separado |
| E05 | `commercial-http.json`, `cart-http.json`, `storefront-http.json`, `catalog-admin-http.json`, `editorial-http.json`: integración real |
| E06 | `operational.json`: transacción PostgreSQL `transaction_read_only=on`, inventario habitual y configuración saneada |
| E07 | `readiness.json`: comando existente check_website_commerce, READ ONLY |
| E08 | `cors-wire.json`, `operational.json.corsOrderPreflight`, config/settings.py y commercialSession.mjs |
| E09 | `visual-status.json`: inventario de navegador y error de acceso nativo; ninguna QA visual ejecutada |
| E10 | `django-check.log`, `migration-check.log`, `erp-js.log`: checks Django y 20 tests JavaScript ERP |

## Cambios integrados desde develop

El merge f77254d tiene padres 1580697 (Website/D5) y 36d2d4b (develop). Comparación contra primer padre: **115 archivos, 4824 inserciones, 792 eliminaciones**. Se integraron seis commits del 21–27/11; ver E01.

| Área | Cambios observados y fuente |
| --- | --- |
| Dashboard / interfaz ERP | Resumen, pendientes, accesos, estilos responsive y sidebar; apps/web/selectors.py, views.py, tests/test_dashboard.py y templates/web/dashboard.html |
| Ventas / POS | Modal y servicios de pagos, validaciones y saldos; apps/sales/payment_services.py, payment_forms.py, apps/api/v1/pos y static/js/pos.js |
| Compras / tesorería | Anticipos, fuentes de pago, validación contado/crédito/vencimiento; apps/purchases/payment_services.py, payment_terms.py, apps/treasury/services.py |
| Inventario | Importación, formularios de movimientos, proveedores y reporte de precios; apps/inventory/importers.py, selectors.py, views y tests |
| Notificaciones | Actualización del contador, avisos de deuda y vencimiento con condiciones de pago; apps/notifications y docs/notifications.md |
| Migraciones ERP | purchases 0013, 0014 y 0015 añadidas por esta línea; no aparecen pendientes en el entorno habitual inspeccionado |

El diff no contiene cambios en apps/websites, apps/api/v1/{websites,website_catalog,commercial_accounts,auth,users}. En config/settings.py solo cambia POS_STATIC_VERSION. Hay cambios indirectos posibles en inventario, precios y servicios ERP; por eso se repitieron pruebas integradas y globales. La ausencia de diff directo no demuestra compatibilidad por sí sola.

## Matriz funcional actual

“Completo técnico” significa código presente y evidencia acotada; no aprobación del piloto.

| Funcionalidad | Estado | Evidencia / límite |
| --- | --- | --- |
| Resolución Website/Company por dominio | Completo técnico | public_content/selectors, E02/E05; hostname desconocido/no publicado sin fallback demo |
| CMS draft, ETag, preview, publicación y SSR | Completo técnico | E05 editorial: guardar sin publicar no altera público, publicación cambia SSR y metadata; aislamiento A/B |
| Catálogo comercial K0–K7 | Completo técnico | website_catalog/urls.py, storefrontApi.mjs, E02/E05; precio/stock del servidor |
| Política comercial ADMIN y publicación CMS | Completo técnico | E05 admin: listas/almacenes/overrides ocultos a CMS, foreign refs rechazadas, 412/428 |
| Catálogos laborales | Preservados en alcance | Ningún cambio de producto D6 en /catalog o /admin/catalog_admin; seguridad de inventario incluida en E02 |
| Login laboral / comercial, refresh, logout | Completo técnico aislado | E02 sesiones y E05 comercial/editorial; JWT comercial no autoriza ERP/CMS |
| Mayoristas y revocación | Completo técnico aislado | test_commercial_sessions/accounts y E05 comercial; aprobación no equivale a membresía ERP |
| Selección pública y carrito por cuenta | Completo técnico | 85 Node, E05 carrito; incorporación explícita; precio y unidades recalculados por Django |
| Registro / verificación / recuperación | Parcial operativo | Código y tests presentes; proveedor externo simulado en pruebas Django; servidor D6 cerrado, sin correo real |
| Preparación idempotente e historial/cancelación | Parcial operativo | Servicios y E02 cubren autorización, huella, privacidad y persistencia; CORS E08 bloquea POST desde navegador cross-origin |
| WhatsApp | Parcial | Servidor construye URL; no hubo apertura/envío ni evidencia de recepción; no representa venta aceptada |
| SMTP / R2/CDN | Pendiente real | E06/E07 sin configuración suficiente ni pruebas externas |
| Bandeja / recepción / aceptación / rechazo | Faltante B5 | Estado actual PREPARED/CANCELLED/EXPIRED, order_requests.py; propuesta en informe 30 |
| Conversión explícita a cotización ERP | Faltante B5 | create_quotation existe, pero no puente desde solicitudes; sin conversión implementada |
| Checkout, cobros, ventas o reservas automáticas | Fuera de alcance | No desarrollados ni autorizados por D6 |

## Pruebas efectivamente ejecutadas

PostgreSQL 18.1 local. El runner existente exige servidor local y ejecuta fixtures, migraciones y tests en `test_apudig_catalog_p0_tests`; integración HTTP en `test_apudig_b4c_http`. Las bases son desechables. La base habitual `apudig_mvp` se consultó únicamente dentro de transacciones READ ONLY para el inventario/readiness; check y makemigrations no escribieron esquema ni datos.

| Ejecución | Resultado |
| --- | --- |
| Website + catalog_api + catalog_security + product_images | 264/264 correctas; incluye aislamiento, permisos, sesiones, recálculo, solicitudes y migraciones de comercio |
| Node tests/*.test.mjs | 85/85 correctas |
| npm run lint | Exit 0; aviso baseline-browser-mapping antiguo |
| npm run build habitual | Exit 0 |
| Build con URLs API locales de integración | Exit 0, Next 16.0.10 |
| Django check | Exit 0, sin problemas |
| makemigrations --check --dry-run | Exit 0, No changes detected |
| JS ERP: notificaciones y condiciones de pago | 20/20 correctas |
| Tesorería, clase completa aislada | 11 pruebas: 3 correctas, 8 errores de conexión cerrada |
| Solo los tres casos nuevos de tesorería | 3/3 correctas en una ejecución nueva |
| HTTP comercial | 10 grupos correctos |
| HTTP carrito/registro cerrado | 5 grupos correctos |
| HTTP storefront SSR/RSC | 11 grupos correctos |
| HTTP administración catálogo ADMIN/CMS | 4 grupos correctos |
| HTTP editorial, login laboral y cambio de empresa | 5 grupos correctos |
| HTTP preflight CORS | OPTIONS 200, **cabecera idempotency-key ausente: incompatibilidad confirmada** |

Total HTTP funcional: **35 grupos correctos**, además de una sonda negativa de CORS. Los clientes Node no aplican las restricciones CORS del navegador. Los servidores de integración mantuvieron comercio/registro cerrados; no se ejecutaron prepare_commerce ni --simulate-email. Las pruebas Django sí ejercitan opt-in y registro mediante fixtures/overrides transaccionales exclusivamente en su base de tests; no constituyen activación de ningún Website habitual. El flujo completo de alta/correo/solicitud D5 sigue como antecedente histórico, no reejecución D6.

La suite global actual ejecutó **893 pruebas, 66 failures y 30 errors**. El baseline comparable es una exportación Git nueva de **1580697**, primer padre del merge, usando el mismo intérprete, dependencias, fecha y configuración de proceso del entorno actual, sin copiar .env al snapshot. Ver E03 y la sección de regresión para la comparación final. La comparación no enfrenta 893 casos contra los 752 de a6ac628 usados en D5: ese baseline omitiría trabajo D5 ya confirmado.

## Hallazgos y regresión

| ID / prioridad | Hallazgo | Evidencia | Corrección separada |
| --- | --- | --- | --- |
| H01 / P0 | El navegador no puede enviar Idempotency-Key cross-origin al crear solicitudes | E08: allow-origin correcto, allow-headers omite idempotency-key; frontend commercialSession.mjs: prepareRequest lo exige; API orders.py lee la cabecera | Permitir explícitamente la cabecera necesaria y agregar regresión de preflight con origen permitido/denegado; revalidar en navegador. No abrir CORS globalmente |
| H02 / P0 | Cinco migraciones comerciales no aplicadas | E06/E07 y tabla de migraciones | Planificar expansión y respaldo, con autorización específica del entorno |
| H03 / P0 | No existe oferta pública con precio autorizado | E06: defaultPublicPriceList=null, 20 ofertas sin precio y 0 overrides | ADMIN debe escoger y verificar una lista propia autorizada; no usar compra/internas como relleno |
| H04 / P0 | El Website del piloto Tolentino no está identificado en el inventario | E06: único Website MI EMPRESA S.A.C./demo.localhost | Confirmar identidad, Company, dominio y permisos del destino; no crear otra empresa por deducción |
| H05 / P0 | SMTP/R2 incompletos y sin aceptación externa | E06/E07 | Checklist del informe 29 y pruebas con recursos/buzones autorizados |
| H06 / P0 | Privacidad y conservación comercial no acreditadas | E06: tablas de políticas/avisos/consentimientos todavía ausentes por migraciones pendientes | Aprobar texto/versionado/plazos/responsables; luego configurar en entorno autorizado |
| H07 / P0 | No existe QA visual D6 | E09 | Reponer acceso de navegador y ejecutar matriz del informe 29 |
| H08 / P1 | Suite ERP global roja; no se aprueba el conjunto ERP | E03 | Analizar errores raíz y remediar por dominio, con controles diferenciales |
| H09 / P1 | Entorno local DEBUG=true; no certifica configuración del futuro despliegue | E06.security; tokens comerciales en almacenamiento del navegador según commercialSession.mjs | Revisar HTTPS/hosts/CORS/proxy/CSP/XSS/dependencias en entorno objetivo; no trasladar diagnóstico local a producción sin inspección |
| H10 / P2 | Notas históricas contradictorias y warnings documentales heredados | Informe 27/planes anteriores y AGENTS | Enlazar la entrega vigente; no declarar OpenAPI completo aprobado sin validación específica |

H01 **ya existía antes del merge**: la única diferencia de settings es POS_STATIC_VERSION; no es una regresión introducida el 27/11. La sonda READ ONLY habitual y la sonda HTTP aislada reproducen el mismo defecto. El impacto aplica a la arquitectura actual con fetch del navegador a una API de otro origen; una topología futura de mismo origen requeriría su propia aceptación, no elimina este defecto del transporte actual.

Resultado diferencial final: baseline **805 / 78 failures / 35 errors**; actual **893 / 66 failures / 30 errors**. Hay **93 identificadores fallidos compartidos**, **20 casos de compras que dejaron de fallar** (sus métodos siguen presentes) y **3 errores de identificadores nuevos**. Ningún caso existente que pasaba en el baseline aparece nuevo entre los fallidos. Esto no demuestra ausencia de defectos fuera de cobertura ni certifica todo el ERP.

Los tres nuevos son `CashSafeOperationsViewTest.test_cash_actions_explain_state_changes_before_submitting`, `test_fund_form_shows_errors_only_after_invalid_submission` y `test_movement_detail_keeps_treasury_section_active`. No existían en el primer padre. En la suite global fallan en setUp con `psycopg.OperationalError: the connection is closed`. La clase completa aislada reproduce 8 errores de11 casos; los tres casos nuevos ejecutados solos pasan3/3. La prueba heredada `test_authenticated_attachment_is_stored_and_downloaded_from_movement` ejecuta `response.close()` antes de los casos afectados en el orden alfabético. Esa línea existe igual en ambos commits: la correlación y la reproducción apuntan a contaminación de conexión en el ciclo de tests, no a tres regresiones funcionales demostradas. La causalidad exacta y su corrección deben investigarse por separado, sin suprimir response.close ni relajar aserciones para esconder el fallo. Ver `treasury-focused.json`, `treasury-new-only.json` y `treasury-focused.log` en E03.

H08 sigue abierto: una suite roja con fallos heredados no se transforma en verde por disminuir el total de errores. No se editó ningún test ni código productivo en esta auditoría.

## Inventario operativo READ ONLY

- Único Website: MI EMPRESA S.A.C., publicado, revisión 26; Company activa; demo.localhost ACTIVE/verificado. Esto no identifica el Website empresarial de Tolentino (H04).
- 20 productos publicados, 5 destacados, 20 ofertas visibles, 0 con precio y 0 overrides. Moneda PEN; todas las ofertas tienen unidad. Afectación observada 10; sin lista pública seleccionada no se puede aceptar el importe final/impuestos del piloto.
- 2 almacenes autorizados activos. No se modificó ni reservó stock; la existencia de almacenes no acredita disponibilidad suficiente para todos los productos.
- Contacto publicado contiene email, teléfono, dirección, horario y WhatsApp. Solo se exportó presencia; no se validó titularidad, destino real o atención operativa.
- Persistencia commerce_enabled: **columna aún no aplicada**; capacidad efectiva false. No debe describirse como opt-in persistido false ya verificado en esta base.
- Registro false; SMTP configurationValid=false; R2 cuenta/bucket/claves ausentes, únicamente base URL presente. Una URL de CDN no acredita un bucket operativo.
- Esquema pendiente impide acreditar avisos, consentimientos, sesiones y solicitudes reales. La protección implementada usa cuotas PostgreSQL con HMAC y límites IP20/h, destino3/h, Website200/h, global1000/h; sin 0015 no está operativa en esta base. Proxy confiable sin configurar: X-Forwarded-For no se acepta como autoridad.

| Migración pendiente | Efecto y dependencia inmediata |
| --- | --- |
| websites.0011_commercial_sessions | Sesiones comerciales; depende websites0010 y partners0005 |
| websites.0012_registration_privacy_and_email_outbox | Registro, avisos, políticas, consentimientos y cola; depende0011 y usuario |
| websites.0013_commercial_order_requests | Solicitudes, restricciones e historial; depende0012 y partners0005 |
| websites.0014_commerce_opt_in | Booleano con defaultFalse en aplicación/DB; depende0013 |
| websites.0015_registration_abuse_limits | Contadores compartidos, índice y unicidad key/window; depende0014 |

El grafo completo y el historial son consistentes según MigrationExecutor/E07. Ninguna otra migración aparece pendiente en este entorno. `makemigrations --check --dry-run` no sustituye esta consulta del historial. Las migraciones ERP añadidas por develop están en el código y no figuran pendientes aquí; otros despliegues necesitan su propio inventario.

## Decisión y siguiente entrega

**NO APTO PARA PILOTO comercial** por H01–H07 y ausencia de aceptación visual/externa. La integración técnica D5 se conserva en la evidencia acotada posterior al merge; no equivale a operación comercial habilitable hoy. El plan de corrección y aceptación está en [29 — operación y QA](29-operacion-y-qa-b4-d6.md). La evolución funcional está solo diseñada en [30 — propuesta B5](30-propuesta-b5.md).

Orden recomendado: corregir H01 en una entrega separada, resolver baseline/fallos ERP, identificar Tolentino, preparar entorno y esquema con autorización, validar recursos externos/privacidad/seguridad y ejecutar QA humana; recién entonces decidir activación. B5 no es requisito para demostrar envío de una intención PREPARED, pero sí para anunciar recepción/aceptación y conversión administradas dentro de APUDIG.

## Reproducción y cierre de la intervención

Desde backend, con el virtualenv existente y PostgreSQL local autorizado para bases de prueba:

```powershell
.venv/Scripts/python.exe docs/architecture/website-integration/run_catalog_security_checks.py --run-isolated . ../.tools/d6-scoped.json apps.websites apps.inventory.tests.test_catalog_api apps.inventory.tests.test_catalog_security apps.inventory.tests.test_product_images
.venv/Scripts/python.exe docs/architecture/website-integration/run_catalog_security_checks.py --run-isolated . ../.tools/d6-current-global.json apps
# Snapshot nuevo creado con git archive de1580697, sin checkout/worktree ni .env copiado:
.venv/Scripts/python.exe docs/architecture/website-integration/d6_run_baseline.py ../.tools/d6-premerge ../.tools/d6-premerge-parity.json apps
.venv/Scripts/python.exe docs/architecture/website-integration/d6_audit_readonly.py
.venv/Scripts/python.exe manage.py check_website_commerce --hostname demo.localhost
.venv/Scripts/python.exe manage.py check
.venv/Scripts/python.exe manage.py makemigrations --check --dry-run
node --test apps/notifications/tests/test_notifications_js.cjs apps/purchases/tests/test_payment_terms_js.cjs
```

Ejecutar los runners de regresión secuencialmente: comparten un nombre de base de tests. No usarlos contra la base habitual. `d6_run_baseline.py` carga la misma configuración en memoria para comparar el snapshot sin copiar secretos; el primer intento de baseline sin esa paridad se conservó localmente y **no** se usó como comparación final.

Desde frontend: `node --test tests/*.test.mjs`, `npm.cmd run lint`, `npm.cmd run build`. Para HTTP se usó el helper existente `run_storefront_integration.py --serve-isolated` con stdin abierto, Django8770/Next8771 y las variables NEXT_PUBLIC_API_V1_URL/WEBSITE_API_V1_URL solo en el proceso de integración. Se ejecutaron commercial-http.integration.mjs, commercial-cart-http.integration.mjs before, storefront-http.integration.mjs, website-catalog-http.integration.mjs y website-acceptance-http.integration.mjs editorial; la sonda d6_transport_probe.mjs solo hizo OPTIONS. No hubo comando prepare_commerce ni activación del registro del servidor.

Al finalizar, el helper recibió stop y retiró su base y contexto de credenciales sintéticas. Next temporal fue detenido y se recompiló sin variables de integración (exit0). La base de cada ejecución Django fue destruida por su runner. El snapshot de código sin .env se conserva en .tools para reproducibilidad; no se borraron árboles de trabajo. Las ramas permanecen iguales; ningún commit/merge/push/despliegue, dependencia instalada, credencial editada, correo enviado o mensaje WhatsApp enviado. El colector `d6_collect_evidence.py` produce los archivos saneados y hashes SHA256; no ejecuta tests ni consulta bases.
