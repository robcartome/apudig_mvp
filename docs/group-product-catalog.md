# M2 · Catálogo maestro y vinculación

## Alcance y modelo

El catálogo maestro identifica artículos equivalentes en un grupo empresarial. Los campos del maestro son descriptivos, incluidos marca canónica de texto, modelo, características y medidas, código de fabricante, código de barras y unidad. El SKU maestro es opcional. El guardado normaliza el SKU y la base de datos comprueba su unicidad dentro del grupo para valores no vacíos. También se impide duplicar la firma canónica, que se calcula a partir de nombre, marca, modelo, especificación, fabricante, código de barras y unidad. Las variantes deben distinguirse en la ficha canónica. La firma detecta altas con la misma especificación normalizada, las coincidencias semánticas siguen siendo decisiones humanas. [Modelo](../apps/inventory/models.py) · [normalización](../apps/inventory/group_matching.py)

`Product.group_product` es opcional. Su propietario, UUID, SKU, categorías, marcas, presentaciones `ProductUnit`, proveedores, imágenes y datos operativos conservan los registros locales. El maestro carece de almacenes, movimientos, cantidades y datos comerciales. Editar la ficha maestra solo modifica el maestro. Un vínculo requiere empresa propietaria activa en el mismo grupo, grupo activo, maestro activo y producto activo. Los vínculos conservados al desactivar un producto local no cuentan para la unicidad parcial de activos. La reactivación comprueba nuevamente alcance y exclusividad. [Modelos](../apps/inventory/models.py) · [guardas de producto](../apps/inventory/product_codes.py)

Para verificar una equivalencia, registrar **unidades canónicas por cada unidad base local** y la evidencia que respalda el factor, por ejemplo «10 unidades por caja, ficha de empaque». Una fila con factor nulo queda pendiente y sólo podrá tratarse como convertible después de su validación. Una unidad base con código `BX` es insuficiente para inferir el tamaño del empaque. El factor de grupo es independiente de `ProductUnit`. La consulta de stock pertenece a una fase posterior. [Servicio](../apps/inventory/group_catalog_services.py)

## Permisos y prueba manual

Aplicar `inventory/0026_product_group_factor_product_group_factor_evidence_and_more` y `inventory/0027_group_catalog_permissions` en una base desechable o copia autorizada. `0026` agrega el esquema con vínculos y factores nulos para los productos existentes. `0027` registra los códigos del catálogo y deja su asignación a los responsables de plataforma. [Esquema](../apps/inventory/migrations/0026_product_group_factor_product_group_factor_evidence_and_more.py) · [permisos](../apps/inventory/migrations/0027_group_catalog_permissions.py)

| Código | Alcance autorizado |
| --- | --- |
| `read.company_groups.catalog` | Abrir el catálogo y consultar fichas canónicas del grupo. Requiere concesión activa de grupo y el permiso explícito en al menos un contexto local habilitado. |
| `manage.company_groups.catalog` | Crear y editar maestros. Requiere lectura del catálogo y la marca `can_manage_catalog` en la concesión. |
| `read.company_groups.local_products` | Ver productos, candidatos e historial local de las empresas que conceden el permiso. Un producto es una ficha de empresa. Un rol explícito de sucursal activa permite consultar esa ficha descriptiva y la herramienta excluye precios, existencias y documentos. |
| `manage.company_groups.product_links` | Confirmar, corregir o desvincular en cada empresa afectada. Exige lectura local y gestión del catálogo. |
| `manage.company_groups.equivalences` | Establecer o modificar el factor verificado en el destino. Requiere también autorización para administrar su vínculo. |

El permiso de rol se exige expresamente para cada capacidad nueva. Un administrador de plataforma, empresa o sucursal necesita las concesiones correspondientes. Los resultados, historiales, búsquedas y formularios se acotan a los productos de las empresas autorizadas. La selección multipartita está firmada y se verifica al confirmar. [Selectores](../apps/inventory/group_catalog_selectors.py) · [vistas](../apps/inventory/views/group_catalog.py)

