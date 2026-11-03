// Синий вариант по макету design/jarvis_blue.html: токены обеих тем,
// сворачиваемое меню (#sb-toggle, localStorage "jarvis-sidebar"),
// подписи пунктов меню, телефонная раскладка, цвета только из токенов.
// Run with: node --test tests/test_blue_ui.js
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const STATIC = path.join(__dirname, '../app/static');
const read = p => fs.readFileSync(path.join(STATIC, p), 'utf8');
const HTML = read('jarvis.html');
const THEME_JS = read('js/core/theme.js');
const SIDEBAR_JS = read('js/core/sidebar.js');
const TOKENS = read('css/tokens.css');

// Значения из макета (блок «Вариант «синий»»). Одно отличие — решение владельца:
// --muted светлой темы #5b6b80 вместо макетного #64748b (контраст ≥ 4.5:1).
const LIGHT = {
  '--bg': '#eceef3', '--panel': '#ffffff', '--soft': '#f3f5f9', '--line': '#e3e7ee',
  '--text': '#0f172a', '--text-2': '#475569', '--muted': '#5b6b80',
  '--ink': '#1b3a8a', '--ink-t': '#ffffff', '--gold': '#1f45b5', '--gold-t': '#ffffff',
  '--gold-soft': '#e4eafb', '--gold-deep': '#1b3a8a', '--red': '#d6363f', '--red-soft': '#fde7e8',
  '--green': '#16a34a', '--green-soft': '#e2f5e8',
};
const DARK = {
  '--bg': '#070c18', '--panel': '#0f172a', '--soft': '#16213a', '--line': '#1f2b45',
  '--text': '#eef2fb', '--text-2': '#b6c0d4', '--muted': '#8592ab',
  '--ink': '#1f3f99', '--ink-t': '#ffffff', '--gold': '#5b82f0', '--gold-t': '#ffffff',
  '--gold-soft': '#1a2a52', '--gold-deep': '#a9bff8', '--red': '#f26b6f', '--red-soft': '#3a1c22',
  '--green': '#4ade80', '--green-soft': '#12301f',
};

// Тело CSS-блока по началу селектора (до закрывающей скобки в начале строки).
function block(css, startsWith) {
  const i = css.indexOf(startsWith);
  assert.ok(i >= 0, `нет блока ${startsWith}`);
  const open = css.indexOf('{', i);
  return css.slice(open + 1, css.indexOf('\n}', open));
}
function vars(body) {
  const out = {};
  for (const m of body.matchAll(/(--[\w-]+):\s*([^;]+);/g)) out[m[1]] = m[2].trim().toLowerCase();
  return out;
}
const TOK = TOKENS.replace(/\r\n/g, '\n');
const lightVars = () => vars(block(TOK, ':root[data-theme="light"]'));
const darkVars = () => vars(block(TOK, ':root,\n:root[data-theme="dark"]'));

