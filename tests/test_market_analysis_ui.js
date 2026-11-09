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
  const meta = element('p');
  const calls = { menuRequest: 0, menuRun: 0 };
  const buttonStates = [];
  const elementsById = { 'analysis-refresh': refreshBtn, 'analysis-meta': meta };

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

  return { J, root, meta, refreshBtn, store, calls, buttonStates, setNextResponse: (d) => { nextResponse = d; } };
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

  assert.ok(text.includes('Какие новости впереди'));
  assert.ok(text.includes('Core PCE Price Index m/m'));
  assert.ok(text.includes('Факт 0.4%'));
  assert.ok(text.includes('плохо для золота'));
  assert.ok(text.includes('инфляция горячее'));
  assert.ok(text.includes('Реакция золота'));
  assert.ok(text.includes('через'));
  assert.ok(text.includes('COT'));
  // cot_summary без change_long/short — только факт по нетто (зеркало format_cot_line_ru).
  assert.ok(text.includes('чистая позиция крупных спекулянтов снизилась на 12 000'), text);
  assert.ok(!text.includes('сократили лонги'), text);
  assert.ok(!text.includes('Новостной риск'));
  assert.ok(!text.includes('Настроение новостей'));
});

test('COT line names what moved when long/short deltas are known (mirrors format_cot_line_ru)', () => {
  const sb = makeSandbox();
  sb.setNextResponse(baseAnalysisPayload({
    calendar_impact: { events: [] },
    cot_summary: { report_date: '2026-10-27', net_position: 150000, change_net_position: -5000,
      change_long: 0, change_short: 5000, direction: 'reducing_longs' },
  }));
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);
  assert.ok(text.includes('крупные спекулянты нарастили шорты: лонги 0, шорты +5 000, нетто -5 000 (отчёт 27.10) → осторожность'), text);
  assert.ok(!text.includes('сократили лонги'), text);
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
  // Время анализа теперь в подписи под заголовком экрана (#analysis-meta).
  assert.ok(sb.meta.textContent.includes('5 мин назад'), sb.meta.textContent);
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

  assert.equal(sb.buttonStates[0], 'Собираю анализ…|true');
  assert.equal(sb.buttonStates[1], 'Обновить|false');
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

  // Тёмная карточка «1 Что сейчас»: ровно одна плашка .closed, без .price.
  const nowCards = findAll(sb.root, (n) => hasClass(n, 'now'));
  assert.equal(nowCards.length, 1, text);
  const banners = findAll(nowCards[0], (n) => hasClass(n, 'closed'));
  assert.equal(banners.length, 1, 'closed market must show exactly one banner in the "now" card');
  const priceNumbers = findAll(nowCards[0], (n) => hasClass(n, 'price'));
  assert.equal(priceNumbers.length, 0, 'closed market must not duplicate a separate price number');

  const idxPriceCard = text.indexOf('Рынок закрыт');
  const idxVerdict = text.indexOf('Что делать');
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
  const idxVerdict = text.indexOf('Что делать');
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

  assert.ok(text.includes('Что может произойти'), text);
  assert.ok(text.includes('Проценты — оценка веса сценария, не статистическая вероятность.'), text);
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

  assert.ok(text.includes('Где важные уровни'), text);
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
  assert.ok(text.includes('цена здесь'), text);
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

test('an upcoming event renders the "Ожидание по прогнозу" line above "Толпа ждёт", hint after it', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({
    calendar_impact: {
      events: [{
        title: 'CPI m/m', country: 'США', currency: 'USD', stars: 3,
        time_utc: '2099-01-01T13:30:00+00:00', time_local: '18:30', date_local: '01.01',
        forecast: '0.3%', previous: '0.1%', actual: '', released: false,
        expectation_lines: ['📌 Ожидание по прогнозу: прогноз 0.3% против пред. 0.1%, ускорение → давление на золото 🔴'],
        pre_hint: 'факт > прогноза → 🔴, < → 🟢',
        crowd_sentiment: { gold_direction: 'DOWN', reason: 'горячая инфляция', materials_count: 3, agree_count: 2 },
      }],
    },
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  const iExp = text.indexOf('📌 Ожидание по прогнозу: прогноз 0.3% против пред. 0.1%');
  const iHint = text.indexOf('факт > прогноза → 🔴, < → 🟢');
  const iCrowd = text.indexOf('Толпа ждёт');
  assert.ok(iExp >= 0 && iHint > iExp && iCrowd > iHint, text);
});

test('a released combo row shows the other members facts right under its own facts', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({
    calendar_impact: {
      events: [{
        title: 'Non-Farm Employment Change + Unemployment Rate + Average Hourly Earnings m/m',
        country: 'США', currency: 'USD', stars: 3,
        time_utc: '2026-11-06T13:30:00+00:00', time_local: '18:30', date_local: '06.11',
        forecast: '63K', previous: '29K', actual: '165K', released: true, available: true,
        verdict_emoji: '🔴', verdict_text: 'выше прогноза', mechanism: null,
        member_facts_line: 'Безработица 4.1% (прогноз 4.2%) · Зарплаты 0.3% (прогноз 0.3%)',
      }],
    },
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  const iOwn = text.indexOf('Факт 165K');
  const iMembers = text.indexOf('Безработица 4.1% (прогноз 4.2%) · Зарплаты 0.3% (прогноз 0.3%)');
  const iVerdict = text.indexOf('плохо для золота');
  assert.ok(iOwn >= 0 && iMembers > iOwn && iVerdict > iMembers, text);
});

test('a manually entered fact is marked "(вручную)"', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({
    calendar_impact: {
      events: [{
        title: 'ISM Services PMI', country: 'США', currency: 'USD', stars: 2,
        time_utc: '2026-11-04T15:00:00+00:00', time_local: '20:00', date_local: '04.11',
        forecast: '50.8', previous: '50.0', actual: '54.5', released: true, available: true,
        actual_source: 'manual', actual_source_title: 'ISM Report On Business, Oct 2026',
        verdict_emoji: '🔴', verdict_text: 'выше прогноза', mechanism: null,
      }],
    },
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  assert.ok(flatten(sb.root).includes('Факт 54.5 (вручную)'), flatten(sb.root));
});

test('a two-star upcoming event renders every expectation line it carries', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({
    calendar_impact: {
      events: [{
        title: 'Average Hourly Earnings m/m + Unemployment Rate', country: 'США', currency: 'USD', stars: 2,
        time_utc: '2099-01-01T13:30:00+00:00', time_local: '18:30', date_local: '01.01',
        forecast: '0.4%', previous: '0.2%', actual: '', released: false,
        expectation_lines: [
          '📌 Ожидание по прогнозу (Average Hourly Earnings m/m): прогноз 0.4% против пред. 0.2%, ускорение → давление на золото 🔴',
          '📌 Ожидание по прогнозу (Unemployment Rate): прогноз 4.3% против пред. 4.1%, рост → поддержка золоту 🟢',
        ],
        pre_hint: 'факт > прогноза → 🔴, < → 🟢',
      }],
    },
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.ok(text.includes('(Average Hourly Earnings m/m): прогноз 0.4%'), text);
  assert.ok(text.includes('(Unemployment Rate): прогноз 4.3%'), text);
});

test('no expectation line when the event carries none', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({
    calendar_impact: {
      events: [{
        title: 'CPI m/m', country: 'США', currency: 'USD', stars: 3,
        time_utc: '2099-01-01T13:30:00+00:00', time_local: '18:30', date_local: '01.01',
        forecast: '0.3%', previous: '', actual: '', released: false,
        expectation_lines: [], pre_hint: 'факт > прогноза → 🔴, < → 🟢',
      }],
    },
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);
  assert.ok(!text.includes('Ожидание по прогнозу'), text);
});

test('a released "в рамках ожиданий" verdict is printed once, not twice', () => {
  const sb = makeSandbox();
  const payload = baseAnalysisPayload({
    calendar_impact: {
      events: [{
        title: 'CPI m/m', country: 'США', currency: 'USD', stars: 3,
        time_utc: '2026-10-28T12:30:00+00:00', time_local: '17:30', date_local: '28.10',
        forecast: '0.3%', previous: '0.2%', actual: '0.31%', released: true,
        verdict_emoji: '⚪', verdict_text: 'в рамках ожиданий', available: true, mechanism: null,
      }],
    },
  });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);
  const count = text.split('в рамках ожиданий').length - 1;
  assert.equal(count, 1, text);
});

// --- Ручные события (app/manual_events.py): только отображение ---

const MIDTERMS = {
  manual: true, title: 'Выборы в Конгресс США (midterms)', stars: 3,
  note: 'Итоги придут ночью и утром 04.11 по Казахстану, время зависит от подсчёта. Возможна повышенная волатильность.',
  date_key: '2026-11-03', date_local: '03.11', past: false,
  verdict_label: 'без вердикта: влияние на золото заранее не определено',
};

function feedEvent(title, dateKey, dateLocal, released, extra) {
  return Object.assign({
    title, country: 'США', currency: 'USD', stars: 2,
    time_utc: released ? '2026-11-02T14:00:00+00:00' : '2099-01-01T14:00:00+00:00',
    time_local: '19:00', date_local: dateLocal, date_key: dateKey,
    forecast: '52.0', previous: '51.0', actual: released ? '55.5' : '', released,
    verdict_emoji: released ? '🔴' : null, verdict_text: released ? 'выше прогноза' : null,
    available: released, mechanism: released ? 'экономика сильнее ожиданий' : null,
    expectation_lines: released ? [] : ['📌 Ожидание по прогнозу: прогноз 52.0 против пред. 51.0, рост → давление на золото 🔴'],
    pre_hint: released ? null : 'факт > прогноза → 🔴, < → 🟢',
  }, extra || {});
}

function findManualRow(root) {
  const rows = [];
  (function walk(el) {
    if (el.className === 'ev' && flatten(el).includes('midterms')) rows.push(el);
    (el.children || []).forEach(walk);
  })(root);
  return rows[0];
}

test('a manual event renders in "Ожидаются" with stars, note and a grey "без вердикта" pill', () => {
  const sb = makeSandbox();
  sb.setNextResponse(baseAnalysisPayload({
    calendar_impact: {
      events: [
        feedEvent('ISM Manufacturing PMI', '2026-11-02', '02.11', true),
        feedEvent('JOLTS Job Openings', '2026-11-03', '03.11', false),
        feedEvent('ISM Services PMI', '2026-11-04', '04.11', false),
      ],
      manual_events: [MIDTERMS],
    },
  }));
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  assert.ok(text.includes('⭐⭐⭐ Выборы в Конгресс США (midterms)'), text);
  assert.ok(text.includes('Итоги придут ночью и утром 04.11 по Казахстану'), text);
  // Порядок проверяем внутри списка событий (.days): крупная фраза блока
  // «Ближайшее — …» над списком тоже упоминает ближайшее событие.
  const days = flatten(findAll(sb.root, (n) => hasClass(n, 'days'))[0]);
  const iLabel = days.indexOf('Ожидаются');
  const iReleased = days.indexOf('ISM Manufacturing PMI');
  const iJolts = days.indexOf('JOLTS Job Openings');
  const iManual = days.indexOf('midterms');
  const iServices = days.indexOf('ISM Services PMI');
  // released first, then "Ожидаются"; same-date feed event stays before the manual one
  assert.ok(iReleased < iLabel && iLabel < iJolts && iJolts < iManual && iManual < iServices, text);

  const row = findManualRow(sb.root);
  assert.ok(row, 'manual .ev row not found');
  const rowText = flatten(row);
  assert.ok(rowText.includes('без вердикта: влияние на золото заранее не определено'), rowText);
  for (const forbidden of ['Прогноз', 'Пред.', 'Факт', 'Ожидание по прогнозу', 'факт >', 'Плохо для золота',
                           'Хорошо для золота', 'Реакция', 'Толпа ждёт', 'через']) {
    assert.ok(!rowText.includes(forbidden), forbidden + ' in ' + rowText);
  }
  let pill = null;
  (function walk(el) {
    if (typeof el.className === 'string' && el.className.indexOf('tag') === 0) pill = el;
    (el.children || []).forEach(walk);
  })(row);
  assert.equal(pill && pill.className, 'tag mute');
});

test('only manual events: the window shows "Ожидаются" + the row, not the "no events" note', () => {
  const sb = makeSandbox();
  sb.setNextResponse(baseAnalysisPayload({ calendar_impact: { events: [], manual_events: [MIDTERMS] } }));
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);
  assert.ok(text.includes('Ожидаются'), text);
  assert.ok(text.includes('midterms'), text);
  assert.ok(!text.includes('Важных событий на этой неделе нет'), text);
});

test('no manual_events key keeps the feed rendering unchanged', () => {
  const sb = makeSandbox();
  sb.setNextResponse(baseAnalysisPayload({
    calendar_impact: { events: [feedEvent('ISM Services PMI', '2026-11-04', '04.11', false)] },
  }));
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);
  assert.ok(text.includes('ISM Services PMI'), text);
  assert.ok(!text.includes('midterms'), text);
});

// ---------------------------------------------------------------------------
// Этап 2 редизайна: блоки макета «Аналитика рынка» — порядок, запасные
// тексты, причины вердикта, границы развилки, ATR. Только отображение.
// ---------------------------------------------------------------------------

function h2Titles(root) {
  return findAll(root, (n) => n.tag === 'h2').map((n) => flatten(n).replace(/\s+/g, ' ').trim());
}

test('blocks render in the mockup order: 1..5, details, charts last', () => {
  const sb = makeSandbox();
  sb.setNextResponse(Object.assign(baseAnalysisPayload({ calendar_impact: { events: [] } }),
    { chart_4h_b64: 'AAAA', chart_d1_b64: 'BBBB' }));
  sb.J.menuAnalysis(true);
  const titles = h2Titles(sb.root);
  assert.deepEqual(titles.slice(0, 5).map((t) => t.split(' ')[0]), ['1', '2', '3', '4', '5'], titles.join(' | '));
  assert.ok(titles[0].includes('Что сейчас с золотом'));
  assert.ok(titles[1].includes('Что делать'));
  assert.ok(titles[2].includes('Где важные уровни'));
  assert.ok(titles[3].includes('Что может произойти'));
  assert.ok(titles[4].includes('Какие новости впереди'));
  assert.ok(titles[5].includes('Графики'));
  const text = flatten(sb.root);
  const iNews = text.indexOf('Какие новости впереди');
  const iDetails = text.indexOf('Подробности для проверки');
  const iCharts = text.indexOf('Графики');
  assert.ok(iNews < iDetails && iDetails < iCharts, text);
  const imgs = findAll(sb.root, (n) => n.tag === 'img');
  assert.equal(imgs.length, 2);
  // Пара «5 Какие новости впереди» | «Подробности» (обе s6), под ней —
  // «Графики» во всю ширину (s12). Правой колонки .side больше нет.
  const grid = sb.root.children[0];
  const kids = grid.children;
  const charts = kids[kids.length - 1];
  const details = kids[kids.length - 2];
  const news = kids[kids.length - 3];
  assert.ok(flatten(news).includes('Какие новости впереди'));
  assert.ok(hasClass(news, 's6'), news.className);
  assert.equal(details.tag, 'details');
  assert.ok(hasClass(details, 'more') && hasClass(details, 's6'), details.className);
  assert.ok(hasClass(charts, 'charts') && hasClass(charts, 's12'), charts.className);
  assert.ok(!findAll(sb.root, (n) => hasClass(n, 'side')).length, 'no right column');
});

test('charts: each chart is its own full-width figure, 4H/1H first then Daily, alt unchanged', () => {
  const sb = makeSandbox();
  sb.setNextResponse(Object.assign(baseAnalysisPayload({ calendar_impact: { events: [] } }),
    { chart_4h_b64: 'AAAA', chart_d1_b64: 'BBBB' }));
  sb.J.menuAnalysis(true);
  const charts = findAll(sb.root, (n) => hasClass(n, 'charts'))[0];
  const grid = findAll(charts, (n) => hasClass(n, 'chart-grid'))[0];
  const figs = grid.children;
  assert.equal(figs.length, 2);
  assert.ok(figs.every((f) => f.tag === 'figure' && hasClass(f, 'chart')));
  assert.deepEqual(figs.map((f) => flatten(f.children[1])), ['График 4H / 1H', 'График Daily']);
  const imgs = figs.map((f) => f.children[0]);
  assert.ok(imgs[0].src.endsWith('AAAA') && imgs[1].src.endsWith('BBBB'));
  assert.ok(imgs[0].alt.endsWith('— График 4H / 1H') && imgs[1].alt.endsWith('— График Daily'),
    imgs.map((i) => i.alt).join(' | '));
});

test('charts CSS: one column, image width 100% / height auto, no fixed sizes', () => {
  const css = fs.readFileSync(path.join(__dirname, '../app/static/css/components/market-analysis.css'), 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, '');
  assert.match(css, /\.charts \.chart-grid \{[^}]*grid-template-columns: minmax\(0, 1fr\)/);
  const img = css.match(/\.charts \.chart img \{([^}]*)\}/)[1];
  assert.match(img, /width: 100%/);
  assert.match(img, /height: auto/);
  assert.doesNotMatch(img, /object-fit|min-height|max-height/);
  assert.doesNotMatch(css, /\.side\b/, 'old right-column rules removed');
  assert.doesNotMatch(css, /chart[^{]*\{[^}]*(min-width|min-height):\s*\d+px/);
});

test('fallback texts when the analysis payload is almost empty', () => {
  const sb = makeSandbox();
  sb.setNextResponse({ analysis: {} });
  assert.doesNotThrow(() => sb.J.menuAnalysis(true));
  const text = flatten(sb.root);
  for (const s of ['Подробный разбор — в блоках ниже.', 'Причины вердикта в ответе анализа не указаны.',
    'Зон рядом с ценой нет', 'Сценарии пока не сформированы', 'Календарь событий недоступен',
    'Новостной риск', 'AI-разбор недоступен.']) {
    assert.ok(text.includes(s), s + ' in ' + text);
  }
  assert.ok(!text.includes('ATR (D1)'), text);
  const h3 = findAll(sb.root, (n) => n.tag === 'h3').map((n) => n.textContent);
  assert.ok(!h3.some((t) => t.startsWith('COT')), h3.join(' | '));
  assert.equal(findAll(sb.root, (n) => n.tag === 'img').length, 0);
});

test('verdict badge drops the leading emoji; reason is the big answer', () => {
  const sb = makeSandbox();
  sb.setNextResponse(baseAnalysisPayload({ verdict_reason: 'Не входить до закрытия за границей.' }));
  sb.J.menuAnalysis(true);
  const badge = findAll(sb.root, (n) => hasClass(n, 'badge'))[0];
  assert.equal(badge.textContent, 'Лучше подождать');
  assert.ok(hasClass(badge, 'warn'));
  const ans = findAll(sb.root, (n) => hasClass(n, 'ans')).map((n) => n.textContent);
  assert.ok(ans.includes('Не входить до закрытия за границей.'), ans.join(' | '));
});

function upcoming(title, stars, msFromNow) {
  return {
    title, country: 'США', currency: 'USD', stars, released: false,
    time_utc: new Date(Date.now() + msFromNow).toISOString(), time_local: '20:00', date_local: '03.11',
    forecast: '7.15M', previous: '7.08M', actual: '',
  };
}

test('reasons list adds the nearest ⭐⭐+ event within 24 hours', () => {
  const sb = makeSandbox();
  sb.setNextResponse(baseAnalysisPayload({
    alignment_text: '2/5 Bearish — weak / divergent',
    premium_discount: 'Discount Zone', momentum_label: 'Weak Bullish',
    calendar_impact: { events: [upcoming('Low impact', 1, 3600e3), upcoming('JOLTS Job Openings', 2, 2 * 3600e3)] },
  }));
  sb.J.menuAnalysis(true);
  const items = findAll(sb.root, (n) => hasClass(n, 'why'))[0].children.map((n) => n.textContent);
  assert.equal(items.length, 3, items.join(' | '));
  assert.ok(items[0].startsWith('Согласованность ТФ: 2/5 медвежье'), items[0]);
  assert.ok(items[1].includes('дисконт') && items[1].includes('импульс бычий (слабый)'), items[1]);
  assert.match(items[2], /^(Сегодня|Завтра) в 20:00 JOLTS Job Openings — возможен резкий ход$/);
});

test('no event reason when the next ⭐⭐+ event is more than 24 hours away or one-star', () => {
  const sb = makeSandbox();
  sb.setNextResponse(baseAnalysisPayload({
    calendar_impact: { events: [upcoming('Far', 3, 30 * 3600e3), upcoming('Small', 1, 3600e3)] },
  }));
  sb.J.menuAnalysis(true);
  assert.ok(!flatten(sb.root).includes('возможен резкий ход'));
});

test('levels: boundaries come from the range scenario', () => {
  const sb = makeSandbox();
  sb.setNextResponse(baseAnalysisPayload({
    price: 3965.16, atr: 70,
    zones: [{ low: 3944.23, high: 3975.83, mid: 3960.03, timeframe: 'Weekly', touches: 2, strength: 'сильная' }],
    scenarios: [
      { name: 'Боковик', probability: 23, bias: 'range', range_low: 3944.23, range_high: 4023.55, trigger: 'внутри' },
      { name: 'Снижение', probability: 49, bias: 'bearish', trigger: 'закрытие ниже 3944.23', target1: 3886.97, target2: 3801.82, invalidation: 4100 },
    ],
  }));
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);
  assert.ok(text.includes('Две границы решают всё: 3944.23 снизу и 4023.55 сверху.'), text);
  assert.match(text, /закрытие выше\s+4023\.55/);
  assert.match(text, /закрытие ниже\s+3944\.23/);
  assert.ok(text.includes('внутри зоны 3944.23–3975.83 · Сильная зона · Неделя · 2 касания'), text);
  assert.ok(text.includes('внутри сильной зоны'), text);
  // лидер — наибольший вес
  const lead = findAll(sb.root, (n) => hasClass(n, 'lead'));
  assert.equal(lead.length, 1);
  assert.ok(flatten(lead[0]).includes('Снижение'));
  assert.ok(text.includes('Больший вес — «Снижение» (49%): закрытие ниже 3944.23.'), text);
});

test('levels: without a range scenario boundaries come from bearish/bullish invalidation', () => {
  const sb = makeSandbox();
  sb.setNextResponse(baseAnalysisPayload({
    price: 3965.16,
    scenarios: [
      { name: 'Снижение', probability: 49, bias: 'bearish', invalidation: 4023.55 },
      { name: 'Рост', probability: 15, bias: 'bullish', invalidation: 3944.23 },
    ],
  }));
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);
  assert.ok(text.includes('Две границы решают всё: 3944.23 снизу и 4023.55 сверху.'), text);
  assert.ok(text.includes('→ бычий сценарий') && text.includes('→ медвежий сценарий'), text);
});

