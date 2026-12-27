// Этап 4 редизайна: Новости (только вид), Календарь событий, COT —
// порядок блоков, запасные тексты, тексты из данных. Только моки.
// Run with: node --test tests/test_info_screens_ui.js
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const STATIC = path.join(__dirname, '../app/static');
const HTML = fs.readFileSync(path.join(STATIC, 'jarvis.html'), 'utf8');
const read = (p) => fs.readFileSync(path.join(STATIC, p), 'utf8');

function boot(screenFile, routes) {
  const w = new JSDOM(HTML, { url: 'http://127.0.0.1:8010/', runScripts: 'outside-only' }).window;
  w.Element.prototype.scrollIntoView = () => {};
  w.eval(read('js/core/dom-helpers.js'));
  const J = w.JARVIS;
  J.menuRequest = (url) => {
    const key = Object.keys(routes).find((k) => url.startsWith(k));
    return Promise.resolve(key ? { ok: true, status: 200, data: routes[key] } : { ok: false, status: 404, data: null });
  };
  J.menuRun = (id, request, render) => request().then((res) => render(res.data));
  w.eval(read(screenFile));
  return { w, J, $: (id) => w.document.getElementById(id) };
}
const settle = () => new Promise((r) => setTimeout(r, 20));
const h2s = (root) => [...root.querySelectorAll('h2')].map((h) => h.textContent.trim());

// ── Разметка экранов ──

test('Новости, Календарь событий, COT — экраны в новом виде, id и data-атрибуты на месте', () => {
  const d = new JSDOM(HTML).window.document;
  for (const id of ['screen-news', 'screen-news-result', 'screen-calendar', 'screen-cot']) {
    assert.ok(d.getElementById(id).classList.contains('clear'), id);
  }
  assert.deepEqual([...d.querySelectorAll('#screen-news [data-action="news"]')].map((b) => b.dataset.hours), ['24', '120', '360', '720']);
  assert.ok(d.querySelector('#screen-news-result [data-back="news"]'));
  for (const id of ['cot-refresh', 'cot-status', 'cot-index-26', 'cot-index-156', 'cot-index-content', 'cot-content', 'calendar-content', 'news-cached-content', 'news-result-content']) {
    assert.ok(d.getElementById(id), id);
  }
});

// ── Календарь событий ──

const EVENTS = { tz_label: 'GMT+5', events: [
  { time: '18:30', currency: 'USD', event: 'ISM Manufacturing PMI', importance: 'High', actual: '55.5', forecast: '54.5', previous: '54.5', impact: 'выше прогноза → давит на золото' },
  { time: '20:00', currency: 'USD', event: 'JOLTS Job Openings', importance: 'Medium', actual: '', forecast: '7.15M', previous: '7.08M', impact: '' },
  { time: '22:00', currency: 'USD', event: 'Crude Oil Inventories', importance: 'Low', actual: null, forecast: '', previous: '-1.2M' },
] };

test('Календарь: «Что дальше» — первое событие без факта; впереди и вышло разделены', async () => {
  const { J, $ } = boot('js/screens/calendar.js', { '/api/calendar/today': EVENTS });
  J.menuCalendar();
  await settle();
  const root = $('calendar-content');
  assert.deepEqual(h2s(root), ['1Что дальше', '2Как читать события', '3Что впереди', '4Что уже вышло']);
  const now = root.querySelector('.now');
  assert.match(now.querySelector('.price').textContent, /^JOLTS Job Openings · 20:00/);
  assert.match(now.querySelector('.say').textContent, /Прогноз 7\.15M · Пред\. 7\.08M\./);
  const cards = root.querySelectorAll('section.q');
  assert.equal(cards[2].querySelector('.ans').textContent, '2 события');
  assert.equal(cards[3].querySelector('.ans').textContent, '1 событие');
  assert.match(cards[3].textContent, /Факт 55\.5 · Прогноз 54\.5 · Пред\. 54\.5/);
  assert.ok(!cards[2].textContent.includes('Факт'));
  assert.equal($('calendar-meta').textContent, 'События на сегодня · время: GMT+5');
  assert.ok(!root.textContent.includes('Реакция золота'));
});

