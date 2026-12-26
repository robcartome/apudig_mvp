document.querySelectorAll('[data-dispatch]').forEach(section => {
  const method = section.querySelector('[name="method"]');
  const update = () => {
    const shipping = method.value !== 'PICKUP';
    section.querySelectorAll('[data-transport], [data-external]').forEach(field => {
      field.hidden = !shipping || (field.hasAttribute('data-external') && method.value !== 'THIRD_PARTY');
      field.querySelector('input').disabled = field.hidden;
    });
    section.querySelector('[name="destination"]').required = shipping;
    section.querySelector('[name="carrier"]').required = shipping;
  };
  method.addEventListener('change', update);
  update();
});
