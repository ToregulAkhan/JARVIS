// Этап 3 редизайна: Обзор, Портфель, Календарь P&L — порядок блоков,
// запасные тексты, расчёт лучшего/худшего/среднего дня из days[].
// Только моки: настоящий jarvis.html + dom-helpers.js + экранный скрипт в jsdom.
// Run with: node --test tests/test_money_screens_ui.js
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const STATIC = path.join(__dirname, '../app/static');
const HTML = fs.readFileSync(path.join(STATIC, 'jarvis.html'), 'utf8');
const read = (p) => fs.readFileSync(path.join(STATIC, p), 'utf8');

// routes: { '/api/...prefix': data }; первый совпавший префикс отвечает.
function boot(screenFile, routes) {
  const w = new JSDOM(HTML, { url: 'http://127.0.0.1:8010/', runScripts: 'outside-only' }).window;
  w.eval(read('js/core/dom-helpers.js'));
  const J = w.JARVIS;
  J.MENU_ASSET = J.MENU_ASSET || 'XAUUSD';
  // На сайте эти помощники экспортирует trades.js (грузится раньше экранов).
  J._fmtDate = J._fmtDate || ((s) => String(s || '').slice(0, 10));
  J.fmtDateTime = J.fmtDateTime || ((s) => String(s || ''));
  J.menuRequest = (url) => {
    const key = Object.keys(routes).find((k) => url.startsWith(k));
    return Promise.resolve(key ? { ok: true, status: 200, data: routes[key] } : { ok: false, status: 404, data: null });
  };
  w.eval(read(screenFile));
  return { w, J, $: (id) => w.document.getElementById(id) };
}
const settle = () => new Promise((r) => setTimeout(r, 20));
const h2s = (w, screenId) => [...w.document.querySelectorAll('#' + screenId + ' h2')].map((h) => h.textContent.trim());

const trade = (i, amt, kind, closedAt) => ({
  id: i, status: 'CLOSED', direction: i % 2 ? 'BUY' : 'SELL', asset: 'XAUUSD', lot_size: 0.1,
  entry_price: 4000 + i, exit_price: 4001 + i, result_amount: amt, result_pct: amt / 100,
  result_kind: kind, opened_at: closedAt, closed_at: closedAt,
});

// ── Расчёт сводки месяца ──

test('pnlMonthSummary: сумма, дни в плюсе/минусе/ноль, лучший/худший, среднее', () => {
  const { J } = boot('js/screens/dashboard.js', {});
  const s = J.pnlMonthSummary([
    { date: '2026-10-12', pnl_amount: 412 },
    { date: '2026-10-16', pnl_amount: -268 },
    { date: '2026-10-23', pnl_amount: 0 },
    { date: '2026-10-30', pnl_amount: 175.2 },
    { date: '2026-10-31', pnl_amount: null },
  ]);
  assert.equal(s.total, 319.2);
  assert.equal(s.tradingDays, 4);
  assert.deepEqual([s.plus, s.minus, s.zero], [2, 1, 1]);
  assert.equal(s.best.date, '2026-10-12');
  assert.equal(s.worst.date, '2026-10-16');
  assert.equal(s.avg, 79.8);
});

test('pnlMonthSummary: пустой месяц — нули и без лучшего/худшего', () => {
  const { J } = boot('js/screens/dashboard.js', {});
  const s = J.pnlMonthSummary([]);
  assert.deepEqual([s.total, s.tradingDays, s.plus, s.minus, s.zero], [0, 0, 0, 0, 0]);
  assert.equal(s.best, null);
  assert.equal(s.worst, null);
  assert.equal(s.avg, null);
  assert.equal(J.pnlMonthSummary(undefined).tradingDays, 0);
});

// ── Порядок блоков (разметка) ──