test('Календарь: запасные тексты — событий нет / всё вышло', async () => {
  let ctx = boot('js/screens/calendar.js', { '/api/calendar/today': { tz_label: 'GMT+5', events: [] } });
  ctx.J.menuCalendar();
  await settle();
  assert.match(ctx.$('calendar-content').textContent, /Событий нет/);
  assert.match(ctx.$('calendar-content').textContent, /Сегодня больше событий не ожидается\./);
  ctx = boot('js/screens/calendar.js', { '/api/calendar/today': { tz_label: 'GMT+5', events: [EVENTS.events[0]] } });
  ctx.J.menuCalendar();
  await settle();
  assert.match(ctx.$('calendar-content').textContent, /Все события сегодняшнего календаря уже вышли\./);
});

// ── COT ──

const report = (day, net, change, long, short) => ({ report_date: `2026-10-${day}`, net_position_non_commercial: net,
  net_position_commercial: -200000, change_net_position: change, open_interest: 600000,
  ...(long !== undefined ? { non_commercial_long: long, non_commercial_short: short } : {}) });

test('COT: заголовок по нетто, серия недель, лонги/шорты раздельно — без «сокращают лонги»', async () => {
  // 20→27: лонги 300000→297000 (−3 000), шорты 75500→78600 (+3 100) → нетто −6 100.
  const reports = [report('06', 242200, 6200, 310000, 67800), report('13', 231300, -10900, 305000, 73700),
    report('20', 224500, -6800, 300000, 75500), report('27', 218400, -6100, 297000, 78600)];
  const { J, $, w } = boot('js/screens/cot.js', {
    '/api/cot/history': { reports },
    '/api/cot/latest': { report_date: '2026-10-27', requested_weeks: 26, actual_weeks_used: 26,
      cot_index_non_commercial: 34, cot_index_commercial: 66 },
  });
  J.menuCot();
  await settle();
  const host = $('cot-content');
  assert.deepEqual([...host.children].map((c) => c.className.split(' ').pop()), ['cot-now', 'cot-chart', 'cot-reports']);
  assert.deepEqual(h2s(w.document.getElementById('screen-cot')).map((t) => t[0]).sort(), ['1', '2', '3', '4']);
  const now = host.querySelector('.cot-now');
  const price = now.querySelector('.price').textContent;
  assert.match(price, /^Чистая позиция снижается/);
  assert.match(price, /3-я неделя подряд · отчёт 27\.10\.2026 · нетто -6\s?100 контрактов за неделю/);
  const say = now.querySelector('.say').textContent;
  assert.match(say, /За неделю у крупных спекулянтов: лонги -3\s?000, шорты \+3\s?100 контрактов\./);
  assert.match(say, /Нетто снизилось и из-за закрытия лонгов, и из-за роста шортов\./);
  assert.ok(!/Сокращают лонги|Наращивают лонги|сокращают лонги/i.test(now.textContent), now.textContent);
  assert.match(host.querySelector('.cot-chart .ans').textContent, /С 06\.10\.2026 чистая позиция спекулянтов снизилась на 23\s?800 контрактов\./);
  assert.equal(host.querySelector('.cot-reports .ans').textContent, '3 нед. подряд нетто снижается.');
  assert.equal($('cot-index-content').querySelector('.ans').textContent, 'COT Index спекулянтов 34 — нейтральная зона.');
});

