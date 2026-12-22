# M5a · Consulta consolidada de compras

Desde el selector de contexto, abrir un grupo y elegir **Compras consolidadas**. El listado consulta los comprobantes de `PurchaseDocument` en su empresa y sucursal originales. El mes actual se aplica al abrir la pantalla y el orden es fecha de emisión descendente, fecha de alta y UUID. Las empresas independientes siguen usando **Compras → Documentos** en su contexto local.

## Permisos

Además de una membresía activa de grupo, cada sucursal requiere acceso operativo y dos permisos explícitos:

| Permiso | Acceso |
| --- | --- |
| `read.purchases.documents` | Lectura existente del módulo local, exigida explícitamente en M5a. |
| `read.company_groups.purchases` | Listado, detalle y Excel de comprobantes en el ámbito autorizado. |
| `read.company_groups.purchase_amounts` | Valores unitarios de compra, impuestos, descuentos, totales e indicadores monetarios. |
| `read.company_groups.purchase_payments` | Estado y filtro de pago, vencimiento y aplicaciones registradas. El importe aplicado también requiere permiso de importes. |
| `read.company_groups.purchase_pdf` | PDF privado generado por APUDIG a partir del registro. El PDF respeta el permiso de importes. |

Los tres permisos adicionales se evalúan por comprobante dentro del ámbito de lectura. Ser administrador no sustituye las concesiones explícitas. Un rol de sucursal solo concede acceso en sus sucursales activas. Para una concesión de empresa se requiere un acceso de empresa sin sucursal y un rol de empresa con el permiso. El selector verifica que la sucursal y el proveedor pertenezcan a la empresa del documento. El listado, el detalle, el PDF y el Excel vuelven a evaluar los permisos en cada solicitud.

La migración `purchases/0018_group_purchase_permissions` agrega cuatro códigos de grupo. Conserva roles y datos operativos. La lectura local se administra con el código existente `read.purchases.documents`; si la instalación trabaja con el acceso legado y todavía carece de ese código, revisar la asignación de roles locales antes de incorporarlo desde **Administración → Permisos**. Registrar el primer permiso de `purchases.documents` activa las reglas de ese módulo en las rutas locales. La migración de M5a evita ese cambio automático.

## Consulta, detalle y exportación

- Filtrar por fechas, empresa, sucursal, proveedor local, nombre o RUC histórico del proveedor, tipo, serie, número, estado, moneda, producto, SKU local o maestro. Se puede buscar el maestro por nombre aunque no tenga un SKU. Los proveedores de igual RUC permanecen separados por empresa. Si se requiere todo el historial, vaciar ambas fechas.
- El SKU local busca el código almacenado en la línea y el SKU vigente. Un SKU local igual en dos empresas puede representar productos distintos. El listado muestra las líneas coincidentes para distinguirlos y permite acotar por maestro, empresa o descripción. Las líneas libres se encuentran por descripción, código, nota o categoría. La búsqueda por maestro usa el vínculo **vigente** en el catálogo y admite productos inactivos. Un vínculo posterior hace visible el antecedente y no cambia la línea ni su descripción histórica.
- El contador incluye todos los comprobantes cuyos estados y filtros coincidan. Los subtotales suman documentos registrados con permiso monetario por moneda original. Borradores, cancelados y notas identificadas por códigos 07/08 se pueden consultar y quedan excluidos del subtotal. Compras todavía no tiene un flujo de devoluciones vinculado a una factura, por lo que no se intenta compensar saldos o invertir importes. El filtro por producto selecciona comprobantes y el importe mostrado es el total de cada comprobante.
- El detalle presenta datos históricos del proveedor y de las líneas, incluida la unidad y el valor neto registrados. El RUC receptor se toma de la empresa propietaria, pues el documento no conserva un RUC receptor histórico independiente. Las recepciones se muestran desde las entradas vinculadas directamente o conciliadas en la sucursal. Las aplicaciones de pago se agrupan por pago registrado de la misma empresa, sucursal, proveedor y moneda. Si una aplicación registrada no coincide con el origen, el estado de pago no se muestra ni se usa para filtrar ese comprobante. El reporte carece de saldos consolidados y de enlaces a caja o tesorería.
- El PDF identifica el archivo como representación de APUDIG y se sirve por una ruta autenticada del grupo. El módulo de compras tenía una previsualización HTML local. Los archivos originales de proveedores y las descargas de PDF/XML/CDR quedan para M5b.
- Excel incluye toda la selección filtrada, con campos monetarios y estados de pago vacíos cuando falta el permiso correspondiente. Conserva tipos de fecha y número y fuerza tipos de texto aunque el contenido empiece con un signo de fórmula. Los datos se procesan por lotes, la salida temporal pasa a disco si crece y el libro abre otra hoja de comprobantes al alcanzar el límite de filas de Excel. La consulta es síncrona y conviene medir su tiempo en el piloto con un volumen representativo.