test('порядок блоков: Обзор 1–6, Портфель 1–6, Календарь 1–3', () => {
  const w = new JSDOM(HTML).window;
  assert.deepEqual(h2s(w, 'screen-dashboard'), ['1Как идут дела', '2Главные цифры', '3Как росла прибыль',
    '4Какие дни были', '5Последние сделки', '6Когда торговать лучше', '7Сколько сделок закрыто']);
  assert.deepEqual(h2s(w, 'screen-portfolio'), ['1Сколько на счёте', '2Главные цифры', '3Как менялся капитал',
    '4Статистика торговли', '5Последние сделки', '6Распределение сделок']);
  assert.deepEqual(h2s(w, 'screen-calendar-pnl'), ['1Итог месяца', '2Лучший и худший день', '3Каждый день месяца']);
  for (const id of ['screen-dashboard', 'screen-portfolio', 'screen-calendar-pnl']) {
    assert.ok(w.document.getElementById(id).classList.contains('clear'), id);
  }
  // Действия портфеля на месте и ведут туда же, что раньше.
  const d = w.document;
  assert.ok(d.querySelector('#screen-portfolio [data-screen="portfolio-deposit"]'));
  assert.ok(d.querySelector('#screen-portfolio [data-screen="portfolio-withdraw"]'));
  // Готового экспорта в API нет — кнопка скрыта, id сохранён.
  assert.ok(d.getElementById('pf-export-btn').hidden);
  assert.ok(d.querySelector('#screen-dashboard [data-screen="trades-new"]'));
  // Скрытые «Движение средств» / «Пополнения всего» не выводятся.
  assert.ok(!d.getElementById('screen-portfolio').textContent.includes('Движение средств'));
  assert.ok(d.getElementById('calendar-pnl-content').classList.contains('cal-full'));
});

// ── Обзор ──

test('Обзор: фразы и плитки из данных', async () => {
  const trades = [
    trade(1, 120, 'win', '2026-10-01T10:00:00Z'), trade(2, -40, 'loss', '2026-10-02T10:00:00Z'),
    trade(3, 0, 'breakeven', '2026-10-03T10:00:00Z'), trade(4, 60, 'win', '2026-10-04T10:00:00Z'),
  ];
  const { w, J, $ } = boot('js/screens/dashboard.js', {
    '/api/trades?': { trades, has_next: false },
    '/api/trades/stats': { overall: { total_trades: 4, wins: 2, losses: 1, win_rate_pct: 50, total_profit_pct: 1.8, total_loss_pct: -0.4, avg_rr: 1.7, current_streak: '1W' },
      drawdown: { max_drawdown_pct: 4.2 } },
    '/api/trades/pnl-calendar': { month: '2026-10', days: [{ date: '2026-10-01', pnl_amount: 120, trades_count: 1 },
      { date: '2026-10-02', pnl_amount: -40, trades_count: 1 }, { date: '2026-10-03', pnl_amount: 0, trades_count: 1 }] },
  });
  J.menuDashboard();
  await settle();
  const now = $('dash-now').textContent;
  assert.match(now, /\+\$140\.00/);
  assert.match(now, /2 из 4 сделок в плюсе/);
  assert.match(now, /Profit Factor 4\.50/);
  assert.match(now, /максимальная просадка 4\.20%/);
  assert.equal($('dash-stats').children.length, 4);
  assert.match($('dash-stats').textContent, /Win Rate50\.0%/);
  assert.match($('dash-stats').textContent, /Avg R:R1 : 1\.70/);
  assert.equal($('dash-cum-ans').textContent, 'Итог +$140.00 за 4 сделки.');
  assert.equal($('dash-cal-ans').textContent, '1 день в плюсе, 1 в минусе, 1 в ноль.');
  assert.equal($('dash-recent-ans').textContent, '2 из 4 последних — в плюсе.');
  assert.equal($('dash-time-ans').textContent, 'Нужно минимум 10 закрытых сделок, чтобы сравнить время.');
  assert.equal($('dash-split').textContent, 'Прибыльные2Убыточные1В ноль1');
  assert.ok($('dash-recent').querySelector('table.tbl'));
  assert.ok(!w.document.getElementById('screen-dashboard').textContent.includes('1,455.20'));
});

test('Обзор: без сделок — запасные тексты', async () => {
  const { J, $ } = boot('js/screens/dashboard.js', {
    '/api/trades?': { trades: [], has_next: false },
    '/api/trades/stats': { overall: {}, drawdown: {} },
    '/api/trades/pnl-calendar': { month: '2026-11', days: [] },
  });
  J.menuDashboard();
  await settle();
  assert.match($('dash-now').textContent, /Закрытых сделок пока нет/);
  assert.equal($('dash-cum-ans').textContent, 'Для графика нужно минимум 2 закрытые сделки с суммой в $.');
  assert.equal($('dash-cal-ans').textContent, 'В этом месяце закрытых сделок нет.');
  assert.equal($('dash-recent-ans').textContent, 'Закрытых сделок пока нет.');
  assert.match($('dash-stats').textContent, /Profit Factor—/);
});

