(function () {
  'use strict';
  document.querySelectorAll('form').forEach(form => {
    const type = form.querySelector('[name="source_type"]');
    const fund = form.querySelector('[name="cash_fund"]');
    const account = form.querySelector('[name="bank_account"]');
    if (!type || !fund || !account) return;
    const voucher = form.querySelector('[name="drawer_movement"]');
    const advance = form.querySelector('[name="advance"]');
    const advances = advance ? [...advance.options].map(option => option.cloneNode(true)) : [];
    const amount = form.querySelector('[name="amount"]');
    if (advance) {
      advance.addEventListener('change', () => {
        if (advance.value) {
          voucher.value = '';
          amount.value = Math.min(Number(advance.selectedOptions[0].dataset.amount), Number(amount.max || Infinity)).toFixed(2);
          showVoucher();
        }
      });
    }
    const original = voucher ? [...voucher.options].map(option => option.cloneNode(true)) : [];
    let includeUnassigned, preview;
    if (voucher) {
      const wrapper = voucher.closest('[data-payment-source]');
      const label = document.createElement('label');
      label.className = 'payment-unassigned';
      includeUnassigned = document.createElement('input');
      includeUnassigned.type = 'checkbox';
      includeUnassigned.className = 'form-check-input';
      label.append(includeUnassigned, ' Mostrar vales antiguos sin proveedor');
      preview = document.createElement('div');
      preview.className = 'payment-voucher-preview';
      preview.setAttribute('aria-live', 'polite');
      wrapper.append(label, preview);
      includeUnassigned.checked = Boolean(voucher.value && !voucher.selectedOptions[0]?.dataset.supplier);
      includeUnassigned.addEventListener('change', filterVouchers);
      voucher.addEventListener('change', () => {
        if (voucher.value) advance.value = "";
        if (voucher.value && amount) {
          amount.value = Math.min(Number(voucher.selectedOptions[0].dataset.amount), Number(amount.max || Infinity)).toFixed(2);
        }
        showVoucher();
      });
    }
    function showVoucher() {
      if (!preview) return;
      preview.replaceChildren();
      if (advance.value) {
        preview.hidden = true;
        return;
      }
      preview.hidden = false;
      if (voucher.value) {
        const title = document.createElement('strong');
        title.textContent = voucher.selectedOptions[0].textContent;
        const detail = document.createElement('span');
        detail.textContent = `${voucher.selectedOptions[0].dataset.register} · ${voucher.selectedOptions[0].dataset.description}`;
        preview.append(title, detail);
      } else preview.textContent = voucher.options.length > 1 ? 'Selecciona el vale de salida. No se descontará efectivo otra vez.' : 'No hay vales disponibles para este proveedor y moneda. Puedes revisar los vales sin proveedor.';
    }
    function filterVouchers() {
      if (!voucher) return;
      const current = voucher.value;
      const selected = advance.value;
      advance.replaceChildren(...advances.filter(option => !option.value ||
        (option.dataset.currency === form.dataset.currency && option.dataset.supplier === form.dataset.supplierId)
      ).map(option => option.cloneNode(true)));
      advance.value = selected;
      voucher.replaceChildren(...original.filter(option => !option.value ||
        ((!form.dataset.currency || option.dataset.currency === form.dataset.currency) &&
        (option.dataset.supplier === form.dataset.supplierId || (!option.dataset.supplier && includeUnassigned.checked)))
      ).map(option => option.cloneNode(true)));
      voucher.value = [...voucher.options].some(option => option.value === current) ? current : '';
      showVoucher();
    }
    function update() {
      [[fund, 'CASH'], [account, 'BANK'], [form.querySelector('[name="cash_session"]'), 'DRAWER'], [form.querySelector('[name="drawer_movement"]'), 'DRAWER_EXISTING']].forEach(([field, value]) => {
        if (!field) return;
        const enabled = type.value === value;
        field.disabled = !enabled;
        field.required = enabled;
        const wrapper = field.closest('[data-payment-source]');
        if (wrapper) wrapper.hidden = !enabled;
      });
      const applying = type.value === 'DRAWER_EXISTING';
      if (advance) {
        advance.disabled = !applying;
        advance.closest('[data-payment-source]').hidden = !applying;
        voucher.required = false;
        for (const name of ['means_of_payment', 'payment_number', 'payment_date', 'reference', 'notes']) {
          const field = form.querySelector(`[name="${name}"]`);
          if (!field) continue;
          field.disabled = applying;
          if (field.type !== 'hidden') field.parentElement.hidden = applying;
        }
      }
      const hint = form.querySelector('[data-payment-source-help]');
      if (hint) hint.textContent = ({CASH: 'El pago se aplicará cuando Tesorería apruebe la salida.', BANK: 'Se registrará el cargo en la cuenta bancaria.', DRAWER: 'Se creará un vale de salida y se descontará el dinero de la gaveta.', DRAWER_EXISTING: 'Selecciona un adelanto o un vale histórico. Puedes aplicar parte del saldo.'})[type.value] || 'Selecciona de dónde salió o saldrá el dinero.';
      filterVouchers();
    }
    type.addEventListener('change', update);
    form.addEventListener('payment:context', () => { if (includeUnassigned) includeUnassigned.checked = false; update(); });
    update();
  });
})();
