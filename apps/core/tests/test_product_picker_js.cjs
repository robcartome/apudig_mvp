const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function fixture() {
  const handlers = {};
  const events = [];
  let options;
  let saveHandlers = 0;
  const select = {
    length: 1,
    data: () => null,
    select2: value => { options = value; },
    on: (name, callback) => { handlers[name] = callback; },
    closest: () => [],
  };
  const heading = { dataset: {} };
  const row = { querySelector: selector => selector === '.line-num' ? heading : null,
    dispatchEvent: event => events.push(event) };
  function jquery(value) {
    if (value === row) return { find: () => select };
    if (value === select) return select;
    let text = '';
    return {
      text(value) { text = String(value); return this; },
      attr() { return this; },
      html() { return text.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;'); },
    };
  }
  const context = {
    window: { Select2Plugin: { build: options => options } },
    document: { getElementById: () => ({ addEventListener: () => { saveHandlers++; } }) },
    jQuery: jquery,
    CustomEvent: class { constructor(type, data) { this.type = type; Object.assign(this, data); } },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../../static/js/components/product-picker.js'), 'utf8'), context);
  return {
    picker: context.window.ProductPicker, row, select, handlers, events, heading,
    options: () => options, saveHandlers: () => saveHandlers,
  };
}

test('report picker works without a creation URL or modal and offers text search', () => {
  const f = fixture();
  f.picker.configure({ searchUrl: '/products/', allowCreate: false, allowSearchText: true, showStock: false, showPrice: false });
  f.picker.init(f.row);
  assert.equal(f.saveHandlers(), 0);
  const results = f.options().ajax.processResults({ products: [{ id: 'p1', sku: 'ABC', name: 'Codo' }] }, { term: 'Codo' }).results;
  assert.deepEqual(Array.from(results, item => item.id), ['p1', 'Codo']);
  assert.equal(results[1]._isSearch, true);
  assert.ok(!results.some(item => item._isCreate));
  f.handlers['select2:select'].call(f.select, { params: { data: results[0] } });
  assert.equal(f.events[0].type, 'product-picker:selected');
  assert.equal(f.events[0].detail.id, 'p1');
  f.handlers['select2:clear'].call(f.select);
  assert.equal(f.events[1].type, 'product-picker:cleared');
  const textResult = f.options().ajax.processResults({ products: [] }, { term: '__create__' }).results[0];
  f.handlers['select2:select'].call(f.select, { params: { data: textResult } });
  assert.equal(f.events[2].detail.id, '__create__');
});

test('movement picker retains product creation by default', () => {
  const f = fixture();
  f.picker.configure({ searchUrl: '/products/', createUrl: '/create/' });
  f.picker.init(f.row);
  assert.equal(f.saveHandlers(), 1);
  const results = f.options().ajax.processResults({ products: [] }, { term: 'Codo' }).results;
  assert.equal(results[0].id, '__create__');
  assert.equal(results[0]._isCreate, true);
});

test('default picker still requires a creation endpoint', () => {
  const f = fixture();
  f.picker.configure({ searchUrl: '/products/' });
  assert.throws(() => f.picker.init(f.row), /requires searchUrl and createUrl/);
});

test('mobile heading follows the selected product and resets when cleared', () => {
  const f = fixture();
  f.picker.configure({ searchUrl: '/products/', allowCreate: false });
  f.picker.init(f.row);
  f.options().templateSelection({ id: 'p1', text: 'ABC123 | Nombre completo del artículo', element: {} });
  assert.equal(f.heading.dataset.productTitle, 'Nombre completo del artículo');
  f.options().templateSelection({ id: 'p2', name: 'Segundo producto' });
  assert.equal(f.heading.dataset.productTitle, 'Segundo producto');
  f.handlers['select2:clear'].call(f.select);
  assert.equal(f.heading.dataset.productTitle, undefined);
});
