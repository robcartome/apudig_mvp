# Adelantos a proveedores

## Diagnóstico y plan

POS registra PAY_OUT en CashMovement. El arqueo filtra por CASH o medio nulo, pero el registro general no llama a Tesorería. Compras clasifica drawer_movement como efectivo antes de comprobar el medio original. El pago de factura desde POS también fuerza la gaveta. MeansOfPayment.bank_account permite asociar una cuenta a cada transferencia o billetera.

1. Separar la trazabilidad del turno del movimiento contable. Vincular el vale a BankMovement y usar el servicio de Tesorería que bloquea la cuenta y comprueba el saldo.
2. Reutilizar SupplierPayment y SupplierPaymentAllocation. Mantener la aprobación de fondos y bloquear pago y cuotas al aplicar. Distinguir la devolución de saldo disponible de la anulación del pago.
3. Unificar la selección en Compras, exponer el registro en Tesorería y revisar los vales históricos mediante consulta de solo lectura.
4. Contrastar las pruebas de PostgreSQL con la línea base.

## Registro y aplicaci?n

- El POS registra un vale por turno. Para transferencias y billeteras exige permiso de egresos bancarios y una cuenta activa, habilitada para pagos, de la empresa y moneda del turno. Si el medio tiene una cuenta vinculada, esa cuenta prevalece. Para una billetera con saldo propio se configura una cuenta de Tesorer?a dedicada y se vincula al medio.
- El movimiento bancario usa el origen POS_VOUCHER y el UUID del vale. El registro comprueba el saldo y la idempotencia dentro de la transacci?n. El arqueo y la declaraci?n de medios excluyen los egresos contabilizados en el banco. La historia del turno conserva el vale.
- Con proveedor, el POS crea un SupplierPayment por el importe original. El pago de una factura desde el POS utiliza el mismo flujo financiero y se distribuye directamente entre cuotas. En Tesorer?a el bot?n Registrar adelanto reutiliza el formulario de Compras con origen TREASURY_ADVANCE. La salida de un fondo de efectivo queda pendiente hasta su aprobaci?n.
- Compras valida empresa, sucursal, proveedor, moneda, estado y saldo. La aplicaci?n bloquea el pago, la factura y las cuotas. La clave de solicitud del formulario se comprueba en la auditor?a bajo el bloqueo del pago. La reversi?n devuelve el importe aplicado a esa factura y conserva el egreso. La anulaci?n del adelanto requiere revertir primero sus aplicaciones.
- Los vales hist?ricos en efectivo se convierten en adelantos en la primera aplicaci?n. Se conserva la opci?n expl?cita de revisar vales sin proveedor. El primer v?nculo requiere permiso de movimientos POS. Un vale bancario hist?rico sin egreso confirmado requiere conciliaci?n previa.

## Esquema

Las migraciones pos.0021 y purchases.0023 a?aden el v?nculo uno a uno entre vale y egreso, la clave de solicitud ?nica por turno y el indicador de adelanto para distinguir la reversi?n de aplicaciones de la anulaci?n de pagos directos. Los campos nuevos admiten los registros anteriores. Las migraciones son de esquema y no contabilizan operaciones retrospectivas.

## Revisi?n hist?rica

El comando es de solo lectura y devuelve JSON por vale. Se puede redirigir a un archivo de auditor?a. Para examinar toda la empresa se omite el filtro de vale.

```powershell
python manage.py audit_supplier_advances --company UUID_EMPRESA --voucher VAL-F0961AEA --dry-run
```

En PostgreSQL local se encontraron cero registros con el prefijo F0961AEA y cero salidas POS no efectivas. Para FECOPE SAC, contrastar la fecha 31/12/2026, PEN 409.90, referencia, cuenta y beneficiario con el extracto BCP. Los candidatos por importe y fecha o referencia requieren comprobaci?n manual. Si ya existe el cargo, verificar sus v?nculos y conciliar el movimiento existente. Si falta y existe comprobante, solicitar autorizaci?n para registrar una ?nica salida con la fecha de operaci?n original y vincularla al vale. Validar el saldo antes de aplicar a F002-0016289. Conservar el historial del turno y el registro de auditor?a.

## Verificaci?n

La l?nea base de PostgreSQL para POS, Compras y Tesorer?a ejecut? 312 pruebas con 36 fallos y 198 errores. Se identificaron 106 errores de configuraci?n de tipos de documento por sucursal y 87 de manifiesto est?tico. Para las pruebas de pagos se habilitaron los tipos de documento de las facturas de prueba y se utiliz? StaticFilesStorage en una configuraci?n temporal.

La ejecuci?n posterior de las tres aplicaciones con una base de pruebas reutilizada dio 318 pruebas, 41 fallos y 160 errores. La reutilizaci?n conserv? el estado de las tablas de permisos posterior a las pruebas transaccionales. La comparaci?n general es orientativa. Esta ejecuci?n precede a las ?ltimas pruebas de POS y a la configuraci?n de archivos est?ticos de la clase de pruebas de pagos.

La ejecuci?n focalizada final en una base PostgreSQL reci?n creada pas? las 55 pruebas de pagos, concurrencia y vales POS. Las pruebas de pagos usan StaticFilesStorage mediante override_settings. El comando de verificaci?n fue

```powershell
python manage.py test apps.purchases.tests.test_payments apps.pos.tests.test_api.PosApiTest.test_supplier_advance_posts_to_linked_bank_once apps.pos.tests.test_api.PosApiTest.test_bank_voucher_requires_treasury_permission apps.pos.tests.test_api.PosApiTest.test_non_cash_voucher_records_payment_means_without_changing_drawer_cash apps.pos.tests.test_api.PosApiTest.test_purchase_voucher_lists_supplier_documents_and_pays_once --noinput
```

Django check y makemigrations --check --dry-run pasaron. La sintaxis de los dos archivos JavaScript se verific? con node --check.
