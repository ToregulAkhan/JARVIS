// Run with: node --test tests/test_cot_ui.js
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function element(tag, className = '', textContent = '') {
  return {
    tag, className, textContent, style: {}, children: [], attrs: {}, handlers: {}, classList: { toggle() {} },
    appendChild(child) { this.children.push(child); },
    replaceChildren(...children) { this.children = children; },
    setAttribute(key, value) { this.attrs[key] = value; },
    addEventListener(name, handler) { this.handlers[name] = handler; },
  };
}
function setup(request, indexRequest = async () => ({ ok: true, data: null })) {
  const elements = Object.fromEntries(['cot-content', 'cot-status', 'cot-refresh', 'cot-index-content', 'cot-index-26', 'cot-index-156'].map(id => [id, element('div')]));
  const J = { mkEl: element, emptyCard: (_, title) => element('div', '', title),
    menuRequest: url => url.startsWith('/api/cot/latest') ? indexRequest(url) : request(url) };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../app/static/js/screens/cot.js'), 'utf8'), {
    window: { JARVIS: J }, document: {
      getElementById: id => elements[id], createElementNS: (_, tag) => element(tag),
    },
  });
  return { J, elements };
}
const settle = () => new Promise(resolve => setImmediate(resolve));
function descendants(el) { return [el, ...el.children.flatMap(descendants)]; }
const row = day => ({ report_date: `2026-09-${day}`, net_position_non_commercial: 250,
  net_position_commercial: -200, change_net_position: -20, open_interest: 600 });

test('COT renders two series, signed change and newest-first table', async () => {
  const { J, elements } = setup(async url => {
    assert.equal(url, '/api/cot/history?weeks=52');
    return { ok: true, data: { reports: [row('08'), row('15')] } };
  });
  J.menuCot(); await settle();
  const nodes = descendants(elements['cot-content']);
  assert.equal(nodes.filter(n => n.tag === 'polyline').length, 2);
  assert.equal(nodes.filter(n => n.tag === 'circle').length, 4);
  assert.ok(nodes.some(n => n.className.includes('cot-down') && n.textContent.includes('-20')));
  const body = nodes.find(n => n.tag === 'tbody');
  assert.equal(body.children[0].children[0].textContent, '15.09.2026');
  assert.equal(elements['cot-status'].textContent, '');
});

test('COT empty state and one-report chart do not fail', async () => {
  let rows = [];
  const { J, elements } = setup(async () => ({ ok: true, data: { reports: rows } }));
  J.menuCot(); await settle();
  assert.match(elements['cot-content'].children[0].textContent, /пока не загружены/);
  rows = [row('15')];
  J.menuCot(); await settle();
  const dots = descendants(elements['cot-content']).filter(n => n.tag === 'circle');
  assert.equal(dots.length, 2);
  assert.ok(dots.every(dot => Number.isFinite(dot.attrs.cx) && Number.isFinite(dot.attrs.cy)));
});

test('failed refresh preserves displayed data and exposes retry message', async () => {
  let fail = false;
  const { J, elements } = setup(async () => {
    if (fail) throw new Error('offline');
    return { ok: true, data: { reports: [row('15')] } };
  });
  J.menuCot(); await settle();
  const content = elements['cot-content'].children;
  fail = true;
  J.menuCot(); await settle();
  assert.equal(elements['cot-content'].children, content);
  assert.match(elements['cot-status'].textContent, /Не удалось/);
});

test('late response cannot overwrite a newer refresh', async () => {
  const resolve = [];
  const { J, elements } = setup(() => new Promise(done => resolve.push(done)));
  J.menuCot(); J.menuCot();
  resolve[1]({ ok: true, data: { reports: [row('15')] } }); await settle();
  const content = elements['cot-content'].children;
  resolve[0]({ ok: true, data: { reports: [] } }); await settle();
  assert.equal(elements['cot-content'].children, content);
});

function indexData(overrides = {}) {
  return { report_date: '2026-09-15', requested_weeks: 26, actual_weeks_used: 26,
    cot_index_non_commercial: 80, cot_index_commercial: 20,
    cot_index_non_commercial_available: 80, cot_index_commercial_available: 20, ...overrides };
}

test('index uses primary values and treats 20 and 80 as neutral', async () => {
  const { J, elements } = setup(async () => ({ ok: true, data: { reports: [] } }),
    async () => ({ ok: true, data: indexData() }));
  J.menuCot(); await settle();
  const nodes = descendants(elements['cot-index-content']);
  assert.equal(nodes.filter(n => n.textContent === 'Нейтральная зона').length, 2);
  assert.equal(nodes.filter(n => n.textContent.includes('недостаточно истории')).length, 0);
  assert.deepEqual(nodes.filter(n => n.attrs.role === 'meter').map(n => n.attrs['aria-valuenow']), ['80', '20']);
});

test('index switches period without reloading chart and warns independently', async () => {
  let historyCalls = 0;
  const urls = [];
  const { J, elements } = setup(async () => {
    historyCalls++; return { ok: true, data: { reports: [row('15')] } };
  }, async url => {
    urls.push(url);
    return { ok: true, data: indexData(url.endsWith('156') ? {
      requested_weeks: 156, actual_weeks_used: 52, cot_index_non_commercial: null,
      cot_index_non_commercial_available: 0, cot_index_commercial: 100,
    } : {}) };
  });
  J.menuCot(); await settle();
  const oldContent = elements['cot-content'].children;
  elements['cot-index-156'].handlers.click(); await settle();
  const nodes = descendants(elements['cot-index-content']);
  assert.equal(historyCalls, 1);
  assert.equal(elements['cot-content'].children, oldContent);
  assert.deepEqual(urls, ['/api/cot/latest?lookback=26', '/api/cot/latest?lookback=156']);
  assert.equal(nodes.filter(n => n.textContent.includes('52 недель вместо 156')).length, 1);
  assert.deepEqual(nodes.filter(n => n.attrs.role === 'meter').map(n => n.attrs['aria-valuenow']), ['0', '100']);
  assert.equal(elements['cot-index-156'].attrs['aria-pressed'], 'true');
});

test('older period response cannot replace current index', async () => {
  const pending = [];
  const { J, elements } = setup(async () => ({ ok: true, data: { reports: [] } }),
    () => new Promise(resolve => pending.push(resolve)));
  J.menuCot();
  elements['cot-index-156'].handlers.click();
  pending[1]({ ok: true, data: indexData({ requested_weeks: 156, actual_weeks_used: 156 }) });
  await settle();
  const content = elements['cot-index-content'].children;
  pending[0]({ ok: true, data: indexData() }); await settle();
  assert.equal(elements['cot-index-content'].children, content);
});
