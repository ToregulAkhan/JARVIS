const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

function element(tag, className = '', textContent = '') {
  return { tag, className, textContent, children: [], style: {},
    appendChild(child) { this.children.push(child); },
    insertBefore(child) { this.children.push(child); },
    set innerHTML(_) { throw new Error('HTML insertion forbidden'); } };
}
function render(data) {
  const root = element('div');
  const J = { MENU_ASSET: 'XAUUSD', resultContainers: { 'news-result': root }, mkEl: element,
    chip: (a,b) => element('span','',a+b), panelCard: () => element('div'), emptyCard: () => element('div'),
    renderInto: (container,child) => container.appendChild(child), menuRequest: () => data,
    menuRun: (id,request,callback) => callback(request()) };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../app/static/js/screens/news.js'),'utf8'), {
    window: {JARVIS:J}, document: {createElement:element, createTextNode:text => element('text','',text)}, sessionStorage: {setItem(){},getItem(){return null;}}
  });
  J.menuNews(24);
  const flatten = el => [el.textContent,...el.children.flatMap(flatten)];
  return flatten(root).join('\n');
}
test('news shows measured context, all headlines and literal untrusted text', () => {
  const news = Array.from({length:8},(_,i) => ({title:`Новость ${i} <img onerror=alert(1)>`,severity:'HIGH',
    market_reaction:{status:'ok',windows:[{change_pct:.8,hours:4}],reaction_type:'consistent',shared_news_count:2}}));
  const output = render({selected_news:news,selected_count:8,report:{cross_asset:{US10Y:{status:'ok',change:-8}},
    technical_period:{status:'unavailable'},factors:[{text:'Фактор',score:17.5}]}});
  for (const text of ['US10Y (Доходн.)', '-8.00 б.п.', '17.5', '+0.80% за 4ч', 'общая для 2', 'Новость 7 <img', 'DXY (Доллар)', 'нет свежих торгов'])
    assert.ok(output.includes(text), text);
});
test('old news response still renders with unavailable reaction', () => {
  const output = render({selected_news:[{title:'Old',severity:'HIGH'}],report:{general_analysis:'Legacy'}});
  assert.ok(output.includes('Legacy'));
  assert.ok(output.includes('Реакция: нет данных'));
});
