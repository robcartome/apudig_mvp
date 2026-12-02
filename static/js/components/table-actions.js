/* Portal the original menu nodes so responsive table overflow cannot clip them. */
(function () {
  'use strict';
  let active = null;
  let nextId = 0;
  const items = (menu) => Array.from(menu.querySelectorAll('a[href], button:not(:disabled)'));

  function close(restoreFocus = false) {
    if (!active) return;
    const { trigger, menu, home } = active;
    menu.hidden = true;
    menu.classList.remove('table-actions__menu--floating');
    home.append(menu);
    trigger.setAttribute('aria-expanded', 'false');
    active = null;
    if (restoreFocus) trigger.focus();
  }

  function open(trigger, focusLast = false) {
    close();
    const home = trigger.parentElement;
    const menu = home.querySelector('.table-actions__menu');
    if (!menu) return;
    active = { trigger, menu, home };
    document.body.append(menu);
    menu.classList.add('table-actions__menu--floating');
    menu.hidden = false;
    trigger.setAttribute('aria-expanded', 'true');
    const rect = trigger.getBoundingClientRect();
    const viewport = window.visualViewport;
    const left = viewport?.offsetLeft || 0;
    const top = viewport?.offsetTop || 0;
    const width = viewport?.width || document.documentElement.clientWidth;
    const height = viewport?.height || window.innerHeight;
    menu.style.maxHeight = `${Math.max(44, height - 16)}px`;
    const size = menu.getBoundingClientRect();
    menu.style.left = `${Math.max(left + 8, Math.min(rect.right - size.width, left + width - size.width - 8))}px`;
    menu.style.top = `${Math.max(top + 8, Math.min(rect.bottom + 4 + size.height <= top + height - 8 ? rect.bottom + 4 : rect.top - size.height - 4, top + height - size.height - 8))}px`;
    const options = items(menu);
    (focusLast ? options.at(-1) : options[0])?.focus();
  }

  function initialize(root) {
    root.querySelectorAll('[data-table-actions-toggle][hidden]').forEach((trigger) => {
      const menu = trigger.parentElement.querySelector('.table-actions__menu');
      menu.id = `table-actions-menu-${++nextId}`;
      trigger.setAttribute('aria-controls', menu.id);
      menu.hidden = true;
      trigger.hidden = false;
    });
  }

  document.addEventListener('click', (event) => {
    const trigger = event.target.closest('[data-table-actions-toggle]');
    if (trigger) {
      if (active?.trigger === trigger) close(true);
      else open(trigger);
    } else if (active && !active.menu.contains(event.target)) close();
    else if (active && event.target.closest('a, button')) {
      // Let native submission and existing direct listeners run before restoring nodes.
      setTimeout(() => close(), 0);
    }
  });
  document.addEventListener('keydown', (event) => {
    const trigger = event.target.closest('[data-table-actions-toggle]');
    if (trigger && ['ArrowDown', 'ArrowUp'].includes(event.key)) {
      event.preventDefault();
      open(trigger, event.key === 'ArrowUp');
      return;
    }
    if (!active) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      close(true);
      return;
    }
    if (event.key === 'Tab') {
      // Resume native tab order from the row, not from the portal at the end of body.
      close(true);
      return;
    }
    if (!active.menu.contains(event.target)) return;
    const options = items(active.menu);
    const index = options.indexOf(document.activeElement);
    let target;
    if (event.key === 'ArrowDown') target = options[(index + 1) % options.length];
    if (event.key === 'ArrowUp') target = options[(index - 1 + options.length) % options.length];
    if (event.key === 'Home') target = options[0];
    if (event.key === 'End') target = options.at(-1);
    if (target) {
      event.preventDefault();
      target.focus();
    }
  });
  document.addEventListener('focusin', (event) => {
    if (active && event.target !== active.trigger && !active.menu.contains(event.target)) close();
  });
  document.addEventListener(
    'scroll',
    (event) => {
      if (active && !active.menu.contains(event.target)) close();
    },
    true,
  );
  window.addEventListener('resize', () => close());
  window.visualViewport?.addEventListener('resize', () => close());
  window.visualViewport?.addEventListener('scroll', () => close());
  initialize(document);
  new MutationObserver(() => {
    if (active && !active.trigger.isConnected) close();
    initialize(document);
  }).observe(document.body, { childList: true, subtree: true });
})();