1. Crear un grupo sintético con dos empresas autorizadas, una tercera empresa del mismo grupo sin permisos locales y Kumo como empresa independiente. Crear artículos homónimos a ambos lados, uno con otro SKU y otro con el mismo SKU y medida distinta. Asignar la concesión activa de grupo y los códigos de la tabla a los roles locales de las dos primeras empresas.
2. Entrar por **Grupo empresarial → Catálogo maestro**. Crear y editar un maestro sin SKU. Repetir con SKU y comprobar que una variante de espacios o mayúsculas se rechaza dentro del mismo grupo.
3. Abrir **Productos locales pendientes → Buscar coincidencias**. Revisar una selección reducida de productos de distintas empresas en la página actual y confirmar **Crear y confirmar vínculos**. La operación registra un maestro y sus vínculos en una sola transacción. Para un maestro existente, usar **Revisar vínculo**, buscar el maestro y confirmar. La tabla muestra las señales de coincidencia y los conflictos de SKU, medidas o presentación. Un producto exclusivo también puede publicarse mediante **Agregar al maestro**, con datos precargados y confirmación explícita.
4. Revisar un vínculo con una presentación distinta. Registrar el factor y su evidencia si los conoce y tiene permiso. Cargar posteriormente la ficha y comprobar la trazabilidad. Corregir o desvincular con motivo. Los reenvíos obsoletos piden una revisión nueva. Cambiar la descripción maestra y comprobar que la ficha local conserva la suya.
5. Revocar el permiso local de una empresa o la concesión de grupo y repetir el acceso. Los productos que dejaron de estar autorizados desaparecen, incluso de candidatos e historial. Una URL de producto fuera del alcance no revela sus datos. Seleccionar Kumo en el contexto de empresa y comprobar que conserva su flujo habitual.

## Coincidencias y diagnóstico

Las señales incluyen SKU, código de barras, coincidencia de nombre normalizado, marca, modelo, medidas, tamaño de empaque y unidad. El código de fabricante se compara con el dato canónico y con códigos identificados explícitamente en textos locales, como «MPN: A123». Los códigos de proveedor se comparan sólo si ambas relaciones activas comparten el mismo RUC de 11 dígitos. Las señales se muestran como evidencias de revisión. No se deduce la identidad únicamente del SKU ni de la semejanza textual. Las diferencias de empaque pueden quedar pendientes de factor. Un conflicto de SKU o medidas detectadas bloquea esa selección hasta corregir sus datos o elegir otra identidad. El buscador ordena señales exactas primero y pagina los resultados autorizados. [Clasificación](../apps/inventory/group_matching.py) · [búsqueda](../apps/inventory/views/group_catalog.py)

Ejecutar el diagnóstico sólo en desarrollo, con datos sintéticos o una copia expresamente autorizada:

```powershell
python manage.py audit_group_catalog <UUID-del-grupo> --limit 50 --settings=config.settings_test_postgres
```

El perfil debe apuntar al clúster desechable con los datos de revisión cargados. El comando devuelve JSON con conteos por empresa, pendientes, inactivos con stock, vínculos inválidos o suspendidos, equivalencias pendientes y ejemplos de SKU compartidos, posibles equivalencias y conflictos. Los productos sin dueño se incluyen únicamente cuando una existencia en el grupo o un vínculo al grupo permite atribuirlos al diagnóstico. Las referencias externas anómalas al maestro se cuentan sin listar productos ajenos. Las comparaciones agrupan señales y se limitan a 200 productos en cada bolsa ambigua. El JSON indica cuándo un conjunto fue recortado. El comando consulta datos y no escribe vínculos. [Comando](../apps/inventory/management/commands/audit_group_catalog.py)

## Concurrencia y límites de escritura

Las operaciones de enlace bloquean primero las empresas en orden UUID usando `lock_product_company`, luego el grupo, el usuario, la concesión y las filas de autorización pertinentes, y finalmente los productos en orden UUID. La edición del maestro serializa las modificaciones por grupo. El servicio vuelve a evaluar el alcance y compara las versiones presentadas antes de guardar. PostgreSQL protege la unicidad activa y las restricciones de factor como última barrera. Una revocación que se confirma antes de que se obtengan los bloqueos impide aplicar el vínculo. Los cambios de estado o unidad por vías masivas de `Product` se rechazan para que cada producto pase por sus validaciones. Guardados habituales de campos comerciales mantienen su contrato. [Servicios](../apps/inventory/group_catalog_services.py) · [guardas](../apps/inventory/product_codes.py)

La selección confirma explícitamente de 1 a 20 productos para **un solo maestro**. La carga masiva permite revisar hasta 25 productos de una empresa por lote y hasta 20 coincidencias por artículo. Véase [publicación de productos existentes](group-catalog-existing-products.md). SQL directo, `save_base(raw=True)` y accesos a gestores privados del ORM quedan fuera de las guardas entre tablas. Las restricciones locales siguen aplicando a la base para esos escritores, y cualquier integración que necesite escribir vínculos debe reutilizar los servicios. Las imágenes siguen con sus claves locales.

## Retiro de una empresa y reversión

