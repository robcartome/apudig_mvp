# Buckets separados para productos y Website

Actualización posterior: la nomenclatura vigente usa el UUID completo sin prefijo y no requiere migración de empresa. Ver [R2 con UUID completo](36-r2-uuid-completo.md); las referencias históricas a `emp_` en esta entrega no son instrucciones para nuevas subidas.

## Configuración prevista

El backend usa la misma cuenta y credenciales R2, con acceso autorizado a ambos buckets. Configurar en el entorno privado del servidor, sin subir el archivo al repositorio:

```dotenv
R2_ACCOUNT_ID=<account-id>
R2_ACCESS_KEY_ID=<access-key>
R2_SECRET_ACCESS_KEY=<secret-key>
R2_BUCKET_NAME=apudig-products
R2_PUBLIC_BASE_URL=https://<dominio-publico-productos>
WEBSITE_R2_BUCKET_NAME=apudig-empresas
WEBSITE_R2_PUBLIC_BASE_URL=https://<dominio-publico-website>
```

Los valores entre ángulos se sustituyen por los valores reales en el servidor. **No cambiar `R2_BUCKET_NAME` a `apudig-empresas`**: ese valor sigue siendo la fuente de productos y de imágenes Website antiguas. El dominio Website debe servir públicamente el bucket nuevo. Si se desea usar el mismo hostname público para ambos, Cloudflare debe enrutar correctamente los prefijos a cada bucket; esto requiere diseño y validación externa, no se configuró en esta entrega. No modificar DNS ni credenciales sin autorización.

`WEBSITE_R2_BUCKET_NAME` y `WEBSITE_R2_PUBLIC_BASE_URL` vacíos deshabilitan nuevas subidas de Website con respuesta503. Las subidas previas siguen usando el origen histórico. Tras actualizar variables es necesario reiniciar Django; no se requieren migraciones de base de datos para esta separación.

## Comportamiento

- Productos conservan claves, bucket y URL actuales; no se tocan sus imágenes.
- Nuevos banners, logos y demás medios del CMS se suben al bucket Website y generan miniatura WebP, con objetos UUID únicos y prefijo `emp_{uuid_empresa_sin_guiones}/website/v2/{uuid_website_sin_guiones}/{tipo}/{uuid_medio}.webp`. La miniatura añade `-thumbnail`. El identificador deriva del UUID inmutable de empresa y no cambia al renombrarla. La separación adicional por Website evita que otro sitio de la misma empresa se atribuya sus medios.
- El segmento `v2` identifica el origen de nuevos objetos y selecciona la URL pública Website. Las claves históricas y URLs absolutas siguen resolviéndose con el código previo y CDN de productos. El historial editorial ya publicado contiene URLs históricas y no se reescribe.
- Se mantienen controles de permisos por empresa/Website, archivos permitidos, tamaño y dimensiones, deduplicación y eliminación lógica. Si falla una subida se limpian solo los objetos recién intentados en el bucket Website; no se eliminan objetos históricos.
- No se añadió `Company.storage_key` ni se asignaron los alias `emp_demo`, `emp_ftolentino`, `emp_mftolentino` o `emp_ftsoledad`. Esos nombres y una migración persistente de empresa requieren conciliación inequívoca de registros y un diseño de compatibilidad que preserve los objetos ya emitidos. El UUID ofrece aislamiento estable para el flujo implementado, pero no equivale a esa asignación nominal.

## Verificación y puesta en marcha

Pruebas con R2 simulado: subida y miniatura al bucket Website, error y limpieza en el mismo bucket, ausencia de configuración, aislamiento de Website/empresa, resolución de claves antiguas y pruebas existentes de productos. La suite enfocada completó 46 pruebas PostgreSQL correctamente, incluyendo concurrencia; evidencia `.tools/r2-final-focused.json`. La suite completa Website pasó **226 pruebas**, evidencia `.tools/r2-websites-final.json`. Un primer recorrido completo encontró una prueba de concurrencia aún configurada con el bucket anterior; se actualizó esa configuración de prueba sin reducir sus aserciones y se repitió la suite. `manage.py check` y `makemigrations --check --dry-run` correctos. Las pruebas no crean recursos ni verifican credenciales, bucket, permisos, CDN o entrega real.

Antes de utilizar `apudig-empresas`, el operador debe confirmar el bucket, que la credencial compartida permite las operaciones requeridas sobre ambos recursos, y una URL HTTPS pública que sirva el nuevo origen. En un entorno autorizado, cargar un banner de prueba y su miniatura, abrirlos desde una sesión sin autenticación y comprobar que las imágenes antiguas siguen funcionando. No subir archivos a producción ni cambiar rutas/DNS por inferencia. Ante fallo, dejar vacía la configuración Website y conservar intactos productos y objetos existentes; las imágenes Website ya subidas requieren seguir sirviendo su URL pública.

## Diagnóstico de subida

El frontend muestra el mensaje que devuelve Django: `jsonRequest.mjs` informa el error pero no es la causa del fallo de R2. El servicio diferencia acceso rechazado, bucket inexistente y conexión; no incluye credenciales ni mensajes privados del proveedor. Tras actualizar el código, reiniciar Django para cargar configuración y manejo de errores. Una validación local sin conexión detectó ambos nombres de bucket apuntando a `apudig-empresas`; confirmar y corregir en configuración privada si productos deben seguir en `apudig-products`. Esa coincidencia no demuestra por sí sola la causa del fallo de subida. La existencia de variables y la forma del Account ID tampoco verifican permisos, conectividad o entrega CDN. No se ejecutaron llamadas a Cloudflare en este diagnóstico.
