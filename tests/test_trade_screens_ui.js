// Этап 5 редизайна: Сделки, Новая сделка, История, Статистика, Анализ
// скриншота, Скриншоты, Похожие ситуации, Пополнить/Снять — новый вид,
// сохранность id/data-атрибутов, порядок блоков. Только моки.
// Run with: node --test tests/test_trade_screens_ui.js
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const STATIC = path.join(__dirname, '../app/static');
const HTML = fs.readFileSync(path.join(STATIC, 'jarvis.html'), 'utf8');
const read = (p) => fs.readFileSync(path.join(STATIC, p), 'utf8');
const doc = () => new JSDOM(HTML).window.document;
const h2s = (d, id) => [...d.querySelectorAll('#' + id + ' h2')].map((h) => h.textContent.trim());

const SCREENS = ['screen-trades', 'screen-trades-new', 'screen-trades-history', 'screen-trades-stats',
  'screen-trades-screenshot', 'screen-screenshots', 'screen-similar', 'screen-portfolio-deposit', 'screen-portfolio-withdraw'];

test('все экраны этапа 5 в новом виде: .clear, шапка с h1, без старых заголовков', () => {
  const d = doc();
  for (const id of SCREENS) {
    const s = d.getElementById(id);
    assert.ok(s.classList.contains('clear'), id);
    assert.ok(s.querySelector(':scope > header.top h1'), id + ' h1');
    assert.ok(!s.querySelector('.page-title, .back-row'), id + ' старая шапка');
  }
});

test('порядок блоков: Сделки 1–3, Новая сделка 1–2, Похожие 1–3, Скриншоты 1–2', () => {
  const d = doc();
  assert.deepEqual(h2s(d, 'screen-trades'), ['1Итог сделок', '2Что сделать', '3Открытые сделки']);
  assert.deepEqual(h2s(d, 'screen-trades-new'), ['1Что за сделка', '2Перед входом проверь']);
  assert.deepEqual(h2s(d, 'screen-similar').map((t) => t.replace(/\s*0$/, '')), ['1Опишите рынок', '2Или загрузите график', '3Что нашлось']);
  assert.deepEqual(h2s(d, 'screen-screenshots'), ['1Сколько сохранено', '2Все скриншоты']);
});

test('навигация и формы сохранены: data-screen, data-back, data-direction, data-pl, data-view, data-nt-icon', () => {
  const d = doc();
  const screens = [...d.querySelectorAll('#screen-trades [data-screen]')].map((b) => b.dataset.screen);
  for (const v of ['trades-new', 'trades-stats', 'trades-history', 'trades-screenshot']) assert.ok(screens.includes(v), v);
  for (const id of ['screen-trades-new', 'screen-trades-history', 'screen-trades-stats', 'screen-trades-screenshot']) {
    assert.ok(d.querySelector('#' + id + ' [data-back="trades"]'), id);
  }
  for (const id of ['screen-portfolio-deposit', 'screen-portfolio-withdraw']) {
    assert.ok(d.querySelector('#' + id + ' [data-back="portfolio"]'), id);
  }
  assert.deepEqual([...d.querySelectorAll('[data-direction]')].map((b) => b.dataset.direction), ['BUY', 'SELL']);
  assert.deepEqual([...d.querySelectorAll('[data-pl]')].map((b) => b.dataset.pl), ['profit', 'loss']);
  assert.deepEqual([...d.querySelectorAll('[data-view]')].map((b) => b.dataset.view), ['grid-lg', 'grid-sm', 'list']);
  assert.ok(d.querySelectorAll('#screen-trades-new [data-nt-icon]').length >= 9);
  // «Добавить скриншот» ведёт на существующий экран анализа (он сохраняет снимок в галерею).
  assert.ok(d.querySelector('#screen-screenshots [data-screen="trades-screenshot"]'));
  assert.equal(d.querySelectorAll('[data-screen="screenshot"]').length, 0);
  // Поля и подписи связаны (доступность).
  for (const id of ['deposit-amount', 'withdraw-amount', 'screenshot-file', 'screenshot-desc']) {
    assert.ok(d.querySelector('label[for="' + id + '"]'), id);
  }
});

test('итог сделок: проценты подписаны «по движению цены»', async () => {
  const w = new JSDOM(HTML, { url: 'http://127.0.0.1:8010/', runScripts: 'outside-only' }).window;
  w.Element.prototype.scrollIntoView = () => {};
  w.eval(read('js/core/dom-helpers.js'));
  const J = w.JARVIS;
  J.menuRequest = (url) => Promise.resolve(url.startsWith('/api/trades/stats')
    ? { ok: true, status: 200, data: { overall: { total_trades: 4, wins: 3, losses: 1, win_rate_pct: 75, avg_rr: 1.7, net_profit_pct: -0.57 } } }
    : { ok: true, status: 200, data: { count: 0, trades: [] } });
  J.menuRun = (id, request, render) => request().then((res) => render(res.data));
  w.eval(read('js/screens/trades.js'));
  J.menuTradesOverview();
  await new Promise((r) => setTimeout(r, 20));
  const strip = w.document.getElementById('trades-summary').textContent;
  assert.match(strip, /Итог, % по движению цены-0\.57%/);
  assert.ok(!strip.includes('Всего прибыль'));
  // Доли прибыльных/убыточных — без знака «+».
  assert.match(strip, /Прибыльных375\.0%/);
  assert.match(strip, /Убыточных125\.0%/);
  assert.ok(!strip.includes('+75.0%') && !strip.includes('+25.0%'), strip);
});

test('мёртвый контейнер #portfolio-content больше не ищется', () => {
  const w = new JSDOM(HTML, { url: 'http://127.0.0.1:8010/', runScripts: 'outside-only' }).window;
  w.eval(read('js/core/dom-helpers.js'));
  assert.ok(!('portfolio' in w.JARVIS.resultContainers));
  assert.ok(!read('js/core/dom-helpers.js').includes('portfolio-content'));
});