test('COT: нетто снизилось только из-за роста шортов — так и написано', async () => {
  const { J, $ } = boot('js/screens/cot.js', {
    '/api/cot/history': { reports: [report('20', 230000, 2000, 300000, 70000), report('27', 225000, -5000, 300000, 75000)] },
    '/api/cot/latest': { report_date: '2026-10-27', requested_weeks: 26, actual_weeks_used: 26, cot_index_non_commercial: 40, cot_index_commercial: 60 },
  });
  J.menuCot();
  await settle();
  const now = $('cot-content').querySelector('.cot-now');
  assert.match(now.querySelector('.price').textContent, /^Чистая позиция снижается/);
  assert.ok(!now.querySelector('.price').textContent.includes('подряд'));
  assert.match(now.textContent, /лонги 0, шорты \+5\s?000 контрактов\. Нетто снизилось за счёт роста шортов\./);
});

test('COT: без раздельных лонгов/шортов — только факт по нетто', async () => {
  const { J, $ } = boot('js/screens/cot.js', {
    '/api/cot/history': { reports: [report('20', 200000, -5000), report('27', 210000, 10000)] },
    '/api/cot/latest': { report_date: '2026-10-27', requested_weeks: 26, actual_weeks_used: 26, cot_index_non_commercial: 85, cot_index_commercial: 10 },
  });
  J.menuCot();
  await settle();
  const now = $('cot-content').querySelector('.cot-now');
  assert.match(now.querySelector('.price').textContent, /^Чистая позиция растёт/);
  assert.match(now.querySelector('.say').textContent,
    /^Изменение нетто за неделю: \+10\s?000 контрактов\. Раздельных данных по лонгам и шортам в отчёте нет\.$/);
  assert.ok(!/лонги/i.test(now.querySelector('.price').textContent));
  assert.ok(!now.textContent.includes('подряд'));
});

// ── Новости: редакционный дизайн Editorial (.ne-root) ──

test('Новости: редакционная 4-секционная сетка, настроение, драйверы и тег важности по severity', async () => {
  const { J, $ } = boot('js/screens/news.js', { '/api/news/period': {
    selected_count: 2,
    selected_news: [
      { title: 'ISM выше прогноза', severity: 'HIGH', source: 'forexlive', link: 'https://example.com/a',
        market_reaction: { status: 'ok', windows: [{ change_pct: -0.22, hours: 1 }], reaction_type: 'consistent' } },
      { title: 'Центробанки покупают золото', severity: 'MEDIUM', source: 'investing.com' },
    ],
    report: { sentiment: 'BEARISH', cross_asset: { DXY: { status: 'ok', change: 0.4 } }, technical_period: { status: 'unavailable' },
      factors: [{ text: 'Сильный доллар: давление на золото', score: 12 }], positive_factors: ['ЦБ покупают'], negative_factors: ['Сильный ISM'],
      main_reasons: ['Данные США'], general_analysis: 'Сильные данные давят на золото.' },
  } });
  J.menuNews(24);
  await settle();
  const root = $('news-result-content');
  assert.ok(root.querySelector('.ne-root'), 'обёртка .ne-root на месте');
  const eyebrows = [...root.querySelectorAll('.ne-eyebrow')].map((e) => e.textContent.trim());
  assert.deepEqual(eyebrows, [
    'Настроение рынка', 'Контекст рынков', 'Источники',
    'Главные факторы по силе влияния', 'Позитивные факторы', 'Негативные факторы',
    'Основные причины', 'Отобранные новости',
  ]);
  assert.match(root.querySelector('.ne-hero').textContent, /Медвежье/);
  assert.match(root.querySelector('.ne-hero').textContent, /Сильные данные давят на золото\./);
  const tags = [...root.querySelectorAll('.ne-news-row .ne-badge')].map((t) => t.className + ':' + t.textContent);
  assert.deepEqual(tags, ['ne-badge ne-badge-loss mono:HIGH', 'ne-badge ne-badge-accent mono:MEDIUM']);
  assert.match(root.textContent, /Реакция: -0\.22% за 1ч · совпало/);
  assert.ok(root.querySelector('.ne-src-link[href="https://example.com/a"]'), 'кнопка Открыть ↗ на месте');
});
