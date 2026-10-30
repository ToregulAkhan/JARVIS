const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

function element(tag, className = '', textContent = '') {
  return {
    tag, className, textContent, children: [], style: {}, disabled: false,
    appendChild(child) { this.children.push(child); },
    insertBefore(child) { this.children.push(child); },
    addEventListener(evt, fn) { this._listeners = this._listeners || {}; this._listeners[evt] = fn; },
    set innerHTML(_) { throw new Error('HTML insertion forbidden'); },
  };
}

function flatten(el) {
  return [el.textContent, ...el.children.flatMap(flatten)].join('\n');
}

// Builds a fresh sandboxed instance of analysis.js with a stateful
// sessionStorage mock + a controllable fake network layer, so each test
// can inspect cache writes and the refresh button's lifecycle in isolation.
function makeSandbox() {
  const store = {};
  const sessionStorageMock = {
    getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    setItem(k, v) { store[k] = v; },
    removeItem(k) { delete store[k]; },
  };
  const root = element('div');
  const refreshBtn = element('button');
  const calls = { menuRequest: 0, menuRun: 0 };
  const buttonStates = [];
  const elementsById = { 'analysis-refresh': refreshBtn };

  // `data` is swapped per-test via J.__setNextResponse before calling menuAnalysis(true/false-with-stale-cache).
  let nextResponse = null;

  const J = {
    MENU_ASSET: 'XAUUSD',
    resultContainers: { analysis: root },
    mkEl: element,
    panelCard: () => element('div'),
    sectionBlock(icon, title, text) {
      const blk = element('div');
      blk.appendChild(element('span', '', title));
      blk.appendChild(element('div', '', text));
      return blk;
    },
    renderInto(container, child) { container.children = [child]; },
    menuRequest() {
      calls.menuRequest += 1;
      return {
        finally(fn) { fn(); return this; },
        then(fn) { return Promise.resolve(fn(nextResponse)); },
      };
    },
    menuRun(id, request, callback) {
      calls.menuRun += 1;
      buttonStates.push(refreshBtn.textContent + '|' + refreshBtn.disabled);
      request();
      callback(nextResponse);
      buttonStates.push(refreshBtn.textContent + '|' + refreshBtn.disabled);
    },
  };

  vm.runInNewContext(
    fs.readFileSync(path.join(__dirname, '../app/static/js/screens/analysis.js'), 'utf8'),
    {
      window: { JARVIS: J },
      document: {
        createElement: element,
        createTextNode: (text) => element('text', '', text),
        getElementById: (id) => elementsById[id] || null,
      },
      sessionStorage: sessionStorageMock,
      Date,
      Math,
      JSON,
    },
  );

  return { J, root, refreshBtn, store, calls, buttonStates, setNextResponse: (d) => { nextResponse = d; } };
}

function baseAnalysisPayload(extra) {
  return { analysis: Object.assign({ asset: 'XAUUSD', price: 2650.5, verdict_label: '⏳ Better to Wait' }, extra) };
}

test('renders the new calendar/sentiment/COT block instead of the old news-risk line', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({
    calendar_impact: {
      events: [
        {
          title: 'Core PCE Price Index m/m', country: 'США', currency: 'USD',
          time_utc: '2026-10-28T12:30:00+00:00', time_local: '17:30', date_local: '28.10',
          forecast: '0.3%', previous: '0.3%', actual: '0.4%', released: true,
          verdict_emoji: '🔴', verdict_text: 'выше прогноза', available: true,
          mechanism: 'инфляция горячее → ФРС жёстче → доллар↑ → золото↓',
          surprise: { diff: 0.1, unit: 'percent' },
          reaction: { status: 'ok', windows: [{ hours: 1, change_pct: -0.4 }] },
        },
        {
          title: 'CPI m/m', country: 'США', currency: 'USD',
          time_utc: '2099-01-01T12:30:00+00:00', time_local: '17:30', date_local: '30.10',
          forecast: '0.3%', previous: '0.2%', actual: '', released: false,
          pre_hint: 'выше прогноза → 🔴, ниже → 🟢',
        },
      ],
    },
    news_sentiment: {
      overall_emoji: '🔴', overall_text: 'преобладает негатив для золота',
      counts: { UP: 3, DOWN: 6, NEUTRAL: 2 }, last_news_time: '21:45', partial: false,
      top_news: [
        { title: 'Fed hints at hike', translated_title: 'ФРС намекает на повышение', expected_direction: 'DOWN', tag: '🏛 ФРС',
          market_reaction: { status: 'ok', windows: [{ hours: 1, change_pct: -0.3 }] } },
      ],
    },
    cot_summary: { report_date: '2026-10-27', net_position: 150000, change_net_position: -12000, direction: 'reducing_longs' },
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.ok(text.includes('События недели'));
  assert.ok(text.includes('Core PCE Price Index m/m'));
  assert.ok(text.includes('Факт 0.4%'));
  assert.ok(text.includes('плохо для золота'));
  assert.ok(text.includes('инфляция горячее'));
  assert.ok(text.includes('Реакция золота'));
  assert.ok(text.includes('через'));
  assert.ok(text.includes('Настроение новостей'));
  assert.ok(text.includes('6 🔴 / 3 🟢 / 2 ⚪'));
  assert.ok(text.includes('последняя новость 21:45'));
  assert.ok(text.includes('🏛 ФРС'));
  assert.ok(text.includes('COT'));
  assert.ok(text.includes('сократили лонги'));
  assert.ok(!text.includes('Новостной риск'));
});

test('falls back to the old "Новостной риск" line when calendar/sentiment keys are absent', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({ news_risk: 'No High Impact News' });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);
  assert.ok(text.includes('Новостной риск'));
  assert.ok(text.includes('Важных новостей нет'));
});

