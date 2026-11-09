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
    if (trimmed.includes(' — ✅ вышло')) {
      const [head, released] = trimmed.split(' — ');
      assert.ok(text.includes(head.replace(/^\d\d\.\d\d \d\d:\d\d /, '')), 'released title ' + head);
      assert.ok(text.includes(released.replace(/ ForexFactory$/, '')), 'released text');
    } else if (/^\d\d\.\d\d \d\d:\d\d /.test(trimmed)) {
      // Header: the card puts the time in its own column, the date in the day
      // title, and each " · " part (label, countdown) in its own element.
      const [head, ...rest] = trimmed.split(' · ');
      const m = head.match(/^\d\d\.\d\d (\d\d:\d\d) (.*)$/);
      assert.ok(text.includes(m[1]), 'time ' + m[1]);
      assert.ok(text.includes(m[2]), 'title ' + m[2] + '\n' + text);
      for (const part of rest) assert.ok(text.includes(part), 'header part ' + part);
    } else if (trimmed.startsWith('🎯')) {
      // Checked as one element by the «🎯 Все ждут» test below.
      continue;
    } else {
      assert.ok(text.includes(trimmed), 'missing on the card: ' + trimmed + '\n' + text);
    }
  }
  // No old-style verdict tags or crowd lines in preview mode.
  assert.ok(!text.includes('Толпа ждёт'));
  assert.equal(findAll(sb.root, (el) => /tag (red|green)/.test(el.className || '')).length, 0);
});

test('«🎯 Все ждут»: the card shows the Telegram line as its first sub-line, head in bold', () => {
  const sb = sandbox(FIXTURE.now_ms);
  sb.respond(payload(FIXTURE.calendar_impact));
  sb.J.menuAnalysis(true);
  const telegram = FIXTURE.lines.map((l) => l.trim()).filter((l) => l.startsWith('🎯'));
  const upcoming = FIXTURE.calendar_impact.events.filter((e) => !e.released && e.outlook);
  assert.ok(telegram.length >= 4 && telegram.length === upcoming.length);
  const cards = findAll(sb.root, (el) => el.className === 'outlook');
  assert.deepEqual(cards.map((el) => el.children.map((c) => c.textContent).join('')), telegram);
  for (const el of cards) assert.equal(el.children[0].tag, 'b');
  // Directly under the title: the first <small> of its row.
  const names = findAll(sb.root, (el) => el.className === 'nm' && el.children.some((c) => c.className === 'outlook'));
  for (const nm of names) assert.equal(nm.children[0].className, 'outlook');
  // Released events never get one.
  assert.ok(FIXTURE.calendar_impact.events.filter((e) => e.released).every((e) => e.outlook === null));
});

test('released event: no fact/verdict/reaction, a ForexFactory link opening in a new tab', () => {
  const sb = sandbox(FIXTURE.now_ms);
  sb.respond(payload(FIXTURE.calendar_impact));
  sb.J.menuAnalysis(true);
  const text = flatten(sb.root);
  const links = findAll(sb.root, (el) => el.tag === 'a');
  assert.equal(links.length, 1);
  assert.equal(links[0].href, 'https://www.forexfactory.com/calendar');
  assert.equal(links[0].target, '_blank');
  assert.equal(links[0].rel, 'noopener');
  assert.equal(links[0].textContent, 'ForexFactory');
  assert.ok(text.includes('ISM Services PMI'));
  assert.ok(!text.includes('54.5') && !text.includes('Факт ') && !text.includes('Реакция золота'), text);
});

test('whole week released keeps "Все события недели уже вышли."', () => {
  const sb = sandbox(FIXTURE.now_ms);
  const released = FIXTURE.calendar_impact.events.filter((e) => e.released);
  assert.ok(released.length >= 1);
  sb.respond(payload(Object.assign({}, FIXTURE.calendar_impact, { events: released })));
  sb.J.menuAnalysis(true);
  assert.ok(flatten(sb.root).includes('Все события недели уже вышли.'));
});

// CALENDAR_ACTUALS_ENABLED=true (default): the current facts view + «🎯 Все ждут»
// and 📰 previews (tests/fixtures/calendar_facts_sync.json, from
// tests/test_calendar_outlook_facts_mode.py).
const FACTS = JSON.parse(fs.readFileSync(path.join(__dirname, 'fixtures', 'calendar_facts_sync.json'), 'utf8'));

test('facts mode: text renderer shows «🎯» right under the header and the 📰 lines, like Telegram', () => {
  const sb = sandbox(FACTS.now_ms);
  const text = sb.J.calendarImpactText(FACTS.calendar_impact).split('\n');
  const tgOutlook = FACTS.lines.filter((l) => l.trim().startsWith('🎯'));
  const tgNews = FACTS.lines.filter((l) => l.trim().startsWith('📰'));
  assert.ok(tgOutlook.length >= 2 && tgNews.length === 1);
  for (const line of tgOutlook.concat(tgNews)) assert.ok(text.includes(line), 'missing: ' + line + '\n' + text.join('\n'));
  for (const line of tgOutlook) {
    const i = text.indexOf(line);
    assert.ok(text[i - 1].includes('⏳'), 'not right under the header: ' + text[i - 1]);
  }
  assert.ok(text.some((l) => l.includes('Факт 54.5')) && !text.some((l) => l.includes('ForexFactory')));
});

test('facts mode: cards show «🎯» first under the title and the 📰 lines', () => {
  const sb = sandbox(FACTS.now_ms);
  sb.respond(payload(FACTS.calendar_impact));
  sb.J.menuAnalysis(true);
  const cards = findAll(sb.root, (el) => el.className === 'outlook');
  const tgOutlook = FACTS.lines.map((l) => l.trim()).filter((l) => l.startsWith('🎯'));
  assert.deepEqual(cards.map((el) => el.children.map((c) => c.textContent).join('')), tgOutlook);
  const names = findAll(sb.root, (el) => el.className === 'nm' && el.children.some((c) => c.className === 'outlook'));
  for (const nm of names) assert.equal(nm.children[0].className, 'outlook');
  const text = flatten(sb.root);
  for (const line of FACTS.lines.map((l) => l.trim()).filter((l) => l.startsWith('📰'))) assert.ok(text.includes(line), line);
});
