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

// Structural query (unlike flatten, which only gives concatenated text) —
// used to check the price card's shape: exactly one pill, no leftover
// .ma-price number, etc.
function findAll(el, pred) {
  const out = pred(el) ? [el] : [];
  return el.children.reduce((acc, c) => acc.concat(findAll(c, pred)), out);
}

function hasClass(el, cls) {
  return (el.className || '').split(/\s+/).includes(cls);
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

test('renders the new calendar/COT block instead of the old news-risk line, with no sentiment block', () => {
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
  assert.ok(text.includes('COT'));
  assert.ok(text.includes('сократили лонги'));
  assert.ok(!text.includes('Новостной риск'));
  assert.ok(!text.includes('Настроение новостей'));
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

// Mirrors tests/test_calendar_impact_block.py's group-trailer-ordering
// tests: the shared reaction + combined verdict must print once, after
// the LAST member of a simultaneous-release group, not after the first.
function simultaneousEvent(title, emoji, extra) {
  return Object.assign({
    title, country: 'США', currency: 'USD', stars: 3,
    time_utc: '2026-10-29T17:30:00+00:00', time_local: '17:30', date_local: '29.10',
    forecast: '0.3%', previous: '0.2%', actual: '0.5%', released: true,
    verdict_emoji: emoji, verdict_text: 'выше прогноза', available: true,
  }, extra);
}

test('group trailer: same verdict shows one reaction after the last member, no combined-verdict line', () => {
  const sb = makeSandbox();
  const sharedReaction = { status: 'ok', windows: [{ hours: 1, change_pct: -0.4 }], shared_news_count: 2 };
  const payload = baseAnalysisPayload({
    calendar_impact: {
      events: [
        simultaneousEvent('ISM Manufacturing PMI', '🔴', { reaction: sharedReaction, group_verdict: { size: 2, emoji: '🔴' } }),
        simultaneousEvent('Retail Sales m/m', '🔴', { reaction: sharedReaction }),
      ],
    },
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.ok(!text.includes('Общий вердикт'), text);
  assert.equal((text.match(/Реакция золота/g) || []).length, 1, text);
  const idxIsm = text.indexOf('ISM Manufacturing PMI');
  const idxRetail = text.indexOf('Retail Sales m/m');
  const idxReaction = text.indexOf('Реакция золота');
  assert.ok(idxIsm < idxRetail && idxRetail < idxReaction, text);
});

test('group trailer: different verdicts show the combined-verdict line after the reaction', () => {
  const sb = makeSandbox();
  const sharedReaction = { status: 'ok', windows: [{ hours: 1, change_pct: -0.4 }], shared_news_count: 2 };
  const payload = baseAnalysisPayload({
    calendar_impact: {
      events: [
        simultaneousEvent('CPI m/m', '🔴', { reaction: sharedReaction, group_verdict: { size: 2, emoji: null } }),
        simultaneousEvent('Unemployment Rate', '🟢', { reaction: sharedReaction }),
      ],
    },
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.equal((text.match(/Реакция золота/g) || []).length, 1, text);
  assert.equal((text.match(/Общий вердикт/g) || []).length, 1, text);
  const idxCpi = text.indexOf('CPI m/m');
  const idxUnemp = text.indexOf('Unemployment Rate');
  const idxReaction = text.indexOf('Реакция золота');
  const idxGroup = text.indexOf('Общий вердикт');
  assert.ok(idxCpi < idxUnemp && idxUnemp < idxReaction && idxReaction < idxGroup, text);
});

test('group trailer: neutral ⚪ mixed with a directional verdict shows the combined-verdict line', () => {
  const sb = makeSandbox();
  const sharedReaction = { status: 'ok', windows: [{ hours: 1, change_pct: -0.4 }], shared_news_count: 2 };
  const payload = baseAnalysisPayload({
    calendar_impact: {
      events: [
        simultaneousEvent('CPI m/m', '🔴', { reaction: sharedReaction, group_verdict: { size: 2, emoji: null } }),
        simultaneousEvent('Consumer Confidence', '⚪', { reaction: sharedReaction, verdict_text: 'в рамках ожиданий' }),
      ],
    },
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.equal((text.match(/Общий вердикт/g) || []).length, 1, text);
  assert.ok(text.includes('⚪ неоднозначно'), text);
});

test('group trailer: a standalone event keeps its own reaction line and shows no combined-verdict line', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({
    calendar_impact: {
      events: [
        simultaneousEvent('Core PCE Price Index m/m', '🔴', {
          reaction: { status: 'ok', windows: [{ hours: 1, change_pct: -0.4 }] },
        }),
      ],
    },
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.equal((text.match(/Реакция золота/g) || []).length, 1, text);
  assert.ok(!text.includes('Общий вердикт'), text);
});

test('market-closed banner REPLACES the price line entirely with one pill, price card before verdict', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({
    market_closed_banner: '⚠️ Рынок закрыт (выходные). Последняя свеча: 3875.35 · пт 23:45 (GMT+5)',
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.ok(text.includes('Рынок закрыт (выходные)'), text);
  assert.ok(!text.includes('💲 Цена:'), text);

  const priceCards = findAll(sb.root, (n) => hasClass(n, 'ma-price-card'));
  assert.equal(priceCards.length, 1, text);
  const pills = findAll(priceCards[0], (n) => hasClass(n, 'ma-pill'));
  assert.equal(pills.length, 1, 'closed market must show exactly one pill in the price card');
  const priceNumbers = findAll(priceCards[0], (n) => hasClass(n, 'ma-price'));
  assert.equal(priceNumbers.length, 0, 'closed market must not duplicate a separate price number');

  const idxPriceCard = text.indexOf('Рынок закрыт');
  const idxVerdict = text.indexOf('Вердикт');
  assert.ok(idxPriceCard !== -1 && idxVerdict !== -1 && idxPriceCard < idxVerdict, text);
});

test('shows the price and its time in the price card when the market is open, price card before verdict', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({ price: 3875.35, price_time_utc: '31.10 13:15 (GMT+5)' });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.ok(text.includes('3875.35'), text);
  assert.ok(text.includes('31.10 13:15 (GMT+5)'), text);
  assert.ok(!text.includes('Рынок закрыт'), text);

  const idxPrice = text.indexOf('3875.35');
  const idxVerdict = text.indexOf('Вердикт');
  assert.ok(idxPrice !== -1 && idxVerdict !== -1 && idxPrice < idxVerdict, text);
});

test('omits the market-closed banner line when the backend does not set it', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({});
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.ok(!text.includes('Рынок закрыт'), text);
});

test('context line labels premium/discount with its source timeframe', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({ premium_discount: 'Discount Zone', premium_discount_source_tf: '1H' });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.ok(text.includes('дисконт (1H, от последнего импульса)'), text);
});

test('alignment line discloses pullback count among agreeing timeframes', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({
    alignment_text: '3/5 Bearish — mixed, transitional phase',
    structures: {
      Weekly: 'Bearish Pullback', Daily: 'Bearish Trend', '4H': 'Range',
      '1H': 'Bearish Trend', '15M': 'Range',
    },
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.ok(text.includes('Согласованность ТФ: 3/5 медвежье'), text);
  assert.ok(text.includes('(1 из них без подтверждения EMA)'), text);
});

test('alignment line omits the pullback breakdown when all agreeing timeframes are clean trends', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({
    alignment_text: '3/5 Bearish — mixed, transitional phase',
    structures: {
      Weekly: 'Bearish Trend', Daily: 'Bearish Trend', '4H': 'Range',
      '1H': 'Bearish Trend', '15M': 'Range',
    },
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.ok(!text.includes('без подтверждения EMA'), text);
});

test('scenarios header carries the probability-is-a-weight disclaimer', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({
    scenarios: [{
      name: 'Бычий сценарий', probability: 60, bias: 'bullish',
      trigger: 'закрытие выше 4035.41', target1: 4060.59, target2: 4098.87, invalidation: 3975.83,
    }],
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.ok(text.includes('🎭 Сценарии (оценка веса сценария, не статистическая вероятность)'), text);
});

// ---------------------------------------------------------------------------
// New .ma-* markup (price+verdict hero / events window / zones window) —
// same underlying logic/data as before, just re-verified against the new
// DOM shape. flatten() concatenates every textContent regardless of which
// element it lives in, so these checks still work as plain substring tests.
// ---------------------------------------------------------------------------

test('zones window carries every inline tag: flip, OB, FVG, liquidity, vulnerable, reversal, touches, timeframe', () => {
  const sb = makeSandbox();
  const zone = {
    low: 4021.03, high: 4035.41, mid: 4028.22, timeframe: 'Daily', type: 'resistance',
    touches: 3, tf_confirmations: 2, retested: true, strength: 'сильная',
  };
  const payload = baseAnalysisPayload({
    price: 4017.72, atr: 5,
    zones: [zone],
    vulnerable_zones: [zone],
    reversal_zones: [zone],
    bullish_ob: '4021.00-4035.50',
    bullish_fvg: '4020.00-4036.00',
    buy_liquidity: '4028.00',
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.ok(text.includes('Зоны интереса'), text);
  assert.ok(text.includes('4021.03–4035.41'), text);
  assert.ok(text.includes('День'), text);
  assert.ok(text.includes('3 касания'), text);
  assert.ok(text.includes('2 ТФ'), text);
  assert.ok(text.includes('flip'), text);
  assert.ok(text.includes('OB'), text);
  assert.ok(text.includes('FVG'), text);
  assert.ok(text.includes('ликвидность'), text);
  assert.ok(text.includes('⚠️уязвимая'), text);
  assert.ok(text.includes('🔄'), text);
  assert.ok(text.includes('Сильная'), text);
  assert.ok(text.includes('Текущая цена'), text);
});

test('an upcoming event shows "Толпа ждёт" and a countdown, but no verdict pill', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({
    calendar_impact: {
      events: [{
        title: 'Federal Funds Rate', country: 'США', currency: 'USD', stars: 3,
        time_utc: '2099-01-01T18:00:00+00:00', time_local: '23:00', date_local: '01.01',
        forecast: '4.50%', previous: '4.25%', actual: '', released: false,
        pre_hint: 'повышение ставки → 🔴, снижение → 🟢',
        crowd_sentiment: { gold_direction: 'DOWN', reason: 'ястребиный тон ФРС', materials_count: 6, agree_count: 5 },
      }],
    },
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.ok(text.includes('Ожидаются'), text);
  assert.ok(text.includes('Толпа ждёт'), text);
  assert.ok(text.includes('через'), text);
  assert.ok(!text.includes('Хорошо для золота'), text);
  assert.ok(!text.includes('Плохо для золота'), text);
  assert.ok(!text.includes('Без вердикта'), text);
});

test('a released event shows fact/forecast/previous and a verdict with its mechanism', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({
    calendar_impact: {
      events: [{
        title: 'Core PCE Price Index m/m', country: 'США', currency: 'USD',
        time_utc: '2026-10-28T12:30:00+00:00', time_local: '17:30', date_local: '28.10',
        forecast: '0.3%', previous: '0.3%', actual: '0.4%', released: true,
        verdict_emoji: '🔴', verdict_text: 'выше прогноза', available: true,
        mechanism: 'инфляция горячее → ФРС жёстче → доллар↑ → золото↓',
      }],
    },
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.ok(text.includes('вышло 28.10 17:30'), text);
  assert.ok(text.includes('Факт 0.4%'), text);
  assert.ok(text.includes('Прогноз 0.3%'), text);
  assert.ok(text.includes('Пред. 0.3%'), text);
  assert.ok(text.includes('Плохо для золота'), text);
  assert.ok(text.includes('инфляция горячее'), text);
});

test('an empty calendar_impact.events array renders the "no events" note without crashing', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({ calendar_impact: { events: [] } });
  sb.setNextResponse(payload);
  assert.doesNotThrow(() => sb.J.menuAnalysis(true));
  const text = flatten(sb.root);

  assert.ok(text.includes('Важных событий на этой неделе нет'), text);
});

test('a missing calendar_impact key falls back to the old "Новостной риск" line without crashing', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({});
  sb.setNextResponse(payload);
  assert.doesNotThrow(() => sb.J.menuAnalysis(true));
  const text = flatten(sb.root);

  assert.ok(text.includes('Новостной риск'), text);
});

test('market_closed_banner replaces the price in the price card (pill, not a plain price line)', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({
    price: 9999.99,
    market_closed_banner: '⚠️ Рынок закрыт (выходные). Последняя свеча: 3875.35 · пт 23:45 (GMT+5)',
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.ok(text.includes('Рынок закрыт (выходные)'), text);
  assert.ok(!text.includes('9999.99'), text);
});
