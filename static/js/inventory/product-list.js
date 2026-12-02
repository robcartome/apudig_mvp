(function () {
  'use strict';
  const element = document.getElementById('product-detail-modal');
  if (!element || !window.bootstrap?.Modal) return;
  const body = element.querySelector('[data-product-detail-body]');
  const modal = bootstrap.Modal.getOrCreateInstance(element);
  let pending = null;
  document.addEventListener('click', async (event) => {
    const link = event.target.closest('[data-product-detail-url]');
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    body.innerHTML =
      '<div class="text-center text-secondary py-4" role="status">Cargando producto…</div>';
    body.setAttribute('aria-busy', 'true');
    modal.show();
    try {
      const response = await fetch(link.dataset.productDetailUrl, {
        headers: { 'X-Requested-With': 'XMLHttpRequest' },
        signal: controller.signal,
        credentials: 'same-origin',
      });
      if (!response.ok || response.redirected)
        throw new Error('No se pudo cargar el producto. Recarga la página e inténtalo de nuevo.');
      const html = await response.text();
      if (pending === controller) body.innerHTML = html;
    } catch (error) {
      if (error.name !== 'AbortError' && pending === controller) {
        body.innerHTML = '<div class="alert alert-danger mb-0" role="alert"></div>';
        body.firstElementChild.textContent = error.message;
      }
    } finally {
      if (pending === controller) body.removeAttribute('aria-busy');
    }
  });
  element.addEventListener('hidden.bs.modal', () => {
    pending?.abort();
    pending = null;
    body.removeAttribute('aria-busy');
  });
})();
