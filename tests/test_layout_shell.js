// Каркас по макету: сохранность id/data-атрибутов, переключатель темы,
// подключение стилей и отсутствие захардкоженных цифр макета.
// Run with: node --test tests/test_layout_shell.js
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const STATIC = path.join(__dirname, '../app/static');
const HTML = fs.readFileSync(path.join(STATIC, 'jarvis.html'), 'utf8');
const THEME_JS = fs.readFileSync(path.join(STATIC, 'js/core/theme.js'), 'utf8');

// id, на которые опираются JS и тесты (инвентаризация Этапа 0).
const REQUIRED_IDS = [
  'sidebar', 'theme-toggle', 'theme-toggle-label', 'content', 'menu-loading', 'menu-error', 'menu-ok',
  'jarvis-backdrop', 'jarvis-widget', 'jarvis-panel', 'jarvis-fab', 'jarvis-close', 'jw-body', 'jw-orb-wrap',
  'ptt', 'ptt-status', 'user-msg', 'user-text', 'answer', 'error', 'tools', 'text-input', 'text-send',
  'jw-attach-btn', 'jw-attach-file',
  'screen-dashboard', 'dash-date-text', 'dash-loading', 'dash-error', 'dash-stats', 'dash-cumulative',
  'dash-radar', 'dash-recent', 'dash-calendar', 'dash-donut', 'dash-besttime', 'dash-stats-block',
  'screen-news', 'news-cached-content', 'screen-news-result', 'news-result-content',
  'screen-analysis', 'analysis-refresh', 'analysis-content',
  'screen-cot', 'cot-refresh', 'cot-status', 'cot-index-26', 'cot-index-156', 'cot-index-content', 'cot-content',
  'screen-calendar', 'calendar-content',
  'screen-similar', 'sim-desc', 'sim-desc-count', 'sim-submit', 'sim-dropzone', 'sim-file', 'sim-file-preview',
  'sim-count-badge', 'similar-content',
  'screen-portfolio', 'pf-loading', 'pf-error', 'pf-stats', 'pf-cumulative', 'pf-donut-trades', 'pf-donut-assets',
  'pf-best', 'pf-statsblock', 'pf-recent', 'pf-banner',
  'screen-portfolio-deposit', 'deposit-amount', 'deposit-submit', 'deposit-result',
  'screen-portfolio-withdraw', 'withdraw-amount', 'withdraw-submit', 'withdraw-result',
  'screen-trades', 'trades-content', 'trades-summary',
  'screen-trades-new', 'new-trade-form', 'new-trade-direction', 'new-trade-lot', 'new-trade-entry', 'new-trade-exit',
  'new-trade-strategy', 'new-trade-result-amount', 'new-trade-preview', 'new-trade-drop', 'new-trade-pick',
  'new-trade-shot', 'new-trade-shot-preview', 'new-trade-submit', 'new-trade-price', 'new-trade-change',
  'new-trade-price-status', 'new-trade-result',
  'screen-trades-history', 'trade-history-content', 'screen-trades-stats', 'trade-stats-content',
  'screen-trades-screenshot', 'screenshot-file', 'screenshot-file-preview', 'screenshot-desc', 'screenshot-submit',
  'screenshot-result',
  'screen-screenshots', 'shots-stats', 'shots-search-input', 'shots-filter-asset', 'shots-filter-tag', 'shots-sort',
  'shots-view-toggle', 'screenshots-content',
  'screen-calendar-pnl', 'cal-pill-label', 'cal-month-input', 'cal-prev-btn', 'cal-next-btn', 'calendar-pnl-content',
];

const NAV = ['main', 'news', 'analysis', 'calendar', 'similar', 'portfolio', 'trades', 'calendar-pnl', 'screenshots', 'cot'];

const doc = () => new JSDOM(HTML).window.document;

test('все id, на которые опираются JS и тесты, на месте и уникальны', () => {
  const d = doc();
  assert.deepEqual(REQUIRED_IDS.filter(id => !d.getElementById(id)), []);
  const all = [...d.querySelectorAll('[id]')].map(el => el.id);
  assert.deepEqual(all.filter((id, i) => all.indexOf(id) !== i), []);
});

test('меню: 10 пунктов data-nav в прежнем порядке, Обзор активен', () => {
  const d = doc();
  const items = [...d.querySelectorAll('#sidebar .sb-item[data-nav]')];
  assert.deepEqual(items.map(b => b.dataset.nav), NAV);
  assert.ok(items[0].classList.contains('active'));
  assert.equal(d.querySelectorAll('#sidebar .sb-item.active').length, 1);
});