// Сделки с заданными UTC-часами: первые 6 в плюсе, остальные 6 в минусе.
async function bestWorst(winHourUtc, lossHourUtc) {
  const trades = [];
  for (let i = 0; i < 12; i++) {
    const hour = i < 6 ? winHourUtc : lossHourUtc;
    trades.push(trade(i, i < 6 ? 50 : -20, i < 6 ? 'win' : 'loss', `2026-10-${String(i + 1).padStart(2, '0')}T${String(hour).padStart(2, '0')}:00:00Z`));
  }
  const ctx = boot('js/screens/dashboard.js', {
    '/api/trades?': { trades, has_next: false },
    '/api/trades/stats': { overall: { total_trades: 12, win_rate_pct: 50 }, drawdown: {} },
    '/api/trades/pnl-calendar': { month: '2026-10', days: [] },
  });
  ctx.J.menuDashboard();
  await settle();
  return ctx.$;
}

test('Обзор: лучшее/худшее время — подписи по Казахстану (GMT+5), блоки считаются в UTC', async () => {
  // 16:00 UTC → блок 15–18 UTC → 20:00–23:00 по Казахстану; 04:00 UTC → 03–06 UTC → 08:00–11:00.
  const $ = await bestWorst(16, 4);
  assert.equal($('dash-time-ans').textContent,
    'Лучше всего — 20:00–23:00, хуже всего — 08:00–11:00 (время Казахстана, GMT+5).');
  const rows = $('dash-besttime').querySelectorAll('.lv');
  assert.equal(rows.length, 2);
  assert.ok(rows[0].classList.contains('sup') && rows[1].classList.contains('res'));
  assert.equal(rows[0].querySelector('.p').textContent, '20:00–23:00');
  assert.equal(rows[1].querySelector('.p').textContent, '08:00–11:00');
  assert.equal(rows[0].querySelector('.d').textContent, '+$300.00');
  assert.equal(rows[1].querySelector('.d').textContent, '−$120.00');
  assert.ok(!$('dash-besttime').textContent.includes('UTC'));
});

test('Обзор: сдвиг на GMT+5 переходит через полночь', async () => {
  // 22:00 UTC → блок 21–24 UTC → 02:00–05:00; 01:00 UTC → блок 00–03 UTC → 05:00–08:00.
  const $ = await bestWorst(22, 1);
  const rows = $('dash-besttime').querySelectorAll('.lv');
  assert.equal(rows[0].querySelector('.p').textContent, '02:00–05:00');
  assert.equal(rows[1].querySelector('.p').textContent, '05:00–08:00');
  // 19:00 UTC → блок 18–21 UTC → 23:00–02:00.
  const $2 = await bestWorst(19, 1);
  assert.equal($2('dash-besttime').querySelector('.lv .p').textContent, '23:00–02:00');
});

test('Обзор: Profit Factor считается в долларах, а не по процентам цены', async () => {
  // Проценты цены дали бы PF 0.70; по долларам 23 / 9 = 2.56.
  const trades = [trade(1, 13, 'win', '2026-10-01T10:00:00Z'), trade(2, 5, 'win', '2026-10-02T10:00:00Z'),
    trade(3, -9, 'loss', '2026-10-03T10:00:00Z'), trade(4, 5, 'win', '2026-10-04T10:00:00Z')];
  const { J, $ } = boot('js/screens/dashboard.js', {
    '/api/trades?': { trades, has_next: false },
    '/api/trades/stats': { overall: { total_trades: 4, wins: 3, losses: 1, win_rate_pct: 75,
      total_profit_pct: 1.32, total_loss_pct: -1.89, net_profit_pct: -0.57 }, drawdown: {} },
    '/api/trades/pnl-calendar': { month: '2026-10', days: [] },
  });
  J.menuDashboard();
  await settle();
  assert.match($('dash-now').textContent, /\+\$14\.00.*3 из 4 сделок в плюсе\. Profit Factor 2\.56/s);
  assert.match($('dash-stats').textContent, /Profit Factor2\.56/);
});

