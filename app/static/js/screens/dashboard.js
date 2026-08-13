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



  // Подсчёт закрытых сделок сегодня / за неделю / за месяц (по closed_at, локально).

  function countTradesByPeriod(closed) {
    var now = new Date();
    var startOfDay = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    var startOfWeek = new Date(startOfDay);
    startOfWeek.setDate(startOfDay.getDate() - startOfDay.getDay()); // вс = начало недели
    var startOfMonth = new Date(now.getFullYear(), now.getMonth(), 1);
    var counts = { today: 0, week: 0, month: 0 };
    for (var i = 0; i < closed.length; i++) {
      var d = new Date(closed[i].closed_at);
      if (isNaN(d.getTime())) continue;
      if (d >= startOfDay) counts.today++;
      if (d >= startOfWeek) counts.week++;
      if (d >= startOfMonth) counts.month++;
    }
    return counts;
  }



  // Текущая серия побед/поражений (по последним закрытым сделкам).

  function computeStreak(closed) {
    var sorted = closed.slice().sort(function (a, b) {
      return new Date(a.closed_at) - new Date(b.closed_at);
    });
    if (!sorted.length) return "—";
    var last = sorted[sorted.length - 1];
    var win = last.is_profit === true || (last.result_amount !== null && last.result_amount !== undefined && last.result_amount > 0);
    var count = 0;
    for (var i = sorted.length - 1; i >= 0; i--) {
      var t = sorted[i];
      var w = t.is_profit === true || (t.result_amount !== null && t.result_amount !== undefined && t.result_amount > 0);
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
    row.appendChild(mkEl("div", "cal-week-ico", "🗓"));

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

    // ── Верхний ряд: стат-карточки ──
    var statsEl = document.getElementById("dash-stats");
    if (statsEl) {
      statsEl.innerHTML = "";
      var netPnl = sumAmounts(closed);
      var winRate = o.win_rate_pct;
      var avgRR = o.avg_rr;
      var totalLossPct = Math.abs(o.total_loss_pct || 0);
      var pf = (totalLossPct > 0) ? ((o.total_profit_pct || 0) / totalLossPct) : ((o.total_profit_pct || 0) > 0 ? 999 : 0);
      var streak = formatStreak(o.current_streak || computeStreak(closed));
      var counts = countTradesByPeriod(closed);

      var winWins = Math.round((o.total_trades || 0) * (winRate || 0) / 100);
      var winLosses = (o.total_trades || 0) - winWins;
      var closedAmounts = closed.map(function (t) { return Number(t.result_amount); }).filter(function (n) { return isFinite(n); });
      var bestAmt = closedAmounts.length ? Math.max.apply(null, closedAmounts) : 0;
      var worstAmt = closedAmounts.length ? Math.min.apply(null, closedAmounts) : 0;
      var streakRaw = String(o.current_streak || computeStreak(closed) || "");
      var streakMatch = streakRaw.match(/^(\d+)\s*([WLwl])$/);
      var streakN = streakMatch ? parseInt(streakMatch[1], 10) : 0;
      var streakIsWin = streakMatch ? streakMatch[2].toUpperCase() === "W" : true;
      var streakRingPct = Math.min(streakN / 6 * 100, 100);

      var cards = [
        statTileCard("Чистая прибыль", (netPnl >= 0 ? "+" : "") + money(netPnl) + " $", cls(netPnl), null,
          '<span class="ds-trend ' + cls(netPnl) + '">' + (netPnl >= 0 ? "▲" : "▼") + '</span>'),
        statTileCard("Win Rate", winRate === null || winRate === undefined ? "—" : winRate.toFixed(2) + "%", null, null,
          svgWinGauge(winRate || 0, winWins, winLosses)),
        statTileCard("Средний R:R", avgRR === null || avgRR === undefined ? "—" : avgRR.toFixed(2), null, null,
          svgRatioBar(Math.min((avgRR || 0) / 3 * 100, 100), bestAmt, worstAmt)),
        statTileCard("Profit Factor", pf >= 999 ? "∞" : (pf > 0 ? pf.toFixed(2) : "—"), null, null,
          svgSparkTrend(pf >= 1)),
        statTileCard("Текущая серия", streak.text, streak.cls + " ds-value--text", null,
          svgRing(streakRingPct, streakIsWin ? "var(--green)" : "var(--red)")),
        statTileCardTrades(counts)
      ];
      for (var i = 0; i < cards.length; i++) statsEl.appendChild(cards[i]);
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

    // Распределение сделок: win/loss из статистики (по спецификации — от total и win-rate).
    var total = o.total_trades || 0;
    var wins = Math.round(total * (o.win_rate_pct || 0) / 100);
    var losses = total - wins;
    renderDonut(document.getElementById("dash-donut"), wins, losses);

    // Radar: только реальные оси.
    var axes = [
      { label: "Win Rate", value: o.win_rate_pct, source: "stats.overall.win_rate_pct" },
      { label: "Profit Factor", value: pf >= 999 ? 100 : (pf > 0 ? Math.min(pf / 2 * 100, 100) : 0), source: "stats.overall (total_profit_pct/total_loss_pct)" },
      { label: "Avg R:R", value: (avgRR === null || avgRR === undefined) ? null : Math.min(avgRR / 3 * 100, 100), source: "stats.overall.avg_rr" },
      { label: "Drawdown", value: (dd.max_drawdown_pct === null || dd.max_drawdown_pct === undefined) ? null : Math.max(0, 100 - dd.max_drawdown_pct * 2), source: "stats.drawdown.max_drawdown_pct" }
    ];
    renderRadar(document.getElementById("dash-radar"), axes);

    renderBestWorstTime(document.getElementById("dash-besttime"), closed);

    // ── Нижний ряд: последние сделки + статистика ──
    renderRecentTrades(document.getElementById("dash-recent"), all);
    renderStatsBlock(document.getElementById("dash-stats-block"), stats, closed);
  }



  function loadPnlMonthFor(container, y, m) {
    var monthStr = y + "-" + String(m + 1).padStart(2, "0");
    menuRequest("/api/trades/pnl-calendar?asset=" + encodeURIComponent(MENU_ASSET) + "&month=" + monthStr)
      .then(function (res) {
        if (res.ok && res.data) renderPnlCalendar(container, res.data, function (yy, mm) { loadPnlMonthFor(container, yy, mm); });
      });
  }



  // Стат-карточка дашборда (большое число + подпись).

  function statTileCard(label, value, clsName, note, visualHtml) {
    var c = mkEl("div", "dash-stat");
    var top = mkEl("div", "ds-top");
    var body = mkEl("div", "ds-body");
    body.appendChild(mkEl("div", "ds-label", label));
    var v = mkEl("div", "ds-value " + (clsName || ""), value);
    body.appendChild(v);
    if (note) body.appendChild(mkEl("div", "ds-note", note));
    top.appendChild(body);
    if (visualHtml) {
      var vis = mkEl("div", "ds-visual");
      vis.innerHTML = visualHtml;
      top.appendChild(vis);
    }
    c.appendChild(top);
    return c;
  }

  // Карточка «Сделки»: три мини-колонки (сегодня / неделя / месяц) как в референсе.
  function statTileCardTrades(counts) {
    var c = mkEl("div", "dash-stat");
    var top = mkEl("div", "ds-top");
    var body = mkEl("div", "ds-body");
    body.appendChild(mkEl("div", "ds-label", "Сделки"));
    var cols = mkEl("div", "ds-trade-cols");
    [["Сегодня", counts.today], ["Неделя", counts.week], ["Месяц", counts.month]].forEach(function (p) {
      var col = mkEl("div", "ds-trade-col");
      col.appendChild(mkEl("div", "ds-trade-col-v", String(p[1])));
      col.appendChild(mkEl("div", "ds-trade-col-l", p[0]));
      cols.appendChild(col);
    });
    body.appendChild(cols);
    top.appendChild(body);
    c.appendChild(top);
    return c;
  }

  // ── Мини-визуализации в стат-карточках (чистый CSS через conic-gradient) ──

  function svgWinGauge(winRate, wins, losses) {
    var p = Math.max(0, Math.min(100, winRate || 0));
    return '<div class="ds-ring ds-ring--split" style="--p:' + p + '">' +
      '<div class="ds-ring-hole"></div></div>' +
      '<div class="ds-ring-legend"><b class="pos">' + wins + '</b><span>·</span><b class="neg">' + losses + '</b></div>';
  }

  function svgRatioBar(pct, bestAmt, worstAmt) {
    var p = Math.max(0, Math.min(100, pct || 0));
    return '<div class="ds-bar-wrap">' +
      '<div class="ds-bar-track"><div class="ds-bar-fill" style="width:' + p + '%"></div></div>' +
      '<div class="ds-bar-ends"><span class="pos">' + (bestAmt >= 0 ? "+" : "") + bestAmt.toFixed(0) + '$</span>' +
      '<span class="neg">' + worstAmt.toFixed(0) + '$</span></div></div>';
  }

  function svgSparkTrend(isUp) {
    return '<svg class="ds-spark" viewBox="0 0 60 28" preserveAspectRatio="none">' +
      (isUp
        ? '<polyline points="0,22 12,18 24,20 36,10 48,12 60,4" class="ds-spark-line pos"/>'
        : '<polyline points="0,6 12,10 24,8 36,18 48,16 60,24" class="ds-spark-line neg"/>') +
      '</svg>';
  }

  function svgRing(pct, color) {
    var p = Math.max(0, Math.min(100, pct || 0));
    return '<div class="ds-ring" style="--p:' + p + ';--ring-color:' + color + '">' +
      '<div class="ds-ring-hole"></div></div>';
  }



  // Лучшее/худшее время суток: группировка по 3-часовым блокам (UTC).

  // Меньше 10 закрытых сделок — «Недостаточно данных» (шум на маленькой выборке).

  function renderBestWorstTime(container, closed) {
    if (!container) return;
    if (closed.length < 10) {
      container.appendChild(mkEl("div", "w-empty",
        "Недостаточно данных для этого графика — минимум 10 закрытых сделок."));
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
      container.appendChild(mkEl("div", "w-empty", "Нет сделок с суммой результата в $."));
      return;
    }
    var best = null, worst = null;
    for (var k = 0; k < keys.length; k++) {
      if (best === null || blocks[keys[k]] > blocks[best]) best = keys[k];
      if (worst === null || blocks[keys[k]] < blocks[worst]) worst = keys[k];
    }
    var wrap = mkEl("div", "best-time");
    var mkRow = function (icon, label, blockKey) {
      var row = mkEl("div", "bt-row");
      row.appendChild(mkEl("span", "bt-label", icon + " " + label));
      var val = blocks[blockKey];
      row.appendChild(mkEl("span", "bt-block", blockKey));
      row.appendChild(mkEl("b", "bt-val " + cls(val), (val >= 0 ? "+" : "") + val.toFixed(2) + " $"));
      return row;
    };
    wrap.appendChild(mkRow("✅", "Лучшее время", best));
    wrap.appendChild(mkRow("❌", "Худшее время", worst));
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
    table.className = "dash-trades-table";
    table.innerHTML = "<thead><tr><th>Dir</th><th class='num'>Lot</th><th class='num'>Entry</th><th class='num'>Exit</th><th class='num'>Результат</th><th>Дата</th></tr></thead><tbody></tbody>";
    var tbody = table.querySelector("tbody");
    recent.forEach(function (t) {
      var tr = document.createElement("tr");
      var tdDir = document.createElement("td");
      var dirTxt = (t.direction || "—");
      tdDir.textContent = dirTxt;
      tdDir.style.color = dirTxt === "SELL" ? "var(--red)" : "var(--green)";
      var tdLot = document.createElement("td"); tdLot.className = "num"; tdLot.textContent = (t.lot_size !== null && t.lot_size !== undefined) ? String(t.lot_size) : "—";
      var tdEntry = document.createElement("td"); tdEntry.className = "num"; tdEntry.textContent = String(t.entry_price);
      var tdExit = document.createElement("td"); tdExit.className = "num"; tdExit.textContent = (t.exit_price !== null && t.exit_price !== undefined) ? String(t.exit_price) : "—";
      var tdPnl = document.createElement("td"); tdPnl.className = "num";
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
      var btn = mkEl("button", "recent-more-btn",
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
  });
})(window.JARVIS);
