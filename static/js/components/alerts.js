(function () {
  'use strict';

  const timers = new WeakMap();

  function stopTimer(alertElement) {
    timers.get(alertElement)?.();
    timers.delete(alertElement);
  }

  function initAutoDismiss(alertElement, configuredTimeout, onDismiss) {
    stopTimer(alertElement);
    if (!(configuredTimeout > 0)) return;

    let remaining = configuredTimeout;
    let startedAt = 0;
    let timerId = null;

    function closeAlert() {
      stopTimer(alertElement);
      if (onDismiss) {
        onDismiss();
        return;
      }
      if (window.bootstrap?.Alert) {
        window.bootstrap.Alert.getOrCreateInstance(alertElement).close();
        return;
      }
      alertElement.remove();
    }

    function startTimer() {
      if (timerId || !alertElement.isConnected) return;
      startedAt = Date.now();
      timerId = window.setTimeout(closeAlert, Math.max(0, remaining));
    }

    function pauseTimer() {
      if (!timerId) return;
      window.clearTimeout(timerId);
      timerId = null;
      remaining -= Date.now() - startedAt;
    }

    const listeners = new AbortController();
    const options = { signal: listeners.signal };
    alertElement.addEventListener('mouseenter', pauseTimer, options);
    alertElement.addEventListener('mouseleave', () => {
      if (!alertElement.matches(':focus-within')) startTimer();
    }, options);
    alertElement.addEventListener('focusin', pauseTimer, options);
    alertElement.addEventListener('focusout', (event) => {
      if (!alertElement.contains(event.relatedTarget) && !alertElement.matches(':hover')) startTimer();
    }, options);
    alertElement.addEventListener('closed.bs.alert', () => stopTimer(alertElement), options);
    timers.set(alertElement, () => {
      listeners.abort();
      window.clearTimeout(timerId);
    });

    startTimer();
  }

  function hide(element) {
    stopTimer(element);
    element.hidden = true;
  }

  function show(element, message, timeout, onDismiss = () => hide(element)) {
    element.querySelector('[data-alert-message]').textContent = message;
    element.hidden = false;
    initAutoDismiss(element, timeout, onDismiss);
  }

  window.AppAlerts = {
    show,
    hide,
    error(message) {
      show(document.getElementById('app-error-toast'), message, 8000);
    },
  };

  document.querySelectorAll('.app-alert[data-auto-dismiss]').forEach((element) => {
    initAutoDismiss(element, Number(element.dataset.autoDismiss));
  });
}());
