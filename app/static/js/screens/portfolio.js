/* ============================================================
 * js/portfolio.js
 * Portfolio: дашборд капитала — стат-карточки, график капитала,
 * распределение сделок/инструментов, лучшие инструменты, статистика
 * торговли, последние сделки, баннер. + Пополнить/Снять (как раньше).
 * ============================================================
 * Паттерн: (function (J) { ... })(window.JARVIS); импорты —
 * алиасы из J, экспорты — Object.assign(J, {...}).
 */
(function (J) {
  "use strict";

  /* --- импорты из других модулей --- */
  var MENU_ASSET = J.MENU_ASSET;
  var mkEl = J.mkEl;
  var emptyCard = J.emptyCard;
  var renderInto = J.renderInto;
  var clearResultEl = J.clearResultEl;
  var setMenuLoading = J.setMenuLoading;
  var setMenuError = J.setMenuError;
  var menuRequest = J.menuRequest;
  var money = J.money;
  var pct = J.pct;
  var cls = J.cls;
  var showText = J.showText;
  var _fmtDate = J._fmtDate;
  var fmtDateTime = J.fmtDateTime;

  var NS = "http://www.w3.org/2000/svg";
  var PORTFOLIO_MAX_DAYS = 3650;

  function requirePortfolioData(res) {
    if (!res.ok || !res.data) {
      console.error("Portfolio API error", res.status, res.data);
      throw new Error("Не удалось загрузить портфель (HTTP " + res.status + "). Попробуйте ещё раз.");
    }
    return res.data;
  }

  /* ===== Загрузка данных ===== */

  // Вся история сделок (открытые + закрытые), постранично — как на дашборде.
  function pfFetchAllTrades() {
    var all = [];
    var page = 0;
    function next() {
      return menuRequest("/api/trades?asset=" + encodeURIComponent(MENU_ASSET) + "&page=" + page + "&limit=100")
        .then(function (res) {
          requirePortfolioData(res);
          var trades = res.data.trades || [];
          for (var i = 0; i < trades.length; i++) all.push(trades[i]);
          if (res.data.has_next && page < 19) { page++; return next(); }
          return all;
        });
    }
    return next();
  }

  function pfClosedTrades(all) {
    var out = [];
    for (var i = 0; i < all.length; i++) {
      var t = all[i];
      if (t.status === "CLOSED" && t.closed_at) out.push(t);
    }
    return out;
  }

  function pfSumAmounts(trades) {
    var s = 0;
    for (var i = 0; i < trades.length; i++) {
      var a = trades[i].result_amount;
      if (a !== null && a !== undefined && isFinite(a)) s += Number(a);
    }
    return s;
  }

  // Максимальная серия побед подряд (для «Лучшая серия»).
  function pfBestWinStreak(closedSorted) {
    var best = 0, cur = 0;
    for (var i = 0; i < closedSorted.length; i++) {
      var t = closedSorted[i];
      var win = t.result_kind === "win";
      if (win) { cur++; if (cur > best) best = cur; } else { cur = 0; }
    }
    return best;
  }

  function pfPlural(n, one, few, many) {
    var mod10 = n % 10, mod100 = n % 100;
    if (mod10 === 1 && mod100 !== 11) return one;
    if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return few;
    return many;
  }

  function menuPortfolio() {
    var loading = document.getElementById("pf-loading");
    var errEl = document.getElementById("pf-error");
    function showErr(msg) { if (errEl) { errEl.textContent = msg; errEl.style.display = "block"; } }
    function hideErr() { if (errEl) errEl.style.display = "none"; }
    if (loading) loading.style.display = "flex";
    hideErr();

    var portfolioReq = menuRequest("/api/portfolio?asset=" + encodeURIComponent(MENU_ASSET) + "&days=" + PORTFOLIO_MAX_DAYS);
    var statsReq = menuRequest("/api/trades/stats?asset=" + encodeURIComponent(MENU_ASSET));
    var openReq = menuRequest("/api/trades/open?asset=" + encodeURIComponent(MENU_ASSET));

    Promise.all([pfFetchAllTrades(), portfolioReq, statsReq, openReq])
      .then(function (results) {
        if (loading) loading.style.display = "none";
        var all = results[0] || [];
        var pf = requirePortfolioData(results[1]);
        var stats = requirePortfolioData(results[2]);
        var openData = requirePortfolioData(results[3]);
        renderPortfolioCore(all, pf, stats, openData);
      })
      .catch(function (err) {
        if (loading) loading.style.display = "none";
        showErr(err.message || "Не удалось загрузить портфель.");
      });
  }

  function renderPortfolioCore(all, pf, stats, openData) {
    ["pf-now", "pf-stats", "pf-cumulative", "pf-donut-trades", "pf-donut-assets",
     "pf-best", "pf-statsblock", "pf-recent", "pf-banner"].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.innerHTML = "";
    });

    var p = pf.portfolio || {}, b = pf.balance || {};
    var o = stats.overall || {}, dd = stats.drawdown || {};
    var closed = pfClosedTrades(all).slice().sort(function (a, c) {
      return new Date(a.closed_at) - new Date(c.closed_at);
    });

    var totalPnl = pfSumAmounts(closed);

    // Начальный капитал
    var startBalance = (dd.start_balance !== undefined && dd.start_balance !== null)
      ? Number(dd.start_balance)
      : null;

    // Если начальный баланс не пришёл из drawdown,
    // пробуем вычислить его через текущий баланс API
    var apiCurrentBalance =
      (b.current_balance !== undefined && b.current_balance !== null)
        ? Number(b.current_balance)
        : null;

    if (startBalance === null && apiCurrentBalance !== null) {
      startBalance = apiCurrentBalance - totalPnl;
    }

    // Текущий капитал приходит с сервера с учётом всех денежных событий
    var currentBalance = null;

    // Cash flows must not be reconstructed from the trade list.
    currentBalance = apiCurrentBalance;

    // Account return is computed by the server with neutral external cash flows.
    var overallPct = dd.return_pct == null ? null : Number(dd.return_pct);

    var wins = closed.filter(function (t) { return t.result_kind === "win"; }).length;
    var losses = closed.filter(function (t) { return t.result_kind === "loss"; }).length;
    var winRate = closed.length ? (wins / closed.length * 100) : (p.win_rate_pct || 0);

    // ── 1 Сколько на счёте: hero-баланс + стеклянные капсулы + фраза ──
    var nowEl = document.getElementById("pf-now");
    if (nowEl) {
      nowEl.innerHTML = "";
      var price = mkEl("div", "price mono", currentBalance !== null ? ("$" + money(currentBalance)) : "—");
      price.appendChild(mkEl("small", null, "текущий баланс · " + MENU_ASSET));
      nowEl.appendChild(price);

      var pills = mkEl("div", "pf-hero-pills");
      if (b.today_pnl !== undefined && b.today_pnl !== null && isFinite(b.today_pnl)) {
        var dayVal = Number(b.today_pnl);
        var dayCls = dayVal > 0 ? "tag-profit" : (dayVal < 0 ? "tag-loss" : "tag-accent");
        pills.appendChild(mkEl("span", "pill-tag " + dayCls, "За день: " + pct(dayVal)));
      }
      if (startBalance !== null && currentBalance !== null && isFinite(startBalance) && isFinite(currentBalance)) {
        var diffStart = currentBalance - startBalance;
        var diffCls = diffStart > 0 ? "tag-profit" : (diffStart < 0 ? "tag-loss" : "tag-accent");
        pills.appendChild(mkEl("span", "pill-tag " + diffCls,
          (diffStart >= 0 ? "Выше стартового: " : "Ниже стартового: ") + pfUsd(diffStart)));
      } else if (overallPct !== null && isFinite(overallPct)) {
        var retCls = overallPct > 0 ? "tag-profit" : (overallPct < 0 ? "tag-loss" : "tag-accent");
        pills.appendChild(mkEl("span", "pill-tag " + retCls, "Доходность: " + pct(overallPct)));
      }
      if (pills.children.length) nowEl.appendChild(pills);

      var say = mkEl("p", "say");
      if (closed.length) {
        say.appendChild(document.createTextNode("Результат торговли "));
        say.appendChild(mkEl("b", null, pfUsd(totalPnl)));
        if (overallPct !== null) {
          say.appendChild(document.createTextNode(", доходность счёта "));
          say.appendChild(mkEl("b", null, pct(overallPct)));
        }
        say.appendChild(document.createTextNode(" — по " + closed.length + " " +
          pfPlural(closed.length, "закрытой сделке", "закрытым сделкам", "закрытым сделкам") + "."));
      } else {
        say.appendChild(document.createTextNode("Закрытых сделок пока нет — результат появится после первой."));
      }
      nowEl.appendChild(say);
    }

    // ── 2 Главные цифры: четыре плитки ──
    var statsEl = document.getElementById("pf-stats");
    if (statsEl) {
      statsEl.appendChild(pfTile("Результат торговли", closed.length ? pfUsd(totalPnl) : "—", "сумма закрытых сделок",
        totalPnl > 0 ? "up" : (totalPnl < 0 ? "dn" : null)));
      statsEl.appendChild(pfTile("Доходность", overallPct !== null ? pct(overallPct) : "—", "к капиталу с учётом пополнений",
        overallPct > 0 ? "up" : (overallPct < 0 ? "dn" : null)));
      statsEl.appendChild(pfTile("Сделок", String(all.length),
        "активных: " + (openData.count !== undefined ? openData.count : 0)));
      statsEl.appendChild(pfTile("Win Rate", closed.length ? pct(winRate, 2).replace("+", "") : "—",
        wins + " из " + closed.length + " сделок"));
    }

    // ── 3 Как менялся капитал ──
    var curve = dd.equity_curve || [];
    var cumAns = document.getElementById("pf-cum-ans");
    if (cumAns) {
      cumAns.textContent = curve.length >= 2
        ? "От $" + money(Number(dd.start_balance || 0)) + " до $" + money(Number(curve[curve.length - 1].balance)) + "."
        : "Для графика нужно минимум 2 закрытые сделки.";
    }
    var cumEl = document.getElementById("pf-cumulative");
    if (cumEl) pfRenderCumulative(cumEl, curve, dd.start_balance || 0);

    // ── Донат «Распределение сделок» ──
    var d1 = document.getElementById("pf-donut-trades");
    if (d1) pfRenderTradesDonut(d1, wins, losses);

    // Донат «по инструментам», «Лучшие инструменты» и баннер в макете
    // Портфеля отсутствуют (один инструмент — XAUUSD): контейнеры скрыты и не
    // заполняются; функции рендера оставлены без изменений.

    // ── Статистика торговли ──
    var sbEl = document.getElementById("pf-statsblock");
    if (sbEl) pfRenderStatsBlock(sbEl, o, dd, closed, p);

    // ── Последние сделки ──
    var recEl = document.getElementById("pf-recent");
    if (recEl) pfRenderRecentTrades(recEl, all);

  }

  /* ===== Плитка цифры макета (.stats > div) ===== */
  function pfTile(label, value, small, valueCls) {
    var t = mkEl("div");
    t.appendChild(mkEl("span", null, label));
    t.appendChild(mkEl("b", valueCls || null, value));
    if (small) t.appendChild(mkEl("small", null, small));
    return t;
  }

  // Сумма в долларах со знаком: +$1,234.50 / −$80.00.
  function pfUsd(v) {
    v = Number(v) || 0;
    return (v > 0 ? "+" : v < 0 ? "−" : "") + "$" + money(Math.abs(v));
  }

  /* ===== SVG: линия капитала с осями ===== */
  function pfRenderCumulative(container, closed, startBalance) {
    if (closed.length < 2) {
      container.appendChild(emptyCard("📈", "Недостаточно данных для этого графика",
        "Нужно минимум 2 закрытые сделки с суммой результата в $."));
      return;
    }
    // The server owns the cash-flow timeline; clients only draw its balances.
    var series = [startBalance].concat(closed.map(function (e) { return e.balance; }));
    var dates = [null].concat(closed.map(function (e) { return e.timestamp; }));

    var min = Math.min.apply(null, series), max = Math.max.apply(null, series);
    if (min === max) { min -= 1; max += 1; }
    var span = max - min;
    var pad = span * 0.08;
    min -= pad; max += pad;

    var W = 560, H = 150, PADX = 8, PADY = 6;
    var n = series.length;
    function x(i) { return n <= 1 ? PADX : PADX + (W - 2 * PADX) * i / (n - 1); }
    function y(v) { return H - PADY - (H - 2 * PADY) * (v - min) / (max - min); }

    var svg = document.createElementNS(NS, "svg");
    svg.setAttribute("class", "chart-svg");
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    svg.setAttribute("preserveAspectRatio", "none");

    // Мягкий акцентный градиент заливки вниз (золото в obsidian/swiss, изумруд в carbon)
    var defs = document.createElementNS(NS, "defs");
    var grad = document.createElementNS(NS, "linearGradient");
    grad.setAttribute("id", "pf-eq-grad");
    grad.setAttribute("x1", "0");
    grad.setAttribute("y1", "0");
    grad.setAttribute("x2", "0");
    grad.setAttribute("y2", "1");
    var s1 = document.createElementNS(NS, "stop");
    s1.setAttribute("offset", "0%");
    s1.setAttribute("stop-color", "var(--accent)");
    s1.setAttribute("stop-opacity", "0.28");
    var s2 = document.createElementNS(NS, "stop");
    s2.setAttribute("offset", "100%");
    s2.setAttribute("stop-color", "var(--accent)");
    s2.setAttribute("stop-opacity", "0");
    grad.appendChild(s1);
    grad.appendChild(s2);
    defs.appendChild(grad);
    svg.appendChild(defs);

    // Едва заметные горизонтальные линии сетки
    [PADY, H / 2, H - PADY].forEach(function (gy) {
      var gl = document.createElementNS(NS, "line");
      gl.setAttribute("x1", String(PADX));
      gl.setAttribute("x2", String(W - PADX));
      gl.setAttribute("y1", gy.toFixed(1));
      gl.setAttribute("y2", gy.toFixed(1));
      gl.setAttribute("class", "pf-grid-line");
      svg.appendChild(gl);
    });

    // Плавная кривая капитала через кубические Безье
    var coords = [];
    for (var j = 0; j < n; j++) coords.push([x(j), y(series[j])]);
    var lineD = "M " + coords[0][0].toFixed(1) + " " + coords[0][1].toFixed(1);
    for (var m = 0; m < coords.length - 1; m++) {
      var p0 = coords[m];
      var p1 = coords[m + 1];
      var cx = ((p0[0] + p1[0]) / 2).toFixed(1);
      lineD += " C " + cx + " " + p0[1].toFixed(1) + ", " + cx + " " + p1[1].toFixed(1) + ", " + p1[0].toFixed(1) + " " + p1[1].toFixed(1);
    }
    var areaD = lineD + " L " + coords[coords.length - 1][0].toFixed(1) + " " + (H - PADY) +
      " L " + coords[0][0].toFixed(1) + " " + (H - PADY) + " Z";

    var area = document.createElementNS(NS, "path");
    area.setAttribute("d", areaD);
    area.setAttribute("class", "chart-area pf-area-grad");
    area.setAttribute("fill", "url(#pf-eq-grad)");
    svg.appendChild(area);

    var line = document.createElementNS(NS, "path");
    line.setAttribute("d", lineD);
    line.setAttribute("fill", "none");
    line.setAttribute("class", "chart-line");
    line.setAttribute("stroke-width", "2.4");
    svg.appendChild(line);

    // Точки
    for (var k = 0; k < n; k++) {
      var dot = document.createElementNS(NS, "circle");
      dot.setAttribute("cx", coords[k][0].toFixed(1));
      dot.setAttribute("cy", coords[k][1].toFixed(1));
      dot.setAttribute("r", k === n - 1 ? "3.5" : "2.2");
      dot.setAttribute("class", "chart-line pf-chart-dot");
      dot.setAttribute("fill", k === n - 1 ? "var(--accent)" : "var(--bg-canvas, var(--bg))");
      svg.appendChild(dot);
    }

    var last = series[series.length - 1];
    var sum = mkEl("div", "chart-line-sum " + cls(last - startBalance),
      "$" + money(last) + " (" + (last - startBalance >= 0 ? "+" : "") + money(last - startBalance) + " $)");
    container.appendChild(sum);

    var wrap = mkEl("div", "pf-chart-wrap");
    var yaxis = mkEl("div", "pf-chart-yaxis");
    [max, min + (max - min) / 2, min].forEach(function (v) {
      yaxis.appendChild(mkEl("div", null, "$" + Math.round(v).toLocaleString("ru-RU")));
    });
    wrap.appendChild(yaxis);
    var mainCol = mkEl("div", "pf-chart-main");
    mainCol.appendChild(svg);
    var xaxis = mkEl("div", "pf-chart-xaxis");
    var firstDate = closed[0].timestamp, lastDate = closed[closed.length - 1].timestamp;
    xaxis.appendChild(mkEl("span", null, _fmtDate(firstDate)));
    xaxis.appendChild(mkEl("span", null, _fmtDate(lastDate)));
    mainCol.appendChild(xaxis);
    wrap.appendChild(mainCol);
    container.appendChild(wrap);
  }

  /* ===== SVG: донат «Распределение сделок» (win/loss) ===== */
  function pfRenderTradesDonut(container, wins, losses) {
    var total = wins + losses;
    if (total < 1) {
      container.appendChild(emptyCard("🍩", "Недостаточно данных", "Нужна хотя бы 1 закрытая сделка."));
      return;
    }
    var svg = pfDonutSvg([
      { value: wins, colorVar: "var(--profit, var(--green))" },
      { value: losses, colorVar: "var(--loss, var(--red))" }
    ]);
    var wrap = mkEl("div", "donut-wrap");
    wrap.appendChild(svg);
    var legend = mkEl("div", "legend");
    legend.appendChild(pfLegendRow("var(--profit, var(--green))", "Прибыльные", wins, total));
    legend.appendChild(pfLegendRow("var(--loss, var(--red))", "Убыточные", losses, total));
    wrap.appendChild(legend);
    container.appendChild(wrap);
  }

  /* ===== SVG: донат «Распределение по инструментам» ===== */
  var ASSET_COLORS = ["var(--accent-2)", "var(--blue)", "var(--green)", "var(--amber)", "var(--red)", "var(--purple)"];
  function pfRenderAssetsDonut(container, closed) {
    if (!closed.length) {
      container.appendChild(emptyCard("🍩", "Недостаточно данных", "Нет закрытых сделок за период."));
      return;
    }
    var byAsset = {};
    closed.forEach(function (t) {
      var a = t.asset || "—";
      byAsset[a] = (byAsset[a] || 0) + 1;
    });
    var assets = Object.keys(byAsset).sort(function (a, b) { return byAsset[b] - byAsset[a]; });
    var total = closed.length;
    var slices = assets.map(function (a, i) {
      return { value: byAsset[a], colorVar: ASSET_COLORS[i % ASSET_COLORS.length] };
    });
    var svg = pfDonutSvg(slices);
    var wrap = mkEl("div", "donut-wrap");
    wrap.appendChild(svg);
    var legend = mkEl("div", "legend");
    assets.forEach(function (a, i) {
      legend.appendChild(pfLegendRow(ASSET_COLORS[i % ASSET_COLORS.length], a, byAsset[a], total));
    });
    wrap.appendChild(legend);
    container.appendChild(wrap);
  }

  function pfLegendRow(colorVar, label, count, total) {
    var row = mkEl("div", "pf-legend-row");
    var dot = mkEl("span", "pf-legend-dot");
    dot.style.background = colorVar;
    row.appendChild(dot);
    row.appendChild(mkEl("span", "pf-legend-label", label));
    var p2 = total ? (count / total * 100) : 0;
    row.appendChild(mkEl("span", "pf-legend-pct", p2.toFixed(1) + "%"));
    row.appendChild(mkEl("span", "pf-legend-count", "(" + count + ")"));
    return row;
  }

  // Многосекторный SVG-донат (общий для обоих графиков).
  function pfDonutSvg(slices) {
    var R = 40, C = 2 * Math.PI * R, sw = 14;
    var total = slices.reduce(function (s, sl) { return s + sl.value; }, 0) || 1;
    var svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", "0 0 120 120");
    var g = document.createElementNS(NS, "g");
    g.setAttribute("transform", "translate(60,60) rotate(-90)");
    var track = document.createElementNS(NS, "circle");
    track.setAttribute("r", String(R)); track.setAttribute("fill", "none");
    track.setAttribute("stroke", "rgba(139,148,158,.2)"); track.setAttribute("stroke-width", String(sw));
    g.appendChild(track);
    var offset = 0;
    slices.forEach(function (sl) {
      if (sl.value <= 0) return;
      var frac = sl.value / total;
      var circle = document.createElementNS(NS, "circle");
      circle.setAttribute("r", String(R)); circle.setAttribute("fill", "none");
      circle.setAttribute("stroke", sl.colorVar); circle.setAttribute("stroke-width", String(sw));
      circle.setAttribute("stroke-dasharray", (frac * C).toFixed(1) + " " + (C * (1 - frac)).toFixed(1));
      circle.setAttribute("stroke-dashoffset", (-offset * C).toFixed(1));
      circle.setAttribute("stroke-linecap", slices.length === 1 ? "butt" : "round");
      g.appendChild(circle);
      offset += frac;
    });
    svg.appendChild(g);
    return svg;
  }

  /* ===== Таблица «Лучшие инструменты» ===== */
  function pfRenderBestInstruments(container, closed) {
    if (!closed.length) {
      container.appendChild(mkEl("div", "w-empty", "Закрытых сделок пока нет."));
      return;
    }
    var byAsset = {};
    closed.forEach(function (t) {
      var a = t.asset || "—";
      if (!byAsset[a]) byAsset[a] = { asset: a, trades: 0, wins: 0, pnl: 0, pcts: [] };
      byAsset[a].trades++;
      if (t.result_kind === "win") byAsset[a].wins++;
      if (t.result_amount !== null && t.result_amount !== undefined) byAsset[a].pnl += Number(t.result_amount);
      if (t.result_pct !== null && t.result_pct !== undefined) byAsset[a].pcts.push(Number(t.result_pct));
    });
    var rows = Object.keys(byAsset).map(function (k) { return byAsset[k]; })
      .sort(function (a, b) { return b.pnl - a.pnl; });

    var table = document.createElement("table");
    table.className = "pf-best-table";
    table.innerHTML = "<thead><tr><th>Инструмент</th><th class='num'>Сделок</th><th class='num'>Win Rate</th>" +
      "<th class='num'>Прибыль</th><th class='num'>Средний результат</th></tr></thead><tbody></tbody>";
    var tbody = table.querySelector("tbody");
    rows.forEach(function (r) {
      var wr = r.trades ? (r.wins / r.trades * 100) : 0;
      var avg = r.pcts.length ? (r.pcts.reduce(function (s, v) { return s + v; }, 0) / r.pcts.length) : null;
      var tr = document.createElement("tr");
      tr.innerHTML =
        "<td>" + r.asset + "</td>" +
        "<td class='num'>" + r.trades + "</td>" +
        "<td class='num'>" + wr.toFixed(2) + "%</td>" +
        "<td class='num " + cls(r.pnl) + "'>" + (r.pnl >= 0 ? "+" : "") + "$" + money(Math.abs(r.pnl)) + "</td>" +
        "<td class='num " + cls(avg) + "'>" + pct(avg) + "</td>";
      tbody.appendChild(tr);
    });
    container.appendChild(table);
  }

  /* ===== Статистика торговли (2 колонки) ===== */
  function pfRenderStatsBlock(container, o, dd, closed, p) {
    var profits = closed.filter(function (t) { return t.result_kind === "win" && t.result_pct != null; }).map(function (t) { return Number(t.result_pct); });
    var lossesArr = closed.filter(function (t) { return t.result_kind === "loss" && t.result_pct != null; }).map(function (t) { return Number(t.result_pct); });
    var avgProfit = profits.length ? (profits.reduce(function (s, v) { return s + v; }, 0) / profits.length) : null;
    var avgLoss = lossesArr.length ? (lossesArr.reduce(function (s, v) { return s + v; }, 0) / lossesArr.length) : null;
    var bestTrade = o.best_trade_pct == null ? null : Number(o.best_trade_pct);
    var worstTrade = o.worst_trade_pct == null ? null : Number(o.worst_trade_pct);

    // Profit Factor в долларах — общая функция, та же, что на Обзоре.
    var profitFactor = J.profitFactorUsd(closed);

    var maxDdPct = dd.max_drawdown_pct !== undefined ? dd.max_drawdown_pct : p.max_drawdown_pct;
    var maxDdAmt = dd.max_drawdown_amount || 0;
    var netProfitAmt = pfSumAmounts(closed);
    var recoveryFactor = maxDdAmt > 0 ? (netProfitAmt / maxDdAmt) : null;

    var bestStreak = pfBestWinStreak(closed);
    var bestHour = p.best_hour_utc !== undefined && p.best_hour_utc !== null ? (p.best_hour_utc + ":00") : "—";

    var colA = [
      ["Средний результат", pct(p.avg_result_pct !== undefined ? p.avg_result_pct : o.avg_trade_pct), cls(p.avg_result_pct !== undefined ? p.avg_result_pct : o.avg_trade_pct)],
      ["Лучшая сделка", bestTrade !== null && isFinite(bestTrade) ? pct(bestTrade) : "—", "pos"],
      ["Худшая сделка", worstTrade !== null && isFinite(worstTrade) ? pct(worstTrade) : "—", "neg"],
      ["Макс. просадка", maxDdPct !== undefined && maxDdPct !== null ? "-" + Math.abs(maxDdPct).toFixed(2) + "%" : "—", "neg"],
      ["Лучшая серия", bestStreak > 0 ? (bestStreak + " " + pfPlural(bestStreak, "прибыль", "прибыли", "прибылей")) : "—", ""]
    ];
    var colB = [
      ["Средняя прибыль", avgProfit !== null ? pct(avgProfit) : "—", "pos"],
      ["Средний убыток", avgLoss !== null ? pct(avgLoss) : "—", "neg"],
      ["Profit Factor", J.fmtPf(profitFactor), ""],
      ["Recovery Factor", recoveryFactor !== null ? recoveryFactor.toFixed(2) : "—", ""],
      ["Best Hour (UTC)", bestHour, ""]
    ];

    var wrap = mkEl("div", "pf-stats-v3");

    // Визуальная полоса соотношения побед и убытков (.duel-bar)
    var winsCnt = closed.filter(function (t) { return t.result_kind === "win"; }).length;
    var lossesCnt = closed.filter(function (t) { return t.result_kind === "loss"; }).length;
    var decided = winsCnt + lossesCnt;
    var winPctBar = decided ? Math.round((winsCnt / decided) * 100) : 50;
    var lossPctBar = decided ? (100 - winPctBar) : 50;

    var duelBox = mkEl("div", "pf-duel-box");
    var duelHead = mkEl("div", "pf-duel-head mono");
    duelHead.appendChild(mkEl("span", "pos", "Средняя прибыль " + (avgProfit !== null ? pct(avgProfit) : "—")));
    duelHead.appendChild(mkEl("span", "neg", "Средний убыток " + (avgLoss !== null ? pct(avgLoss) : "—")));
    duelBox.appendChild(duelHead);

    var duelBar = mkEl("div", "duel-bar");
    var dWin = mkEl("div", "duel-win");
    dWin.style.width = winPctBar + "%";
    var dLoss = mkEl("div", "duel-loss");
    dLoss.style.width = lossPctBar + "%";
    duelBar.appendChild(dWin);
    duelBar.appendChild(dLoss);
    duelBox.appendChild(duelBar);
    wrap.appendChild(duelBox);

    // Однослойный hairline-список (.metric-list) без вложенных коробок
    var dual = mkEl("div", "pf-dualstats metric-list");
    [colA, colB].forEach(function (rows) {
      var grid = mkEl("div", "stats-block");
      rows.forEach(function (r) {
        grid.appendChild(mkEl("div", "sb-k", r[0]));
        grid.appendChild(mkEl("div", "sb-v mono " + r[2], r[1]));
      });
      dual.appendChild(grid);
    });
    wrap.appendChild(dual);
    container.appendChild(wrap);
    container.appendChild(mkEl("p", "foot",
      "Проценты сделок — по движению цены. Profit Factor и Recovery Factor — в долларах, просадка — от баланса."));
  }

  /* ===== Таблица «Последние сделки» ===== */
  function pfRenderRecentTrades(container, all) {
    var closed = pfClosedTrades(all).slice().sort(function (a, b) {
      return new Date(b.closed_at || b.opened_at) - new Date(a.closed_at || a.opened_at);
    });
    var recent = closed.slice(0, 6);
    if (!recent.length) {
      container.appendChild(mkEl("div", "w-empty", "Закрытых сделок пока нет."));
      return;
    }
    var table = document.createElement("table");
    table.className = "tbl pf-trades-table";
    table.innerHTML = "<thead><tr><th>Инструмент</th><th>Направление</th><th class='num'>Объем</th>" +
      "<th class='num'>Вход</th><th class='num'>Выход</th><th class='num'>% по движению цены</th>" +
      "<th class='num'>Прибыль</th><th>Дата</th></tr></thead><tbody></tbody>";
    var tbody = table.querySelector("tbody");
    recent.forEach(function (t) {
      var tr = document.createElement("tr");
      var dir = (t.direction || "—").toUpperCase();
      var resultPct = t.result_pct !== null && t.result_pct !== undefined ? Number(t.result_pct) : null;
      var resultAmt = t.result_amount !== null && t.result_amount !== undefined ? Number(t.result_amount) : null;
      tr.innerHTML =
        "<td>" + (t.asset || "—") + "</td>" +
        "<td><span class='pf-dir " + (dir === "SELL" ? "sell" : "buy") + "'>" + dir + "</span></td>" +
        "<td class='num'>" + (t.lot_size !== null && t.lot_size !== undefined ? t.lot_size : "—") + "</td>" +
        "<td class='num'>" + t.entry_price + "</td>" +
        "<td class='num'>" + (t.exit_price !== null && t.exit_price !== undefined ? t.exit_price : "—") + "</td>" +
        "<td class='num " + cls(resultPct) + "'>" + (resultPct !== null ? pct(resultPct) : "—") + "</td>" +
        "<td class='num " + cls(resultAmt) + "'>" + (resultAmt !== null ? pfUsd(resultAmt) : "—") + "</td>" +
        "<td>" + _fmtDate(t.closed_at || t.opened_at) + "</td>";
      tbody.appendChild(tr);
    });
    container.appendChild(table);
  }

  /* ===== Баннер снизу ===== */
  function pfRenderBanner(container, winRate, closedCount) {
    var positive = closedCount === 0 || winRate >= 50;
    var wrap = mkEl("div", "pf-banner" + (positive ? "" : " warn"));
    var textBox = mkEl("div", "pf-banner-text");
    if (closedCount === 0) {
      textBox.appendChild(mkEl("div", "pfb-title", "👋 Начните торговать"));
      textBox.appendChild(mkEl("div", "pfb-sub", "Запишите первую сделку, чтобы увидеть аналитику портфеля."));
    } else if (positive) {
      textBox.appendChild(mkEl("div", "pfb-title", "🏆 Держите темп! 💪"));
      textBox.appendChild(mkEl("div", "pfb-sub", "Вы показываете отличные результаты. Продолжайте в том же духе!"));
    } else {
      textBox.appendChild(mkEl("div", "pfb-title", "⚠️ Стоит пересмотреть подход"));
      textBox.appendChild(mkEl("div", "pfb-sub", "Win-rate ниже 50% — загляните в статистику и разберите последние сделки."));
    }
    wrap.appendChild(textBox);
    var btn = mkEl("button", "pf-banner-btn", "📊 Анализировать стратегию");
    btn.type = "button";
    btn.addEventListener("click", function () { J.navigate("analysis"); });
    wrap.appendChild(btn);
    container.appendChild(wrap);
  }

  // --- 💼 Пополнить / Снять (балансовые транзакции через существующий движок) ---

  function bindDepositWithdraw() {
    var depBtn = document.getElementById("deposit-submit");
    var depInput = document.getElementById("deposit-amount");
    if (depBtn && depInput) depBtn.addEventListener("click", function () {
      submitBalanceTx("DEPOSIT", depInput, "deposit");
    });
    var wdBtn = document.getElementById("withdraw-submit");
    var wdInput = document.getElementById("withdraw-amount");
    if (wdBtn && wdInput) wdBtn.addEventListener("click", function () {
      submitBalanceTx("WITHDRAWAL", wdInput, "withdraw");
    });
  }

  function submitBalanceTx(txType, input, containerKey) {
    var el = J.resultContainers[containerKey];
    if (!el) return;
    var amount = parseFloat(input.value);
    if (isNaN(amount) || amount <= 0) {
      setMenuError("Введите корректную сумму больше 0.");
      return;
    }
    clearResultEl(el);
    setMenuLoading(true);
    menuRequest("/api/portfolio/balance", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ asset: MENU_ASSET, tx_type: txType, amount: amount })
    }).then(function (res) {
      setMenuLoading(false);
      if (!res.ok) {
        setMenuError((res.data && res.data.detail) ? res.data.detail : ("Ошибка сервера: " + res.status));
        return;
      }
      showText(el, "✅ Операция выполнена.\n\nТекущий баланс: **" + money(res.data.current_balance) + "**");
    }).catch(function () {
      setMenuLoading(false);
      setMenuError("Не удалось связаться с сервером.");
    });
  }

  /* --- экспорты для других модулей --- */
  Object.assign(J, {
    menuPortfolio: menuPortfolio,
    bindDepositWithdraw: bindDepositWithdraw,
  });
})(window.JARVIS);
