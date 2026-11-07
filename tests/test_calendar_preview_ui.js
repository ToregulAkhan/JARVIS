// Preview-only calendar on the web: both renderers (text + cards) show the
// same lines as Telegram for the same week (tests/fixtures/calendar_preview_sync.json,
// produced and checked by tests/test_calendar_preview_sync.py).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const FIXTURE = JSON.parse(fs.readFileSync(path.join(__dirname, 'fixtures', 'calendar_preview_sync.json'), 'utf8'));

function element(tag, className = '', textContent = '') {
  return {
    tag, className, textContent, children: [], style: {}, attrs: {},
    appendChild(child) { this.children.push(child); },
    insertBefore(child) { this.children.push(child); },
    setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener() {},
    set innerHTML(_) { throw new Error('HTML insertion forbidden'); },
  };
}

function flatten(el) {
  return [el.textContent, ...el.children.flatMap(flatten)].join('\n');
}

function findAll(el, pred) {
  const out = pred(el) ? [el] : [];
  return el.children.reduce((acc, c) => acc.concat(findAll(c, pred)), out);
}

function sandbox(nowMs) {
  class FixedDate extends Date {
    constructor(...args) { super(...(args.length ? args : [nowMs])); }
    static now() { return nowMs; }
  }
  const root = element('div');
  let response = null;
  const J = {
    MENU_ASSET: 'XAUUSD', resultContainers: { analysis: root }, mkEl: element,
    panelCard: () => element('div'),
    sectionBlock: () => element('div'),
    renderInto(container, child) { container.children = [child]; },
    menuRequest() { return { finally(fn) { fn(); return this; }, then(fn) { return Promise.resolve(fn(response)); } }; },
    menuRun(id, request, callback) { request(); callback(response); },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../app/static/js/screens/analysis.js'), 'utf8'), {
    window: { JARVIS: J },
    document: { createElement: element, createTextNode: (t) => element('text', '', t), getElementById: () => null },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    Date: FixedDate, Math, JSON,
  });
  return { J, root, respond(d) { response = d; } };
}

function payload(calendarImpact) {
  return { analysis: { asset: 'XAUUSD', price: 2650.5, verdict_label: '⏳ Better to Wait', calendar_impact: calendarImpact } };
}

test('text renderer reproduces the Telegram lines exactly', () => {
  const sb = sandbox(FIXTURE.now_ms);
  assert.equal(sb.J.calendarImpactText(FIXTURE.calendar_impact), FIXTURE.lines.join('\n'));
});

test('card renderer shows every Telegram line of every upcoming event', () => {
  const sb = sandbox(FIXTURE.now_ms);
  sb.respond(payload(FIXTURE.calendar_impact));
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);
  for (const line of FIXTURE.lines) {
    const trimmed = line.trim();
    if (/^\d\d\.\d\d \d\d:\d\d /.test(trimmed)) {
      // Header: the card puts the time in its own column, the date in the day
      // title, and each " · " part (label, countdown) in its own element.
      const [head, ...rest] = trimmed.split(' · ');
      const m = head.match(/^\d\d\.\d\d (\d\d:\d\d) (.*)$/);
      assert.ok(text.includes(m[1]), 'time ' + m[1]);
      assert.ok(text.includes(m[2]), 'title ' + m[2] + '\n' + text);
      for (const part of rest) assert.ok(text.includes(part), 'header part ' + part);
    } else {
      assert.ok(text.includes(trimmed), 'missing on the card: ' + trimmed + '\n' + text);
    }
  }
  // No old-style verdict tags or crowd lines in preview mode.
  assert.ok(!text.includes('Толпа ждёт'));
  assert.equal(findAll(sb.root, (el) => /tag (red|green)/.test(el.className || '')).length, 0);
});