test('Обзор: при Profit Factor < 1 (в долларах) фраза нейтральная, без «в плюсе»', async () => {
  const trades = [trade(1, 10, 'win', '2026-10-01T10:00:00Z'), trade(2, 5, 'win', '2026-10-02T10:00:00Z'),
    trade(3, -20, 'loss', '2026-10-03T10:00:00Z')];
  const { J, $ } = boot('js/screens/dashboard.js', {
    '/api/trades?': { trades, has_next: false },
    '/api/trades/stats': { overall: { total_trades: 3, wins: 2, losses: 1, win_rate_pct: 66.67 }, drawdown: {} },
    '/api/trades/pnl-calendar': { month: '2026-10', days: [] },
  });
  J.menuDashboard();
  await settle();
  const now = $('dash-now').textContent;
  assert.match(now, /−\$5\.00/);
  assert.match(now, /Прибыльных: 2, убыточных: 1 из 3\. Profit Factor 0\.75/);
  assert.ok(!now.includes('в плюсе'), now);
});

test('Profit Factor на Обзоре и Портфеле совпадает на одних и тех же сделках', async () => {
  const trades = [trade(1, 96, 'win', '2026-10-01T10:00:00Z'), trade(2, -60, 'loss', '2026-10-02T10:00:00Z'),
    trade(3, 140, 'win', '2026-10-03T10:00:00Z'), trade(4, -268, 'loss', '2026-10-04T10:00:00Z'),
    trade(5, 0, 'breakeven', '2026-10-05T10:00:00Z'), trade(6, 235, 'win', '2026-10-06T10:00:00Z'),
    { ...trade(7, 50, 'open', '2026-10-07T10:00:00Z'), status: 'OPEN', closed_at: null }];
  const routes = {
    '/api/trades?': { trades, has_next: false },
    '/api/trades/stats': { overall: { total_trades: 6, win_rate_pct: 50, total_profit_pct: 0.4, total_loss_pct: -2.0 },
      drawdown: { start_balance: 10000, return_pct: 1.4, equity_curve: [] } },
    '/api/trades/pnl-calendar': { month: '2026-10', days: [] },
    '/api/portfolio?': { portfolio: {}, balance: { current_balance: 10143 } },
    '/api/trades/open': { count: 1 },
  };
  const dash = boot('js/screens/dashboard.js', routes);
  dash.J.menuDashboard();
  const pf = boot('js/screens/portfolio.js', routes);
  pf.J.menuPortfolio();
  await settle();
  const dashPf = [...dash.$('dash-stats').children].find((t) => t.querySelector('span').textContent === 'Profit Factor').querySelector('b').textContent;
  const keys = [...pf.$('pf-statsblock').querySelectorAll('.sb-k')];
  const pfPf = keys.find((k) => k.textContent === 'Profit Factor').nextElementSibling.textContent;
  assert.equal(dashPf, '1.44'); // (96 + 140 + 235) / (60 + 268) = 471 / 328 = 1.436
  assert.equal(pfPf, dashPf);
  assert.match(pf.$('pf-statsblock').textContent, /по движению цены/);
});

test('Счётчики: неделя с понедельника 00:00 по Казахстану (GMT+5)', () => {
  const { J } = boot('js/screens/dashboard.js', {});
  const at = (iso) => ({ closed_at: iso });
  // Среда 04.11.2026 15:00 по Казахстану.
  const now = Date.parse('2026-11-04T10:00:00Z');
  const closed = [
    at('2026-11-04T05:00:00Z'), // ср 10:00 KZ — сегодня
    at('2026-11-03T18:59:00Z'), // вт 23:59 KZ — неделя, не сегодня
    at('2026-11-01T19:01:00Z'), // пн 00:01 KZ — первый момент недели
    at('2026-11-01T18:59:00Z'), // вс 23:59 KZ — прошлая неделя, но ноябрь
    at('2026-10-31T18:59:00Z'), // сб 31.10 23:59 KZ — октябрь
  ];
  assert.deepEqual({ ...J.countTradesByPeriod(closed, now) }, { today: 1, week: 3, month: 4 });
  // Воскресенье 08.11 15:00 KZ: неделя всё ещё с понедельника 02.11.
  assert.equal(J.countTradesByPeriod(closed, Date.parse('2026-11-08T10:00:00Z')).week, 3);
  // Понедельник 09.11 00:30 KZ: новая неделя — ни одной сделки.
  assert.equal(J.countTradesByPeriod(closed, Date.parse('2026-11-08T19:30:00Z')).week, 0);
});

