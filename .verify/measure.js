// Measure dashboard layout
const out = [];
function box(sel) {
  const el = document.querySelector(sel);
  if (!el) return out.push(sel + ": NOT FOUND");
  const r = el.getBoundingClientRect();
  const cs = getComputedStyle(el);
  out.push(sel + " -> " + Math.round(r.width) + "x" + Math.round(r.height) + " at " + Math.round(r.left) + "," + Math.round(r.top) +
    " scrollH=" + el.scrollHeight + " clientH=" + el.clientHeight + " overflow=" + cs.overflow);
}
box("#screen-dashboard");
box(".dash-board");
box(".dash-stats");
box(".w-cum");
box("#dash-cumulative");
box(".w-cal");
box("#dash-calendar");
box(".w-donut");
box(".w-radar");
box("#dash-radar");
box(".w-bt");
box(".w-recent");
box("#dash-recent");
box(".w-stats");
box("#dash-stats-block");
// check for any element overflowing its widget body (clipping)
document.querySelectorAll(".dash-board .widget").forEach(function(w){
  const wr = w.getBoundingClientRect();
  w.querySelectorAll("*").forEach(function(c){
    const cr = c.getBoundingClientRect();
    if (cr.bottom > wr.bottom + 1 && cr.top < wr.bottom && cr.height > 2) {
      out.push("CLIP? " + c.className + " bottom " + Math.round(cr.bottom) + " > widget bottom " + Math.round(wr.bottom));
    }
  });
});
out.push("scrollHeight=" + document.documentElement.scrollHeight + " clientHeight=" + document.documentElement.clientHeight);
console.log(out.join("\n"));
