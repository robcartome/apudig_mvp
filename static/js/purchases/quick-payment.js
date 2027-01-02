(() => {
  const form = document.getElementById('quick-payment-form');
  if (!form || !window.bootstrap) return;
  const modal = new bootstrap.Modal(document.getElementById('quickPaymentModal'));
  const fields = form.elements;
  const { source_type: origin, amount, advance, drawer_movement: voucher,
    bank_account: account, means_of_payment: means, reference } = fields;
  const unassigned = document.getElementById('quick-unassigned');
  const preview = form.querySelector('.payment-voucher-preview');
  const message = form.querySelector('.payment-message');
  const submit = form.querySelector('button[type="submit"]');
  const options = new Map([account, means, fields.cash_session, advance, voucher].map(
    select => [select, [...select.options]]
  ));
  for (const option of options.get(advance)) {
    if (!option.value) continue;
    const data = option.dataset;
    data.detail = option.textContent;
    option.textContent = data.title + ' | ' + data.means + ' | ' + data.currency + ' ' + data.amount;
  }
  let purchase;

  function filter(select, matches) {
    const selected = select.value;
    select.replaceChildren(...options.get(select).filter(option => !option.value || matches(option.dataset)));
    if (selected) select.value = selected;
    if (select.selectedIndex < 0) select.selectedIndex = 0;
  }

  function showMessage(text, warning = false) {
    message.textContent = text;
    message.hidden = !text;
    message.classList.toggle('is-warning', warning);
  }

  function updateMeans() {
    const bank = origin.value === 'BANK';
    filter(means, data => bank
      ? data.kind !== 'CASH' && (!data.account || data.account === account.value)
      : data.kind === 'CASH');
    if (means.options.length === 2) means.selectedIndex = 1;
    means.options[0].textContent = means.options.length > 1 ? 'Seleccionar medio' : 'Sin medios compatibles';
    reference.required = means.selectedOptions[0]?.dataset.reference === '1';
    reference.labels[0].classList.toggle('required', reference.required);
    reference.placeholder = reference.required ? 'N.º de operación' : 'Opcional';
  }

  function updateAdvance() {
    advance.options[0].textContent = advance.options.length > 1
      ? 'Seleccionar adelanto' : 'Sin adelantos disponibles para este proveedor';
    advance.disabled = advance.options.length === 1;
    voucher.options[0].textContent = voucher.options.length > 1
      ? 'Seleccionar vale' : 'Sin vales disponibles';
    voucher.disabled = voucher.options.length === 1;
    const selected = advance.value ? advance.selectedOptions[0] : voucher.selectedOptions[0];
    const available = selected?.value ? Number(selected.dataset.amount) : 0;
    amount.max = Math.min(available, Number(purchase.balance)).toFixed(2);
    amount.value = available ? amount.max : '';
    amount.disabled = !available;
    submit.disabled = !available;
    preview.hidden = !available;
    if (available) {
      preview.textContent = voucher.value
        ? selected.dataset.register + ' · ' + selected.dataset.description
        : selected.dataset.detail;
    }
    showMessage(available ? 'M\u00e1ximo a aplicar: ' + purchase.currency + ' ' + amount.max
      : advance.disabled ? 'Puedes revisar los vales históricos de efectivo.'
      : 'Selecciona un adelanto o un vale histórico de este proveedor.');
  }

  function changeOrigin() {
    const source = origin.value;
    const applying = source === 'DRAWER_EXISTING';
    form.querySelector('.payment-fields').hidden = !source;
    form.querySelectorAll('[data-source]').forEach(group => {
      group.hidden = !group.dataset.source.split(' ').includes(source);
      group.querySelectorAll('input, select').forEach(input => { input.disabled = group.hidden; });
    });
    fields.payment_number.disabled = applying;
    submit.textContent = applying ? 'Aplicar adelanto' : source === 'CASH' ? 'Solicitar pago' : 'Registrar pago';
    submit.disabled = !source;
    reference.value = '';
    means.value = '';
    advance.value = voucher.value = '';
    form.querySelector('details').open = false;
    amount.max = purchase.balance;
    amount.value = Number(purchase.balance).toFixed(2);
    if (applying) {
      updateAdvance();
      return;
    }
    if (!source) {
      showMessage('');
      return;
    }
    const select = { BANK: account, CASH: fields.cash_fund, DRAWER: fields.cash_session }[source];
    if (select.options.length === 2) select.selectedIndex = 1;
    updateMeans();
    const hint = {
      CASH: 'Tesorería debe aprobar la salida antes de aplicar el pago.',
      BANK: 'El pago se descontará de la cuenta seleccionada.',
      DRAWER: 'Se registrará una salida de efectivo en la gaveta.',
    };
    showMessage(select.options.length === 1 ? 'No hay opciones disponibles para este origen.' : hint[source],
      source === 'CASH' || select.options.length === 1);
  }

  function filterVouchers() {
    filter(voucher, data => data.currency === purchase.currency &&
      (data.supplier === purchase.supplierId || (!data.supplier && unassigned.checked)));
  }

  form.addEventListener('change', event => {
    const field = event.target;
    if (field.name === 'source_type') changeOrigin();
    if (field === account || field === means) updateMeans();
    if (field === unassigned) filterVouchers();
    if (field === advance || field === voucher || field === unassigned) {
      if (field === advance) voucher.value = '';
      if (field === voucher) advance.value = '';
      updateAdvance();
    }
  });

  document.querySelectorAll('.js-quick-payment').forEach(button => {
    button.addEventListener('click', () => {
      purchase = button.dataset;
      form.reset();
      form.querySelector('.modal-body').scrollTop = 0;
      form.action = purchase.paymentUrl;
      fields.request_key.value = crypto.randomUUID();

      document.getElementById('quick-payment-supplier').textContent = purchase.supplier;
      document.getElementById('quick-payment-document').textContent = purchase.document;
      document.getElementById('quick-payment-currency').textContent = purchase.currency;
      const money = new Intl.NumberFormat('es-PE', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
      form.querySelectorAll('[data-total]').forEach(item => {
        item.textContent = purchase.currency + ' ' + money.format(Number(purchase[item.dataset.total]));
      });
      form.querySelector('[data-pending]').hidden = !Number(purchase.pending);
      filter(account, data => data.currency === purchase.currency);
      filter(fields.cash_session, data => data.currency === purchase.currency);
      filter(advance, data => data.currency === purchase.currency && data.supplier === purchase.supplierId);
      filterVouchers();
      changeOrigin();
      modal.show();
    });
  });
  document.getElementById('quick-payment-details').addEventListener('click', () => {
    const previewButton = document.querySelector(
      `.js-document-preview[data-document-id="${purchase.documentId}"]`
    );
    form.closest('.modal').addEventListener('hidden.bs.modal', () => previewButton.click(), { once: true });
    modal.hide();
  });
  form.closest('.modal').addEventListener('shown.bs.modal', () => origin[0].focus());
  form.addEventListener('submit', () => { submit.disabled = true; });
})();
