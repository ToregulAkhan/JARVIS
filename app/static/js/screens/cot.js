/* Gold COT — native SVG charts, matching the portfolio screen. */
(function (J) {
  "use strict";
  var mkEl = J.mkEl;
  var requestId = 0;
  var indexRequestId = 0;
  var indexLookback = 26;
  var indexButtons = [document.getElementById("cot-index-26"), document.getElementById("cot-index-156")];
  var series = [
    { key: "net_position_non_commercial", label: "Спекулянты (Non-Commercial)", color: "var(--accent-2)" },
    { key: "net_position_commercial", label: "Хеджеры (Commercial)", color: "var(--blue)" }
  ];
  function number(value) { return value == null ? "—" : value.toLocaleString("ru-RU"); }
  function signed(value) { return value == null ? "—" : (value > 0 ? "+" : "") + number(value); }
  function date(value) { return value.split("-").reverse().join("."); }
  function direction(value) { return value > 0 ? "cot-up" : value < 0 ? "cot-down" : ""; }
  function svgNode(tag, attrs, text) {
    var node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    Object.keys(attrs).forEach(function (key) { node.setAttribute(key, attrs[key]); });
    if (text != null) node.textContent = text;
    return node;
  }
  function card(label, value, note, color) {
    var el = mkEl("div", "dash-stat");
    el.appendChild(mkEl("div", "ds-label", label));
    el.appendChild(mkEl("div", "ds-value", number(value)));
    el.appendChild(mkEl("div", "ds-note " + (color || ""), note));
    return el;
  }
  function renderIndex(latest) {
    var host = document.getElementById("cot-index-content");
    host.replaceChildren();
    if (!latest) {
      host.appendChild(mkEl("p", "pf-title-sub", "Для расчёта индекса нужны сохранённые отчёты."));
      return;
    }
    var data = latest;
    if (data.requested_weeks !== indexLookback) throw new Error("COT index missing");
    host.appendChild(mkEl("p", "pf-title-sub", "Индекс на " + date(latest.report_date)));
    var cards = mkEl("div", "dash-stats cot-index-stats");
    ["non_commercial", "commercial"].forEach(function (field, i) {
      var incomplete = data["cot_index_" + field] == null;
      var value = incomplete ? data["cot_index_" + field + "_available"] : data["cot_index_" + field];
      var zone = value == null ? "Нет данных" : value > 80 ? "Около максимума · экстремум" : value < 20 ? "Около минимума · экстремум" : "Нейтральная зона";
      var el = mkEl("div", "dash-stat");
      el.appendChild(mkEl("div", "ds-label", series[i].label));
      el.appendChild(mkEl("div", "ds-value", "COT Index: " + (value == null ? "—" : value.toLocaleString("ru-RU", { maximumFractionDigits: 1 }))));
      el.appendChild(mkEl("div", "ds-note" + (value != null && (value < 20 || value > 80) ? " cot-index-warning" : ""), zone));
      if (value != null) {
        var meter = mkEl("div", "cot-index-meter");
        meter.setAttribute("role", "meter");
        meter.setAttribute("aria-label", "COT Index · " + series[i].label);
        meter.setAttribute("aria-valuemin", "0");
        meter.setAttribute("aria-valuemax", "100");
        meter.setAttribute("aria-valuenow", String(value));
        meter.setAttribute("aria-valuetext", value.toFixed(1) + " из 100 · " + zone);
        var marker = mkEl("span", "cot-index-marker");
        marker.style.left = value + "%";
        meter.appendChild(marker); el.appendChild(meter);
        var labels = mkEl("div", "cot-index-ticks");
        [0, 20, 80, 100].forEach(function (n) {
          var tick = mkEl("span", "", String(n)); tick.style.left = n + "%"; labels.appendChild(tick);
        });
        el.appendChild(labels);
      }
      if (incomplete) {
        el.appendChild(mkEl("p", "cot-index-warning", "Расчёт на основе " + data.actual_weeks_used +
          " недель вместо " + data.requested_weeks + " — недостаточно истории"));
      }
      cards.appendChild(el);
    });
    host.appendChild(cards);
  }
  function loadCotIndex() {
    var current = ++indexRequestId;
    var host = document.getElementById("cot-index-content");
    host.replaceChildren(mkEl("p", "pf-title-sub", "Расчёт индекса…"));
    J.menuRequest("/api/cot/latest?lookback=" + indexLookback).then(function (res) {
      if (current !== indexRequestId) return;
      if (!res.ok) throw new Error("cot index");
      renderIndex(res.data);
    }).catch(function () {
      if (current !== indexRequestId) return;
      host.replaceChildren(mkEl("p", "pf-title-sub", "Не удалось загрузить COT Index. Нажмите «Обновить», чтобы повторить."));
    });
  }
  function renderChart(reports) {
    var widget = mkEl("div", "widget cot-widget");
    widget.appendChild(mkEl("h2", "w-title", "Чистая позиция по неделям · контракты"));
    var legend = mkEl("div", "cot-legend");
    series.forEach(function (s) {
      var item = mkEl("span", "", "━ " + s.label);
      item.style.color = s.color;
      legend.appendChild(item);
    });
    widget.appendChild(legend);
    var values = [0];
    reports.forEach(function (r) { series.forEach(function (s) { values.push(r[s.key]); }); });
    var min = Math.min.apply(null, values), max = Math.max.apply(null, values);
    var pad = (max - min || 2) * 0.1;
    min -= pad; max += pad;
    var first = Date.parse(reports[0].report_date), last = Date.parse(reports[reports.length - 1].report_date);
    function x(r) { return last === first ? 390 : 80 + 620 * (Date.parse(r.report_date) - first) / (last - first); }
    function y(v) { return 230 - 210 * (v - min) / (max - min); }
    var svg = svgNode("svg", { viewBox: "0 0 780 270", role: "img", "aria-label": "Чистые позиции спекулянтов и хеджеров по золоту" });
    [min, 0, max].forEach(function (v) {
      svg.appendChild(svgNode("line", { x1: 80, x2: 700, y1: y(v), y2: y(v), stroke: "var(--border)", "stroke-dasharray": v === 0 ? "4 3" : "none" }));
      svg.appendChild(svgNode("text", { x: 72, y: y(v) + 4, "text-anchor": "end", fill: "var(--muted)", "font-size": 12 }, number(Math.round(v))));
    });
    series.forEach(function (s) {
      svg.appendChild(svgNode("polyline", { points: reports.map(function (r) { return x(r) + "," + y(r[s.key]); }).join(" "), fill: "none", stroke: s.color, "stroke-width": 2 }));
      reports.forEach(function (r) {
        var dot = svgNode("circle", { cx: x(r), cy: y(r[s.key]), r: 3, fill: s.color });
        dot.appendChild(svgNode("title", {}, date(r.report_date) + " · " + s.label + ": " + number(r[s.key])));
        svg.appendChild(dot);
      });
    });
    [reports[0], reports[reports.length - 1]].forEach(function (r, i) {
      if (reports.length === 1 && i === 1) return;
      svg.appendChild(svgNode("text", { x: x(r), y: 255, "text-anchor": "middle", fill: "var(--muted)", "font-size": 12 }, date(r.report_date)));
    });
    widget.appendChild(svg);
    return widget;
  }
  function render(reports) {
    var host = document.getElementById("cot-content");
    host.replaceChildren();
    if (!reports.length) {
      host.appendChild(J.emptyCard("", "Отчёты пока не загружены", "В базе пока нет данных CFTC. Для загрузки запустите или перезапустите основной сервис JARVIS вместе с сайтом. Кнопка «Обновить» проверяет сохранённые отчёты."));
      return;
    }
    var latest = reports[reports.length - 1];
    host.appendChild(mkEl("p", "pf-title-sub", "Данные на " + date(latest.report_date) + " · дата среза CFTC, обычно вторник"));
    var stats = mkEl("div", "dash-stats cot-stats");
    stats.appendChild(card("Спекулянты · чистая позиция", latest.net_position_non_commercial,
      "За неделю: " + signed(latest.change_net_position), direction(latest.change_net_position)));
    stats.appendChild(card("Хеджеры · чистая позиция", latest.net_position_commercial, "Длинные минус короткие позиции"));
    stats.appendChild(card("Открытый интерес", latest.open_interest, "Фьючерсные контракты"));
    host.appendChild(stats);
    host.appendChild(renderChart(reports));
    var widget = mkEl("div", "widget cot-widget");
    widget.appendChild(mkEl("h2", "w-title", "Последние 10 отчётов"));
    var wrap = mkEl("div", "cot-table-wrap");
    var table = mkEl("table", "cot-table");
    var head = mkEl("thead"), header = mkEl("tr");
    ["Дата среза", "Спекулянты · нетто", "Хеджеры · нетто", "Изменение за неделю", "Открытый интерес"].forEach(function (label) {
      var th = mkEl("th", "", label); th.scope = "col"; header.appendChild(th);
    });
    head.appendChild(header); table.appendChild(head);
    var body = mkEl("tbody");
    reports.slice(-10).reverse().forEach(function (r) {
      var tr = mkEl("tr");
      [date(r.report_date), number(r.net_position_non_commercial), number(r.net_position_commercial), signed(r.change_net_position), number(r.open_interest)].forEach(function (v, i) {
        tr.appendChild(mkEl("td", i === 3 ? direction(r.change_net_position) : "", v));
      });
      body.appendChild(tr);
    });
    table.appendChild(body); wrap.appendChild(table); widget.appendChild(wrap); host.appendChild(widget);
  }
  function menuCot() {
    loadCotIndex();
    var current = ++requestId;
    var status = document.getElementById("cot-status");
    status.textContent = "Загрузка отчётов…";
    J.menuRequest("/api/cot/history?weeks=52").then(function (res) {
      if (current !== requestId) return;
      if (!res.ok || !res.data || !Array.isArray(res.data.reports)) throw new Error("cot");
      render(res.data.reports);
      status.textContent = "";
    }).catch(function () {
      if (current === requestId) status.textContent = "Не удалось загрузить отчёты. Повторите запрос.";
    });
  }
  document.getElementById("cot-refresh").addEventListener("click", menuCot);
  indexButtons.forEach(function (button, i) {
    button.addEventListener("click", function () {
      indexLookback = i === 0 ? 26 : 156;
      indexButtons.forEach(function (item, j) {
        item.classList.toggle("primary", i === j);
        item.setAttribute("aria-pressed", String(i === j));
      });
      loadCotIndex();
    });
  });
  Object.assign(J, { menuCot: menuCot });
})(window.JARVIS);