1. Obtener el diagnóstico en una copia autorizada, identificar los vínculos de la empresa y guardar su correspondencia y evidencia. Desvincular productos activos e inactivos con un motivo registrado mientras esté habilitada la revisión. Si la empresa o el grupo están inactivos, autorizar una ventana de reactivación controlada para retirar los vínculos y cerrar el acceso después. El cambio de grupo, incluso a vacío, se bloquea mientras exista algún vínculo.
2. Desactivar el maestro sin vínculos cuando ya no se use. El borrado físico de maestros se bloquea para que los antecedentes sigan siendo interpretables. Si cambia la unidad canónica, desvincular primero y volver a verificar factores al vincular.
3. Para revertir el esquema, respaldar las fichas, vínculos y equivalencias antes de bajar a `inventory/0025`. `0027` conserva los códigos de permiso al revertirse para preservar sus asignaciones. `0026` elimina la tabla y los campos de M2 al revertirse. Las claves y registros operativos se mantienen en sus tablas originales. Una nueva aplicación crea el esquema vacío.

Antes del piloto quedan la confirmación de RUC reales, revisión de consumidores externos y publicación explícita del catálogo V1, conciliación de productos históricos sin dueño y las incidencias base, incluido el arqueo intermitente reproducido en M0. M2 se validó con datos sintéticos. Para M3 se recomienda reutilizar los servicios de catálogo y previsualizar la creación local con `lock_product_company`, el mismo ámbito de permisos y verificación de unidad. [Pendientes y plan](company-groups-implementation-plan.md)

## Archivos de M2

| Área | Archivos |
| --- | --- |
| Datos y guardas | `apps/inventory/models.py`, `product_codes.py`, `admin.py`, `views/masters.py`; `apps/companies/models.py` |
| Servicios y búsquedas | `apps/inventory/group_catalog_services.py`, `group_catalog_selectors.py`, `group_matching.py` |
| Aplicación MVT | `apps/inventory/group_catalog_forms.py`, `views/group_catalog.py`, `urls.py`; `apps/companies/{selectors,views}.py`; `apps/users/permissions.py`; `templates/inventory/group_catalog/*.html`; `templates/web/company_group.html` |
| Migraciones | `apps/inventory/migrations/0026_product_group_factor_product_group_factor_evidence_and_more.py`, `0027_group_catalog_permissions.py` |
| Diagnóstico y pruebas | `apps/inventory/management/commands/audit_group_catalog.py`, `apps/inventory/tests/test_group_catalog.py` |
| Documentación | `docs/group-product-catalog.md`, `docs/company-groups-architecture.md`, `docs/company-groups-implementation-plan.md` |

## Validación y comparación con M1

| Verificación | Resultado |
| --- | --- |
| Pruebas dirigidas en SQLite | 160 descubiertas, 147 correctas y 13 omisiones de concurrencia. Incluye grupos M1, acceso y usuarios, M2, códigos automáticos, inventario y catálogo API. |
| Pruebas dirigidas en PostgreSQL 18.1 | 160 correctas. Incluye colisiones de identidad, confirmaciones concurrentes sobre el mismo producto, unicidad activa por empresa y revocación durante la confirmación. |
| Suite completa, SQLite | 842 descubiertas, 829 contabilizadas por el runner, 13 omisiones, 70 fallos y 25 errores. Los 95 identificadores y su clasificación coinciden con M1. |
| Suite completa, PostgreSQL 18.1 | 842 ejecutadas, 67 fallos y 31 errores. Los 98 identificadores y su clasificación estaban en M1. El caso intermitente de arqueo que apareció en M1 no falló en la pasada de M2. |
| Aplicar y revertir migraciones | Correcto en SQLite en memoria y PostgreSQL desechable. La muestra previa tenía un producto, una existencia y líneas relacionadas de movimiento, compra y cotización. Se compararon sus UUID, relaciones y valores tras aplicar M2, registrar un vínculo sintético y revertir a `0025`. |
| Chequeos adicionales | `manage.py check`, `manage.py makemigrations --check --dry-run` y `git diff --check` correctos. JavaScript, 31 pruebas correctas. |

La comparación usó los ajustes en memoria de M0 y M1 para almacenamiento de estáticos y hash de contraseñas. Se compararon identificadores y clasificación de fallos y errores. En las causas revisadas se repiten las respuestas HTTP 403 en analítica de compras, `DocumentType.DoesNotExist` en pruebas de cotización y la conexión cerrada de algunas pruebas de tesorería. La ausencia del fallo intermitente de arqueo en M2 no presupone una corrección de tesorería. No se cambiaron expectativas de pruebas existentes para obtener estos resultados. [Línea base de M1](company-groups-implementation-plan.md#resultados-de-m1) · [diagnóstico original](company-groups-audit.md#línea-base-de-verificación)