test('levels: boundary rows are hidden when invalidations are not numbers', () => {
  const sb = makeSandbox();
  sb.setNextResponse(baseAnalysisPayload({
    price: 3965.16, atr: 70,
    zones: [{ low: 3988.99, high: 4023.55, mid: 4006.27, timeframe: 'Daily', touches: 1, strength: 'средняя' }],
    scenarios: [{ name: 'Снижение', probability: 60, bias: 'bearish', invalidation: '—' }],
  }));
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);
  assert.ok(!text.includes('Две границы'), text);
  assert.ok(!text.includes('закрытие выше'), text);
  assert.ok(text.includes('Ближайшие зоны выше и ниже цены.'), text);
  assert.ok(text.includes('3988.99–4023.55'), text);
});

test('details show ATR (D1) as the average daily move, without a zone-width line', () => {
  const sb = makeSandbox();
  sb.setNextResponse(baseAnalysisPayload({ atr: 71.43, ai_summary: 'Daily медвежий, импульс 1H бычий.' }));
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);
  assert.ok(text.includes('ATR (D1): 71.43 — средний дневной ход'), text);
  assert.ok(!text.includes('Зона не шире'), text);
  assert.ok(text.includes('Разбор AI'), text);
  assert.ok(text.includes('Daily медвежий, импульс 1H бычий.'), text);
  const details = findAll(sb.root, (n) => n.tag === 'details');
  assert.equal(details.length, 1);
  assert.equal(details[0].open, true);
});

