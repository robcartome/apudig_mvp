document.querySelectorAll('[data-related-stock]').forEach(panel => {
  const content = panel.querySelector('.related-stock-content');
  let product = null;
  let controller;
  let loaded = false;

  panel.addEventListener('stock:product', event => {
    controller?.abort();
    controller = null;
    product = event.detail;
    loaded = false;
    panel.open = false;
    panel.hidden = !product;
    content.replaceChildren();
  });

  panel.addEventListener('toggle', async () => {
    if (!panel.open || !product || loaded || controller) return;
    const request = new AbortController();
    controller = request;
    content.textContent = 'Consultando existencias…';
    try {
      const url = new URL(panel.dataset.url.replace('00000000-0000-0000-0000-000000000000',
        encodeURIComponent(product)), window.location.origin);
      url.searchParams.set('company', panel.dataset.company);
      const response = await fetch(url, {signal: request.signal, redirect: 'error'});
      if (!response.ok) throw new Error();
      const html = await response.text();
      if (!request.signal.aborted) {
        content.innerHTML = html;
        loaded = true;
      }
    } catch {
      if (!request.signal.aborted) content.textContent = 'No se pudo consultar el stock del grupo. Cierra y abre esta sección para reintentar.';
    } finally {
      if (controller === request) controller = null;
    }
  });
});
