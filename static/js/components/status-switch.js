/* Enhance POST forms without changing state until the server confirms it. */
(function () {
  'use strict';
  document.addEventListener('submit', async event => {
    const form = event.target;
    if (!form.matches('[data-status-switch]') || event.defaultPrevented) return;
    event.preventDefault();
    const control = form.querySelector('[role="switch"]');
    if (control.disabled) return;
    const error = form.querySelector('[data-status-error]');
    const data = new FormData(form);
    control.disabled = true;
    control.setAttribute('aria-busy', 'true');
    error.hidden = true;
    try {
      const response = await fetch(form.action, {
        method: 'POST', body: data, credentials: 'same-origin',
        headers: { 'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json' },
      });
      if (!response.headers.get('content-type')?.includes('application/json')) {
        throw new Error('No se pudo guardar el estado. Recarga la página e inténtalo de nuevo.');
      }
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'No se pudo guardar el estado.');
      if (typeof result.active !== 'boolean') throw new Error('La respuesta del servidor no es válida.');
      control.setAttribute('aria-checked', String(result.active));
      control.title = `${result.active ? 'Desactivar' : 'Activar'} ${control.dataset.statusLabel}`;
      form.querySelector('[name="active"]').value = String(!result.active);
    } catch (exception) {
      error.textContent = exception.message || 'No se pudo guardar el estado.';
      error.hidden = false;
    } finally {
      control.disabled = false;
      control.removeAttribute('aria-busy');
    }
  });
})();
