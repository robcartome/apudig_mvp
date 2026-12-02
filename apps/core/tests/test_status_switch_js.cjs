const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function setup(fetch) {
  let submit;
  const control = {
    disabled: false, attributes: { 'aria-checked': 'true' }, dataset: { statusLabel: 'Producto' },
    setAttribute(name, value) { this.attributes[name] = value; },
    removeAttribute(name) { delete this.attributes[name]; },
  };
  const input = { value: 'false' };
  const error = { hidden: true, textContent: '' };
  const form = {
    action: '/inventory/products/example/status/',
    matches: selector => selector === '[data-status-switch]',
    querySelector: selector => ({ '[role="switch"]': control, '[data-status-error]': error, '[name="active"]': input })[selector],
  };
  vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, '../../../static/js/components/status-switch.js'), 'utf8'), {
    document: { addEventListener: (name, listener) => { submit = listener; } },
    FormData: class { constructor() { this.active = input.value; this.csrfmiddlewaretoken = 'csrf'; } }, fetch,
  });
  const event = { target: form, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
  return { control, input, error, event, submit: () => submit(event) };
}

function response(body, ok = true, contentType = 'application/json') {
  return { ok, headers: { get: () => contentType }, json: async () => body };
}

test('submits CSRF and explicit state; UI waits for server confirmation and blocks duplicate requests', async () => {
  let resolve;
  let calls = 0;
  const f = setup((url, options) => {
    calls++;
    assert.equal(options.method, 'POST');
    assert.equal(options.credentials, 'same-origin');
    assert.equal(options.body.active, 'false');
    assert.equal(options.body.csrfmiddlewaretoken, 'csrf');
    return new Promise(done => { resolve = done; });
  });
  const pending = f.submit();
  assert.equal(f.control.disabled, true);
  assert.equal(f.control.attributes['aria-checked'], 'true');
  await f.submit();
  assert.equal(calls, 1);
  resolve(response({ active: false }));
  await pending;
  assert.equal(f.control.attributes['aria-checked'], 'false');
  assert.equal(f.input.value, 'true');
  assert.equal(f.control.title, 'Activar Producto');
  assert.equal(f.control.disabled, false);
  assert.equal(f.control.attributes['aria-busy'], undefined);
});

test('permission and network failures preserve state and allow retry', async () => {
  for (const fetch of [
    async () => response({ error: 'Sin permiso' }, false),
    async () => { throw new Error('Sin conexión'); },
    async () => response({}, true, 'text/html'),
    async () => response({ active: 'false' }),
  ]) {
    const f = setup(fetch);
    await f.submit();
    assert.equal(f.error.hidden, false);
    assert.ok(f.error.textContent);
    assert.equal(f.control.attributes['aria-checked'], 'true');
    assert.equal(f.input.value, 'false');
    assert.equal(f.control.disabled, false);
  }
});

test('unrelated or already handled forms are left alone', async () => {
  let calls = 0;
  const f = setup(async () => { calls++; return response({ active: false }); });
  f.event.target = { matches: () => false };
  await f.submit();
  assert.equal(f.event.defaultPrevented, false);
  assert.equal(calls, 0);
});
