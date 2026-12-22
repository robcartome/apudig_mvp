# Publicación de productos existentes en el catálogo de grupo

## Problema y solución

Los productos históricos siguen perteneciendo a su empresa y necesitan un vínculo explícito al maestro. El flujo previo exigía al menos dos productos para crear un maestro desde pendientes y no permitía revisar varios maestros en un lote. Se admite ahora publicar un solo producto existente y revisar lotes desde la interfaz MVT, reutilizando permisos, validación de identidad, servicios de enlace y auditoría.

## Operación visual

1. Seleccionar el contexto del grupo empresarial y abrir **Catálogo maestro**.
2. Para un artículo, abrir **Ver productos pendientes**, localizarlo y pulsar **Agregar al maestro**. Revisar los datos propuestos y confirmar. Si existe un maestro, utilizar **Vincular a un maestro**.
3. Para varios artículos, pulsar **Agregar productos existentes**, elegir la empresa de origen, buscar por nombre o SKU y, opcionalmente, activar **Solo SKU compartidos con otras empresas autorizadas**.
4. Seleccionar hasta 25 productos de la página y pulsar **Revisar productos seleccionados**. Esta etapa consulta datos sin crear maestros ni enlaces.
5. Comprobar cada propuesta, sus empresas, descripción, unidad, presentación y maestro existente si corresponde. Marcar expresamente las propuestas aprobadas y pulsar **Confirmar propuestas marcadas**.
6. Revisar posteriormente las equivalencias. Los factores quedan pendientes de verificación, incluso cuando las unidades coinciden.
7. Para que otra empresa obtenga el artículo, abrir la ficha maestra y usar el flujo existente de incorporación a la empresa de destino. El permiso de incorporación se administra por separado.

Por ejemplo, seleccionar MFT como origen propone el vínculo con el producto FT que tenga el mismo SKU dentro del alcance autorizado. Un producto exclusivo de FT también puede publicarse eligiendo FT como origen. La selección de origen determina de qué ficha se toman los datos canónicos. Los productos locales conservan sus UUID, SKU, precios, existencias e historial.

## Seguridad, límites y conflictos

- Se requieren concesión activa de grupo, administración de catálogo y permisos de lectura y vinculación en cada empresa afectada. Las empresas independientes, otros grupos y empresas sin autorización quedan fuera de las propuestas.
- El mismo SKU es una señal de búsqueda, requiere revisión y validación de identidad. Los conflictos de descripción o medidas y la ambigüedad entre maestros bloquean la propuesta. Un código diferente se revisa mediante **Buscar coincidencias** o **Vincular a un maestro**.
- Los SKU se comparan sin espacios exteriores y sin distinguir mayúsculas. No se infieren equivalencias por prefijos o semejanza parcial. Los productos inactivos se revisan individualmente antes de publicarlos.
- Máximo 25 artículos de origen y 20 coincidencias por artículo. Las selecciones individuales admiten de 1 a 20 productos para un maestro. Las búsquedas se paginan y las propuestas usan fichas descriptivas sin precios ni stock.
- La confirmación usa tokens firmados por usuario, grupo y empresa que caducan en una hora. Revalida permisos, versiones de productos, maestro y conjunto de coincidencias bajo los bloqueos existentes. Cualquier cambio exige una nueva revisión.
- Cada lote confirmado es atómico. Una validación fallida revierte todos sus maestros, enlaces y auditorías. Los vínculos existentes se reutilizan y un reenvío obsoleto no duplica registros.
- Los productos históricos sin empresa y los SKU duplicados dentro de una empresa requieren conciliación individual. La carga no publica automáticamente todo el catálogo de producción.

## Archivos y esquema

Servicios en `apps/inventory/group_catalog_batch.py` y `group_catalog_services.py`, formulario en `group_catalog_forms.py`, vistas en `views/group_catalog.py` y ruta `grupo/catalogo/carga-masiva/` en `urls.py`. Interfaz en `templates/inventory/group_catalog/{list,products,master_form,candidates,batch,batch_review}.html`. Regresiones en `apps/inventory/tests/test_group_catalog_batch.py`.

El selector de página y su contador accesible están en `static/js/inventory/group-catalog-batch.js`. Esta ampliación reutiliza el esquema existente y no requiere migraciones nuevas.

## Criterios de aceptación y revisión visual

- Un producto anterior puede crear un maestro desde pendientes con datos precargados y confirmación explícita.
- MFT y FT comparten maestro al confirmar una propuesta compatible del mismo SKU. Un producto exclusivo también puede publicarse.
- Abrir o revisar una carga no cambia registros. Sólo se aplican las propuestas marcadas.
- Las propuestas incompatibles muestran su motivo y acceso a revisión individual.
- La publicación mantiene intactas las fichas comerciales y operativas locales y deja pendiente la equivalencia.
- Una empresa sin permisos queda excluida del selector y de las coincidencias. Revocar acceso o cambiar datos entre revisión y confirmación impide escribir.
- Revisar los encabezados, ayudas, filtros, estados vacíos y navegación en escritorio y móvil. La verificación automatizada de respuestas HTTP no sustituye esa revisión visual en el entorno de uso.

## Verificación del 21 de diciembre de 2026

Se añadieron 18 regresiones para publicación individual histórica, confirmación explícita y selectiva, coincidencias compartidas, productos exclusivos, reutilización del maestro, diferencias de presentación, permisos, aislamiento, firmas alteradas, cambios posteriores a la revisión, reenvíos y reversión atómica ante errores.

| Verificación | Resultado |
| --- | --- |
| Catálogo, carga, incorporación, stock grupal y consulta operativa en SQLite | 60 descubiertas, 56 contabilizadas por el runner y 4 omisiones de concurrencia; sin fallos ni errores. |
| Mismas pruebas dirigidas en PostgreSQL 18.1 | 60 correctas. |
| Suite completa en SQLite | 924 descubiertas, 907 contabilizadas por el runner y 17 omisiones; 69 fallos y 24 errores preexistentes. |
| Suite completa en PostgreSQL 18.1 | 924 ejecutadas; 66 fallos y 30 errores preexistentes. |
| Comparación con la revisión M7 anterior | Mismos identificadores y clasificación de fallos y errores en ambos motores; ninguno nuevo ni retirado. |
| Chequeos | `manage.py check`, `makemigrations --check --dry-run`, `git diff --check` y `node --check` correctos. Selección de toda la página, selección parcial y desmarcado comprobados con un DOM simulado en Node. |

Se usaron perfiles de prueba, almacenamiento estático simple y hash de contraseñas de prueba. PostgreSQL se ejecutó en un clúster local desechable. Los informes comparables se conservaron en `.venv/apudig-catalog-bulk-{focus,full}-{sqlite3,postgresql}.{txt,log}`, excluidos de Git. Las expectativas de las pruebas previas se conservaron.

Quedan la revisión visual en el navegador con usuarios reales autorizados, el lote piloto supervisado y la conciliación de productos históricos sin empresa o con códigos ambiguos. Las incidencias existentes de la suite siguen pendientes. No se modificaron registros de producción durante esta implementación.
