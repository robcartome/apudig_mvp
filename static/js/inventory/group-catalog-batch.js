document.querySelectorAll('[data-catalog-batch]').forEach((form) => {
  const selectPage = form.querySelector('[data-select-page]');
  const products = Array.from(form.querySelectorAll('input[name="products"]'));
  const counter = form.querySelector('[data-selection-count]');
  if (!selectPage || !counter) return;

  function updateSelection() {
    const selected = products.filter((product) => product.checked).length;
    selectPage.checked = products.length > 0 && selected === products.length;
    selectPage.indeterminate = selected > 0 && selected < products.length;
    counter.textContent = `${selected} de ${products.length} productos seleccionados en esta página`;
  }

  selectPage.addEventListener('change', () => {
    products.forEach((product) => { product.checked = selectPage.checked; });
    updateSelection();
  });
  products.forEach((product) => product.addEventListener('change', updateSelection));
  updateSelection();
});
