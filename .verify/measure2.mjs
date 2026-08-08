// Focused measurements: radar SVG, recent rows, stats children, calendar weeks.
const expr = String.raw`(() => {
  const out = [];
  const radarSvg = document.querySelector('.w-radar svg');
  if (radarSvg) {
    const r = radarSvg.getBoundingClientRect();
    const cs = getComputedStyle(radarSvg);
    out.push('radar-svg ' + Math.round(r.width) + 'x' + Math.round(r.height) + '@' + Math.round(r.left) + ',' + Math.round(r.top) +
      ' va=' + cs.verticalAlign + ' display=' + cs.display + ' aspect=' + radarSvg.getAttribute('viewBox'));
  }
  const rows = document.querySelectorAll('#dash-recent .trow, #dash-recent tr, #dash-recent .trade-row');
  out.push('recent rows found=' + rows.length);
  const last = rows[rows.length - 1];
  if (last) {
    const lr = last.getBoundingClientRect();
    const w = document.querySelector('.w-recent').getBoundingClientRect();
    out.push('last row bottom=' + Math.round(lr.bottom) + ' widget bottom=' + Math.round(w.bottom) + ' => ' + (lr.bottom <= w.bottom ? 'FITS' : 'CLIPS'));
  }
  const statsItems = document.querySelectorAll('#dash-stats-block .stat, #dash-stats-block .kpi, #dash-stats-block > div');
  out.push('stats children=' + statsItems.length);
  const tbl = document.querySelector('#dash-recent table, #dash-recent .tbl, #dash-recent');
  if (tbl) out.push('recent scrollH=' + tbl.scrollHeight + ' clientH=' + tbl.clientHeight);
  const weeks = document.querySelectorAll('#dash-calendar .week, #dash-calendar [class*=week]');
  out.push('calendar weeks found=' + weeks.length);
  const donut = document.querySelector('.w-donut svg');
  if (donut) { const d = donut.getBoundingClientRect(); out.push('donut-svg ' + Math.round(d.width) + 'x' + Math.round(d.height)); }
  return out.join('\n');
})()`;

const targets = await fetch('http://127.0.0.1:9222/json').then(r => r.json());
const page = targets.find(t => t.type === 'page');
if (!page) { console.error('no page target'); process.exit(1); }
const ws = new WebSocket(page.webSocketDebuggerUrl);
let id = 0; const pending = new Map();
ws.onmessage = ev => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); } };
await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
const send = (method, params) => new Promise(res => { const myId = ++id; pending.set(myId, res); ws.send(JSON.stringify({ id: myId, method, params })); });
const res = await send('Runtime.evaluate', { expression: expr, returnByValue: true });
console.log(res.result?.result?.value ?? JSON.stringify(res.result));
ws.close();
