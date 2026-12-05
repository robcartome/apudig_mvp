/* Reuse the movement product picker as a read-only report filter. */
(function () {
  'use strict';
  const picker = document.getElementById('products-sold-picker');
  if (!picker) return;
  ProductPicker.configure({
    searchUrl: picker.dataset.searchUrl,
    allowCreate: false,
    allowSearchText: true,
    showStock: false,
    showPrice: false,
    priceMode: 'sale',
  });
  ProductPicker.init(picker);
}());