test('data-атрибуты навигации сохранены', () => {
  const d = doc();
  const vals = attr => [...d.querySelectorAll(`[${attr}]`)].map(el => el.getAttribute(attr));
  for (const v of ['trades-new', 'trades-stats', 'trades-history', 'trades-screenshot', 'portfolio-deposit', 'portfolio-withdraw']) {
    assert.ok(vals('data-screen').includes(v), `data-screen=${v}`);
  }
  for (const v of ['news', 'portfolio', 'trades']) assert.ok(vals('data-back').includes(v), `data-back=${v}`);
  assert.deepEqual(vals('data-hours'), ['24', '120', '360', '720']);
  assert.equal(d.querySelectorAll('[data-action="news"]').length, 4);
});

test('переключатель темы: метка внутри кнопки, без emoji', () => {
  const d = doc();
  const btn = d.getElementById('theme-toggle');
  assert.ok(btn.contains(d.getElementById('theme-toggle-label')));
  assert.doesNotMatch(btn.textContent, /[\u{1F300}-\u{1FAFF}☀-➿]/u);
});

// Страница с инлайн-скриптом темы из <head> (внешние скрипты вырезаны) + theme.js.
function themed(saved) {
  const html = HTML.replace(/<script src="[^"]*"><\/script>/g, '');
  const w = new JSDOM(html, {
    url: 'http://127.0.0.1:8010/', runScripts: 'dangerously',
    beforeParse(win) {
      if (saved) win.localStorage.setItem('jarvis-theme', saved);
      win.matchMedia = () => ({ matches: false });
    },
  }).window;
  w.eval(THEME_JS);
  return w;
}
const loaded = w => new Promise(res => (w.document.readyState === 'loading'
  ? w.document.addEventListener('DOMContentLoaded', () => res(w)) : res(w)));

test('тема ставится до отрисовки из localStorage "jarvis-theme"', () => {
  assert.equal(themed('obsidian').document.documentElement.getAttribute('data-theme'), 'obsidian');
  assert.equal(themed('swiss').document.documentElement.getAttribute('data-theme'), 'swiss');
  assert.equal(themed('carbon').document.documentElement.getAttribute('data-theme'), 'carbon');
  assert.equal(themed('light').document.documentElement.getAttribute('data-theme'), 'swiss');
  assert.equal(themed('dark').document.documentElement.getAttribute('data-theme'), 'obsidian');
  assert.equal(themed(null).document.documentElement.getAttribute('data-theme'), 'obsidian');
});

test('клик по переключателям меняет все 3 темы (obsidian/swiss/carbon) и сохраняет выбор', async () => {
  const w = await loaded(themed('obsidian'));
  const d = w.document;
  const swissBtn = d.querySelector('.theme-btn[data-theme-set="swiss"]');
  const carbonBtn = d.querySelector('.theme-btn[data-theme-set="carbon"]');
  const obsidianBtn = d.querySelector('.theme-btn[data-theme-set="obsidian"]');
  assert.ok(swissBtn && carbonBtn && obsidianBtn, 'все 3 кнопки тем на месте');

  swissBtn.click();
  assert.equal(d.documentElement.getAttribute('data-theme'), 'swiss');
  assert.equal(w.localStorage.getItem('jarvis-theme'), 'swiss');
  assert.equal(d.getElementById('theme-toggle-label').textContent, 'Светлая тема');
  assert.equal(d.getElementById('theme-toggle').getAttribute('aria-pressed'), 'true');

  carbonBtn.click();
  assert.equal(d.documentElement.getAttribute('data-theme'), 'carbon');
  assert.equal(w.localStorage.getItem('jarvis-theme'), 'carbon');

  obsidianBtn.click();
  assert.equal(d.documentElement.getAttribute('data-theme'), 'obsidian');
  assert.equal(w.localStorage.getItem('jarvis-theme'), 'obsidian');

  // Legacy #theme-toggle тоже циклически переключает темы
  d.getElementById('theme-toggle').click();
  assert.equal(d.documentElement.getAttribute('data-theme'), 'swiss');
});

test('плавающий верхний док: 5 главных разделов, подвкладки, 3 темы и кнопка JARVIS', () => {
  const d = doc();
  assert.ok(d.querySelector('.ambient-mesh .blob-1'), 'фоновый ambient-mesh');
  const mainTabs = [...d.querySelectorAll('#top-dock .pill-tab[data-dock-group]')];
  assert.equal(mainTabs.length, 5);
  assert.ok(d.getElementById('dock-subnav'), 'панель подвкладок');
  assert.ok(d.getElementById('dock-jarvis-btn'), 'кнопка открытия JARVIS в доке');
  assert.ok(d.getElementById('screen-bot-v2'), 'экран Бот v2');
});