test('header meta shows age, candle time and data source without emoji', () => {
  const sb = makeSandbox();
  sb.setNextResponse(baseAnalysisPayload({ price_time_utc: '02.11 19:45 (GMT+5)', data_source: 'twelvedata' }));
  sb.J.menuAnalysis(true);
  assert.match(sb.meta.textContent, /^Анализ от \d\d:\d\d \(только что\) · по свече 02\.11 19:45 \(GMT\+5\) · Источник: Twelve Data/);
});

test('zone containing the price is shown only in the "цена здесь" row, not in the support/resistance lists', () => {
  const sb = makeSandbox();
  const hereZone = {
    low: 4041.2, high: 4070.0, mid: 4055.6, timeframe: 'Daily', type: 'support',
    touches: 3, tf_confirmations: 1, strength: 'средняя',
  };
  const res = {
    low: 4084.1, high: 4098.87, mid: 4091.49, timeframe: 'Daily', type: 'resistance',
    touches: 3, tf_confirmations: 1, strength: 'средняя',
  };
  const sup = {
    low: 4008.0, high: 4023.55, mid: 4015.78, timeframe: '4H', type: 'support',
    touches: 2, tf_confirmations: 1, strength: 'слабая',
  };
  const payload = baseAnalysisPayload({ price: 4060.0, atr: 73.3, zones: [hereZone, res, sup] });
  sb.setNextResponse(payload);
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);

  const lad = findAll(sb.root, (el) => hasClass(el, 'lad'))[0];
  assert.ok(lad, text);
  const ladText = flatten(lad);
  assert.ok(ladText.includes('цена здесь · внутри зоны 4041.20–4070.00'), ladText);
  // only in the "цена здесь" row — not repeated under «Ниже цены — поддержка»
  assert.equal(ladText.split('4041.20–4070.00').length - 1, 1, ladText);
  assert.ok(ladText.includes('4084.10–4098.87'), ladText);  // other zones still listed
  assert.ok(ladText.includes('4008.00–4023.55'), ladText);
});