## Implementación

El selector toma la intersección de las sucursales que conceden lectura local y lectura de grupo y verifica su par con la empresa del documento. Los filtros por líneas usan `Exists`. El total se calcula directamente sobre los documentos del alcance, sin unir líneas, recepciones ni liquidaciones al conjunto principal. El listado pagina antes de cargar las líneas encontradas y usa `select_related` para las relaciones de la cabecera. Se conservan los índices de empresa/sucursal, fecha y estado disponibles en compras y las claves foráneas existentes.

[Selectores](../apps/purchases/group_purchase_selectors.py) · [filtros](../apps/purchases/group_purchase_forms.py) · [vistas](../apps/purchases/group_views.py) · [Excel y PDF](../apps/purchases/group_purchase_exports.py) · [rutas](../apps/purchases/urls.py) · [migración](../apps/purchases/migrations/0018_group_purchase_permissions.py) · [pruebas](../apps/purchases/tests/test_group_purchases.py)

## Prueba manual en una base desechable

1. Ejecutar `python manage.py migrate`. Preparar un grupo sintético con Mega, Ferretol, FT, dos sucursales de Mega, otro grupo y Kumo como empresa independiente.
2. En **Administración → Usuarios → Grupos**, asignar la membresía. Revisar los roles de empresa y sucursal, y conceder los permisos de la tabla desde **Roles → Permisos**. Preparar usuarios de solo lectura, de una sucursal y con permisos monetarios/PDF.
3. Entrar al grupo. Buscar un maestro con SKU locales diferentes, un SKU que represente productos distintos y una línea libre. Revisar que un documento con varias líneas, ingresos o pagos se cuente una vez. Comparar subtotales en PEN y USD.
4. Abrir un detalle y el PDF con permisos distintos. Revisar que un UUID ajeno responda 404 y que revocar el acceso o desactivar una sucursal se refleje al volver a consultar. Exportar una selección de varias páginas y comprobar que estén completas, con columnas financieras visibles solo en su ámbito.
5. Volver al contexto de empresa y abrir el listado local, incluida Kumo. Comparar existencias, pagos y cuotas antes y después de la consulta.

## Verificación automatizada

Se ejecutaron las pruebas de grupos, administración, catálogo maestro, incorporación, stock, movimientos manuales y compras consolidadas. PostgreSQL pasó 64 pruebas y SQLite pasó 59, con cinco pruebas de concurrencia reservadas a PostgreSQL. El escenario de compras verifica el ámbito parcial, líneas libres, productos inactivos, historial con vínculos posteriores, fechas y estados, monedas, PDF y Excel, revalidación de acceso, renderizado sin consultas por fila y ausencia de escrituras al consultar.

| Suite completa | Descubiertas | Ejecutadas | Omitidas | Fallos | Errores | Fallos y errores en M4 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| SQLite | 879 | 864 | 15 | 69 | 24 | 70 y 25 |
| PostgreSQL | 879 | 879 | 0 | 66 | 30 | 67 y 31 |

La comparación por identificador y tipo de incidencia no encontró casos nuevos. Las excepciones y aserciones de los casos que siguen fallando coinciden después de normalizar UUID, tokens y datos de la respuesta HTML. Las dos incidencias de M4 que pasaron en la suite actual, el filtro diario de cierres POS y la reversión de inventario al anular una venta, se reprodujeron después en ambos motores con el reloj de pruebas ajustado al horario del registro M4, cuando el día UTC difería del día local de Lima. `check`, `makemigrations --check --dry-run` y `git diff --check` finalizaron correctamente.

## Registro centralizado en M5b

La columna de estado distingue ahora la modalidad y el filtro **Modalidad** permite consultar cualquiera de las dos. La pantalla y Excel separan el importe documentado del total de compras operativas. Los estados de pago de los documentos archivados no entran en filtros financieros. Desde el detalle se accede a los originales según los permisos y el botón **Registrar comprobante** se ofrece a los roles con destinos autorizados. [Registro centralizado](group-purchase-registration.md) · [originales](purchase-attachments.md)
