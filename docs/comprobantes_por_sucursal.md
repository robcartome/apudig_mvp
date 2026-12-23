# Comprobantes por sucursal

En Administración → Configuraciones se encuentran:

- **Tipos de documento:** catálogo global. El administrador de empresa puede consultarlo; únicamente el superusuario puede crear o modificar tipos. El código de un tipo existente permanece fijo.
- **Comprobantes por sucursal:** permite habilitar tipos por Ventas, Compras y Almacén. Una sucursal nueva necesita esta configuración antes de operar con comprobantes.
- **Series documentales:** numeración propia para los documentos emitidos. Crear una serie no habilita automáticamente un tipo. En compras, la serie y número son los del proveedor y no requieren una serie propia.

Cotizaciones, órdenes, documentos de venta, notas de crédito, compras, movimientos manuales y POS consultan la configuración de la sucursal. La validación de los servicios impide registrar tipos no habilitados mediante envíos directos. Un tipo global inactivo tampoco puede utilizarse.

Deshabilitar un tipo no elimina documentos históricos. Los borradores de venta o compra necesitan un tipo habilitado para continuar su registro o emisión. Los movimientos automáticos de una venta o compra conservan el tipo de su documento de origen; no requieren una segunda habilitación en Almacén.

## Despliegue

Después de desplegar el código, ejecutar con el entorno habitual del servidor:

```sh
python manage.py migrate
python manage.py collectstatic --noinput
```

Reiniciar los procesos de la aplicación y revisar Comprobantes por sucursal.

Las migraciones `partners.0006` y `partners.0007` crean la configuración e inicializan las sucursales existentes. Ventas habilita los tipos con series activas de esa misma empresa y sucursal. Compras conserva los tipos activos de Ventas/Facturación y agrega Nota de Venta; Almacén conserva los tipos activos que antes ofrecía el formulario. Estas opciones iniciales pueden restringirse después del despliegue. Las migraciones no modifican correlativos ni documentos históricos.

Los nuevos tipos añadidos por el superusuario requieren habilitación por sucursal. El catálogo configura sus datos; los flujos especializados y las integraciones requieren soporte en la aplicación.

## Verificación

```sh
python manage.py test apps.partners.tests.test_document_policy apps.sales.tests.test_base_unit_fallback --keepdb
python manage.py check
python manage.py makemigrations --check --dry-run
```