function contrast(a, b) {
  const lum = h => {
    const c = [1, 3, 5].map(i => parseInt(h.substr(i, 2), 16) / 255)
      .map(v => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
  };
  const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
}
// var(--x) → значение --x из той же темы.
const val = (v, k) => (v[k].startsWith('var(') ? val(v, v[k].slice(4, -1)) : v[k]);

test('токены светлой темы совпадают с макетом', () => {
  const v = lightVars();
  for (const [k, x] of Object.entries(LIGHT)) assert.equal(v[k], x, `светлая ${k}`);
});

test('токены тёмной темы совпадают с макетом (тёмная — тема по умолчанию)', () => {
  const v = darkVars();
  for (const [k, x] of Object.entries(DARK)) assert.equal(v[k], x, `тёмная ${k}`);
});

test('поправки контраста: текст на фонах ≥ 4.5:1 в обеих темах', () => {
  for (const [name, v] of [['светлая', lightVars()], ['тёмная', darkVars()]]) {
    const pairs = [
      ['--now-accent', '--ink', 'акцент на главной карточке'],
      ['--ink-t', '--ink', 'текст на главной карточке'],
      ['--green-deep', '--green-soft', 'зелёный тег'],
      ['--green-deep', '--panel', 'зелёный текст'],
      ['--red-deep', '--red-soft', 'красный тег'],
      ['--red-deep', '--panel', 'красный текст'],
      ['--gold-deep', '--gold-soft', 'синий тег'],
      ['--gold-t', '--gold-fill', 'бейдж «Что делать»'],
      ['--on-fill', '--green-deep', 'BUY'],
      ['--on-fill', '--red-deep', 'SELL'],
      ['--text-2', '--soft', 'вторичный текст на плитке'],
      ['--muted', '--soft', 'подпись на плитке'],
      ['--muted', '--bg', 'подпись в шапке экрана'],
      ['--muted', '--panel', 'подпись в карточке'],
    ];
    for (const [fg, bg, what] of pairs) {
      const r = contrast(val(v, fg), val(v, bg));
      assert.ok(r >= 4.5, `${name}: ${what} ${fg}/${bg} = ${r.toFixed(2)}`);
    }
  }
});

// Свёрнутое меню зависит от темы (решение владельца).
const SBC_LIGHT = {
  '--sbc-bg': '#dfe7fb', '--sbc-ic': '#33508f', '--sbc-hover': 'rgba(27, 58, 138, .10)',
  '--sbc-act-bg': '#1b3a8a', '--sbc-act-ic': '#ffffff', '--sbc-logo-bg': '#1b3a8a', '--sbc-logo-fg': '#ffffff',
  '--sbc-btn': '#ffffff', '--sbc-btn-line': '#c9d5f3', '--sbc-btn-ic': '#1b3a8a',
};
const SBC_DARK = {
  '--sbc-bg': '#0c1838', '--sbc-ic': 'rgba(255, 255, 255, .72)', '--sbc-hover': 'rgba(255, 255, 255, .10)',
  '--sbc-act-bg': '#5b82f0', '--sbc-act-ic': '#ffffff',
  '--sbc-btn': 'rgba(255, 255, 255, .08)', '--sbc-btn-line': 'rgba(255, 255, 255, .16)', '--sbc-btn-ic': '#ffffff',
};

test('свёрнутое меню: цвета светлой и тёмной темы', () => {
  const l = lightVars(), d = darkVars();
  for (const [k, x] of Object.entries(SBC_LIGHT)) assert.equal(l[k], x, `светлая ${k}`);
  for (const [k, x] of Object.entries(SBC_DARK)) assert.equal(d[k], x, `тёмная ${k}`);
  assert.match(l['--sbc-lines'], /rgba\(27, 58, 138, \.07\)/, 'светлая: линии');
  assert.match(d['--sbc-lines'], /rgba\(255, 255, 255, \.045\)/, 'тёмная: линии');
});

test('свёрнутое меню: значки ≥ 3:1 на фоне, белый значок на активной капсуле ≥ 3:1', () => {
  // Полупрозрачный значок тёмной темы — смешиваем с фоном меню.
  const solid = (c, bg) => {
    const m = c.match(/rgba\((\d+), (\d+), (\d+), ([\d.]+)\)/);
    if (!m) return c;
    const b = [1, 3, 5].map(i => parseInt(bg.substr(i, 2), 16));
    return '#' + [1, 2, 3].map(i => Math.round(+m[i] * +m[4] + b[i - 1] * (1 - +m[4])).toString(16).padStart(2, '0')).join('');
  };
  for (const [name, v] of [['светлая', lightVars()], ['тёмная', darkVars()]]) {
    const bg = val(v, '--sbc-bg');
    assert.ok(contrast(solid(val(v, '--sbc-ic'), bg), bg) >= 3, `${name}: значки на фоне`);
    assert.ok(contrast(val(v, '--sbc-act-ic'), val(v, '--sbc-act-bg')) >= 3, `${name}: белый на капсуле`);
    const btn = solid(val(v, '--sbc-btn'), bg);
    assert.ok(contrast(val(v, '--sbc-btn-ic'), btn) >= 3, `${name}: значок кнопок`);
    assert.ok(contrast(val(v, '--sbc-focus'), bg) >= 3, `${name}: кольцо фокуса`);
  }
});

test('sidebar.css: свёрнутое меню берёт цвета только из токенов --sbc-*', () => {
  const sb = read('css/components/sidebar.css');
  const block = sb.slice(sb.indexOf('@media (min-width: 821px)'));
  const colorDecls = [...block.matchAll(/(?:background(?:-color|-image)?|color|border-color|outline-color):\s*([^;]+);/g)].map(m => m[1].trim());
  assert.ok(colorDecls.length >= 10);
  for (const v of colorDecls) assert.match(v, /^(var\(--sbc-[\w-]+\)|transparent)$/, v);
});

// Страница с инлайн-скриптом из <head> (внешние скрипты вырезаны) + theme.js + sidebar.js.
function page(sidebar) {
  const html = HTML.replace(/<script src="[^"]*"><\/script>/g, '');
  const w = new JSDOM(html, {
    url: 'http://127.0.0.1:8010/', runScripts: 'dangerously',
    beforeParse(win) {
      if (sidebar != null) win.localStorage.setItem('jarvis-sidebar', sidebar);
      win.matchMedia = () => ({ matches: false });
    },
  }).window;
  w.eval(THEME_JS);
  w.eval(SIDEBAR_JS);
  return w;
}
const loaded = w => new Promise(res => (w.document.readyState === 'loading'
  ? w.document.addEventListener('DOMContentLoaded', () => res(w)) : res(w)));

test('состояние меню восстанавливается до отрисовки из localStorage "jarvis-sidebar"', () => {
  // Класс ставит тот же инлайн-скрипт в <head>, что и тему.
  const head = HTML.slice(0, HTML.indexOf('</head>'));
  const inline = head.match(/<script>([\s\S]*?)<\/script>/)[1];
  assert.match(inline, /jarvis-theme/);
  assert.match(inline, /jarvis-sidebar/);
  assert.ok(page('1').document.documentElement.classList.contains('sb-collapsed'));
  assert.ok(!page('0').document.documentElement.classList.contains('sb-collapsed'));
  assert.ok(!page(null).document.documentElement.classList.contains('sb-collapsed'));
});

test('#sb-toggle сворачивает и разворачивает меню, меняет aria-expanded и подписи, сохраняет выбор', async () => {
  const w = await loaded(page(null));
  const d = w.document;
  const btn = d.getElementById('sb-toggle');
  assert.ok(btn, '#sb-toggle есть');
  assert.ok(d.querySelector('#sidebar .sb-head').contains(btn), 'кнопка в шапке меню');
  assert.equal(btn.getAttribute('aria-expanded'), 'true');
  assert.equal(btn.getAttribute('aria-label'), 'Свернуть меню');
  assert.equal(btn.title, 'Свернуть меню');

  btn.click();
  assert.ok(d.documentElement.classList.contains('sb-collapsed'));
  assert.equal(btn.getAttribute('aria-expanded'), 'false');
  assert.equal(btn.getAttribute('aria-label'), 'Развернуть меню');
  assert.equal(btn.title, 'Развернуть меню');
  assert.equal(w.localStorage.getItem('jarvis-sidebar'), '1');

  btn.click();
  assert.ok(!d.documentElement.classList.contains('sb-collapsed'));
  assert.equal(btn.getAttribute('aria-expanded'), 'true');
  assert.equal(btn.getAttribute('aria-label'), 'Свернуть меню');
  assert.equal(w.localStorage.getItem('jarvis-sidebar'), '0');
});

test('после перезагрузки свёрнутого меню кнопка сразу говорит «Развернуть меню»', async () => {
  const w = await loaded(page('1'));
  const btn = w.document.getElementById('sb-toggle');
  assert.equal(btn.getAttribute('aria-expanded'), 'false');
  assert.equal(btn.getAttribute('aria-label'), 'Развернуть меню');
});

test('у каждого пункта меню title и aria-label с названием, текст в .sb-label', () => {
  const d = new JSDOM(HTML).window.document;
  const items = [...d.querySelectorAll('#sidebar .sb-item[data-nav]')];
  assert.equal(items.length, 10);
  for (const it of items) {
    const label = it.querySelector('.sb-label');
    assert.ok(label, `.sb-label у ${it.dataset.nav}`);
    const text = label.textContent.trim();
    assert.equal(it.getAttribute('title'), text);
    assert.equal(it.getAttribute('aria-label'), text);
    assert.ok(label.classList.contains('sb-txt'), 'старый хук .sb-txt сохранён');
  }
  // Кнопка темы: подпись прячется в свёрнутом меню, значок остаётся.
  assert.ok(d.getElementById('theme-toggle-label').classList.contains('sb-label'));
  assert.ok(d.querySelector('#theme-toggle .theme-toggle-dot svg'));
});

test('на ≤820px кнопки сворачивания нет, свёрнутые стили действуют только шире 820px', () => {
  const resp = read('css/responsive.css').replace(/\r\n/g, '\n');
  const m820 = resp.slice(resp.indexOf('@media (max-width: 820px)'));
  assert.match(m820.slice(0, m820.indexOf('\n}')), /\.sb-toggle[^{]*\{\s*display:\s*none/);
  const sb = read('css/components/sidebar.css');
  const mq = sb.indexOf('@media (min-width: 821px)');
  const collapsed = [...sb.matchAll(/html\.sb-collapsed/g)].map(m => m.index);
  assert.ok(mq >= 0 && collapsed.length > 0 && collapsed.every(i => i > mq), 'правила sb-collapsed внутри min-width: 821px');
  assert.match(sb, /prefers-reduced-motion: reduce/);
  assert.match(read('css/layout.css'), /html\.sb-collapsed #content \{ margin-left: var\(--sb-w-collapsed\)/);
});

test('новый #sb-toggle на месте, sidebar.js подключён после theme.js', () => {
  const d = new JSDOM(HTML).window.document;
  for (const id of ['sidebar', 'sb-toggle', 'theme-toggle', 'theme-toggle-label', 'content']) {
    assert.ok(d.getElementById(id), id);
  }
  const srcs = [...d.querySelectorAll('script[src]')].map(s => s.getAttribute('src'));
  const i = name => srcs.findIndex(s => s.includes(name));
  assert.ok(i('core/theme.js') >= 0 && i('core/sidebar.js') > i('core/theme.js'));
});

test('новые цвета только в tokens.css: в стилях синего варианта нет hex-цветов', () => {
  for (const f of ['css/components/clear.css', 'css/components/sidebar.css', 'css/layout.css',
    'css/components/market-analysis.css', 'css/components/money-screens.css',
    'css/components/info-screens.css', 'css/components/trade-screens.css']) {
    const css = read(f).replace(/\/\*[\s\S]*?\*\//g, '').replace(/url\("[^"]*"\)/g, '');
    assert.deepEqual(css.match(/#[0-9a-fA-F]{3,8}\b/g) || [], [], f);
  }
});

test('пара «5 | Подробности»: details в сетке — колонка с бледным логотипом, как у карточек', () => {
  const clear = read('css/components/clear.css');
  assert.match(clear, /\.clear \.grid > details\.more\[open\]:not\(\.s12\),[\s\S]*?\{ display: flex; flex-direction: column; \}/);
  assert.match(clear, /\.clear \.grid > details\.more\[open\]:not\(\.s12\)::after,[\s\S]*?mask:/);
  assert.match(clear, /@media \(max-width: 1100px\)[^}]*\}[^}]*details\.more::after[^}]*display: none/);
});

test('текст на всю ширину карточки: у текстовых блоков нет max-width', () => {
  const clear = read('css/components/clear.css').replace(/\/\*[\s\S]*?\*\//g, '');
  // В правилах .ans/.sub/.say/.why/p нет ограничения ширины…
  for (const m of clear.matchAll(/([^{}]+)\{([^}]*)\}/g)) {
    const sel = m[1], body = m[2];
    if (/\.(ans|sub|say|why)\b|\bp\b/.test(sel) && /max-width\s*:/.test(body)) {
      assert.match(body, /max-width:\s*none/, `max-width у ${sel.trim()}`);
    }
  }
  // …и есть явный сброс, перебивающий старые стили (в т.ч. .ec-text 32ch).
  assert.match(clear, /\.clear \.q \.ans, \.clear \.q \.sub, \.clear \.q \.say, \.clear \.q p, \.clear \.q \.why,\s*\.clear \.mgrid p, \.clear \.empty-card \.ec-text \{ max-width: none; \}/);
  // Во всех стилях экранов редизайна нет ограничений в ch.
  for (const f of ['css/components/clear.css', 'css/components/market-analysis.css', 'css/components/money-screens.css',
    'css/components/info-screens.css', 'css/components/trade-screens.css']) {
    assert.doesNotMatch(read(f), /max-width:\s*\d+(\.\d+)?ch/, f);
  }
});

test('длинный текст и списки — одной колонкой: column-count/columns нигде не используются', () => {
  const files = walk(STATIC).filter(f => /\.(css|html|js)$/.test(f) && !/(purify|marked)\.min\.js$/.test(f));
  const hits = files.filter(f => /column-count|(?<![-\w])columns\s*:|columnCount/.test(fs.readFileSync(f, 'utf8')));
  assert.deepEqual(hits, []);
});

test('главная карточка: линии и свечение из токенов, акцент --now-accent', () => {
  const clear = read('css/components/clear.css');
  assert.match(clear, /\.clear \.now \{[^}]*background-image: var\(--ink-lines\), var\(--ink-glow\)/);
  assert.match(clear, /\.clear \.now \.say b \{ color: var\(--now-accent\)/);
});

function walk(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap(e => {
    if (e.name === '.visual-browser') return [];
    const p = path.join(dir, e.name);
    return e.isDirectory() ? walk(p) : [p];
  });
}

test('в app/static нет цифр макета', () => {
  const files = walk(STATIC).filter(f => /\.(html|css|js)$/.test(f) && !/(purify|marked)\.min\.js$/.test(f));
  for (const needle of ['1,455.20', '12,840', '3965.16']) {
    assert.deepEqual(files.filter(f => fs.readFileSync(f, 'utf8').includes(needle)), [], needle);
  }
});
