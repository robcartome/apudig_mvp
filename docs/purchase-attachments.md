# Originales de compra

El formulario de una compra local permite adjuntar PDF, XML, CDR XML y una imagen JPG o PNG al crear o editar el borrador, si el usuario tiene permiso de carga. La imagen se convierte a WebP. Los archivos se validan y guardan junto con el borrador. Al editar sus datos, los XML y CDR se vuelven a comprobar.

Al eliminar un borrador se eliminan sus adjuntos activos y retirados del almacenamiento. La limpieza se intenta después de confirmar la eliminación en la base de datos. Si falla, la clave queda pendiente y se puede reintentar con `python manage.py retry_purchase_original_deletions`. La anulación de una compra registrada conserva sus archivos para trazabilidad.

Para Cloudflare R2, configura `PURCHASE_ORIGINALS_R2_BUCKET` con un bucket privado distinto del bucket público de imágenes y las credenciales R2 existentes. Las claves nuevas siguen `purchases/<empresa>/<comprobante>/<tipo>/<uuid>`. Las descargas pasan por la aplicación y sus permisos. Los archivos locales existentes se siguen leyendo desde `PURCHASE_ORIGINALS_ROOT`. Con el bucket vacío se mantiene el almacenamiento local. El comando local de auditoría indica cuántos originales R2 quedan fuera de su revisión.

**Documentos originales** aparece en el detalle individual y en el consolidado según los permisos del usuario. Desde el registro de grupo también se puede adjuntar cada tipo antes de confirmar. Los tipos admitidos son PDF, XML UBL, CDR en XML e imagen JPG o PNG convertida a WebP. Los ZIP no están admitidos. El PDF generado por APUDIG conserva su acción y permiso propios.

## Almacenamiento y acceso

Configurar `PURCHASE_ORIGINALS_ROOT` con un directorio privado, separado de `MEDIA_ROOT`, estáticos o servidores públicos. Por defecto se utiliza `private_purchase_originals` dentro del proyecto. Para contenedores o varias instancias, montar un volumen privado compartido y persistente. El tamaño máximo predeterminado es 8 MiB por archivo y se configura con `PURCHASE_ORIGINALS_MAX_SIZE`. Configurar límites de solicitud coherentes en el servidor HTTP.

PostgreSQL conserva el UUID, documento, tipo, nombre de descarga, clave privada, tipo MIME, tamaño, SHA-256, usuario y estado de retiro. El nombre del archivo físico se genera con UUID. Las descargas comprueban la jurisdicción del comprobante y se envían como adjunto autenticado. El PDF se verifica por estructura básica y se rechazan marcadores comunes de contenido activo o cifrado. Esta comprobación no sustituye un análisis antimalware.

| Acción | Permiso local | Permiso adicional en grupo |
| --- | --- | --- |
| Cargar | `create.purchases.originals` | `create.company_groups.purchase_attachments` |
| Descargar | `read.purchases.originals` concede el archivo con todos sus datos | `read.company_groups.purchase_attachments`, `read.company_groups.purchase_amounts` y `read.company_groups.purchase_payments` |
| Retirar | `manage.purchases.originals` | `manage.company_groups.purchase_attachments` |
| Reemplazar | Cargar y retirar | Cargar y retirar |

Siempre se requiere lectura local del comprobante y, en grupo, el alcance M5a. Los usuarios de solo carga pueden subir un original y no obtienen acceso a sus bytes. Un reemplazo deja el registro previo retirado. Los archivos retirados permanecen en almacenamiento privado para auditoría, sin descarga por la ruta de originales activos.

## Verificación documental

La lectura XML acepta raíces UBL con namespaces reconocidos, rechaza DTD e instrucciones de procesamiento y limita profundidad, nodos y tamaño. Se comparan RUC, tipo, serie, número, fecha y moneda. Si el XML incluye total pagadero, se coteja con el total de las líneas ingresadas. Los CDR en XML deben referenciar el comprobante. Los datos históricos de la factura salen de las líneas revisadas e ingresadas por el operador. M5b no importa productos automáticamente desde el XML.

**Captura manual** indica que el operador ingresó el RUC. **Coincidencia con XML** indica que los datos del XML cargado coinciden con el documento y la compradora. Retirar el XML activo devuelve el estado a captura manual. Ambos estados son internos. La comprobación no verifica firma digital ni estado ante SUNAT.

## Integridad y recuperación

Cada contenido tiene un hash único por comprobante y solo puede existir un original activo por tipo. Repetir el mismo archivo activo devuelve el registro previo. Carga, retiro y reemplazo generan auditoría. La transacción conserva el documento, sus efectos locales y los metadatos como una unidad. Si la operación falla, se eliminan los archivos nuevos y se conservan los archivos anteriores.

Una interrupción del proceso inmediatamente después de escribir al volumen puede dejar bytes sin metadatos. Ejecutar `python manage.py audit_purchase_originals` en una ventana sin cargas para comparar el volumen con la base. El comando solo informa diferencias. Verificar respaldo y actividad antes de retirar un archivo incongruente. Respaldar base y volumen en conjunto para poder restaurar las referencias.