test('shows an age label and reuses a fresh (<15 min) cache without a new request', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({ news_risk: 'No High Impact News' });
  const fetchedAt = Date.now() - 5 * 60 * 1000;
  sb.store['cache:analysis'] = JSON.stringify({ payload, fetchedAt });

  sb.J.menuAnalysis(false);

  assert.equal(sb.calls.menuRequest, 0);
  assert.equal(sb.calls.menuRun, 0);
  const text = flatten(sb.root);
  assert.ok(text.includes('5 мин назад'), text);
});

test('auto-refreshes instead of showing a cache older than 15 minutes', () => {
  const sb = makeSandbox();
  const stalePayload = baseAnalysisPayload({ price: 1111.0, news_risk: 'No High Impact News' });
  const freshPayload = baseAnalysisPayload({ price: 2222.0, news_risk: 'No High Impact News' });
  sb.store['cache:analysis'] = JSON.stringify({ payload: stalePayload, fetchedAt: Date.now() - 20 * 60 * 1000 });
  sb.setNextResponse(freshPayload);

  sb.J.menuAnalysis(false);

  assert.equal(sb.calls.menuRun, 1);
  const text = flatten(sb.root);
  assert.ok(text.includes('2222.00'), text);
  assert.ok(!text.includes('1111.00'), text);
});

test('the refresh button is disabled with a loading label while the request is in flight', () => {
  const sb = makeSandbox();
  sb.setNextResponse(baseAnalysisPayload({ news_risk: 'No High Impact News' }));

  sb.J.menuAnalysis(true);

  assert.equal(sb.buttonStates[0], '⏳ Собираю анализ…|true');
  assert.equal(sb.buttonStates[1], '🔄 Обновить|false');
});

test('renders "Толпа ждёт" for an upcoming event and the web-only hint', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({
    calendar_impact: {
      events: [
        {
          title: 'Federal Funds Rate', country: 'США', currency: 'USD', stars: 3,
          time_utc: '2099-01-01T18:00:00+00:00', time_local: '23:00', date_local: '01.01',
          forecast: '4.50%', previous: '4.25%', actual: '', released: false,
          pre_hint: 'повышение ставки → 🔴, снижение → 🟢, без изменений → ⚪',
          crowd_sentiment: { gold_direction: 'DOWN', reason: 'ястребиный тон ФРС', materials_count: 6, agree_count: 5 },
        },
      ],
    },
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.ok(text.includes('Толпа ждёт: золото 🔴↓ — ястребиный тон ФРС (5 из 6)'), text);
  assert.ok(text.includes('всё в цене?'), text);
  assert.ok(text.includes('Это мнение рынка по новостям, не прогноз Jarvis'), text);
});

test('no "Толпа ждёт" hint when no event carries crowd_sentiment', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({
    calendar_impact: {
      events: [
        {
          title: 'GDP', country: 'США', currency: 'USD', stars: 2,
          time_utc: '2099-01-01T18:00:00+00:00', time_local: '23:00', date_local: '01.01',
          forecast: '3.2%', previous: '1.5%', actual: '', released: false, pre_hint: null,
        },
      ],
    },
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.ok(!text.includes('Толпа ждёт'), text);
  assert.ok(!text.includes('не прогноз Jarvis'), text);
});
