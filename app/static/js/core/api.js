/* ============================================================
 * js/api.js
 * Обёртки над fetch для меню: menuRequest (fetch -> {ok,status,data}) и
menuRun (спиннер -> запрос -> рендер/ошибка).
 * ============================================================
 * Модуль Фазы 1: выделен из jarvis.html без изменения поведения.
 * Паттерн: (function (J) { ... })(window.JARVIS); импорты —
 * алиасы из J, экспорты — Object.assign(J, {...}).
 */
(function (J) {
  "use strict";

  /* --- импорты из других модулей --- */
  var resultContainers = J.resultContainers;
  var clearResultEl = J.clearResultEl;
  var setMenuLoading = J.setMenuLoading;
  var setMenuError = J.setMenuError;

  /* ===== тело модуля (перенесено 1:1 из jarvis.html) ===== */





  // fetch → { ok, status, data }. Сеть отвечает JSON всегда (даже ошибки —

  // FastAPI detail), но на случай пустого тела не роняемся.

  // Local requests do not require a key. Retain optional production credentials.
  function authFetch(url, options) {
    var opts = Object.assign({}, options || {});
    if (["POST", "PUT", "PATCH", "DELETE"].includes((opts.method || "GET").toUpperCase())) {
      var key = sessionStorage.getItem("jarvis-api-key");
      opts.headers = Object.assign({}, opts.headers || {});
      if (key) opts.headers["X-API-Key"] = key;
    }
    if ((opts.method || "GET").toUpperCase() === "POST" && /\/api\/(trades|portfolio\/balance)$/.test(url)) {
      // Reuse the options object on retries to retain the same operation identity.
      if (options) {
        options.headers = Object.assign({}, options.headers || {});
        options.headers["Idempotency-Key"] = options.headers["Idempotency-Key"] || crypto.randomUUID();
        opts.headers["Idempotency-Key"] = options.headers["Idempotency-Key"];
      }
    }
    return fetch(url, opts).then(function (response) {
      if (response.status === 401) sessionStorage.removeItem("jarvis-api-key");
      return response;
    });
  }

  function menuRequest(url, options) {
    var opts = options || {};
    // Без кэша: Portfolio/журнал всегда отдают свежие цифры (на случай любого
    // промежуточного кэша). Для POST/DELETE это не влияет, для GET — страховка.
    opts.cache = "no-store";
    return authFetch(url, opts).then(function (r) {
      return r.json().then(function (d) {
        return { ok: r.ok, status: r.status, data: d };
      }).catch(function () {
        return { ok: r.ok, status: r.status, data: null };
      });
    });
  }



  // YouTube-style Skeleton Loaders только для 3 экранов:
  // "analysis" (Анализ рынка), "news-result" (Анализ новостей), "calendar" (Экон. календарь).
  // Все DOM-узлы создаются безопасно через document.createElement (без innerHTML).
  function skEl(tag, cls) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    return n;
  }

  function skShimmer(cls, w, h) {
    var n = skEl("div", "sk-shimmer" + (cls ? " " + cls : ""));
    if (w) n.style.width = w;
    if (h) n.style.height = h;
    return n;
  }

  function skHeadRow(leftW, rightW) {
    var row = skEl("div", "sk-row-between");
    row.appendChild(skShimmer("sk-eyebrow", leftW || "128px"));
    if (rightW) row.appendChild(skShimmer("sk-pill", rightW));
    return row;
  }

  function skKvRows(count) {
    var list = skEl("div", "sk-kv-list");
    var widths = [
      ["38%", "34%"],
      ["44%", "40%"],
      ["36%", "46%"],
      ["42%", "28%"],
      ["34%", "32%"]
    ];
    for (var i = 0; i < count; i++) {
      var w = widths[i % widths.length];
      var row = skEl("div", "sk-kv-row");
      row.appendChild(skShimmer("sk-line", w[0]));
      row.appendChild(skShimmer("sk-line", w[1]));
      list.appendChild(row);
    }
    return list;
  }

  function buildAnalysisSkeleton(root) {
    // 1) Верхний ряд (7 + 5): Hero цены/диапазона + Карточка вердикта
    var row1 = skEl("div", "sk-bento");

    var hero = skEl("div", "sk-panel sk-span-7");
    hero.appendChild(skHeadRow("150px", "118px"));
    hero.appendChild(skShimmer("sk-price", "210px"));
    var subStack = skEl("div", "sk-stack-sm");
    subStack.appendChild(skShimmer("sk-line", "88%"));
    subStack.appendChild(skShimmer("sk-line", "64%"));
    hero.appendChild(subStack);
    var rangeWrap = skEl("div", "sk-range-wrap");
    rangeWrap.appendChild(skHeadRow("110px", "124px"));
    rangeWrap.appendChild(skShimmer("sk-bar", "100%"));
    hero.appendChild(rangeWrap);
    row1.appendChild(hero);

    var verdict = skEl("div", "sk-panel sk-span-5");
    verdict.appendChild(skHeadRow("96px", "126px"));
    verdict.appendChild(skShimmer("sk-title", "84%"));
    verdict.appendChild(skKvRows(4));
    row1.appendChild(verdict);
    root.appendChild(row1);

    // 2) Горизонтальная лента из 6 ячеек (1W..15M + ATR)
    var ribbon = skEl("div", "sk-tf-ribbon");
    for (var t = 0; t < 6; t++) {
      var cell = skEl("div", "sk-tf-cell");
      cell.appendChild(skHeadRow("48%", "26px"));
      cell.appendChild(skShimmer("sk-line-lg", "72%"));
      cell.appendChild(skShimmer("sk-line-sm", "82%"));
      ribbon.appendChild(cell);
    }
    root.appendChild(ribbon);

    // 3) Средний ряд (6 + 6): Лестница уровней (5 строк) + Сетка сценариев 2×2
    var row3 = skEl("div", "sk-bento");

    var levels = skEl("div", "sk-panel sk-span-6");
    levels.appendChild(skHeadRow("140px", "114px"));
    var lad = skEl("div", "sk-stack-sm");
    for (var l = 0; l < 5; l++) {
      var lr = skEl("div", "sk-ladder-row");
      lr.appendChild(skShimmer("sk-line", "118px"));
      lr.appendChild(skShimmer("sk-line", (68 + (l % 3) * 10) + "%"));
      lr.appendChild(skShimmer("sk-pill", "78px"));
      lad.appendChild(lr);
    }
    levels.appendChild(lad);
    row3.appendChild(levels);

    var scen = skEl("div", "sk-panel sk-span-6");
    scen.appendChild(skHeadRow("148px", "96px"));
    var scGrid = skEl("div", "sk-grid-2");
    for (var s = 0; s < 4; s++) {
      var sc = skEl("div", "sk-sub-card");
      sc.appendChild(skHeadRow("68%", "36px"));
      sc.appendChild(skShimmer("sk-bar-sm", "100%"));
      sc.appendChild(skShimmer("sk-line", "90%"));
      sc.appendChild(skShimmer("sk-line-sm", "72%"));
      scGrid.appendChild(sc);
    }
    scen.appendChild(scGrid);
    row3.appendChild(scen);
    root.appendChild(row3);

    // 4) Нижняя карточка графика (height: 260px)
    var chartPanel = skEl("div", "sk-panel");
    chartPanel.appendChild(skHeadRow("170px", "180px"));
    chartPanel.appendChild(skShimmer("sk-chart-box", "100%", "260px"));
    root.appendChild(chartPanel);
  }

  function buildNewsSkeleton(root) {
    // 1) Верхний ряд (8 + 4): Hero брифа + стек Контекст рынков / Источники
    var row1 = skEl("div", "sk-bento");

    var hero = skEl("div", "sk-panel sk-span-8");
    var topRow = skEl("div", "sk-row-between");
    var sent = skEl("div", "sk-row-gap");
    sent.appendChild(skShimmer("sk-icon-sq", "48px", "48px"));
    var sentText = skEl("div", "sk-stack-xs");
    sentText.appendChild(skShimmer("sk-eyebrow", "110px"));
    sentText.appendChild(skShimmer("sk-title", "124px"));
    sent.appendChild(sentText);
    topRow.appendChild(sent);
    var badges = skEl("div", "sk-row-gap");
    badges.appendChild(skShimmer("sk-pill", "116px"));
    badges.appendChild(skShimmer("sk-pill", "128px"));
    topRow.appendChild(badges);
    hero.appendChild(topRow);

    hero.appendChild(skShimmer("sk-title", "88%"));
    var lead = skEl("div", "sk-stack-sm");
    lead.appendChild(skShimmer("sk-line", "100%"));
    lead.appendChild(skShimmer("sk-line", "94%"));
    lead.appendChild(skShimmer("sk-line", "74%"));
    hero.appendChild(lead);

    var bal = skEl("div", "sk-range-wrap");
    bal.appendChild(skHeadRow("132px", "126px"));
    bal.appendChild(skShimmer("sk-bar", "100%"));
    hero.appendChild(bal);
    row1.appendChild(hero);

    var stack = skEl("div", "sk-span-4 sk-side-stack");
    var ctx = skEl("div", "sk-panel sk-compact");
    ctx.appendChild(skHeadRow("126px", "76px"));
    ctx.appendChild(skKvRows(5));
    stack.appendChild(ctx);

    var src = skEl("div", "sk-panel sk-compact");
    src.appendChild(skHeadRow("92px", "68px"));
    var srcList = skEl("div", "sk-stack-sm");
    srcList.appendChild(skShimmer("sk-source-bar", "100%"));
    srcList.appendChild(skShimmer("sk-source-bar", "100%"));
    srcList.appendChild(skShimmer("sk-source-bar", "84%"));
    src.appendChild(srcList);
    stack.appendChild(src);

    row1.appendChild(stack);
    root.appendChild(row1);

    // 2) 3-колоночный ряд главных факторов (.sk-grid-3)
    var drivers = skEl("div", "sk-grid-3");
    for (var d = 0; d < 3; d++) {
      var dc = skEl("div", "sk-panel sk-compact");
      dc.appendChild(skHeadRow("62px", "90px"));
      dc.appendChild(skShimmer("sk-line-lg", "82%"));
      dc.appendChild(skShimmer("sk-line", "96%"));
      dc.appendChild(skShimmer("sk-line", "74%"));
      drivers.appendChild(dc);
    }
    root.appendChild(drivers);

    // 3) Нижний ряд 6 + 6 (Позитивные / Негативные факторы)
    var row3 = skEl("div", "sk-bento");
    for (var col = 0; col < 2; col++) {
      var fp = skEl("div", "sk-panel sk-span-6");
      fp.appendChild(skHeadRow("146px", "82px"));
      for (var f = 0; f < 2; f++) {
        var fi = skEl("div", "sk-factor-row");
        fi.appendChild(skShimmer("sk-line-lg", "76%"));
        fi.appendChild(skShimmer("sk-line", "96%"));
        fi.appendChild(skShimmer("sk-line", "82%"));
        fp.appendChild(fi);
      }
      row3.appendChild(fp);
    }
    root.appendChild(row3);
  }

  function buildCalendarSkeleton(root) {
    // 1) Верхняя компактная панель сводки недели
    var top = skEl("div", "sk-panel sk-compact");
    top.appendChild(skHeadRow("160px", "108px"));
    top.appendChild(skShimmer("sk-title", "64%"));
    var pills = skEl("div", "sk-row-gap");
    pills.appendChild(skShimmer("sk-pill", "108px"));
    pills.appendChild(skShimmer("sk-pill", "124px"));
    pills.appendChild(skShimmer("sk-pill", "96px"));
    top.appendChild(pills);
    root.appendChild(top);

    // 2) Основная панель расписания: 6 строк событий (.sk-cal-row)
    var listPanel = skEl("div", "sk-panel");
    listPanel.appendChild(skHeadRow("144px", "88px"));
    var list = skEl("div", "sk-cal-list");
    for (var i = 0; i < 6; i++) {
      var row = skEl("div", "sk-cal-row");
      row.appendChild(skShimmer("sk-line-lg", "60px"));
      var mid = skEl("div", "sk-stack-xs");
      mid.appendChild(skShimmer("sk-line-lg", (56 + (i % 3) * 14) + "%"));
      mid.appendChild(skShimmer("sk-line-sm", (40 + (i % 2) * 18) + "%"));
      row.appendChild(mid);
      row.appendChild(skShimmer("sk-pill", "76px"));
      list.appendChild(row);
    }
    listPanel.appendChild(list);
    root.appendChild(listPanel);
  }

  function buildSkeleton(containerKey) {
    if (containerKey !== "analysis" && containerKey !== "news-result" && containerKey !== "calendar") {
      return null;
    }
    var root = skEl("div", "sk-root");
    root.setAttribute("aria-busy", "true");
    root.setAttribute("aria-label", "Загрузка…");
    if (containerKey === "analysis") buildAnalysisSkeleton(root);
    else if (containerKey === "news-result") buildNewsSkeleton(root);
    else if (containerKey === "calendar") buildCalendarSkeleton(root);
    return root;
  }

  // Общий прогон запроса: скелетон (для analysis/news-result/calendar) или
  // стандартный спиннер → запрос → рендер/ошибка в контейнер экрана.
  var _menuRunInFlight = {};

  function menuRun(containerKey, request, render) {
    var el = resultContainers[containerKey];
    if (!el) return;
    if (_menuRunInFlight[containerKey]) return;
    _menuRunInFlight[containerKey] = true;
    clearResultEl(el);
    var sk = buildSkeleton(containerKey);
    if (sk !== null) {
      setMenuLoading(false);
      el.appendChild(sk);
      el.style.display = "block";
    } else {
      setMenuLoading(true);
    }
    request().then(function (res) {
      setMenuLoading(false);
      if (!res.ok) {
        if (sk !== null) clearResultEl(el);
        setMenuError((res.data && res.data.detail) ? res.data.detail : ("Ошибка сервера: " + res.status));
        return;
      }
      try { render(res.data); }
      catch (e) {
        if (sk !== null) clearResultEl(el);
        setMenuError("Не удалось отобразить результат.");
      }
    }).catch(function () {
      setMenuLoading(false);
      if (sk !== null) clearResultEl(el);
      setMenuError("Не удалось связаться с сервером.");
    }).finally(function () {
      _menuRunInFlight[containerKey] = false;
    });
  }

  /* --- экспорты для других модулей --- */
  Object.assign(J, {
    authFetch: authFetch,
    menuRequest: menuRequest,
    menuRun: menuRun,
    buildSkeleton: buildSkeleton,
  });
})(window.JARVIS);
