# Nomenclatura R2 por empresa

> **Histórico, sustituido:** el diseño y migración descritos a continuación fueron retirados por decisión posterior. No ejecutar el comando ni aplicar `companies.0016`. La nomenclatura vigente está en [R2 con UUID completo](36-r2-uuid-completo.md).

`Company.storage_key` identifica de forma persistente el prefijo de nuevas imágenes Website: `emp_{12_hex_uuid}_{alias}`. El alias se normaliza a ASCII minúsculo, números y guiones bajos, se limita a 40 caracteres y usa `empresa` si queda vacío. Si la clave completa colisiona, se añade `_2`, `_3`, etc.; la restricción única y reintentos transaccionales cubren concurrencia. El campo no se expone para edición; el formulario administrativo permite un alias opcional únicamente al crear y muestra la clave al editar. Cambiar el nombre/RUC no cambia la clave.

Las nuevas claves son `{storage_key}/website/v2/{website_uuid_hex}/{tipo}/{media_uuid}.webp`; la miniatura añade `-thumbnail`. Se mantienen los tipos que soporta el CMS: `logo`, `banners`, `promotions`, `sections`, `media`. Un UUID identifica cada imagen y otro identifica cada Website. Productos permanecen con sus rutas y bucket anteriores. El backend valida empresa, Website y permisos; la clave no reemplaza la autorización.

Se reconocen para lectura y propiedad las claves v2 anteriores con `emp_{uuid_completo}` y las claves históricas previas, sin mover objetos ni modificar snapshots/URLs. Las claves v2 nuevas y antiguas usan el CDN Website; las más antiguas conservan el CDN de productos. El mismo bucket separado y la baja lógica siguen vigentes.

## Migración y asignación controlada

`companies.0016_company_storage_key` agrega el campo, asigna claves derivadas del UUID/nombre a empresas existentes y añade unicidad. No asigna automáticamente los nombres comerciales propuestos por coincidencias. **La migración aún no se ha aplicado a la base habitual ni a producción**. Antes de desplegar, preparar respaldo/restauración ensayada y comprobar `showmigrations`/`migrate --plan`. Después, con autorización específica para la base indicada y servicios detenidos, aplicar la migración junto con el código compatible. Hasta aplicarla, el nuevo código espera una columna que no existe en el esquema anterior.

La consulta local en transacción READ ONLY identificó `DEMO SAC` (UUID `da2954a3-2cbe-414d-9a03-0b6b2368c995`) y `MI EMPRESA S.A.C.` (UUID `082cf4ac-ec5c-4bf5-b1cc-d17d9dfe0e04`). No se ha confirmado que correspondan a las empresas propuestas, ni se han asignado sus alias. El operador debe identificar Company y UUID en cada entorno de forma inequívoca.

Antes de utilizar el prefijo nuevo, un operador autorizado puede previsualizar una única asignación inicial por UUID y clave esperada:

```powershell
python manage.py prepare_company_storage_alias --company <uuid-confirmado> --alias <alias-aprobado> --expected-key <clave-actual>
```

El comando muestra empresa, clave actual y propuesta, sin escribir. Solo tras verificación y autorización explícita para la base correcta, repetir con `--apply`. Registra auditoría, requiere clave esperada vigente, bloquea la empresa, rechaza si la clave ya tiene medios v2 o si ya se confirmó un alias. Las subidas toman el mismo bloqueo. No cambia claves existentes ni mueve archivos. Suspender escritores durante la ventana y verificar también posibles objetos huérfanos externos antes de aplicar. Una clave ya usada o confirmada es permanente; una migración/copia de archivos se trata como proyecto independiente.

Se propone `WEBSITE_R2_BUCKET_NAME=apudig-empresas` y `WEBSITE_R2_PUBLIC_BASE_URL=https://assets.apudig.com`; productos siguen usando `apudig-products` y `https://media.apudig.com`. No se ha probado ni cambiado configuración DNS, credenciales, buckets o CDN reales. Los valores reales y permisos deben verificarse antes de habilitar el entorno. SMTP continúa pendiente y sin cambios. Ver [separación de buckets](34-r2-buckets-separados.md).
