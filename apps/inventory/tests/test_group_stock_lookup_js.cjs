const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createLookup } = require('../../../static/js/components/operational-group-stock.js');

function fixture() {
  const calls = [];
  const events = [];
  const lookup = createLookup((selection, signal) => new Promise((resolve, reject) => {
    calls.push({ selection, signal, resolve, reject });
  }), (state, result) => events.push({ state, result }));
  return { lookup, calls, events };
}

test('an older response cannot overwrite a new product or reopen a dismissed panel', async () => {
  const { lookup, calls, events } = fixture();
  assert.equal(calls.length, 0);
  const first = lookup.load(() => ({ product: 'A' }));
  const second = lookup.load(() => ({ product: 'B' }));
  assert.equal(calls[0].signal.aborted, true);
  calls[1].resolve('new');
  await second;
  calls[0].resolve('stale');
  await first;
  assert.deepEqual(events.filter(item => item.state === 'ready'), [{ state: 'ready', result: 'new' }]);
  const third = lookup.load(() => ({ product: 'C' }));
  lookup.cancel();
  calls[2].resolve('closed');
  await third;
  assert.equal(events.at(-1).state, 'loading');
});

test('a warehouse or unit change while loading invalidates that response', async () => {
  const { lookup, calls, events } = fixture();
  const selection = { product: 'A', warehouse: 'first', unit: 'base' };
  const pending = lookup.load(() => ({ ...selection }));
  selection.unit = 'box';
  calls[0].resolve('old unit');
  await pending;
  assert.equal(events.at(-1).state, 'changed');
  assert.ok(!events.some(item => item.state === 'ready'));
});

test('a completed result is cleared when the selection changes without fetching again', async () => {
  const { lookup, calls, events } = fixture();
  const selection = { product: 'A', warehouse: 'first', unit: 'base', quantity: '2' };
  const pending = lookup.load(() => ({ ...selection }));
  calls[0].resolve('first result');
  await pending;
  assert.equal(events.at(-1).state, 'ready');
  lookup.invalidate();
  assert.equal(events.at(-1).state, 'ready');
  selection.warehouse = 'second';
  lookup.invalidate();
  assert.equal(events.at(-1).state, 'changed');
  assert.equal(calls.length, 1);
  const refreshed = lookup.load(() => ({ ...selection }));
  calls[1].resolve('second result');
  await refreshed;
  assert.equal(events.at(-1).result, 'second result');
});

test('a selection change aborts a pending lookup and discards a late reply', async () => {
  const { lookup, calls, events } = fixture();
  const selection = { product: 'A', pos_session: 'cash-1' };
  const pending = lookup.load(() => ({ ...selection }));
  selection.pos_session = 'cash-2';
  lookup.invalidate();
  assert.equal(calls[0].signal.aborted, true);
  calls[0].resolve('old session');
  await pending;
  assert.equal(events.at(-1).state, 'changed');
  assert.ok(!events.some(item => item.state === 'ready'));
  assert.equal(calls.length, 1);
});

test('POS action reads the cart and an error leaves the sale and search context intact', async () => {
  const source = fs.readFileSync(path.join(__dirname, '../../../static/js/pos.js'), 'utf8');
  const begin = source.indexOf("  byId('cart-lines').addEventListener('click',");
  const end = source.indexOf("  byId('cart-lines').addEventListener('change',", begin);
  assert.ok(begin >= 0 && end > begin);
  const line = { id: 'p', unitId: 'box', quantity: 3, netPrice: 40, discount: 2, taxType: '10' };
  const state = {
    cart: new Map([['p', line]]), activeCartLineId: 'other', session: { id: 'cash' }, draftTransactionId: 'draft',
    register: { default_warehouse: 'local' }, selectedCustomer: { id: 'client' }, payments: [{ meansId: 'cash' }],
    productResults: [{ id: 'search-result' }],
  };
  const initial = structuredClone(state);
  const { lookup, calls, events } = fixture();
  let posClick;
  let pending;
  const row = { dataset: { lineId: 'p' } };
  vm.runInNewContext(source.slice(begin, end), {
    byId: () => ({ addEventListener: (_, handler) => { posClick = handler; } }),
    window: { GroupStockLookup: { open(read) { pending = lookup.load(read); } } },
    state, fixed: (value, digits) => value.toFixed(digits),
  });
  let stopped = false;
  posClick({
    target: { closest: selector => selector === '[data-line-id]' ? row : { dataset: { action: 'group-stock' } } },
    stopPropagation() { stopped = true; },
  });
  assert.equal(stopped, true);
  assert.deepEqual({ ...calls[0].selection }, {
    product: 'p', unit: 'box', quantity: '3.000', warehouse: 'local',
    pos_draft: 'draft', pos_session: 'cash', cart: true,
  });
  calls[0].reject(new Error('offline'));
  await pending;
  assert.equal(events.at(-1).state, 'error');
  assert.deepEqual(state, initial);
});
