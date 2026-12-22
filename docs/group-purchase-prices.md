# M6 · Historial y referencias de compra

Desde **Menú de usuario → Cambiar empresa/sucursal → Grupos empresariales**, abrir **Historial de precios** en el espacio del grupo. Seleccionar un producto maestro. La pantalla muestra las líneas registradas de productos locales vinculados, incluidas las documentarias y las de productos inactivos. Excluye borradores, anulaciones y notas de crédito o débito identificadas por los códigos de la aplicación. El enlace del comprobante abre el detalle M5a con sus propios permisos.

## Comparación histórica

El valor comercial se toma de la línea existente mediante `PurchaseDocumentLine.price_unit`, con IGV en líneas gravadas. Es el criterio del reporte local de cambios, antes de descuentos de línea y del documento. La interfaz muestra esos descuentos por separado. Los soles usan un factor de cambio de uno y los dólares usan el tipo de cambio del comprobante. Otros códigos de moneda y tratamientos tributarios quedan visibles como originales, pendientes de un criterio comparable.

El comparable es **valor comercial × tipo de cambio ÷ (factor de la línea × equivalencia canónica histórica)**. Usa el evento de auditoría más reciente anterior a la creación del comprobante cuya fecha local sea igual o anterior a la emisión. Ese evento debe acreditar un vínculo con el mismo maestro, evidencia del factor, unidad base compatible y la misma unidad canónica. Una vinculación posterior permite encontrar el antecedente y conserva visible su importe original. El antecedente queda sin comparable si no se puede acreditar la equivalencia de su fecha. La pantalla muestra la fecha del vínculo cuando está disponible.

Se conservan hasta cinco cambios efectivos por empresa, sucursal, producto local y proveedor, por fecha de emisión. Una repetición del mismo comparable se omite del resumen. El listado de líneas conserva el detalle completo paginado.

## Permisos y publicación

| Acción | Permisos |
| --- | --- |
| Leer el historial y su documento | Membresía de grupo, alcance operativo del origen, `read.purchases.documents`, `read.company_groups.purchases`, `read.company_groups.purchase_amounts` y `read.company_groups.purchase_price_history` en la sucursal de origen. |
| Publicar referencia | Lectura de origen y `manage.company_groups.purchase_references` en un rol de empresa con acceso general a la empresa destino. El producto destino debe estar activo y compartir maestro con la línea de otra empresa. |
| Revocar referencia | Membresía y el mismo permiso de gestión en la empresa destino. |

Asignar permisos en **Administración → Roles → Permisos**. Para la gestión de referencias, asignar el rol al usuario en la empresa destino y comprobar que tenga un acceso de empresa con el campo de sucursal vacío en **Django Admin → Accesos de empresa** (`UserCompanyAccess`). Los permisos asignados solo a una sucursal no habilitan una escritura para el producto de toda la empresa.

Las migraciones `inventory/0031_productreferenceprice` y `0032_group_price_permissions` crean el historial de referencias y registran los dos permisos nuevos. Los roles se asignan de forma explícita. La publicación conserva la línea origen, el maestro, el producto destino, el actor, la fecha y una copia del cálculo. La transacción y una restricción de unicidad parcial dejan una sola referencia abierta por producto destino. Publicar otra cierra la anterior, repetir la misma publicación devuelve la existente y revocar deja una entrada de auditoría.

En cada consulta se comprueban la fuente, los permisos vigentes y los vínculos de origen y destino. Una fuente cancelada, un cambio de vínculo o la pérdida de acceso puede dejar el importe o su procedencia fuera de la vista. Una referencia cerrada o no disponible conserva su cálculo original. La referencia es informativa y está separada del precio propio de compra, el costo valorizado y el precio de venta.

## Prueba manual

1. En una base de prueba, aplicar `python manage.py migrate`, preparar dos empresas de un grupo y vincular sus productos a un maestro. Usar una equivalencia acreditada antes de registrar la compra.
2. Registrar una línea en USD y otra en PEN. Comparar original, tipo de cambio, unidad, impuestos y valor comparable. Revisar un documento previo al vínculo y comprobar el motivo de falta de equivalente.
3. Publicar una referencia para el producto local de la otra empresa. Comparar compra, costo y venta de ese producto antes y después. Publicar una nueva referencia y revocarla. Comprobar las entradas de auditoría y que se conserva el importe anterior.
4. Repetir con un usuario restringido a una sucursal, retirar un permiso de origen y consultar una fuente cancelada. Verificar que el importe y el enlace queden acotados. Un administrador del destino conserva la revocación dentro de su alcance.

El piloto debe contrastar las equivalencias documentadas con las presentaciones reales y medir el historial con volúmenes representativos. Las equivalencias que no puedan fecharse requieren evidencia revisada antes de poder reutilizar importes antiguos. M7 podrá exponer stock grupal bajo demanda conservando el contexto y los precios transaccionales locales.

## Verificación

Pasaron 82 pruebas focalizadas en PostgreSQL y 75 en SQLite, con siete casos de concurrencia reservados a PostgreSQL. Se comprobó la equivalencia histórica en dólares, el historial sin factor a la fecha, el límite de cinco cambios, el aislamiento por sucursal, la preservación de precios locales, la publicación concurrente, la revocación y la migración histórica de inventario.

| Suite completa | Descubiertas | Ejecutadas | Omitidas | Fallos | Errores |
| --- | ---: | ---: | ---: | ---: | ---: |
| SQLite | 896 | 879 | 17 | 70 | 25 |
| PostgreSQL | 896 | 896 | 0 | 67 | 31 |

La comparación con M5b conservó los identificadores y las causas de los casos que ya fallaban. En los dos motores reaparecieron las dos incidencias horarias conocidas de M4, cierre diario de caja y reversión de stock al anular una venta, cuando el día UTC difería del de Lima. Ambas pasaron en SQLite y PostgreSQL al repetirlas con el horario de M5b. `manage.py check`, `makemigrations --check --dry-run` y `git diff --check` pasaron.
