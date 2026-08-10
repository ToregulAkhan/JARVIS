// Connect to headless Chrome CDP and measure the dashboard layout.
const LIST = [
  '#screen-dashboard',
  '.dash-board',
  '.dash-stats',
  '.w-cum', '#dash-cumulative',
  '.w-cal', '#dash-calendar',
  '.w-donut',
  '.w-radar', '#dash-radar', '.radar-score',
  '.w-bt',
  '.w-recent', '#dash-recent',
  '.w-stats', '#dash-stats-block',
];

const expr = `(() => {
  const out = [];
  const box = (sel) => {
    const el = document.querySelector(sel);
    if (!el) return out.push(sel + ': NOT FOUND');
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    out.push(sel + ' ' + Math.round(r.width) + 'x' + Math.round(r.height) + '@' + Math.round(r.left) + ',' + Math.round(r.top) +
      ' scrollH=' + el.scrollHeight + ' clientH=' + el.clientHeight + ' ovf=' + cs.overflow);
  };
  ${LIST.map(s => 'box(' + JSON.stringify(s) + ');').join('\n  ')}
  // any element overflowing its widget body => clipping risk
  document.querySelectorAll('.dash-board .widget').forEach(function(w){
    const wr = w.getBoundingClientRect();
    w.querySelectorAll('*').forEach(function(c){
      const cr = c.getBoundingClientRect();
      if (cr.bottom > wr.bottom + 1 && cr.top < wr.bottom && cr.height > 2) {
        out.push('CLIP? .' + String(c.className).split(' ')[0] + ' bottom ' + Math.round(cr.bottom) + ' > widget bottom ' + Math.round(wr.bottom));
      }
    });
  });
  out.push('page scrollH=' + document.documentElement.scrollHeight + ' clientH=' + document.documentElement.clientHeight);
  // scrollbar check
  const hasHScroll = document.documentElement.scrollWidth > document.documentElement.clientWidth;
  out.push('html h-scrollbar=' + hasHScroll);
  return out.join('\\n');
})()`;

const targets = await fetch('http://127.0.0.1:9222/json').then(r => r.json());
const page = targets.find(t => t.type === 'page');
if (!page) { console.error('no page target'); process.exit(1); }
const ws = new WebSocket(page.webSocketDebuggerUrl);
let id = 0;
const pending = new Map();
ws.onmessage = (ev) => {
  const msg = JSON.parse(ev.data);
  if (msg.id && pending.has(msg.id)) { pending.get(msg.id)(msg); pending.delete(msg.id); }
};
await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
const send = (method, params) => new Promise(res => {
  const myId = ++id;
  pending.set(myId, res);
  ws.send(JSON.stringify({ id: myId, method, params }));
});
// wait a beat for layout/network settle
await new Promise(r => setTimeout(r, 2500));
const res = await send('Runtime.evaluate', { expression: expr, returnByValue: true });
console.log(res.result?.result?.value ?? JSON.stringify(res.result));
ws.close();