test('Обзор: карточка «Сколько сделок закрыто» — сегодня / неделя / месяц', async () => {
  const nowIso = new Date().toISOString();
  const { J, $ } = boot('js/screens/dashboard.js', {
    '/api/trades?': { trades: [trade(1, 10, 'win', nowIso), trade(2, -5, 'loss', '2020-01-01T10:00:00Z')], has_next: false },
    '/api/trades/stats': { overall: {}, drawdown: {} },
    '/api/trades/pnl-calendar': { month: '2026-10', days: [] },
  });
  J.menuDashboard();
  await settle();
  assert.equal($('dash-counts').textContent, 'Сегодня1Неделя1Месяц1');
});

// ── Календарь P&L ──

test('Календарь: итог месяца и лучший/худший/средний день из days[]', async () => {
  const { J, $ } = boot('js/screens/dashboard.js', {
    '/api/trades/pnl-calendar': { month: '2026-10', days: [
      { date: '2026-10-12', pnl_amount: 412, trades_count: 2 },
      { date: '2026-10-16', pnl_amount: -268, trades_count: 1 },
      { date: '2026-10-23', pnl_amount: 0, trades_count: 1 },
    ] },
  });
  J.menuCalendarPnl();
  await settle();
  const now = $('calpnl-now').textContent;
  assert.match(now, /\+\$144\.00/);
  assert.match(now, /3 торговых дня/);
  assert.match(now, /1 день в плюсе, 1 в минусе, 1 в ноль\. В среднем \+\$48\.00 за день\./);
  const best = $('calpnl-best');
  assert.equal(best.querySelector('.ans').textContent, 'Лучший день +$412.00, худший −$268.00.');
  const rows = [...best.querySelectorAll('.lv')].map((r) => r.textContent);
  assert.deepEqual(rows, ['пн 12.10лучший день+$412.00', 'пт 16.10худший день−$268.00', 'в среднемза торговый день+$48.00']);
  assert.ok($('calendar-pnl-content').querySelector('.cal-grid'));
});

test('Календарь: месяц без сделок — запасные тексты', async () => {
  const { J, $ } = boot('js/screens/dashboard.js', { '/api/trades/pnl-calendar': { month: '2026-11', days: [] } });
  J.menuCalendarPnl();
  await settle();
  assert.match($('calpnl-now').textContent, /В этом месяце закрытых сделок нет\./);
  assert.match($('calpnl-best').textContent, /Сравнивать пока нечего/);
});

// ── Портфель ──

test('Портфель: баланс, фраза, четыре плитки и график из существующих данных', async () => {
  const trades = [trade(1, 200, 'win', '2026-10-01T10:00:00Z'), trade(2, -50, 'loss', '2026-10-02T10:00:00Z')];
  const { J, $ } = boot('js/screens/portfolio.js', {
    '/api/trades?': { trades, has_next: false },
    '/api/portfolio?': { portfolio: { win_rate_pct: 50 }, balance: { current_balance: 10150 } },
    '/api/trades/stats': { overall: {}, drawdown: { start_balance: 10000, return_pct: 1.5,
      equity_curve: [{ timestamp: '2026-10-01T10:00:00Z', balance: 10200 }, { timestamp: '2026-10-02T10:00:00Z', balance: 10150 }] } },
    '/api/trades/open': { count: 1 },
  });
  J.menuPortfolio();
  await settle();
  const now = $('pf-now').textContent;
  assert.match(now, /\$10150\.00/);
  assert.match(now, /Результат торговли \+\$150\.00, доходность счёта \+1\.50% — по 2 закрытым сделкам\./);
  assert.equal($('pf-stats').children.length, 4);
  assert.match($('pf-stats').textContent, /Сделок2активных: 1/);
  assert.equal($('pf-cum-ans').textContent, 'От $10000.00 до $10150.00.');
  assert.ok($('pf-recent').querySelector('table.tbl'));
  assert.ok(!$('pf-stats').textContent.includes('Пополнения'));
  // Убыток в «Последних сделках» — со знаком минус, прибыль — с плюсом.
  const recent = $('pf-recent').textContent;
  assert.ok(recent.includes('−$50.00'), recent);
  assert.ok(recent.includes('+$200.00'), recent);
});
