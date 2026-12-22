/* Explicit, read-only lookup shared by inventory, sales and the web POS. */
(function () {
  'use strict';

  const emptyId = '00000000-0000-0000-0000-000000000000';

  function createLookup(fetchFragment, display) {
    let pending;
    let selectionReader;
    let selectionKey;

    function cancel() {
      pending?.abort();
      pending = null;
      selectionReader = null;
      selectionKey = null;
    }

    function invalidate() {
      if (selectionReader && selectionKey !== JSON.stringify(selectionReader())) {
        cancel();
        display('changed');
      }
    }

    async function load(readSelection) {
      cancel();
      const selection = readSelection();
      if (selection?.state) {
        display(selection.state);
        return;
      }
      if (!selection?.product) {
        display('empty');
        return;
      }
      const controller = new AbortController();
      pending = controller;
      const key = JSON.stringify(selection);
      selectionReader = readSelection;
      selectionKey = key;
      display('loading');
      try {
        const result = await fetchFragment(selection, controller.signal);
        if (pending !== controller) return;
        if (key !== JSON.stringify(readSelection())) {
          display('changed');
        } else {
          display('ready', result);
        }
      } catch (error) {
        if (pending !== controller || error.name === 'AbortError') return;
        display(key === JSON.stringify(readSelection()) ? (error.state || 'error') : 'changed');
      } finally {
        if (pending === controller) pending = null;
      }
    }

    return { load, cancel, invalidate };
  }

  if (typeof module === 'object' && module.exports) {
    module.exports = { createLookup };
    return;
  }

  const dialog = document.getElementById('group-stock-dialog');
  if (!dialog) return;
  const dialogParent = dialog.parentElement;
  const content = dialog.querySelector('[data-group-stock-content]');
  const messages = {
    empty: 'Selecciona un producto local para consultar.',
    loading: 'Consultando stock…',
    changed: 'La selección cambió. Actualiza la consulta.',
    context: 'La sucursal del formulario difiere del contexto activo.',
    access: 'El producto o el acceso ya no está disponible. Revisa tu contexto y permisos.',
    error: 'No se pudo consultar el stock. Intenta actualizar la consulta.',
  };
  let readSelection;

  const lookup = createLookup(async ({ product, ...selection }, signal) => {
    const params = new URLSearchParams({ company: dialog.dataset.company, store: dialog.dataset.store });
    for (const [key, value] of Object.entries(selection)) {
      if (value !== null && value !== undefined) params.set(key, value);
    }
    const url = dialog.dataset.url.replace(emptyId, encodeURIComponent(product));
    const response = await fetch(`${url}?${params}`, { credentials: 'same-origin', cache: 'no-store', signal });
    if (response.redirected || [401, 403, 404, 409].includes(response.status)) {
      throw Object.assign(new Error(), { state: 'access' });
    }
    if (!response.ok) throw new Error();
    const template = document.createElement('template');
    template.innerHTML = await response.text();
    const fragment = template.content.querySelector('[data-group-stock-result]');
    if (!fragment) throw new Error();
    return fragment;
  }, (state, payload) => {
    content.setAttribute('aria-busy', String(state === 'loading'));
    if (state === 'ready') {
      content.replaceChildren(payload);
    } else {
      content.textContent = messages[state];
    }
  });

  function open(read, trigger) {
    readSelection = read;
    if (!dialog.open) {
      // Keep focus inside the product preview when it already has a modal focus trap.
      const preview = trigger?.closest('.modal.show');
      if (preview) preview.append(dialog);
      dialog.showModal();
    }
    lookup.load(readSelection);
  }

  dialog.addEventListener('close', () => {
    lookup.cancel();
    content.replaceChildren();
    readSelection = null;
    if (dialog.parentElement !== dialogParent) dialogParent.append(dialog);
  });
  dialog.addEventListener('keydown', event => {
    if (event.key === 'Escape' && dialog.parentElement !== dialogParent) event.stopPropagation();
  });
  window.addEventListener('pagehide', () => {
    lookup.cancel();
    if (dialog.open) dialog.close();
  });
  dialog.querySelector('[data-group-stock-refresh]').addEventListener('click', () => {
    if (readSelection) lookup.load(readSelection);
  });
  for (const eventName of ['input', 'change', 'product-picker:selected', 'product-picker:cleared']) {
    document.addEventListener(eventName, () => {
      if (dialog.open) lookup.invalidate();
    });
  }
  document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-group-stock-product]');
    if (button) open(() => ({ product: button.isConnected ? button.dataset.groupStockProduct : '' }), button);
    const lineButton = event.target.closest('[data-group-stock-line]');
    if (!lineButton) return;
    const row = lineButton.closest('.line-row');
    open(() => {
      if (!row?.isConnected || row.dataset.isManual === 'true'
          || row.querySelector('input[name$="-DELETE"]')?.checked) return null;
      const form = row.closest('form');
      const store = form?.querySelector('[name="store"]')?.value;
      if (store && store !== dialog.dataset.store) return { state: 'context' };
      return {
        product: row.querySelector('input[name$="-product"]')?.value,
        unit: row.querySelector('.product-unit-select')?.value,
        quantity: row.querySelector('input[name$="-quantity"]')?.value.trim().replace(',', '.'),
        warehouse: form?.querySelector('[name="warehouse"]')?.value,
        draft: dialog.dataset.draft,
      };
    }, lineButton);
  });

  window.GroupStockLookup = { open, invalidate: lookup.invalidate };
}());