test('стили: tokens → base → layout → clear → redesign-glass, шрифты Inter + JetBrains Mono', () => {
  const hrefs = [...doc().querySelectorAll('link[rel="stylesheet"]')].map(l => l.getAttribute('href'));
  const idx = name => hrefs.findIndex(h => h.includes(name));
  assert.ok(idx('family=Outfit') >= 0, 'Outfit подключён');
  assert.ok(idx('family=Inter') >= 0, 'Inter подключён');
  assert.ok(idx('JetBrains+Mono') >= 0, 'JetBrains Mono подключён');
  assert.ok(idx('tokens.css') < idx('base.css'));
  assert.ok(idx('base.css') < idx('layout.css'));
  assert.ok(idx('layout.css') < idx('components/clear.css'));
  assert.ok(idx('redesign-glass.css?v=20261227m') > idx('components/trade-screens.css'));
  assert.equal(idx('refinement.css'), -1);
  const tokens = fs.readFileSync(path.join(STATIC, 'css/tokens.css'), 'utf8');
  assert.match(tokens, /--font:\s*"Outfit",[^;]*system-ui/);
  const light = tokens.split(':root[data-theme="light"]')[1];
  const dark = tokens.split(':root[data-theme="light"]')[0];
  for (const t of ['--bg', '--panel', '--soft', '--line', '--ink', '--gold', '--gold-soft', '--red-soft', '--green-soft']) {
    assert.match(light, new RegExp(`${t}:`), `светлая тема: ${t}`);
    assert.match(dark, new RegExp(`${t}:`), `тёмная тема: ${t}`);
  }
});

test('компоненты clear.css работают только внутри .clear', () => {
  const css = fs.readFileSync(path.join(STATIC, 'css/components/clear.css'), 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, '').replace(/@media[^{]*\{/g, '');
  const selectors = [...css.matchAll(/([^{}]+)\{/g)].flatMap(m => m[1].split(',')).map(s => s.trim()).filter(Boolean);
  assert.deepEqual(selectors.filter(s => !s.startsWith('.clear')), []);
});

function walk(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap(e => {
    if (e.name === '.visual-browser') return [];
    const p = path.join(dir, e.name);
    return e.isDirectory() ? walk(p) : [p];
  });
}

test('в app/static нет захардкоженных цифр из макета', () => {
  const files = walk(STATIC).filter(f => /\.(html|css|js)$/.test(f) && !/(purify|marked)\.min\.js$/.test(f));
  for (const needle of ['1,455.20', '12,840', '3965.16']) {
    assert.deepEqual(files.filter(f => fs.readFileSync(f, 'utf8').includes(needle)), [], needle);
  }
});

test('redesign-glass.css: скрывает [hidden] подвкладки и дублирующий #jarvis-fab', () => {
  const glass = fs.readFileSync(path.join(STATIC, 'css/redesign-glass.css'), 'utf8');
  assert.match(glass, /\.dock-subnav-bar\s+\[hidden\][\s\S]*?display:\s*none\s*!important/);
  assert.match(glass, /\.pill-tabs\[hidden\][\s\S]*?display:\s*none\s*!important/);
  assert.match(glass, /#jarvis-fab\s*\{[\s\S]*?display:\s*none\s*!important/);
  const d = doc();
  assert.ok(d.getElementById('dock-jarvis-btn'), '#dock-jarvis-btn на месте');
  assert.ok(d.getElementById('jarvis-fab'), '#jarvis-fab сохранён в DOM');
  assert.match(glass, /\.clear\s+\.q\s+h2\s+\.n\s*\{[\s\S]*?display:\s*none\s*!important/);
  assert.match(glass, /invert\(0\.92\)\s+hue-rotate\(180deg\)/);
  const tradesSections = [...d.querySelectorAll('#screen-trades > .grid > section.q')];
  assert.deepEqual(tradesSections.map(s => s.className), ['q s12', 'q s6', 'q s6']);
  assert.ok(d.getElementById('hist-filter-tabs'), 'капсульные фильтры #hist-filter-tabs на месте');
  assert.match(glass, /\.glass-ribbon\s*\{/);
  assert.match(glass, /\.duel-bar\s*\{/);
  assert.ok(d.querySelector('#jarvis-panel .jw-emblem'), 'эмблема J в шапке #jarvis-panel');
  assert.ok(d.querySelector('#ptt .orb-core'), 'живая голосовая сфера .orb-core в #ptt');
  assert.equal(d.querySelectorAll('#jarvis-panel .jw-prompt-card').length, 4, '4 карточки быстрого старта 2x2');
  assert.match(glass, /#jarvis-panel\s+\.jw-chips[\s\S]*?flex-wrap:\s*nowrap\s*!important/);
  assert.match(glass, /\.ne-bento\s*\{/);
  assert.match(glass, /\.ne-span-8\s*\{/);
  assert.match(glass, /\.ne-drivers-grid\s*\{/);
  assert.match(glass, /\.ae-bento\s*\{/);
  assert.match(glass, /\.ae-tf-ribbon\s*\{/);
  assert.match(glass, /\.ae-seg-tabs\s*\{/);
  assert.match(glass, /\.sk-shimmer\s*\{/);
  assert.match(glass, /prefers-reduced-motion:\s*reduce/);
});
