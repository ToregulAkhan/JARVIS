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
  // Плитка цифры макета (.stats > div): подпись, значение, пояснение.
  function card(label, value, note, color) {
    var el = mkEl("div", "");
    el.appendChild(mkEl("span", "", label));
    el.appendChild(mkEl("b", "", number(value)));
    el.appendChild(mkEl("small", color || "", note));
    return el;
  }
  // Карточка-вопрос макета: «N  Заголовок» + класс порядка в сетке.
  function qCard(num, title, cls) {
    var sec = mkEl("section", "q " + cls);
    var h = mkEl("h2", "");
    h.appendChild(mkEl("span", "n", String(num)));
    h.appendChild(mkEl("span", "", title));
    sec.appendChild(h);
    return sec;
  }
  // Что изменилось за неделю: лонги и шорты спекулянтов по двум последним
  // отчётам (если в отчётах есть раздельные позиции). Только арифметика.
  function longShortSay(reports, change) {
    var say = mkEl("p", "say", "");
    var latest = reports[reports.length - 1], prev = reports[reports.length - 2];
    var num = function (v) { return typeof v === "number" && isFinite(v); };
    if (prev && num(latest.non_commercial_long) && num(latest.non_commercial_short) &&
        num(prev.non_commercial_long) && num(prev.non_commercial_short)) {
      var dL = latest.non_commercial_long - prev.non_commercial_long;
      var dS = latest.non_commercial_short - prev.non_commercial_short;
      say.appendChild(mkEl("span", "", "За неделю у крупных спекулянтов: "));
      say.appendChild(mkEl("b", "", "лонги " + signed(dL) + ", шорты " + signed(dS)));
      say.appendChild(mkEl("span", "", " контрактов. "));
      var why = "";
      if (change < 0) {
        why = dL < 0 && dS > 0 ? "Нетто снизилось и из-за закрытия лонгов, и из-за роста шортов."
          : dL < 0 ? "Нетто снизилось за счёт сокращения лонгов."
          : dS > 0 ? "Нетто снизилось за счёт роста шортов." : "";
      } else if (change > 0) {
        why = dL > 0 && dS < 0 ? "Нетто выросло и из-за новых лонгов, и из-за закрытия шортов."
          : dL > 0 ? "Нетто выросло за счёт новых лонгов."
          : dS < 0 ? "Нетто выросло за счёт закрытия шортов." : "";
      }
      if (why) say.appendChild(mkEl("span", "", why));
    } else {
      say.textContent = "Изменение нетто за неделю: " + signed(change) +
        " контрактов. Раздельных данных по лонгам и шортам в отчёте нет.";
    }
    return say;
  }

  // Сколько последних отчётов подряд изменение нетто спекулянтов одного знака.
  function changeStreak(reports) {
    var last = reports[reports.length - 1].change_net_position;
    if (last == null || last === 0) return 0;
    var n = 0;
    for (var i = reports.length - 1; i >= 0; i--) {
      var c = reports[i].change_net_position;
      if (c == null || c === 0 || (c > 0) !== (last > 0)) break;
      n++;
    }
    return n;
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
    var cards = mkEl("div", "cot-index-list");
    var answer = mkEl("p", "ans", "");
    host.appendChild(answer);
    ["non_commercial", "commercial"].forEach(function (field, i) {
      var incomplete = data["cot_index_" + field] == null;
      var value = incomplete ? data["cot_index_" + field + "_available"] : data["cot_index_" + field];
      var zone = value == null ? "Нет данных" : value > 80 ? "Около максимума · экстремум" : value < 20 ? "Около минимума · экстремум" : "Нейтральная зона";
      if (i === 0) {
        answer.textContent = value == null ? "COT Index спекулянтов: нет данных."
          : "COT Index спекулянтов " + value.toLocaleString("ru-RU", { maximumFractionDigits: 1 }) + " — " + zone.toLowerCase() + ".";
      }
      var el = mkEl("div", "cot-index-item");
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
    host.appendChild(mkEl("p", "foot", "Индекс на " + date(latest.report_date)));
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
    var widget = qCard(3, "Как менялась позиция", "s6 cot-chart");
    var first = reports[0], latest = reports[reports.length - 1];
    var delta = latest.net_position_non_commercial - first.net_position_non_commercial;
    widget.appendChild(mkEl("p", "ans", reports.length < 2 ? "Пока один отчёт — динамики нет."
      : "С " + date(first.report_date) + " чистая позиция спекулянтов " +
        (delta > 0 ? "выросла на " + number(delta) : delta < 0 ? "снизилась на " + number(-delta) : "не изменилась") +
        (delta ? " контрактов." : ".")));
    widget.appendChild(mkEl("p", "foot", "Чистая позиция по неделям · контракты"));
    var legend = mkEl("div", "cot-legend");
    series.forEach(function (s) {
      // Цвет — только у метки линии; подпись обычным цветом текста (контраст).
      var item = mkEl("span", "", "");
      var swatch = mkEl("i", "cot-swatch", "━");
      swatch.style.color = s.color;
      item.appendChild(swatch);
      item.appendChild(mkEl("span", "", s.label));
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
      var empty = J.emptyCard("", "Отчёты пока не загружены", "В базе пока нет данных CFTC. Для загрузки запустите или перезапустите основной сервис JARVIS вместе с сайтом. Кнопка «Обновить» проверяет сохранённые отчёты.");
      empty.className = ((empty.className || "") + " q s6 cot-now").trim();
      host.appendChild(empty);
      return;
    }
    var latest = reports[reports.length - 1];
    var change = latest.change_net_position;

    // 1 Что делают крупные игроки — только факты. Нетто падает и при закрытии
    // лонгов, и при росте шортов, поэтому заголовок говорит о нетто, а не о лонгах.
    var now = qCard(1, "Что делают крупные игроки", "s6 now cot-now");
    var streak = changeStreak(reports);
    var verdict = change > 0 ? "Чистая позиция растёт" : change < 0 ? "Чистая позиция снижается"
      : change === 0 ? "Чистая позиция не изменилась" : "Нет данных об изменении";
    var big = mkEl("div", "price md", verdict);
    big.appendChild(mkEl("small", "", (streak > 1 ? streak + "-я неделя подряд · " : "") + "отчёт " +
      date(latest.report_date) + " · нетто " + signed(change) + " контрактов за неделю"));
    now.appendChild(big);
    now.appendChild(longShortSay(reports, change));
    host.appendChild(now);

    host.appendChild(renderChart(reports));

    // 4 Последние отчёты — цифры последнего среза + таблица.
    var widget = qCard(4, "Последние отчёты", "s6 cot-reports");
    widget.appendChild(mkEl("p", "ans", streak > 1
      ? streak + " нед. подряд нетто " + (change < 0 ? "снижается" : "растёт") + "."
      : "Данные на " + date(latest.report_date) + "."));
    widget.appendChild(mkEl("p", "foot", "Данные на " + date(latest.report_date) + " · дата среза CFTC, обычно вторник"));
    var stats = mkEl("div", "stats cot-stats");
    stats.appendChild(card("Спекулянты · нетто", latest.net_position_non_commercial,
      "За неделю: " + signed(latest.change_net_position), direction(latest.change_net_position)));
    stats.appendChild(card("Хеджеры · нетто", latest.net_position_commercial, "Длинные минус короткие"));
    stats.appendChild(card("Открытый интерес", latest.open_interest, "Фьючерсные контракты"));
    now.appendChild(stats); // цифры последнего среза — в карточке 1, под выводом
    var wrap = mkEl("div", "cot-table-wrap");
    var table = mkEl("table", "tbl cot-table");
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
