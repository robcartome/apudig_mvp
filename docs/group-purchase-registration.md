# M5b · Registro centralizado de compras

Desde **Cambiar empresa/sucursal → Grupos empresariales**, elegir el grupo, abrir **Compras consolidadas** y pulsar **Registrar comprobante**. El primer paso solicita la empresa, la sucursal y la modalidad. La cabecera y las líneas se validan con los catálogos de esa compradora. La sesión conserva el contexto del grupo. Cambiar el destino abre un formulario nuevo.

## Modalidades

| Modalidad | Resultado al confirmar |
| --- | --- |
| Documentaria | `PurchaseDocument` registrado con cantidades y valores históricos, sin entrada de stock, pasivo, pagos ni actualización de precios. Puede contener líneas libres con una categoría local. Se identifica como documentaria en la consulta local, consolidada y Excel. |
| Operativa | Usa los servicios locales para impuestos, líneas, registro y cuenta por pagar. De forma predeterminada no crea un ingreso. La recepción nueva, conciliación y actualización de precios tienen permisos adicionales. Los pagos se gestionan desde el contexto operativo de la compradora. |

Un documento archivado tiene estado de pago **No aplica**. Los servicios de tesorería, cuotas, recepción y cargos adicionales verifican su modalidad. El reporte de grupo separa el importe documentado de las compras operativas, por moneda. Los reportes operativos conservan el criterio anterior para los comprobantes existentes. M6 puede consultar las líneas documentarias como historia facturada con conocimiento de su modalidad.

La conversión a operativa queda pendiente. Debe conservar el UUID y la identidad fiscal, registrar los cambios y confirmar una sola vez cada efecto financiero y de inventario, incluso con concurrencia. El registro centralizado bloquea un alta nueva para esa misma identidad.

## Permisos

La migración `purchases/0020_group_purchase_registration_permissions` incorpora los códigos nuevos sin asignar roles. Configurar la membresía y el acceso operativo antes de conceder capacidades. Los controles se vuelven a ejecutar al confirmar, dentro de la transacción que protege empresa, sucursal, grupo y concesiones.

| Acción | Permisos |
| --- | --- |
| Entrar al formulario y registrar | Lectura local y grupal de M5a, `create.company_groups.purchases`, `manage.purchases.documents` y `authorize.purchases.documents` sobre el mismo destino. |
| Compra operativa | `authorize.company_groups.operational_purchases`. |
| Conciliar o crear recepción | `manage.company_groups.purchase_receipts`. |
| Actualizar precios de la compradora | `manage.company_groups.purchase_prices`. El formulario inicia con esta opción desmarcada. El ingreso, cuando se pide, utiliza la valorización de inventario habitual. |
| Crear proveedor local | `create.company_groups.purchase_suppliers` y `manage.partners.suppliers`, junto con el ámbito de registro. |
| Incorporar un producto desde su maestro | Concesiones M3 de lectura de catálogo, incorporación local y gestión de productos en el destino. |
| Gestionar originales | Permisos de [originales de compra](purchase-attachments.md), independientes de los permisos del PDF de APUDIG. |

Si los permisos locales de compras aún funcionan por fallback, revisar los roles de lectura, gestión y autorización antes de registrar esos códigos en el catálogo. La migración evita cambiar automáticamente las reglas de permisos de las vistas locales de compra.

## Stock, productos y duplicados

Una recepción previa se selecciona entre ingresos confirmados de la misma sucursal y proveedor. La conciliación asigna la cantidad disponible en unidades de stock y admite recepciones parciales. Los ingresos se bloquean antes de asignar cantidades. Solo **Generar ingreso** crea una nueva entrada. El formulario pide fecha y almacén en ese caso.

Usar **Incorporar producto maestro** o **Crear proveedor local** antes de completar el documento. La incorporación reutiliza M3 y genera únicamente la ficha de la compradora, con SKU propio y existencias iniciales en cero. La creación de proveedor reutiliza sus formularios con titularidad local. Las líneas libres documentarias mantienen el concepto facturado cuando no existe un producto identificado.

