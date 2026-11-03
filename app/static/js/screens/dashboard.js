/* ============================================================
 * js/dashboard.js
 * Дашборд «Обзор»: сводка, кумулятивный график, donut, radar, P&L-календарь,
последние сделки, статистика; полноразмерный P&L-календарь.
 * ============================================================
 * Модуль Фазы 1: выделен из jarvis.html без изменения поведения.
 * Паттерн: (function (J) { ... })(window.JARVIS); импорты —
 * алиасы из J, экспорты — Object.assign(J, {...}).
 */
(function (J) {
  "use strict";

  /* --- импорты из других модулей --- */
  var MENU_ASSET = J.MENU_ASSET;
  var formatStreak = J.formatStreak;
  var mkEl = J.mkEl;
  var emptyCard = J.emptyCard;
  var money = J.money;
  var pct = J.pct;
  var cls = J.cls;
  var _fmtDate = J._fmtDate;
  var menuRequest = J.menuRequest;

  /* ===== тело модуля (перенесено 1:1 из jarvis.html) ===== */



  // ════════════════════════════════════════════════════════════════════════

  // Дашборд «Обзор» + полноразмерный P&L-календарь

  // ════════════════════════════════════════════════════════════════════════



  // Загрузить ВСЕ сделки (пагинация до 20 страниц по 100) — дашборду нужен

  // полный журнал: кумулятивная кривая, серия, распределение по часам и т.д.

  // Лимит — защита от бесконечного цикла на огромных журналах.

  function fetchAllTrades() {
    var all = [];
    var page = 0;
    function next() {
      return menuRequest("/api/trades?asset=" + encodeURIComponent(MENU_ASSET) + "&page=" + page + "&limit=100")
        .then(function (res) {
          if (!res.ok || !res.data) return all;
          var trades = res.data.trades || [];
          for (var i = 0; i < trades.length; i++) all.push(trades[i]);
          if (res.data.has_next && page < 19) { page++; return next(); }
          return all;
        });
    }
    return next();
  }



  // ── Разметка макета (design/jarvis_all_pages.html): только вид ──

  function setText(id, text) {
    var el = document.getElementById(id);
    if (el) el.textContent = text;
    return el;
  }

  // Сумма в долларах со знаком: +$1,234.50 / −$80.00 / $0.00.
  function fmtUsd(v) {
    v = Number(v) || 0;
    return (v > 0 ? "+" : v < 0 ? "−" : "") + "$" + money(Math.abs(v));
  }

  // Абзац с выделенными кусками: parts — строки или {b: "жирный кусок"}.
  function richP(clsName, parts) {
    var p = mkEl("p", clsName);
    parts.forEach(function (x) {
      if (x === null || x === undefined || x === "") return;
      if (typeof x === "string") p.appendChild(document.createTextNode(x));
      else p.appendChild(mkEl("b", null, x.b));
    });
    return p;
  }

  // Крупное число тёмной карточки с подписью.
  function bigPrice(value, small) {
    var el = mkEl("div", "price", value);
    if (small) el.appendChild(mkEl("small", null, small));
    return el;
  }

  // Строка «уровня» (.lv): метка · пояснение · значение справа.
  function lvRow(rowCls, p, w, d, dCls) {
    var row = mkEl("div", "lv" + (rowCls ? " " + rowCls : ""));
    row.appendChild(mkEl("span", "p", p));
    row.appendChild(mkEl("span", "w", w));
    row.appendChild(mkEl("span", "d" + (dCls ? " " + dCls : ""), d));
    return row;
  }

  // Плитка цифры (.stats > div): подпись, крупное значение, пояснение.
  function statTile(label, value, small, valueCls) {
    var t = mkEl("div");
    t.appendChild(mkEl("span", null, label));
    t.appendChild(mkEl("b", valueCls || null, value));
    if (small) t.appendChild(mkEl("small", null, small));
    return t;
  }

  var WEEKDAY_SHORT = ["вс", "пн", "вт", "ср", "чт", "пт", "сб"];

  // "2026-10-12" → "пн 12.10" (дата как есть, без сдвига пояса).
  function dayLabel(dateStr) {
    var p = String(dateStr || "").split("-");
    if (p.length !== 3) return String(dateStr || "—");
    var wd = new Date(Date.UTC(+p[0], +p[1] - 1, +p[2])).getUTCDay();
    return WEEKDAY_SHORT[wd] + " " + p[2] + "." + p[1];
  }

  // Сводка месяца по days[] из /api/trades/pnl-calendar — только арифметика
  // над реальными данными: сумма, дни в плюсе/минусе/ноль, лучший/худший
  // день, среднее за торговый день (дни без сделок в days[] не приходят).
  function pnlMonthSummary(days) {
    var rows = (days || []).filter(function (d) {
      return d && d.pnl_amount !== null && d.pnl_amount !== undefined && isFinite(d.pnl_amount);
    });
    var s = { total: 0, tradingDays: rows.length, plus: 0, minus: 0, zero: 0, best: null, worst: null, avg: null };
    rows.forEach(function (d) {
      var v = Number(d.pnl_amount);
      s.total += v;
      if (v > 0) s.plus++; else if (v < 0) s.minus++; else s.zero++;
      if (!s.best || v > Number(s.best.pnl_amount)) s.best = d;
      if (!s.worst || v < Number(s.worst.pnl_amount)) s.worst = d;
    });
    s.total = Math.round(s.total * 100) / 100;
    if (rows.length) s.avg = Math.round(s.total / rows.length * 100) / 100;
    return s;
  }

  function daysPhrase(s) {
    return s.plus + " " + plural(s.plus, "день", "дня", "дней") + " в плюсе, " +
      s.minus + " в минусе, " + s.zero + " в ноль";
  }

  // Закрытые сделки с непустым closed_at — единый источник для виджетов.

  function closedTrades(all) {
    var out = [];
    for (var i = 0; i < all.length; i++) {
      var t = all[i];
      if (t.status === "CLOSED" && t.closed_at) out.push(t);
    }
    return out;
  }



  function sumAmounts(trades) {
    var s = 0;
    for (var i = 0; i < trades.length; i++) {
      var a = trades[i].result_amount;
      if (a !== null && a !== undefined && isFinite(a)) s += Number(a);
    }
    return s;
  }



  // Текущая серия побед/поражений (по последним закрытым сделкам).

  function computeStreak(closed) {
    var sorted = closed.slice().sort(function (a, b) {
      return new Date(a.closed_at) - new Date(b.closed_at);
    });
    if (!sorted.length) return "—";
    var last = sorted[sorted.length - 1];
    var win = last.result_kind === "win";
    var count = 0;
    for (var i = sorted.length - 1; i >= 0; i--) {
      var t = sorted[i];
      var w = t.result_kind === "win";
      if (w === win) count++; else break;
    }
    return count + (win ? "W" : "L");
  }



  // ── SVG: линейный график кумулятивной прибыли (золото на тёмном) ──

  function renderCumulativeChart(container, closed) {
    var withAmt = closed.filter(function (t) {
      return t.result_amount !== null && t.result_amount !== undefined && isFinite(t.result_amount);
    });
    if (withAmt.length < 2) {
      container.appendChild(emptyCard("📈", "Недостаточно данных для этого графика",
        "Нужно минимум 2 закрытые сделки с суммой результата в $."));
      return;
    }
    var sorted = withAmt.slice().sort(function (a, b) { return new Date(a.closed_at) - new Date(b.closed_at); });
    var cum = [], run = 0, i;
    for (i = 0; i < sorted.length; i++) { run += Number(sorted[i].result_amount); cum.push(run); }

    var W = 560, H = 150, PAD = 8;
    var min = Math.min.apply(null, cum), max = Math.max.apply(null, cum);
    var span = (max - min) || 1;
    var n = cum.length;
    function x(i) { return n <= 1 ? PAD : PAD + (W - 2 * PAD) * i / (n - 1); }
    function y(v) { return H - PAD - (H - 2 * PAD) * (v - min) / span; }

    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("class", "chart-svg");
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    svg.setAttribute("preserveAspectRatio", "none");

    var area = document.createElementNS(ns, "polygon");
    var pts = ""; for (i = 0; i < n; i++) pts += x(i).toFixed(1) + "," + y(cum[i]).toFixed(1) + " ";
    area.setAttribute("points", PAD + "," + (H - PAD) + " " + pts + (W - PAD) + "," + (H - PAD));
    // Цвет — через CSS-класс, а не через атрибут: в SVG-атрибутах var() не работает.
    area.setAttribute("class", "chart-area");
    svg.appendChild(area);

    var line = document.createElementNS(ns, "polyline");
    line.setAttribute("points", pts.trim());
    line.setAttribute("fill", "none");
    line.setAttribute("class", "chart-line");
    line.setAttribute("stroke-width", "2");
    svg.appendChild(line);

    // Последнее значение — подпись сверху справа.
    var last = cum[cum.length - 1];
    var sum = mkEl("div", "chart-line-sum " + cls(last), (last >= 0 ? "+" : "") + last.toFixed(2) + " $");
    container.appendChild(sum);
    container.appendChild(svg);
  }



  // ── SVG: donut «распределение сделок» (win/loss) ──

  function renderDonut(container, wins, losses) {
    var total = wins + losses;
    if (total < 2) {
      container.appendChild(emptyCard("🍩", "Недостаточно данных для этого графика",
        "Нужно минимум 2 закрытые сделки."));
      return;
    }
    var R = 40, C = 2 * Math.PI * R, sw = 14;
    var winFrac = wins / total;
    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    // Размер задаёт CSS (в дашборде «один экран» — по высоте виджета);
    // viewBox сохраняет пропорции, поэтому width/height в атрибутах не нужны.
    svg.setAttribute("viewBox", "0 0 120 120");
    // Размер задаёт CSS (.dash-board .donut-wrap svg). Инлайн width больше
    // не ставим: фолбэк-размер был мёртв — график живёт только на дашборде.
    var g = document.createElementNS(ns, "g");
    g.setAttribute("transform", "translate(60,60) rotate(-90)");

    var track = document.createElementNS(ns, "circle");
    track.setAttribute("r", String(R)); track.setAttribute("fill", "none");
    track.setAttribute("stroke", "rgba(139,148,158,.25)"); track.setAttribute("stroke-width", String(sw));
    g.appendChild(track);

    // Убыточная часть — красной дугой на весь круг (её перекрывает зелёная
    // дуга прибыльных). Так убытки всегда видно красным, а не серым фоном.
    if (losses > 0) {
      var loss = document.createElementNS(ns, "circle");
      loss.setAttribute("r", String(R)); loss.setAttribute("fill", "none");
      loss.setAttribute("class", "donut-loss"); loss.setAttribute("stroke-width", String(sw));
      g.appendChild(loss);
    }

    if (wins > 0) {
      var win = document.createElementNS(ns, "circle");
      win.setAttribute("r", String(R)); win.setAttribute("fill", "none");
      win.setAttribute("class", "donut-win"); win.setAttribute("stroke-width", String(sw));
      win.setAttribute("stroke-dasharray", (winFrac * C).toFixed(1) + " " + (C * (1 - winFrac)).toFixed(1));
      win.setAttribute("stroke-linecap", "round");
      g.appendChild(win);
    }
    svg.appendChild(g);

    var wrap = mkEl("div", "donut-wrap");
    wrap.appendChild(svg);
    var legend = mkEl("div", "legend");
    var wr = mkEl("div", "lg-win");
    wr.appendChild(document.createTextNode("✅ Прибыльные: "));
    wr.appendChild(mkEl("b", null, String(wins)));
    var lr = mkEl("div", "lg-loss");
    lr.appendChild(document.createTextNode("❌ Убыточные: "));
    lr.appendChild(mkEl("b", null, String(losses)));
    legend.appendChild(wr); legend.appendChild(lr);
    legend.appendChild(mkEl("div", null, "Win-rate: " + (total ? (winFrac * 100).toFixed(1) : "0") + "%"));
    wrap.appendChild(legend);
    container.appendChild(wrap);
  }



  // ── SVG: radar «Оценка трейдера» (только оси с реальными метриками) ──

  // Оси: Win Rate, Profit Factor, Avg R:R, Max Drawdown. Значения нормируются

  // в 0–100: WR — как есть (%); PF — min(pf/2*100, 100); RR — min(rr/3*100, 100);

  // Drawdown — max(0, 100 − dd*2) (меньше просадка = лучше). Прочерк/пропуск

  // осей, для которых нет данных (Recovery Factor, consistency и т.п.), —

  // сознательно не добавляем: в журнале их никто не считает.

  function renderRadar(container, axes) {
    // axes: [{label, value (0-100), source}]
    // ВАЖНО: оси с value === null НЕ выбрасываем из фигуры — иначе, когда
    // в статистике нет avg_rr, из 4 осей остаётся 3 и радар вырождается в
    // перекошенный треугольник. Такие оси рисуем как полноценный луч со
    // значением 0 и помечаем подпись «(нет данных)», чтобы пустой угол
    // читался как отсутствие метрики, а не как плохой результат.
    var withData = axes.filter(function (a) {
      return a.value !== null && a.value !== undefined && isFinite(a.value);
    });
    if (withData.length < 3) {
      container.appendChild(emptyCard("🕸", "Недостаточно данных для этого графика",
        "Нужно минимум 3 метрики с данными."));
      return;
    }

    var n = axes.length;
    // Геометрия: R — радиус фигуры, PAD — поле под подписи осей со всех сторон.
    // Подпись рисуется на R+LBL от центра, ей нужно ещё ~половина ширины
    // текста; 58px хватает под самую длинную («Profit Factor»).
    var R = 68, LBL = 16, PAD = 82;
    var CX = R + PAD, CY = R + PAD;
    var SIZE = (R + PAD) * 2;

    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    // Размер — из CSS (виджет в сетке дашборда), пропорции держит viewBox.
    svg.setAttribute("viewBox", "0 0 " + SIZE + " " + SIZE);
    // Размер задаёт CSS (.dash-board > .w-radar svg). Инлайн width больше
    // не ставим: фолбэк-размер был мёртв — график живёт только на дашборде.

    // Углы: ровно 360/n между осями, первая ось строго вверх (-90°).
    function ang(i) { return -Math.PI / 2 + 2 * Math.PI * i / n; }
    function px(i, r) { return CX + r * Math.cos(ang(i)); }
    function py(i, r) { return CY + r * Math.sin(ang(i)); }
    function pt(i, r) { return px(i, r).toFixed(1) + "," + py(i, r).toFixed(1); }

    // Сетка (25/50/75/100) + лучи осей
    [25, 50, 75, 100].forEach(function (lvl) {
      var p = document.createElementNS(ns, "polygon");
      var str = ""; for (var i = 0; i < n; i++) str += pt(i, R * lvl / 100) + " ";
      p.setAttribute("points", str.trim());
      p.setAttribute("fill", "none");
      p.setAttribute("stroke", lvl === 100 ? "rgba(139,148,158,.35)" : "rgba(139,148,158,.18)");
      svg.appendChild(p);
    });
    for (var i = 0; i < n; i++) {
      var l = document.createElementNS(ns, "line");
      l.setAttribute("x1", CX); l.setAttribute("y1", CY);
      l.setAttribute("x2", px(i, R).toFixed(1)); l.setAttribute("y2", py(i, R).toFixed(1));
      l.setAttribute("stroke", "rgba(139,148,158,.2)");
      svg.appendChild(l);
    }

    function norm(a) {
      if (a.value === null || a.value === undefined || !isFinite(a.value)) return 0;
      return Math.max(0, Math.min(100, a.value));
    }

    // Полигон значений — по всем n осям (без данных = 0)
    var poly = document.createElementNS(ns, "polygon");
    var pstr = ""; for (var j = 0; j < n; j++) pstr += pt(j, R * norm(axes[j]) / 100) + " ";
    poly.setAttribute("points", pstr.trim());
    poly.setAttribute("class", "radar-poly"); poly.setAttribute("stroke-width", "2");
    poly.setAttribute("stroke-linejoin", "round");
    svg.appendChild(poly);

    // Точки на вершинах — видно, где именно проходит значение
    for (var d = 0; d < n; d++) {
      var dot = document.createElementNS(ns, "circle");
      dot.setAttribute("cx", px(d, R * norm(axes[d]) / 100).toFixed(1));
      dot.setAttribute("cy", py(d, R * norm(axes[d]) / 100).toFixed(1));
      dot.setAttribute("r", "2.5");
      dot.setAttribute("class", "radar-dot");
      svg.appendChild(dot);
    }

    // Подписи осей: якорь и вертикальный сдвиг зависят от положения оси,
    // иначе текст справа/слева наезжает на фигуру, а нижний — на линии.
    for (var k = 0; k < n; k++) {
      var cosv = Math.cos(ang(k)), sinv = Math.sin(ang(k));
      var t = document.createElementNS(ns, "text");
      t.setAttribute("x", px(k, R + LBL).toFixed(1));
      t.setAttribute("y", py(k, R + LBL).toFixed(1));
      t.setAttribute("text-anchor", Math.abs(cosv) < 0.3 ? "middle" : (cosv > 0 ? "start" : "end"));
      // dominant-baseline поддержан не везде — сдвигаем через dy в em.
      t.setAttribute("dy", sinv > 0.3 ? "0.9em" : (sinv < -0.3 ? "-0.35em" : "0.32em"));
      t.setAttribute("font-size", "10");
      t.setAttribute("fill", "#8b949e");
      var hasVal = axes[k].value !== null && axes[k].value !== undefined && isFinite(axes[k].value);
      t.textContent = hasVal ? axes[k].label : axes[k].label + " —";
      if (!hasVal) t.setAttribute("opacity", ".55");
      svg.appendChild(t);
    }
    // «Общий балл» — среднее нормализованных 0–100 значений по осям, у
    // которых есть данные (оси без данных в среднее не входят).
    var sum = 0;
    for (var s = 0; s < withData.length; s++) sum += Math.max(0, Math.min(100, withData[s].value));
    var score = Math.round(sum / withData.length);
    var foot = mkEl("div", "radar-score");
    foot.appendChild(mkEl("span", "rs-label", "Общий балл"));
    foot.appendChild(mkEl("b", "rs-value " + (score >= 60 ? "pos" : (score >= 40 ? "" : "neg")), String(score)));
    foot.appendChild(mkEl("span", "rs-note",
      "среднее по " + withData.length + " из " + n + " метрик (0–100)"));
    var note = mkEl("div", "radar-explainer");

    var insight = mkEl("div", "radar-insight");
    insight.appendChild(foot);
    insight.appendChild(note);
    var layout = mkEl("div", "radar-layout");
    layout.appendChild(svg);
    layout.appendChild(insight);
    container.appendChild(layout);
  }



  // ── P&L-календарь: месяц (Пн–Вс) + недельная сводка ──

  // data — ответ /api/trades/pnl-calendar; daysMap — по дате "YYYY-MM-DD".

  function renderPnlCalendar(container, data, onMonthChange) {
    container.innerHTML = "";
    var full = container.classList.contains("cal-full"); // полноразмерный экран «Календарь» — заголовок/навигация во внешнем тулбаре
    var daysMap = {};
    (data.days || []).forEach(function (d) { daysMap[d.date] = d; });

    var monthStart = new Date(data.month + "-01T00:00:00");
    if (isNaN(monthStart.getTime())) { container.appendChild(mkEl("div", "w-empty", "Некорректный месяц.")); return; }
    var y = monthStart.getFullYear(), m = monthStart.getMonth();
    var firstDay = new Date(y, m, 1).getDay();        // 0=Вс … 6=Сб
    var offset = (firstDay === 0) ? 6 : firstDay - 1; // сдвиг до Пн
    var daysInMonth = new Date(y, m + 1, 0).getDate();

    var prevB, nextB;
    if (full) {
      // На полном экране заголовок месяца и ‹ › живут в page-head (jarvis.html);
      // здесь только обновляем их текст/значение и переподвешиваем обработчики.
      var pillLabel = document.getElementById("cal-pill-label");
      var monthInput = document.getElementById("cal-month-input");
      if (pillLabel) pillLabel.textContent = monthName(m) + " " + y;
      if (monthInput) {
        monthInput.value = y + "-" + String(m + 1).padStart(2, "0");
        monthInput.onchange = function () {
          if (!monthInput.value) return;
          var parts = monthInput.value.split("-");
          onMonthChange(parseInt(parts[0], 10), parseInt(parts[1], 10) - 1);
        };
      }
      prevB = document.getElementById("cal-prev-btn");
      nextB = document.getElementById("cal-next-btn");
    } else {
      var head = mkEl("div", "cal-month");
      head.appendChild(mkEl("div", "cal-title", monthName(m) + " " + y));
      var nav = mkEl("div", "cal-nav");
      prevB = mkEl("button", null, "‹"); prevB.type = "button";
      prevB.title = "Предыдущий месяц";
      nextB = mkEl("button", null, "›"); nextB.type = "button";
      nextB.title = "Следующий месяц";
      nav.appendChild(prevB); nav.appendChild(nextB);
      head.appendChild(nav);
      container.appendChild(head);
    }

    var wd = mkEl("div", "cal-weekdays");
    ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"].forEach(function (d, wi) {
      wd.appendChild(mkEl("span", (wi === 5 || wi === 6) ? "cal-wd-weekend" : null, d));
    });
    container.appendChild(wd);

    var grid = mkEl("div", "cal-grid");
    // Пустые ячейки до первого дня месяца
    for (var pad = 0; pad < offset; pad++) {
      grid.appendChild(mkEl("div", "cal-cell"));
    }
    var weeks = [];      // суммы pnl по неделям
    var weekDays = [];   // pnl каждого дня недели — для мини-графика недельной сводки
    var weekRanges = []; // диапазон чисел месяца в каждой неделе — для подписи "1 авг – 7 авг"
    for (var d2 = 1; d2 <= daysInMonth; d2++) {
      var dateStr = y + "-" + String(m + 1).padStart(2, "0") + "-" + String(d2).padStart(2, "0");
      var cell = mkEl("div", "cal-cell");
      var dayNum = mkEl("div", "cc-day", String(d2));
      cell.appendChild(dayNum);
      var pnlV = null;
      if (daysMap[dateStr]) {
        var info = daysMap[dateStr];
        var pnl = info.pnl_amount;
        if (pnl !== null && pnl !== undefined) {
          pnlV = Number(pnl);
          cell.classList.add(pnlV >= 0 ? "win" : "loss");
          var pnlLine = mkEl("div", "cc-pnl", (pnlV >= 0 ? "+" : "") + pnlV.toFixed(0) + " $");
          if (full) pnlLine.appendChild(mkEl("span", "cc-arrow", pnlV >= 0 ? "↗" : "↘"));
          cell.appendChild(pnlLine);
        }
        if (info.trades_count) cell.appendChild(mkEl("div", "cc-count", info.trades_count + (info.trades_count === 1 ? " сделка" : " сделки")));
      }
      grid.appendChild(cell);
      // Недельная сумма: индекс строки сетки — считаем напрямую от позиции дня,
      // а не «увеличиваем при попадании на понедельник» (старая формула теряла
      // первую неполную неделю месяцев, начинающихся не с понедельника).
      var wIdx = Math.floor((d2 - 1 + offset) / 7);
      if (weeks[wIdx] === undefined) { weeks[wIdx] = 0; weekDays[wIdx] = []; weekRanges[wIdx] = { from: d2, to: d2 }; }
      weeks[wIdx] += (pnlV !== null ? pnlV : 0);
      weekDays[wIdx].push(pnlV);
      weekRanges[wIdx].to = d2;
    }
    container.appendChild(grid);

    // Недельная сводка
    if (weeks.length) {
      if (full) {
        var list = mkEl("div", "cal-week-list");
        for (var w = 0; w < weeks.length; w++) {
          list.appendChild(buildWeekRow(w, weeks[w], weekDays[w], weekRanges[w], m));
        }
        container.appendChild(list);
      } else {
        var ws = mkEl("div");
        for (var w2 = 0; w2 < weeks.length; w2++) {
          var row = mkEl("div", "cal-week");
          row.appendChild(mkEl("span", null, "Неделя " + (w2 + 1)));
          var b = mkEl("b", weeks[w2] >= 0 ? "pos" : "neg",
            (weeks[w2] >= 0 ? "+" : "") + weeks[w2].toFixed(2) + " $");
          row.appendChild(b);
          ws.appendChild(row);
        }
        container.appendChild(ws);
      }
    }

    if (prevB) prevB.onclick = function () {
      var nm = new Date(y, m - 1, 1);
      onMonthChange(nm.getFullYear(), nm.getMonth());
    };
    if (nextB) nextB.onclick = function () {
      var nm = new Date(y, m + 1, 1);
      onMonthChange(nm.getFullYear(), nm.getMonth());
    };
  }

  // Короткие названия месяцев (Р.п.) — для подписи диапазона недели.
  var MONTH_SHORT = ["янв", "февр", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"];

  // Строка недельной сводки на полном экране «Календарь»: иконка, название +
  // диапазон дат, сумма, мини-график по дням недели, шеврон.
  function buildWeekRow(idx, sum, dayVals, range, monthIdx) {
    var row = mkEl("div", "cal-week-row");
    row.appendChild(mkEl("div", "cal-week-ico", String(idx + 1)));

    var info = mkEl("div", "cal-week-info");
    info.appendChild(mkEl("div", "cal-week-title", "Неделя " + (idx + 1)));
    var subText = range ? (range.from + " " + MONTH_SHORT[monthIdx] + " – " + range.to + " " + MONTH_SHORT[monthIdx]) : "";
    info.appendChild(mkEl("div", "cal-week-sub", subText));
    row.appendChild(info);

    var amtCls = sum > 0 ? "pos" : (sum < 0 ? "neg" : "zero");
    row.appendChild(mkEl("div", "cal-week-amount " + amtCls, (sum > 0 ? "+" : "") + sum.toFixed(2) + " $"));

    var spark = mkEl("div", "cal-week-spark");
    var vals = dayVals || [];
    var maxAbs = 1;
    vals.forEach(function (v) { if (v !== null && v !== undefined) maxAbs = Math.max(maxAbs, Math.abs(v)); });
    vals.forEach(function (v) {
      var bar = mkEl("div", "cal-spark-bar");
      if (v === null || v === undefined) {
        bar.classList.add("empty");
        bar.style.height = "4px";
      } else {
        bar.classList.add(v >= 0 ? "pos" : "neg");
        bar.style.height = Math.max(4, Math.round(Math.abs(v) / maxAbs * 24)) + "px";
      }
      spark.appendChild(bar);
    });
    row.appendChild(spark);

    row.appendChild(mkEl("div", "cal-week-chevron", "›"));
    return row;
  }



  function monthName(m) {
    return ["Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
            "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь"][m] || String(m + 1);
  }



  // ── 📊 Обзор (дашборд) ──

  function menuDashboard() {
    var loading = document.getElementById("dash-loading");
    var errEl = document.getElementById("dash-error");
    function showErr(msg) {
      if (errEl) { errEl.textContent = msg; errEl.style.display = "block"; }
    }
    function hideErr() { if (errEl) errEl.style.display = "none"; }
    if (loading) loading.style.display = "flex";
    hideErr();

    // Параллельно: журнал сделок, статистика, календарь текущего месяца.
    var statsReq = menuRequest("/api/trades/stats?asset=" + encodeURIComponent(MENU_ASSET));
    function loadDashCalendar() {
      var now = new Date();
      var monthStr = now.getFullYear() + "-" + String(now.getMonth() + 1).padStart(2, "0");
      return menuRequest("/api/trades/pnl-calendar?asset=" + encodeURIComponent(MENU_ASSET) + "&month=" + monthStr);
    }

    Promise.all([fetchAllTrades(), statsReq, loadDashCalendar()])
      .then(function (results) {
        if (loading) loading.style.display = "none";
        var all = results[0] || [];
        var stats = results[1] && results[1].ok ? (results[1].data || {}) : {};
        var calData = results[2] && results[2].ok ? (results[2].data || {}) : null;
        var closed = closedTrades(all);
        renderDashboardCore(all, closed, stats, calData);
      })
      .catch(function () {
        if (loading) loading.style.display = "none";
        showErr("Не удалось загрузить дашборд.");
      });
  }



  // Отрисовка дашборда из готовых данных.

  function renderDashboardCore(all, closed, stats, calData) {
    var o = stats.overall || {};
    var dd = stats.drawdown || {};

    // Дашборд перерисовывается при каждом возврате на «Обзор», а render-функции
    // ниже делают appendChild — без очистки виджеты дублировались бы.
    ["dash-stats", "dash-cumulative", "dash-calendar", "dash-donut", "dash-radar",
     "dash-besttime", "dash-recent", "dash-stats-block"].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.innerHTML = "";
    });

    var netPnl = sumAmounts(closed);
    var winRate = o.win_rate_pct;
    var avgRR = o.avg_rr;
    // Profit Factor — в долларах (result_amount), той же функцией, что на Портфеле.
    var pf = J.profitFactorUsd(closed);
    var pfText = closed.length ? J.fmtPf(pf) : "—";
    var streak = formatStreak(o.current_streak || computeStreak(closed));
    var ddPct = (dd.max_drawdown_pct === null || dd.max_drawdown_pct === undefined) ? null : Math.abs(Number(dd.max_drawdown_pct));
    var kinds = { win: 0, loss: 0, breakeven: 0 };
    closed.forEach(function (t) { if (kinds[t.result_kind] !== undefined) kinds[t.result_kind]++; });

    // ── 1 Как идут дела: чистая прибыль + фраза из существующих цифр ──
    var nowEl = document.getElementById("dash-now");
    if (nowEl) {
      nowEl.innerHTML = "";
      nowEl.appendChild(bigPrice(fmtUsd(netPnl), "чистая прибыль за всё время · " + closed.length + " " +
        plural(closed.length, "закрытая сделка", "закрытые сделки", "закрытых сделок")));
      if (closed.length) {
        // При Profit Factor < 1 (или без данных) — нейтрально, только цифры, без оценки «в плюсе».
        var pfBelowOne = !(pf >= 1);
        var parts = pfBelowOne
          ? [{ b: "Прибыльных: " + kinds.win + ", убыточных: " + kinds.loss + " из " + closed.length }, ". Profit Factor " + pfText]
          : [{ b: kinds.win + " из " + closed.length + " сделок в плюсе" }, ". Profit Factor " + pfText];
        if (ddPct !== null) parts.push(", максимальная просадка " + ddPct.toFixed(2) + "%");
        parts.push(".");
        var streakText = String(streak.text || "").replace(/^[^A-Za-zА-Яа-яЁё0-9—]+/, "");
        if (streakText && streakText !== "—") parts.push(" Серия: " + streakText + ".");
        nowEl.appendChild(richP("say", parts));
      } else {
        nowEl.appendChild(richP("say", ["Закрытых сделок пока нет — запишите первую сделку."]));
      }
    }

    // ── 2 Главные цифры: четыре плитки ──
    var statsEl = document.getElementById("dash-stats");
    if (statsEl) {
      statsEl.innerHTML = "";
      var total0 = o.total_trades || 0;
      statsEl.appendChild(statTile("Win Rate", winRate === null || winRate === undefined ? "—" : winRate.toFixed(1) + "%",
        total0 ? ((o.wins !== undefined ? o.wins : kinds.win) + " из " + total0 + " сделок") : "нет закрытых сделок"));
      statsEl.appendChild(statTile("Profit Factor", pfText, "прибыль / убыток"));
      statsEl.appendChild(statTile("Avg R:R", avgRR === null || avgRR === undefined ? "—" : "1 : " + avgRR.toFixed(2), "риск к прибыли"));
      statsEl.appendChild(statTile("Drawdown", ddPct === null ? "—" : "−" + ddPct.toFixed(2) + "%", "максимальная просадка", ddPct ? "dn" : null));
    }

    // ── 3 Как росла прибыль: крупная фраза над графиком ──
    var withAmt = closed.filter(function (t) { return t.result_amount !== null && t.result_amount !== undefined && isFinite(t.result_amount); });
    setText("dash-cum-ans", withAmt.length >= 2
      ? "Итог " + fmtUsd(netPnl) + " за " + withAmt.length + " " + plural(withAmt.length, "сделку", "сделки", "сделок") + "."
      : "Для графика нужно минимум 2 закрытые сделки с суммой в $.");

    // ── 4 Какие дни были (текущий месяц) ──
    if (calData) {
      var ms = pnlMonthSummary(calData.days);
      setText("dash-cal-ans", ms.tradingDays ? (daysPhrase(ms) + ".") : "В этом месяце закрытых сделок нет.");
    } else {
      setText("dash-cal-ans", "Календарь не загрузился.");
    }

    // ── 5 Последние сделки: сколько из последних в плюсе ──
    var recentSorted = closed.slice().sort(function (a, b) {
      return new Date(b.closed_at || b.opened_at) - new Date(a.closed_at || a.opened_at);
    }).slice(0, RECENT_LIMIT);
    var recentWins = recentSorted.filter(function (t) { return Number(t.result_amount) > 0 || t.result_kind === "win"; }).length;
    setText("dash-recent-ans", recentSorted.length
      ? recentWins + " из " + recentSorted.length + " последних — в плюсе."
      : "Закрытых сделок пока нет.");

    // ── 7 Сколько сделок: сегодня / неделя / месяц (как в старой плитке «Сделки») ──
    var countsEl = document.getElementById("dash-counts");
    if (countsEl) {
      countsEl.innerHTML = "";
      var counts = countTradesByPeriod(closed);
      [["Сегодня", counts.today], ["Неделя", counts.week], ["Месяц", counts.month]].forEach(function (p) {
        var c = mkEl("div");
        c.appendChild(mkEl("span", null, p[0]));
        c.appendChild(mkEl("b", null, String(p[1])));
        countsEl.appendChild(c);
      });
    }

    // ── 6 Когда торговать лучше: счётчики под лучшим/худшим временем ──
    var splitEl = document.getElementById("dash-split");
    if (splitEl) {
      splitEl.innerHTML = "";
      [["Прибыльные", kinds.win], ["Убыточные", kinds.loss], ["В ноль", kinds.breakeven]].forEach(function (p) {
        var c = mkEl("div");
        c.appendChild(mkEl("span", null, p[0]));
        c.appendChild(mkEl("b", null, String(p[1])));
        splitEl.appendChild(c);
      });
    }

    // ── Средний ряд: графики ──
    renderCumulativeChart(document.getElementById("dash-cumulative"), closed);

    var calEl = document.getElementById("dash-calendar");
    if (calEl) {
      calEl.innerHTML = "";
      if (calData) {
        renderPnlCalendar(calEl, calData, function (y, m) {
          loadPnlMonthFor(calEl, y, m);
        });
      } else {
        calEl.appendChild(mkEl("div", "w-empty", "Не удалось загрузить календарь."));
      }
    }

    // Донат, радар и текстовый блок «Статистика» в макете Обзора отсутствуют:
    // их контейнеры (#dash-donut, #dash-radar, #dash-stats-block) скрыты и
    // больше не заполняются. Функции renderDonut/renderRadar/renderStatsBlock
    // оставлены без изменений — на случай возврата этих виджетов.
    renderBestWorstTime(document.getElementById("dash-besttime"), closed);
    renderRecentTrades(document.getElementById("dash-recent"), all);
  }



  function loadPnlMonthFor(container, y, m) {
    var monthStr = y + "-" + String(m + 1).padStart(2, "0");
    menuRequest("/api/trades/pnl-calendar?asset=" + encodeURIComponent(MENU_ASSET) + "&month=" + monthStr)
      .then(function (res) {
        if (res.ok && res.data) {
          renderPnlCalendar(container, res.data, function (yy, mm) { loadPnlMonthFor(container, yy, mm); });
          if (container.id === "calendar-pnl-content") renderPnlSummary(res.data, y, m);
        }
      });
  }

  // Блоки 1–2 экрана «Календарь»: итог месяца и лучший/худший день — из days[].
  function renderPnlSummary(data, y, m) {
    var s = pnlMonthSummary(data && data.days);
    var monthTitle = monthName(m) + " " + y;
    var nowEl = document.getElementById("calpnl-now");
    if (nowEl) {
      nowEl.innerHTML = "";
      if (!s.tradingDays) {
        nowEl.appendChild(bigPrice("$0.00", monthTitle + " · торговых дней нет"));
        nowEl.appendChild(richP("say", ["В этом месяце закрытых сделок нет."]));
      } else {
        nowEl.appendChild(bigPrice(fmtUsd(s.total), monthTitle + " · " + s.tradingDays + " " +
          plural(s.tradingDays, "торговый день", "торговых дня", "торговых дней")));
        nowEl.appendChild(richP("say", [{ b: s.plus + " " + plural(s.plus, "день", "дня", "дней") + " в плюсе" },
          ", " + s.minus + " в минусе, " + s.zero + " в ноль. В среднем " + fmtUsd(s.avg) + " за день."]));
      }
    }
    var bestEl = document.getElementById("calpnl-best");
    if (bestEl) {
      bestEl.innerHTML = "";
      if (!s.tradingDays) {
        bestEl.appendChild(mkEl("p", "ans", "Сравнивать пока нечего — в этом месяце нет закрытых сделок."));
        return;
      }
      var sameDay = s.best.date === s.worst.date;
      bestEl.appendChild(mkEl("p", "ans", sameDay
        ? "Торговый день один: " + fmtUsd(s.best.pnl_amount) + "."
        : "Лучший день " + fmtUsd(s.best.pnl_amount) + ", худший " + fmtUsd(s.worst.pnl_amount) + "."));
      var lad = mkEl("div", "lad");
      lad.appendChild(lvRow("sup", dayLabel(s.best.date), "лучший день", fmtUsd(s.best.pnl_amount), Number(s.best.pnl_amount) >= 0 ? "up" : "dn"));
      if (!sameDay) lad.appendChild(lvRow("res", dayLabel(s.worst.date), "худший день", fmtUsd(s.worst.pnl_amount), Number(s.worst.pnl_amount) >= 0 ? "up" : "dn"));
      lad.appendChild(lvRow(null, "в среднем", "за торговый день", fmtUsd(s.avg)));
      bestEl.appendChild(lad);
    }
  }



  // Подпись 3-часового блока по времени Казахстана (GMT+5, без перехода на
  // летнее время): "15:00-18:00" (UTC) → "20:00–23:00", "21:00-24:00" → "02:00–05:00".
  // Сам блок считается в UTC, как раньше; сдвигается только подпись.
  function kzBlockLabel(utcKey) {
    var start = parseInt(String(utcKey), 10) || 0;
    var pad = function (h) { return String(h % 24).padStart(2, "0") + ":00"; };
    return pad(start + 5) + "–" + pad(start + 8);
  }

  // Подсчёт закрытых сделок сегодня / за неделю / за месяц по календарю
  // Казахстана (GMT+5, без летнего времени): неделя — с понедельника 00:00.
  // nowMs — необязательный «сейчас» (для тестов).
  var KZ_MS = 5 * 3600 * 1000, DAY_MS = 24 * 3600 * 1000;
  function countTradesByPeriod(closed, nowMs) {
    var now = nowMs === undefined ? Date.now() : nowMs;
    var kzNow = new Date(now + KZ_MS);                       // UTC-поля = время Казахстана
    var startOfDay = Date.UTC(kzNow.getUTCFullYear(), kzNow.getUTCMonth(), kzNow.getUTCDate()) - KZ_MS;
    var sinceMonday = (kzNow.getUTCDay() + 6) % 7;           // пн = 0 … вс = 6
    var startOfWeek = startOfDay - sinceMonday * DAY_MS;
    var startOfMonth = Date.UTC(kzNow.getUTCFullYear(), kzNow.getUTCMonth(), 1) - KZ_MS;
    var counts = { today: 0, week: 0, month: 0 };
    for (var i = 0; i < closed.length; i++) {
      var t = new Date(closed[i].closed_at).getTime();
      if (isNaN(t) || t > now) continue;
      if (t >= startOfDay) counts.today++;
      if (t >= startOfWeek) counts.week++;
      if (t >= startOfMonth) counts.month++;
    }
    return counts;
  }

  // Лучшее/худшее время суток: группировка по 3-часовым блокам (UTC).

  // Меньше 10 закрытых сделок — «Недостаточно данных» (шум на маленькой выборке).

  function renderBestWorstTime(container, closed) {
    if (!container) return;
    if (closed.length < 10) {
      setText("dash-time-ans", "Нужно минимум 10 закрытых сделок, чтобы сравнить время.");
      return;
    }
    var blocks = {};
    for (var i = 0; i < closed.length; i++) {
      var t = closed[i];
      var amt = t.result_amount;
      if (amt === null || amt === undefined || !isFinite(amt)) continue;
      var d = new Date(t.closed_at);
      if (isNaN(d.getTime())) continue;
      var h = d.getUTCHours();
      var b = Math.floor(h / 3) * 3;
      var key = String(b).padStart(2, "0") + ":00-" + String(b + 3).padStart(2, "0") + ":00";
      if (!blocks[key]) blocks[key] = 0;
      blocks[key] += Number(amt);
    }
    var keys = Object.keys(blocks);
    if (!keys.length) {
      setText("dash-time-ans", "Нет сделок с суммой результата в $.");
      return;
    }
    var best = null, worst = null;
    for (var k = 0; k < keys.length; k++) {
      if (best === null || blocks[keys[k]] > blocks[best]) best = keys[k];
      if (worst === null || blocks[keys[k]] < blocks[worst]) worst = keys[k];
    }
    setText("dash-time-ans", "Лучше всего — " + kzBlockLabel(best) + ", хуже всего — " + kzBlockLabel(worst) +
      " (время Казахстана, GMT+5).");
    var label = kzBlockLabel;
    var wrap = mkEl("div", "lad");
    wrap.appendChild(lvRow("sup", label(best), "лучшее время", fmtUsd(blocks[best]), cls(blocks[best]) === "pos" ? "up" : "dn"));
    wrap.appendChild(lvRow("res", label(worst), "худшее время", fmtUsd(blocks[worst]), cls(blocks[worst]) === "pos" ? "up" : "dn"));
    container.appendChild(wrap);
  }



  // Таблица «Последние сделки» — direction/lot/entry/exit/result/date.

  // Показываем фиксированные RECENT_LIMIT строк и уводим за остальными на

  // экран «История сделок»: скролл внутри карточки обрезал верхнюю строку

  // пополам и выглядел как баг вёрстки, а не как «тут можно проскроллить».

  var RECENT_LIMIT = 5;

  function renderRecentTrades(container, all) {
    if (!container) return;
    var closed = closedTrades(all).slice().sort(function (a, b) {
      return new Date(b.closed_at || b.opened_at) - new Date(a.closed_at || a.opened_at);
    });
    var recent = closed.slice(0, RECENT_LIMIT);
    if (!recent.length) {
      container.appendChild(mkEl("div", "w-empty", "Закрытых сделок пока нет."));
      return;
    }
    var table = document.createElement("table");
    table.className = "tbl dash-trades-table";
    table.innerHTML = "<thead><tr><th>Тип</th><th class='r'>Лот</th><th class='r'>Вход</th><th class='r'>Выход</th><th class='r'>Результат: % по движению цены · $</th><th>Дата</th></tr></thead><tbody></tbody>";
    var tbody = table.querySelector("tbody");
    recent.forEach(function (t) {
      var tr = document.createElement("tr");
      var tdDir = document.createElement("td");
      var dirTxt = (t.direction || "—");
      tdDir.appendChild(mkEl("span", "tag " + (dirTxt === "SELL" ? "red" : "green"), dirTxt));
      var tdLot = document.createElement("td"); tdLot.className = "r"; tdLot.textContent = (t.lot_size !== null && t.lot_size !== undefined) ? String(t.lot_size) : "—";
      var tdEntry = document.createElement("td"); tdEntry.className = "r"; tdEntry.textContent = String(t.entry_price);
      var tdExit = document.createElement("td"); tdExit.className = "r"; tdExit.textContent = (t.exit_price !== null && t.exit_price !== undefined) ? String(t.exit_price) : "—";
      var tdPnl = document.createElement("td"); tdPnl.className = "r";
      var pnlTxt = "—", pnlCls = "";
      if (t.result_pct !== null && t.result_pct !== undefined) {
        var num = Number(t.result_pct);
        pnlCls = num >= 0 ? "pos" : "neg";
        pnlTxt = (num >= 0 ? "+" : "") + num.toFixed(2) + "%";
        if (t.result_amount !== null && t.result_amount !== undefined) {
          pnlTxt += " · " + ((t.result_amount >= 0 ? "+" : "") + Number(t.result_amount).toFixed(2) + "$");
        }
      }
      tdPnl.textContent = pnlTxt;
      tdPnl.classList.add(pnlCls);
      var tdDate = document.createElement("td"); tdDate.textContent = _fmtDate(t.closed_at || t.opened_at);
      tr.appendChild(tdDir); tr.appendChild(tdLot); tr.appendChild(tdEntry); tr.appendChild(tdExit); tr.appendChild(tdPnl); tr.appendChild(tdDate);
      tbody.appendChild(tr);
    });
    container.appendChild(table);

    // Хвост истории не прячем молча — говорим, сколько сделок осталось.
    if (closed.length > RECENT_LIMIT) {
      var more = closed.length - RECENT_LIMIT;
      var foot = mkEl("div", "recent-more");
      var btn = mkEl("button", "more-link",
        "Ещё " + more + " " + plural(more, "сделка", "сделки", "сделок") + " → вся история");
      btn.type = "button";
      btn.setAttribute("data-screen", "trades-history");
      foot.appendChild(btn);
      container.appendChild(foot);
    }
  }



  // Русские склонения для счётчиков: 1 сделка / 2-4 сделки / 5+ сделок.

  function plural(n, one, few, many) {
    var mod10 = n % 10, mod100 = n % 100;
    if (mod10 === 1 && mod100 !== 11) return one;
    if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return few;
    return many;
  }



  // Текстовый блок «Статистика» из /api/trades/stats.

  function renderStatsBlock(container, stats, closed) {
    if (!container) return;
    var o = stats.overall || {};
    var dd = stats.drawdown || {};
    // Серия — человекочитаемо («🟢 3 победы подряд»), а не сырое «3W» из API.
    var _streakRow = formatStreak(o.current_streak || (closed ? computeStreak(closed) : null));
    var rows = [
      ["Всего сделок", String(o.total_trades || 0), ""],
      ["Win-rate", pct(o.win_rate_pct, 1), ""],
      ["Чистый результат", pct(o.net_profit_pct), cls(o.net_profit_pct)],
      ["Avg R:R", (o.avg_rr === null || o.avg_rr === undefined) ? "—" : o.avg_rr.toFixed(2), ""],
      ["Средняя сделка", pct(o.avg_trade_pct), cls(o.avg_trade_pct)],
      ["Лучшая / худшая", (o.best_trade_pct === null || o.best_trade_pct === undefined ? "—" : pct(o.best_trade_pct)) + " / " + (o.worst_trade_pct === null || o.worst_trade_pct === undefined ? "—" : pct(o.worst_trade_pct)), ""],
      ["Серия", _streakRow.text, _streakRow.cls],
      ["Max просадка", pct(dd.max_drawdown_pct), "neg"]
    ];
    var grid = mkEl("div", "stats-block");
    rows.forEach(function (r) {
      grid.appendChild(mkEl("div", "sb-k", r[0]));
      var v = mkEl("div", "sb-v " + r[2], r[1]);
      grid.appendChild(v);
    });
    container.appendChild(grid);
  }



  // ── 🗓 Полноразмерный P&L-календарь (несколько месяцев назад) ──

  var _pnlCal = { y: null, m: null };

  function menuCalendarPnl() {
    var el = document.getElementById("calendar-pnl-content");
    if (!el) return;
    el.innerHTML = "";
    var now = new Date();
    if (_pnlCal.y === null) { _pnlCal.y = now.getFullYear(); _pnlCal.m = now.getMonth(); }
    renderPnlCalendar(el, { month: _pnlCal.y + "-" + String(_pnlCal.m + 1).padStart(2, "0"), days: [] }, function (y, m) {
      _pnlCal.y = y; _pnlCal.m = m;
      menuCalendarPnl();
    });
    loadPnlMonthFor(el, _pnlCal.y, _pnlCal.m);
  }

  /* --- экспорты для других модулей --- */
  Object.assign(J, {
    menuDashboard: menuDashboard,
    menuCalendarPnl: menuCalendarPnl,
    pnlMonthSummary: pnlMonthSummary,
    countTradesByPeriod: countTradesByPeriod,
  });
})(window.JARVIS);
