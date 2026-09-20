// Run with: node --test tests/test_trade_history_ui.js
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function renderHistory(trade) {
  const container = {};
  const mkEl = (tag, className = '', textContent = '') => ({
    tag, className, textContent, children: [],
    appendChild(child) { this.children.push(child); },
    setAttribute() {}, addEventListener() {},
  });
  const J = {
    MENU_ASSET: 'XAUUSD', resultContainers: { 'trade-history': container },
    mkEl, trashIcon: () => mkEl('svg'),
    menuRun(key, request, render) { render({ count: 1, trades: [trade] }); },
    renderInto(el, node) { el.node = node; },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,
    '../app/static/js/screens/trades.js'), 'utf8'), { window: { JARVIS: J } });
  J.menuTradeHistory(0);
  return container.node.children[0].children[0];
}

for (const [amount, profit, color] of [[25, true, 'win'], [-12.5, false, 'loss'], [0, true, 'breakeven'], [0, false, 'breakeven']]) {
  test(`history displays ${amount} dollars, is_profit=${profit}, without exit price`, () => {
    const card = renderHistory({
      id: 1, asset: 'XAUUSD', direction: 'SELL', status: 'CLOSED',
      entry_price: 2500, exit_price: null, lot_size: null,
      result_pct: null, result_amount: amount, is_profit: profit, result_kind: color,
      opened_at: '2026-09-09T12:00:00', closed_at: null,
    });
    assert.equal(card.className, `trade-card ${color}`);
    const pnl = card.children[1];
    assert.equal(pnl.children[0].textContent, '—');
    assert.equal(pnl.children[1].textContent,
      `${amount >= 0 ? '+' : ''}${amount.toFixed(2)} $`);
    assert.equal(card.children[0].children[0].children[0].textContent, '#1 SELL');
    assert.equal(card.children[0].children[0].children[1].textContent, 'Закрыта');
    assert.notEqual(card.children[0].children[0].children[2].textContent, '—');
  });
}

test('history still displays percentage and dollar results for existing trades', () => {
  const card = renderHistory({ id: 2, status: 'CLOSED', result_pct: 1.25,
    result_amount: 50, is_profit: true, result_kind: "win" });
  assert.equal(card.children[1].children[0].textContent, '+1.25%');
  assert.equal(card.children[1].children[1].textContent, '+50.00 $');
});

test('open trades keep their open appearance', () => {
  const card = renderHistory({ id: 3, status: 'OPEN', result_amount: null });
  assert.equal(card.className, 'trade-card open');
  assert.equal(card.children[1].children.length, 1);
  assert.equal(card.children[1].children[0].textContent, '—');
});
