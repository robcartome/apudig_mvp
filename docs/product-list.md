# Listado y detalle de productos

El listado `/inventory/products/` incluye P. Compra junto a P. Venta. La columna
Estado usa el componente compartido `components/status_switch.html`. Ver detalles
es la única acción rápida; Editar y Eliminar permanecen en los tres puntos.

El modal usa tarjetas Tabler y hasta 1120 px de ancho. La imagen y las
características (con etiquetas encima de los valores) se agrupan en una columna;
en laptop y escritorio los precios ocupan otra columna. En tablet y móvil las
tarjetas se apilan. Las listas de precios se presentan como filas adaptables,
con importe y moneda alineados a la derecha. El switch no muestra texto de
Activo/Inactivo; conserva tooltip, nombre accesible y `aria-checked`.

## Código reutilizado

La API de catálogo ya ofrecía imágenes, códigos activos de proveedor, precios y
listas de precios. La consulta común vive ahora en
`apps/inventory/selectors.py:get_product_detail_queryset`, con relaciones y
precios activos precargados. La usan tanto el catálogo público/privado como el
detalle web. El serializer aprovecha la precarga de precios en lugar de repetir
su consulta. La API conserva sus rutas, respuesta y filtro de productos activos.

La vista web incluye también productos inactivos y muestra nombre, imágenes,
SKU, código de barras, códigos de proveedor, unidad, categoría, marca, modelo,
descripción, estado, control de stock, precios y listas activas con su moneda.
Un único parcial sirve para el modal y para la página de detalle sin JavaScript.
Los valores y textos siguen escapados por Django.

## Interruptor compartido

Archivos: `templates/components/status_switch.html`,
`static/css/components/status-switch.css` y
`static/js/components/status-switch.js`. CSS y JavaScript se cargan desde la base.

```django
{% include "components/status_switch.html" with action_url=status_url active=obj.active label=obj.name enabled=can_manage_products next_url=request.get_full_path csrf_token=csrf_token only %}
```

La URL receptora debe aceptar POST con CSRF y un valor explícito `active=true` o
`active=false`. Para peticiones AJAX devuelve `{"active": true}` (o `false`);
ante errores devuelve un estado HTTP apropiado y, opcionalmente, `{"error": "…"}`.
El componente conserva el estado anterior hasta que el servidor confirma,
bloquea envíos simultáneos y muestra errores sin perder el estado. Funciona con
teclado, tiene semántica `switch`, foco visible y respeta movimiento reducido.
Sin JavaScript se envía el formulario normalmente.

## Backend y permisos

- `GET /inventory/products/<uuid>/`: detalle completo o parcial según la cabecera
  `X-Requested-With`. Requiere sesión, empresa activa y `read.inventory.products`.
- `POST /inventory/products/<uuid>/status/`: estado explícito, validado por la
  vista y guardado por `services.set_product_active`. Requiere sesión, CSRF,
  empresa activa y `manage.inventory.products`. Las repeticiones son idempotentes.
- Ambas operaciones buscan el producto dentro de la empresa activa. El permiso
  respeta la política central existente, incluido su acceso legado cuando el
  módulo no tiene permisos configurados. Los usuarios sin gestión ven el switch
  deshabilitado; sin lectura no aparece el icono de detalle.
- El envío sin JavaScript conserva filtros/página mediante `next`, validado para
  impedir redirecciones externas. No cambia stock, precios ni otros campos.

No se añaden dependencias, modelos ni migraciones.

## Validación

```powershell
.\.venv\Scripts\python.exe manage.py test apps.inventory.tests.test_product_list_details apps.core.tests.test_table_actions --settings=config.settings_test --noinput
node --test apps/core/tests/test_status_switch_js.cjs apps/core/tests/test_table_actions_js.cjs
.\.venv\Scripts\python.exe manage.py collectstatic --noinput --verbosity 0
.\.venv\Scripts\python.exe manage.py check --settings=config.settings_test
.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run --settings=config.settings_test
```

Las pruebas cubren datos de detalle, precarga de consultas, catálogo público y
privado, permisos, aislamiento por empresa, CSRF, repetición de solicitudes,
redirección segura, errores del interruptor y el único icono rápido de detalle.
La revisión visual y las capturas quedan pendientes porque el host de acceso al
navegador no estuvo disponible.

Resultado de esta extensión: pasan las 18 pruebas de detalle/estado y las 12 de
acciones de tablas, más 8 pruebas JavaScript (3 del interruptor y 5 del menú).
También pasan sintaxis de JavaScript, `check`, revisión de migraciones y
`collectstatic`.

Se ejecutaron Inventario y las pruebas del componente: 170 casos. Permanecen 31
fallos y 13 errores anteriores; se compararon sus identificadores con una
ejecución de 140 pruebas de Inventario usando el backend y listado originales
de `HEAD`, cargados solo en memoria. Los 44 casos fallidos coinciden exactamente;
no hay nuevos fallos. Se usaron SQLite en memoria y MD5 como hasher exclusivo del
proceso de pruebas para acelerar los fixtures.
