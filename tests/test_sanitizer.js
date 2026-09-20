const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { JSDOM } = require('jsdom');

function sanitizer() {
  const dom = new JSDOM('', { runScripts: 'outside-only' });
  dom.window.JARVIS = {};
  dom.window.eval(fs.readFileSync('app/static/purify.min.js', 'utf8'));
  dom.window.eval(fs.readFileSync('app/static/js/core/sanitize.js', 'utf8'));
  return dom;
}

test('DOMPurify rejects encoded schemes and executable markup', () => {
  const dom = sanitizer();
  for (const href of ['javascript:alert(1)', 'java\tscript:alert(1)', 'java&#9;script:alert(1)', 'java\nscript:alert(1)', 'data:text/html,test']) {
    const output = dom.window.JARVIS.sanitizeHtml(`<a href="${href}" onclick="alert(1)">link</a><img src=x onerror=alert(1)><svg onload=alert(1)></svg><script>alert(1)</script>`);
    const parsed = new JSDOM(output).window.document;
    assert.equal(parsed.querySelector('a').hasAttribute('href'), false);
    assert.equal(parsed.querySelector('[onclick],img,svg,script'), null);
  }
  dom.window.close();
});

test('DOMPurify preserves safe formatting and https links', () => {
  const dom = sanitizer();
  assert.equal(dom.window.JARVIS.sanitizeHtml('<p><strong>Gold</strong> <a href="https://example.com">report</a></p>'), '<p><strong>Gold</strong> <a href="https://example.com">report</a></p>');
  dom.window.close();
});
