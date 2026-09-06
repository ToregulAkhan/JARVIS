// Run with: node --test tests/test_portfolio_ui.js
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

for (const failedPath of ['/api/portfolio?', '/api/trades?']) {
  test(`portfolio displays and logs API errors from ${failedPath}`, async () => {
    const elements = {
      'pf-error': { style: {}, textContent: '' },
      'pf-loading': { style: {} },
    };
    const requests = [], errors = [];
    const detail = { detail: [{ msg: 'Input should be less than or equal to 3650' }] };
    const J = {
      MENU_ASSET: 'XAUUSD',
      menuRequest(url) {
        requests.push(url);
        return Promise.resolve(url.startsWith(failedPath)
          ? { ok: false, status: 422, data: detail }
          : { ok: true, status: 200, data: { trades: [], has_next: false } });
      },
    };
    vm.runInNewContext(fs.readFileSync(path.join(__dirname,
      '../app/static/js/screens/portfolio.js'), 'utf8'), {
      window: { JARVIS: J },
      document: { getElementById: id => elements[id] || null },
      console: { error: (...args) => errors.push(args) },
    });
    J.menuPortfolio();
    await new Promise(resolve => setImmediate(resolve));
    assert.ok(requests.some(url => url.endsWith('&days=3650')));
    assert.equal(elements['pf-error'].style.display, 'block');
    assert.match(elements['pf-error'].textContent, /422/);
    assert.equal(elements['pf-loading'].style.display, 'none');
    assert.equal(errors[0][2], detail);
  });
}