El grupo registra la identidad fiscal normalizada con compradora, RUC emisor, tipo, serie y número. El número se compara sin ceros iniciales y se unifican espacios y separadores. La sucursal, modalidad y UUID del proveedor no forman parte de la identidad. Una restricción única protege nuevas altas de grupo. La transacción bloquea la compradora y consulta también las identidades históricas comparables para impedir duplicados sin modificar sus UUID o datos. El alta y edición local respetan las claves ya creadas por M5b y mantienen el tratamiento anterior de documentos locales sin identidad completa. Antes del piloto ejecutar `python manage.py audit_purchase_fiscal_identity` sobre una copia autorizada para identificar duplicados preexistentes.

El formulario lleva un identificador firmado asociado al usuario, grupo, destino y modalidad con vigencia de 24 horas. El reenvío devuelve el mismo comprobante al conservar su identificador. Otro usuario o solicitud que presenta la misma identidad fiscal recibe el aviso de duplicado. Ante un conflicto, consultar el documento desde su empresa titular, según los permisos existentes.

## Prueba manual

1. Aplicar `python manage.py migrate` en una base de prueba. Asignar a un operador acceso a una sucursal de Mega y otra de FT, y a un segundo usuario limitarlo a una sucursal. Configurar un proveedor y productos locales. Mantener Kumo como empresa independiente.
2. Registrar una factura documentaria de FT. Confirmar que aparece en FT y el grupo, con opción para verificar importes y archivos según el rol. Revisar que falte en Mega y que no genere deuda. Repetir el envío y comprobar que conserva el mismo UUID.
3. Registrar una compra operativa de Mega con una recepción parcial existente. Comparar el kardex antes y después. En otro comprobante, seleccionar un ingreso nuevo y verificar que se aplique una sola vez en su almacén.
4. Intentar guardar la misma factura con otro proveedor de igual RUC y otra sucursal de la misma empresa. Comprobar el aviso de duplicado. Cambiar de usuario y verificar que un destino no concedido no sea seleccionable.
5. Cargar un PDF sintético, un XML con RUC correcto y otro con RUC ajeno. Comprobar el mensaje de error, el estado de verificación, el detalle y la descarga con dos roles. Verificar en Excel que los importes documentados estén separados de los operativos.

## Reversión y siguiente fase

Revocar los permisos de registro para detener altas nuevas. La anulación se realiza en la empresa propietaria y conserva la identidad fiscal. Antes de revertir el esquema, respaldar y revisar las facturas documentarias, adjuntos y efectos operativos. Retirar el código que interpreta las modalidades mientras sigan presentes registros documentarios los podría exponer a reglas operativas antiguas.

Para M6, usar los importes y unidades congelados de la línea y su modalidad. Mantener separadas la referencia histórica, el costo de inventario y el precio vigente. Antes de publicar comparaciones, verificar moneda, tratamiento tributario y equivalencia histórica.

## Verificación automatizada

Las pruebas focalizadas abarcaron registro y originales de M5b, consulta M5a, administración y catálogo de grupos, stock, movimientos manuales y la migración histórica de inventario. PostgreSQL pasó 76 pruebas. SQLite pasó 70 con seis pruebas de concurrencia reservadas a PostgreSQL. Se comprobaron la propiedad y visibilidad local del comprobante, las dos modalidades, la carga y sustitución de originales, el rechazo de un RUC ajeno, la limpieza al fallar una operación, la conciliación parcial, el bloqueo concurrente, el reenvío, el saldo operativo y ambos subtotales de Excel.

| Suite completa | Descubiertas | Ejecutadas | Omitidas | Fallos | Errores |
| --- | ---: | ---: | ---: | ---: | ---: |
| SQLite | 890 | 874 | 16 | 69 | 24 |
| PostgreSQL | 890 | 890 | 0 | 66 | 30 |

Ambas suites completas conservan los identificadores, clasificación y causas de M5a. La prueba focalizada de migración histórica pasa después de retirar del esquema de compras una dependencia generada que obligaba a aplicar migraciones de inventario ajenas al cambio. `manage.py check`, `makemigrations --check --dry-run` y `git diff --check` terminaron correctamente.
