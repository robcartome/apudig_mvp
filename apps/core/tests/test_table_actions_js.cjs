const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function fixture() {
  const listeners = {};
  let mutation;
  let document;
  class Element {
    constructor(classes = '') {
      this.classes = new Set(classes.split(' '));
      this.children = [];
      this.attributes = {};
      this.style = {};
      this.classList = { add: value => this.classes.add(value), remove: value => this.classes.delete(value) };
      this.isConnected = true;
    }
    append(child) {
      if (child.parentElement) child.parentElement.children = child.parentElement.children.filter(item => item !== child);
      this.children.push(child);
      child.parentElement = this;
    }
    contains(child) { return child === this || this.children.some(item => item.contains(child)); }
    setAttribute(name, value) { this.attributes[name] = value; }
    focus() { document.activeElement = this; }
    getBoundingClientRect() { return this.rect || { left: 200, right: 236, top: 700, bottom: 736, width: 36, height: 36 }; }
    closest(selector) {
      if (selector === '[data-table-actions-toggle]' && this.toggle) return this;
      if (selector === 'a, button' && this.action) return this;
      return this.parentElement?.closest(selector) || null;
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0]; }
    querySelectorAll(selector) {
      const descendants = this.children.flatMap(child => [child, ...child.descendants()]);
      if (selector === '[data-table-actions-toggle][hidden]') return descendants.filter(item => item.toggle && item.hidden);
      if (selector === '.table-actions__menu') return descendants.filter(item => item.classes.has('table-actions__menu'));
      if (selector === 'a[href], button:not(:disabled)') return descendants.filter(item => item.action && !item.disabled);
      throw new Error(`Unexpected selector: ${selector}`);
    }
    descendants() { return this.children.flatMap(child => [child, ...child.descendants()]); }
  }
  const body = new Element();
  document = {
    body, documentElement: { clientWidth: 375 }, activeElement: null,
    addEventListener: (name, callback) => { listeners[name] = callback; },
    querySelectorAll: selector => body.querySelectorAll(selector),
  };
  const home = new Element();
  const trigger = new Element();
  trigger.toggle = true;
  trigger.hidden = true;
  const menu = new Element('table-actions__menu');
  menu.rect = { width: 240, height: 160 };
  const first = new Element(); first.action = true;
  const disabled = new Element(); disabled.action = true; disabled.disabled = true;
  const last = new Element(); last.action = true;
  menu.append(first); menu.append(disabled); menu.append(last);
  home.append(trigger); home.append(menu); body.append(home);
  const window = { innerHeight: 800, addEventListener: (name, callback) => { listeners[name] = callback; } };
  vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, '../../../static/js/components/table-actions.js'), 'utf8'), {
    document, window, setTimeout: callback => callback(),
    MutationObserver: class { constructor(callback) { mutation = callback; } observe() {} },
  });
  function emit(name, target, key) {
    const event = { target, key, prevented: false, preventDefault() { this.prevented = true; } };
    listeners[name](event);
    return event;
  }
  return { document, body, home, trigger, menu, first, last, disabled, emit, mutation };
}

test('menu starts collapsed, opens outside the table and restores the original nodes', () => {
  const f = fixture();
  assert.equal(f.trigger.hidden, false);
  assert.equal(f.menu.hidden, true);
  assert.equal(f.trigger.attributes['aria-controls'], f.menu.id);
  f.emit('click', f.trigger);
  assert.equal(f.menu.parentElement, f.body);
  assert.equal(f.menu.hidden, false);
  assert.equal(f.trigger.attributes['aria-expanded'], 'true');
  assert.equal(f.document.activeElement, f.first);
  assert.equal(f.menu.style.top, '536px'); // Opens upwards near the viewport bottom.
  assert.ok(parseFloat(f.menu.style.left) >= 8);
  assert.ok(parseFloat(f.menu.style.left) + 240 <= 375 - 8);
  f.emit('click', f.trigger);
  assert.equal(f.menu.parentElement, f.home);
  assert.equal(f.menu.children[0], f.first);
  assert.equal(f.menu.hidden, true);
});

test('keyboard skips disabled actions, wraps and returns focus with Escape', () => {
  const f = fixture();
  f.emit('keydown', f.trigger, 'ArrowUp');
  assert.equal(f.document.activeElement, f.last);
  f.emit('keydown', f.last, 'ArrowDown');
  assert.equal(f.document.activeElement, f.first);
  f.emit('keydown', f.first, 'End');
  assert.equal(f.document.activeElement, f.last);
  f.emit('keydown', f.last, 'Escape');
  assert.equal(f.document.activeElement, f.trigger);
  assert.equal(f.trigger.attributes['aria-expanded'], 'false');
});

test('Tab resumes from the row; outside click, resize and table scrolling dismiss the menu', () => {
  const f = fixture();
  f.emit('click', f.trigger);
  const event = f.emit('keydown', f.first, 'Tab');
  assert.equal(event.prevented, false);
  assert.equal(f.document.activeElement, f.trigger);
  for (const name of ['click', 'resize', 'scroll', 'focusin']) {
    f.emit('click', f.trigger);
    f.emit(name, f.body);
    assert.equal(f.menu.hidden, true, name);
    assert.equal(f.menu.parentElement, f.home, name);
  }
});

test('scrolling within the menu keeps it open and action activation remains native', () => {
  const f = fixture();
  f.emit('click', f.trigger);
  f.emit('scroll', f.menu);
  assert.equal(f.menu.hidden, false);
  const event = f.emit('click', f.first);
  assert.equal(event.prevented, false);
  assert.equal(f.menu.hidden, true);
  assert.equal(f.menu.children[0], f.first);
});

test('dynamically inserted partials receive a unique controlled menu', () => {
  const f = fixture();
  const Element = f.home.constructor;
  const home = new Element();
  const trigger = new Element();
  trigger.toggle = true;
  trigger.hidden = true;
  const menu = new Element('table-actions__menu');
  home.append(trigger); home.append(menu); f.body.append(home);
  f.mutation();
  assert.equal(trigger.hidden, false);
  assert.notEqual(menu.id, f.menu.id);
  assert.equal(trigger.attributes['aria-controls'], menu.id);
  assert.equal(f.trigger.attributes['aria-controls'], f.menu.id);
});