test('04.11 14:00: a manual event whose date passed (hide_after not yet) is among past events with "итоги подводятся"', () => {
  const sb = makeSandbox();
  const past = Object.assign({}, MIDTERMS, { past: true, status_label: 'итоги подводятся' });
  sb.setNextResponse(baseAnalysisPayload({
    calendar_impact: {
      events: [
        feedEvent('ISM Manufacturing PMI', '2026-11-02', '02.11', true),
        feedEvent('ISM Services PMI', '2026-11-04', '04.11', false),
      ],
      manual_events: [past],
    },
  }));
  sb.J.menuAnalysis(true);
  const days = flatten(findAll(sb.root, (n) => hasClass(n, 'days'))[0]);
  const iManual = days.indexOf('midterms');
  const iLabel = days.indexOf('Ожидаются');
  assert.ok(iManual >= 0 && iLabel > iManual, days);  // NOT under «Ожидаются»
  assert.ok(days.includes('03.11 · уже вышло'), days);
  const row = findManualRow(sb.root);
  assert.ok(flatten(row).includes('итоги подводятся'), flatten(row));
  // the headline "Ближайшее — …" points at the real upcoming event
  assert.ok(flatten(sb.root).includes('Ближайшее — ISM Services PMI'), flatten(sb.root));
});

