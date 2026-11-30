# R2 Website: UUID completo

Las nuevas imágenes Website se guardan como `{company_uuid_hex}/website/v2/{website_uuid_hex}/{tipo}/{image_uuid}.webp`; la miniatura añade `-thumbnail`. Las claves se generan en Django con los UUID existentes, sin nombres, alias ni prefijos adicionales. Los tipos siguen los soportados por el CMS. Las subidas siguen usando `WEBSITE_R2_BUCKET_NAME` y su URL pública; productos mantienen `R2_BUCKET_NAME`, sus claves y su CDN.

## Compatibilidad y propiedad

- Claves anteriores `emp_{uuid_completo}/website/v2/...` mantienen su URL Website y se validan con UUID completo de empresa y Website.
- Claves anteriores `emp_{uuid_corto}_{alias}/website/v2/...` mantienen su URL Website. Como el UUID abreviado no garantiza identidad, solo se consideran propias si existe un registro WebsiteMedia con la clave exacta para el Website correspondiente.
- Claves Website anteriores a v2 siguen resolviéndose con las reglas históricas y CDN de productos; URLs absolutas y snapshots editoriales no se reescriben.
- La eliminación de medios del CMS es lógica y evita borrar medios referenciados por revisiones. No se copian, mueven ni eliminan objetos históricos automáticamente.

Se retiraron el campo experimental `Company.storage_key`, alias en formulario, comando de asignación, auxiliares y pruebas exclusivos, junto con la migración no confirmada `companies.0016_company_storage_key`. Antes de retirarla, una consulta PostgreSQL READ ONLY confirmó que **no estaba aplicada en la base local `apudig_mvp`**. No se inspeccionaron bases externas ni se realizaron migraciones habituales. Si esa migración fue aplicada en otro entorno, detener la actualización allí y preparar una migración correctiva compatible con sus datos; no eliminar historial ni usar `--fake`.

Configuración prevista, sin cambios automáticos en `.env` o Cloudflare:

```dotenv
R2_BUCKET_NAME=apudig-products
R2_PUBLIC_BASE_URL=https://media.apudig.com
WEBSITE_R2_BUCKET_NAME=apudig-empresas
WEBSITE_R2_PUBLIC_BASE_URL=https://business.apudig.com
```

Comprobar que ambas URLs públicas realmente sirven los buckets correspondientes y que la credencial tiene permisos antes de una prueba externa autorizada. La compatibilidad de claves en código no verifica la existencia de objetos ni la configuración CDN real. SMTP continúa aplazado.

## Verificación

- PostgreSQL aislado: módulo Website completo, **228 pruebas correctas** (`.tools/r2-uuid-website.json`).
- PostgreSQL aislado: **49 pruebas correctas** de medios, rutas antiguas/nuevas, concurrencia editorial e imágenes de producto (`.tools/r2-uuid-final.json`). Incluyen reemplazo de banner preservando revisión anterior, baja lógica, aislamiento y almacenamiento simulado.
- `makemigrations --check --dry-run`, `manage.py check` y `git diff --check`: correctos. Se verificaron los cuatro valores de bucket/CDN de la configuración local sin leer ni imprimir credenciales; coinciden con los indicados arriba.
- No hubo acceso al bucket real, cambio DNS, modificación de secretos o escrituras en base habitual. La compatibilidad real de objetos y CDN necesita verificación externa autorizada.
