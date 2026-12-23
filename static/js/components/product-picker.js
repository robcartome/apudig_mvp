/**
 * product-picker.js — Reusable Select2 product picker.
 *
 * Responsibilities:
 *   - Initialize / destroy Select2 on a row's .product-select element
 *   - Keep the hidden Django product input in sync
 *   - Trigger generic DOM events for consumers:
 *       • product-picker:selected
 *       • product-picker:cleared
 *   - Handle quick product creation through a configurable modal
 *   - Support read-only filters with allowCreate:false and optional text search
 *
 * Requires: jQuery, Select2, bootstrap, window.ApiService, window.Select2Plugin
 * Exposes: window.ProductPicker = { configure, init, destroy, open }
 */
window.ProductPicker = (function ($) {
  'use strict';

  const DEFAULTS = {
    searchUrl: '',
    stockUrl: '',
    createUrl: '',
    getWarehouse: () => '',
    getSupplier: () => '',
    modalId: 'quickCreateModal',
    errorId: 'qc-error',
    nameId: 'qc-name',
    skuId: 'qc-sku',
    unitId: 'qc-unit',
    saveButtonId: 'qc-btn-save',
    priceDecimals: 2,
    priceMode: 'purchase',
    allowCreate: true,
    allowSearchText: false,
    showStock: true,
    showPrice: true,
  };

  let settings = { ...DEFAULTS };
  let quickCreateRow = null;
  let saveAttached = false;

  function configure(options) {
    settings = { ...settings, ...options };
  }

  function ensureConfigured() {
    if (!settings.searchUrl || (settings.allowCreate && !settings.createUrl)) {
      throw new Error('ProductPicker requires searchUrl and createUrl.');
    }
  }

  function getElement(id) {
    return document.getElementById(id);
  }

  function esc(str) {
    return $('<div>').text(str || '').html();
  }

  function getWarehouse() {
    return typeof settings.getWarehouse === 'function' ? settings.getWarehouse() : '';
  }

  function getSupplier() {
    return typeof settings.getSupplier === 'function' ? settings.getSupplier() : '';
  }

  function emitSelected(row, product) {
    const hiddenInput = row.querySelector('input[type=hidden][name*="-product"]');
    if (hiddenInput) hiddenInput.value = product.id;

    row.dispatchEvent(new CustomEvent('product-picker:selected', {
      bubbles: true,
      detail: product,
    }));
  }

  function emitCleared(row) {
    const hiddenInput = row.querySelector('input[type=hidden][name*="-product"]');
    if (hiddenInput) hiddenInput.value = '';
    const heading = row.querySelector('.line-num');
    if (heading) delete heading.dataset.productTitle;

    row.dispatchEvent(new CustomEvent('product-picker:cleared', {
      bubbles: true,
    }));
  }

  function openCreateModal(row, term) {
    quickCreateRow = row;

    getElement(settings.nameId).value = term || '';
    getElement(settings.skuId).value = '';
    getElement(settings.unitId).value = '';
    const categoryEl = getElement('qc-category');
    const tracksInventoryEl = getElement('qc-tracks-inventory');
    if (categoryEl) categoryEl.value = '';
    if (tracksInventoryEl) tracksInventoryEl.checked = true;

    const errorEl = getElement(settings.errorId);
    if (errorEl) errorEl.classList.add('d-none');

    bootstrap.Modal.getOrCreateInstance(getElement(settings.modalId)).show();
  }

  function attachSaveHandler() {
    if (saveAttached) return;
    saveAttached = true;

    getElement(settings.saveButtonId).addEventListener('click', async () => {
      const name = getElement(settings.nameId).value.trim();
      const sku = getElement(settings.skuId).value.trim();
      const unitId = getElement(settings.unitId).value;
      const categoryId = getElement('qc-category')?.value || '';
      const tracksInventory = getElement('qc-tracks-inventory')?.checked ?? true;
      const button = getElement(settings.saveButtonId);
      const errorEl = getElement(settings.errorId);

      if (!name || !unitId) {
        if (errorEl) {
          errorEl.textContent = !name
            ? 'El nombre del producto es requerido.'
            : 'Seleccione una unidad de medida.';
          errorEl.classList.remove('d-none');
        }
        return;
      }

      button.disabled = true;
      try {
        const product = await ApiService.post(
          settings.createUrl,
          { name, sku, unit_id: unitId, category_id: categoryId, tracks_inventory: tracksInventory }
        );

        bootstrap.Modal.getInstance(getElement(settings.modalId)).hide();

        if (quickCreateRow) {
          const $select = $(quickCreateRow).find('.product-select');
          const option = new Option(product.name, product.id, true, true);
          $select.append(option).trigger('change');
          emitSelected(quickCreateRow, product);
        }
      } catch (error) {
        if (errorEl) {
          errorEl.textContent = error.message || 'Error al crear el producto.';
          errorEl.classList.remove('d-none');
        }
      } finally {
        button.disabled = false;
      }
    });
  }

  function renderOption(product) {
    if (product.loading || product.disabled) {
      return $('<div class="text-muted" style="font-size:.85rem">').text(product.text);
    }

    if (product._isCreate) {
      return $(`<div class="d-flex align-items-center gap-2 py-1 text-primary fw-semibold"
                     style="font-size:.85rem">
        <i class="ti ti-plus fs-5"></i>
        <span>Crear <strong>${esc(product.text)}</strong></span>
      </div>`);
    }

    if (product._isSearch) {
      return $('<div class="text-primary py-1">').text(`Buscar texto: ${product.text}`);
    }

    const totalStock = (product.total_stock !== null && product.total_stock !== undefined) ? product.total_stock : '—';
    const stockClass = typeof totalStock === 'number'
      ? (totalStock > 0 ? 'text-success' : totalStock < 0 ? 'text-danger' : 'text-muted')
      : 'text-muted';

    const showSalePrice = settings.priceMode === 'sale';
    const supplierDetail = !showSalePrice && (product.supplier_code || product.supplier_product_name)
      ? `<div class="text-primary" style="font-size:.72rem">Proveedor: ${esc(product.supplier_code || 'SIN-COD')} ${esc(product.supplier_product_name || '')}</div>`
      : '';
    const priceLabel = showSalePrice ? 'P.Venta' : 'P.Compra';
    const priceValue = showSalePrice
      ? product.price_sale
      : (product.supplier_purchase_price ?? product.price_purchase);
    return $(`
      <div class="d-flex justify-content-between align-items-start gap-3 py-1" title='${esc(product.name || product.text)}'>
        <div style="min-width:0">
          <div 
            class="fw-semibold text-truncate"
            style="font-size:.85rem"
          >
            ${esc(product.sku || 'SIN-COD')} | ${esc(product.name || product.text)}
          </div>
          ${settings.showStock ? `<div class="text-muted" style="font-size:.72rem">
            Stock sucursal: <strong class="${stockClass}">${totalStock}</strong>
            ${esc(product.unit || '')}
          </div>` : ''}
          ${supplierDetail}
        </div>
        ${settings.showPrice ? `<div class="text-end text-muted flex-shrink-0" style="font-size:.72rem">
          ${priceLabel}<br><strong>${CurrencyDisplay.symbol('PEN')} ${parseFloat(priceValue ?? 0).toFixed(settings.priceDecimals)}</strong>
        </div>` : ''}
      </div>`);
  }

  function selectedProductName(product) {
    const parts = String(product.text || '').split('|');
    return product.name || product.element?.dataset?.name
      || (parts.length > 1 ? parts.slice(1).join('|').trim() : product.text) || '';
  }

  function buildSelectedLabel(product) {
    // Una opción cargada por código puede traer solo ``text`` con el formato
    // "SKU | Nombre", sin las propiedades completas de una búsqueda AJAX.
    const optionData = product.element?.dataset || {};
    const textParts = String(product.text || '').split('|').map(part => part.trim());
    const hasCodeAndName = textParts.length > 1;
    const code = product.sku || optionData.sku || (hasCodeAndName ? textParts[0] : 'SIN-COD');
    const name = selectedProductName(product);
    if (!settings.showStock) {
      return product.sku || optionData.sku || hasCodeAndName ? `${code} | ${name}` : name;
    }
    const total = optionData.totalStock ?? product.total_stock ?? '—';
    return `${code} | ${name} | Stock sucursal: ${total}`;
  }

  function renderSelection(product, row) {
    const heading = row.querySelector('.line-num');
    if (heading) {
      if (product.id) heading.dataset.productTitle = selectedProductName(product);
      else delete heading.dataset.productTitle;
    }
    const label = buildSelectedLabel(product);
    return $('<span class="product-picker-selection">').text(label).attr('title', label);
  }

  function init(row) {
    ensureConfigured();
    if (settings.allowCreate) attachSaveHandler();

    const $select = $(row).find('.product-select');
    if (!$select.length || $select.data('select2')) return;

    $select.select2(window.Select2Plugin.build({
      placeholder: 'Buscar producto…',
      allowClear: true,
      minimumInputLength: 0,
      language: {
        noResults: () => 'No se encontró el producto',
        searching: () => 'Buscando…',
        inputTooShort: () => '',
        loadingMore: () => 'Cargando más resultados…',
      },
      ajax: {
        delay: 300,
        transport(params, success, failure) {
          const term = (params.data.q || '').trim();
          const controller = new AbortController();
          ApiService.get(
            `${settings.searchUrl}?q=${encodeURIComponent(term)}&warehouse=${encodeURIComponent(getWarehouse())}&supplier=${encodeURIComponent(getSupplier())}`,
            { signal: controller.signal }
          ).then(success).catch(error => {
            if (error.name !== 'AbortError') failure(error);
          });
          return { abort: () => controller.abort() };
        },
        data: params => ({ q: params.term || '' }),
        processResults(data, params) {
          const term = (params.term || '').trim();
          const results = (data.products || []).map(product => ({
            id: product.id,
            text: product.name,
            ...product,
          }));

          if (settings.allowCreate && term.length >= 3) {
            results.push({ id: '__create__', text: term, _isCreate: true });
          }
          if (settings.allowSearchText && term) {
            results.push({ id: term, text: term, _isSearch: true });
          }

          return { results };
        },
      },
      templateResult: renderOption,
      templateSelection: product => renderSelection(product, row),
    }));

    const option = $select[0].selectedOptions[0];
    if (settings.stockUrl && option?.value && settings.showStock) {
      const productId = option.value;
      ApiService.get(`${settings.stockUrl}?product=${encodeURIComponent(productId)}&warehouse=${encodeURIComponent(getWarehouse())}`)
        .then(data => {
          if ($select.val() !== productId || !option.isConnected) return;
          option.dataset.totalStock = data.total_stock;
          $select.trigger('change.select2');
        }).catch(() => {});
    }

    $select.on('select2:select', function (event) {
      const product = event.params.data;
      const currentRow = $(this).closest('.line-row')[0] || row;

      if (settings.allowCreate && product._isCreate) {
        $(this).val(null).trigger('change');
        openCreateModal(currentRow, product.text);
        return;
      }

      emitSelected(currentRow, product);
    });

    $select.on('select2:clear', function () {
      emitCleared($(this).closest('.line-row')[0] || row);
    });
  }

  function destroy(row) {
    const $select = $(row).find('.product-select');
    if ($select.data('select2')) $select.select2('destroy');
  }

  function open(row) {
    const $select = $(row).find('.product-select');
    if ($select.data('select2')) $select.select2('open');
  }

  return { configure, init, destroy, open };
}(jQuery));