test('"цена здесь" row carries the inside zone labels: strength, TF, touches, N TF, flip, OB, FVG, liquidity, ⚠️уязвимая', () => {
  const sb = makeSandbox();
  const hereZone = {
    low: 4041.2, high: 4070.0, mid: 4055.6, timeframe: 'Daily', type: 'support',
    touches: 3, tf_confirmations: 2, retested: true, strength: 'сильная',
  };
  const other = {
    low: 4084.1, high: 4098.87, mid: 4091.49, timeframe: '4H', type: 'resistance',
    touches: 2, tf_confirmations: 1, strength: 'слабая',
  };
  sb.setNextResponse(baseAnalysisPayload({
    price: 4060.0, atr: 73.3,
    zones: [hereZone, other],
    vulnerable_zones: [hereZone],
    reversal_zones: [hereZone],
    bullish_ob: '4045.00-4065.00',
    bullish_fvg: '4050.00-4062.00',
    buy_liquidity: '4055.00',
  }));
  sb.J.menuAnalysis(true);
  const lad = findAll(sb.root, (el) => hasClass(el, 'lad'))[0];
  const here = findAll(lad, (el) => hasClass(el, 'here'))[0];
  assert.ok(here, flatten(lad));
  const hereText = flatten(here);
  for (const part of ['цена здесь · внутри зоны 4041.20–4070.00', 'Сильная зона', 'День', '3 касания',
                      '2 ТФ', 'flip', 'OB', 'FVG', 'ликвидность', '⚠️уязвимая', '🔄']) {
    assert.ok(hereText.includes(part), part + ' missing in ' + hereText);
  }
  // still not duplicated in the lists; the other zone keeps its own labels
  const ladText = flatten(lad);
  assert.equal(ladText.split('4041.20–4070.00').length - 1, 1, ladText);
  assert.ok(ladText.includes('Слабая зона'), ladText);
});

test('«Подробности» end with the server-built timings line, incl. the AI-limit note', () => {
  const sb = makeSandbox();
  const line = 'Анализ собран за 43.1 с: котировки 4.0 с (1w 0.0 · 1d 0.0 · 4h 1.0 · 1h 2.0 · 15m 4.0), ' +
    'AI-резюме 40.0 с, AI-сценарии 12.0 с. AI-разбор не успел, показан базовый текст';
  sb.setNextResponse(baseAnalysisPayload({ timings: { total: 43.1, ai_timed_out: true }, timings_text: line }));
  sb.J.menuAnalysis(true);
  const details = findAll(sb.root, (el) => el.tag === 'details');
  assert.equal(details.length, 1);
  const last = details[0].children[details[0].children.length - 1];
  assert.equal(last.textContent, line);
  assert.ok(hasClass(last, 'timings'));
});

test('no timings line when the server sent none', () => {
  const sb = makeSandbox();
  sb.setNextResponse(baseAnalysisPayload({}));
  sb.J.menuAnalysis(true);
  assert.ok(!flatten(sb.root).includes('Анализ собран за'));
});
