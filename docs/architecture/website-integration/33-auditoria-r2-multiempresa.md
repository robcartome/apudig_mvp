# Auditoría inicial R2 multiempresa — B4-D7

## Alcance y situación

SMTP se pospone por instrucción del usuario. La autenticación y el código existente de correo se conservan; no se configura proveedor ni se inicia worker. Esta revisión no accede a Cloudflare, no cambia DNS ni secretos, y no demuestra la existencia/configuración del bucket `apudig-empresas`.

## Implementación existente

| Área | Evidencia | Estado |
| --- | --- | --- |
| Empresa | `apps/companies/models.py:Company` | UUID y nombre/RUC, sin identificador permanente `emp_` propio. CompanyForm declara sus campos y no expone identificador técnico. |
| Website | `apps/websites/models.py:Website.storage_prefix` y `storage_keys.py` | Prefijo guardado por Website, único cuando no está vacío; fallback `companies/{company_uuid}`. No equivale a clave por empresa para todos los módulos. Existen prefijos históricos personalizados. |
| Productos | `apps/inventory/product_image_storage.py` | `products/{company_uuid}/{product_uuid}/{slot}.webp`; miniaturas con nombres fijos. Sustituir en el mismo slot sobrescribe la clave y puede dejar imagen/miniatura en versiones distintas ante fallo parcial. |
| URLs | `build_public_url` | Las URLs absolutas históricas se conservan; las claves relativas se unen con el valor actual de `R2_PUBLIC_BASE_URL`. Cambiar el CDN o bucket sin enrutamiento/copia compatible puede romper claves históricas aunque no se cambie la BD. |
| Website media | `media_storage.py` | Reutiliza decoder/optimizador de inventario, claves UUID, miniaturas y control de permisos; deduplicación por Website/checksum, limpieza de cargas fallidas y baja lógica. Evita borrar físicamente recursos históricos. |
| Productos, persistencia | `apps/inventory/views/masters.py:_apply_product_image_changes` | Sube/reemplaza/elimina dentro del flujo de edición; la eliminación externa precede al commit DB y la compensación se limita a nuevas ranuras. No cambiar a claves versionadas sin resolver correctamente rollback, limpieza y referencias previas. |
| R2 | `product_image_storage.py:_get_r2_client`, `config/settings.py` | Un cliente R2 compartido con `R2_ACCOUNT_ID`, credenciales y bucket; Website lo reutiliza. El adaptador deriva el endpoint del Account ID. No existen aún referencias por objeto a un bucket de origen. |
| Next | `ad_frontend/next.config.mjs`, `CatalogImage.jsx` | Configuración Next vacía; componentes de imágenes relevantes usan `unoptimized`. No hay secretos R2 en ese contrato ni necesidad demostrada de `remotePatterns` adicional. |
| Aislamiento | `media_storage.py`, `apps/inventory/tests/test_product_images.py` | Website valida empresa/permisos y propiedad; hay prueba que impide editar producto de otra empresa. Hace falta extender las pruebas a los nuevos prefijos y manejo de claves heredadas. |

La evidencia local D6 solo identificó el Website `MI EMPRESA S.A.C.` en `demo.localhost`. No demuestra que corresponda a ninguna de las cuatro empresas indicadas ni inventaría los datos de producción; no se deben asignar claves por coincidencia de nombre.

## Propuesta técnica pendiente de implementación

1. Agregar `Company.storage_key` no editable, validado y único, con generación del lado servidor. Migración expandir → poblar de forma determinista/segura → constraint y NOT NULL. Asignar `emp_demo`, `emp_ftolentino`, `emp_mftolentino`, `emp_ftsoledad` únicamente tras conciliar el UUID real de cada empresa con su propietario; no fijar RUC/nombre o hacer asignaciones automáticas por coincidencia. La generación concurrente debe reservar la clave mediante unicidad DB y reintentar sufijos correlativos bajo transacción. Mantener el identificador al renombrar.
2. Producir claves nuevas con un componente aleatorio/versionado por subida: `{storage_key}/products/{product_uuid}/originals/{uuid}.webp` y su thumbnail correspondiente. Conservar slots por campos de producto, no por nombre mutable del objeto. En Website mantener una tabla de mapeo de tipos autorizados y construir prefijos desde la empresa autenticada; los nombres de archivo y rutas no provienen del frontend.
3. Conservar lectura/propiedad de claves antiguas, incluidos `websites/{website_uuid}/media/...`, `companies/{company_uuid}/website/...` y prefijos Website persistidos. Antes de cambiar `owns_media_key`, probar explícitamente referencias de snapshots, borradores y Website de otra empresa. No sobrescribir `Website.storage_prefix` histórico para forzar la estructura nueva.
4. Resolver ubicación de los objetos antiguos por inventario y configuración del CDN. Si se usa un CDN distinto para el bucket nuevo, se necesita conservar el origen de cada clave o una regla de enrutamiento verificada; un cambio único de `R2_PUBLIC_BASE_URL` no acredita compatibilidad. No copiar/borrar objetos ni cambiar DNS durante esta fase.
5. Para reemplazos: cargar ambos objetos nuevos; si falla cualquier PUT, limpiar únicamente claves de esa carga; guardar referencias atómicamente; diferir la limpieza de claves viejas hasta el commit y solo tras verificar propiedad y que no se trate de una URL/bucket histórico. Diseñar tratamiento de `transaction.on_commit`, fallos de limpieza y referencias compartidas; no borrar físicamente recursos si no se puede acreditar origen y titularidad. Para Website conservar referencias de revisión y baja lógica.
6. Añadir pruebas PostgreSQL para unicidad y concurrencia, renombrado y migración de empresas; mocks R2 para cargas, miniaturas, fallos parciales/rollback, reemplazos y aislamiento; tests de URLs y rutas antiguas. Probar dos empresas y evitar cualquier llamada al bucket real hasta autorización específica.

## Estado y riesgos

**Pendiente:** no se ha añadido `storage_key`, no hay migración nueva ni rutas versionadas y no se han ejecutado pruebas R2 nuevas en esta intervención. La propuesta requiere implementar la estrategia completa y probarla antes de alterar el flujo de imágenes; el entorno de producción/bucket anterior y la correspondencia de las cuatro empresas requieren conciliación autorizada. La instalación real del bucket y las pruebas contra él permanecen sujetas a autorización.
