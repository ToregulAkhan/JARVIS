/* ============================================================
 * js/news.js
 * AI News Analysis: чипы источников, факторы, отчёт за период.
 * ============================================================
 * Модуль Фазы 1: выделен из jarvis.html без изменения поведения.
 * Паттерн: (function (J) { ... })(window.JARVIS); импорты —
 * алиасы из J, экспорты — Object.assign(J, {...}).
 */
(function (J) {
  "use strict";

  /* --- импорты из других модулей --- */
  var MENU_ASSET = J.MENU_ASSET;
  var resultContainers = J.resultContainers;
  var mkEl = J.mkEl;
  var chip = J.chip;
  var panelCard = J.panelCard;
  var emptyCard = J.emptyCard;
  var renderInto = J.renderInto;
  var menuRequest = J.menuRequest;
  var menuRun = J.menuRun;

  /* ===== тело модуля (перенесено 1:1 из jarvis.html) ===== */



  // --- 📰 AI News Analysis (период) ---

  // Структура блоков повторяет format_news_period_report() (app/bot/formatters.py):

  // заголовок → период → «проанализировано N» → время анализа (GMT+5) →

  // источники → причины/позитив/негатив/общий анализ → настроение рынка.

  function pad2(n) { return (n < 10 ? "0" : "") + n; }

  // Блок факторов: заголовок + маркированный список. tone — цвет полосы.

  function factorBlock(tone, title, items) {
    var blk = mkEl("div", "factor-block" + (tone ? " " + tone : ""));
    blk.appendChild(mkEl("h4", null, title));
    var ul = mkEl("ul", "dots");
    (items || []).forEach(function (s) { ul.appendChild(mkEl("li", null, s)); });
    if (!items || !items.length) ul.appendChild(mkEl("li", "muted", "—"));
    blk.appendChild(ul);
    return blk;
  }



  // Чипы источников: ≤24ч — имя + ссылка (до 12), дольше — уникальные имена.

  function buildSourceChips(selected, hours) {
    selected = selected || [];
    var box = mkEl("div", "src-chips");
    if (!selected.length) {
      box.appendChild(mkEl("span", "muted", "• —"));
      return box;
    }
    var makeChip = function (labelText, href) {
      var c = mkEl("span", "src-chip");
      c.appendChild(mkEl("span", "sc-icon", "🔗"));
      if (href) {
        var a = document.createElement("a");
        a.href = href; a.target = "_blank"; a.rel = "noopener noreferrer";
        a.textContent = labelText;
        c.appendChild(a);
      } else {
        c.appendChild(document.createTextNode(labelText));
      }
      return c;
    };
    if (hours <= 24) {
      var MAX_SOURCES = 12;
      var shown = selected.slice(0, MAX_SOURCES);
      var hidden = selected.slice(MAX_SOURCES);
      var toggle = null;
      function addChipNodes(items) {
        items.forEach(function (n) {
          box.insertBefore(makeChip(n.source || "Источник", n.link || null), toggle);
        });
      }
      addChipNodes(shown);
      if (hidden.length) {
        var hiddenChips = [];
        toggle = mkEl("button", "src-chip src-chip-toggle", "…и ещё " + hidden.length);
        toggle.type = "button";
        toggle.addEventListener("click", function () {
          var collapsed = hiddenChips.length === 0;
          if (collapsed) {
            hidden.forEach(function (n) {
              var c = makeChip(n.source || "Источник", n.link || null);
              box.insertBefore(c, toggle);
              hiddenChips.push(c);
            });
            toggle.textContent = "Свернуть";
          } else {
            hiddenChips.forEach(function (c) { if (c.parentNode) c.parentNode.removeChild(c); });
            hiddenChips = [];
            toggle.textContent = "…и ещё " + hidden.length;
          }
        });
        box.appendChild(toggle);
      }
    } else {
      var seen = {}, unique = [];
      selected.forEach(function (n) {
        var src = n.source || "Источник";
        if (!seen[src]) { seen[src] = true; unique.push(src); }
      });
      unique.forEach(function (name) { box.appendChild(makeChip(name, null)); });
    }
    return box;
  }



  // Кэш отчётов по периодам в sessionStorage (ключи "cache:news:24h/5d/15d/30d",
  // последний выбранный период — "cache:news:last"): переживает переходы между
  // разделами и перезагрузку страницы (F5), очищается браузером при закрытии
  // вкладки/окна. Чтение/запись обёрнуты в try/catch — в приватном режиме или
  // при переполнении квоты кэш просто отключается (запросы уходят как обычно).
  var _newsCacheKeys = { 24: "cache:news:24h", 120: "cache:news:5d", 360: "cache:news:15d", 720: "cache:news:30d" };
  var _newsCacheLastKey = "cache:news:last";

  function readNewsCache(hours) {
    try { return JSON.parse(sessionStorage.getItem(_newsCacheKeys[hours] || "cache:news:" + hours) || "null"); }
    catch (e) { return null; }
  }

  function writeNewsCache(hours, d) {
    try {
      sessionStorage.setItem(_newsCacheKeys[hours] || "cache:news:" + hours, JSON.stringify(d));
      sessionStorage.setItem(_newsCacheLastKey, String(hours));
    } catch (e) { /* кэш недоступен — не сохраняем */ }
  }

  function readNewsLastPeriod() {
    try {
      var h = parseInt(sessionStorage.getItem(_newsCacheLastKey) || "0", 10);
      return h || null;
    } catch (e) { return null; }
  }

  var periodLabels = { 24: "Последние 24 часа", 120: "Последние 5 дней", 360: "Последние 15 дней", 720: "Последние 30 дней" };

  function renderNewsReport(d, hours, container) {
    var el0 = container || resultContainers["news-result"];
    if (!el0) return;
    if (d.empty) {
      renderInto(el0, emptyCard("📭", "Новостей за период нет",
        d.message || "Пока нечего анализировать по золоту за выбранный период."));
      return;
    }
    var rep = d.report || {};
    var periodLabel = periodLabels[hours] || ("Последние " + hours + " часов");

    // Время анализа в таймзоне пользователя (GMT+5, как в formatters.py).
    var now = new Date();
    var utcMs = now.getTime() + now.getTimezoneOffset() * 60000;
    var gmt5 = new Date(utcMs + 5 * 3600 * 1000);
    var timeStr = pad2(gmt5.getUTCDate()) + "." + pad2(gmt5.getUTCMonth() + 1) + "." + gmt5.getUTCFullYear() +
                  " " + pad2(gmt5.getUTCHours()) + ":" + pad2(gmt5.getUTCMinutes());

    var sentiment = String(rep.sentiment || "NEUTRAL").toUpperCase();
    var sentimentIcon = { BULLISH: "🟢", NEUTRAL: "🟡", BEARISH: "🔴" }[sentiment] || "🟡";
    var sentimentLabel = { BULLISH: "Бычье", NEUTRAL: "Нейтральное", BEARISH: "Медвежье" }[sentiment] || "Нейтральное";

    var wrap = mkEl("div", "result-wrap");

    // 1. Meta-чипы: период / новостей / время анализа
    var chipsRow = mkEl("div", "meta-chips");
    chipsRow.appendChild(chip("📅 Период", periodLabel));
    chipsRow.appendChild(chip("📊 Проанализировано", String(d.selected_count || 0) + " новостей"));
    chipsRow.appendChild(chip("🕒 Анализ", timeStr + " GMT+5"));
    wrap.appendChild(chipsRow);

    // 2. Sentiment banner — крупный блок настроения рынка
    var banner = mkEl("div", "sentiment-banner " + sentiment.toLowerCase());
    banner.appendChild(mkEl("span", "s-icon", sentimentIcon));
    var btext = mkEl("div");
    btext.appendChild(mkEl("div", "s-title", "Настроение рынка"));
    btext.appendChild(mkEl("div", "s-text", sentimentLabel));
    banner.appendChild(btext);
    wrap.appendChild(banner);

    // 3. Источники — карточка с чипами
    var srcCard = panelCard();
    srcCard.appendChild(mkEl("div", "sb-title", "🔗 Источники"));
    srcCard.appendChild(buildSourceChips(d.selected_news, hours));
    wrap.appendChild(srcCard);

    // 4. Факторы — два цветных блока рядом + причины на всю ширину
    var grid = mkEl("div", "factors-grid");
    grid.appendChild(factorBlock("green", "🟢 Позитивные факторы", rep.positive_factors));
    grid.appendChild(factorBlock("red", "🔴 Негативные факторы", rep.negative_factors));
    wrap.appendChild(grid);
    wrap.appendChild(factorBlock("", "📌 Основные причины", rep.main_reasons));

    // 5. Общий анализ — выделенная цитата
    var quote = mkEl("div", "analysis-quote");
    quote.appendChild(mkEl("div", "sb-title", "🧠 Общий анализ новостей"));
    quote.appendChild(mkEl("p", null, rep.general_analysis || "Недостаточно данных для развёрнутого анализа."));
    wrap.appendChild(quote);

    // 6. Отобранные новости — карточки с severity-пиллом
    if (d.selected_news && d.selected_news.length) {
      var newsCard = panelCard();
      newsCard.appendChild(mkEl("div", "sb-title", "📌 Отобранные новости"));
      var list = mkEl("div", "news-list");
      d.selected_news.slice(0, 6).forEach(function (n) {
        var item = mkEl("div", "news-item");
        item.appendChild(mkEl("span", "pill n-sev " + String(n.severity || "MEDIUM").toLowerCase(), n.severity || "—"));
        var body = mkEl("div");
        body.appendChild(mkEl("div", "n-title", n.translated_title || n.title || ""));
        if (n.source || n.link) {
          var srcLine = mkEl("div", "n-source", n.source || "");
          if (n.link) {
            var lnk = document.createElement("a");
            lnk.href = n.link; lnk.target = "_blank"; lnk.rel = "noopener noreferrer";
            lnk.textContent = " 🔗";
            srcLine.appendChild(lnk);
          }
          body.appendChild(srcLine);
        }
        item.appendChild(body);
        list.appendChild(item);
      });
      newsCard.appendChild(list);
      wrap.appendChild(newsCard);
    }

    renderInto(el0, wrap);
  }

  // Показ последнего выбранного периода при заходе на экран news: читает
  // кэш из sessionStorage и рендерит его в превью-контейнер экрана news.
  // Если за сессию период не выбирался (или кэш недоступен) — ничего не
  // делает, экран остаётся просто меню периодов (пустое состояние).
  function showNewsCached() {
    var last = readNewsLastPeriod();
    if (!last) return;
    var cached = readNewsCache(last);
    var el = document.getElementById("news-cached-content");
    if (!el || !cached) return;
    renderNewsReport(cached, last, el);
  }

  function menuNews(hours) {
    hours = hours || 24;
    menuRun("news-result", function () { return menuRequest("/api/news/period?asset=" + MENU_ASSET + "&hours=" + hours); }, function (d) {
      writeNewsCache(hours, d);
      renderNewsReport(d, hours);
    });
  }

  /* --- экспорты для других модулей --- */
  Object.assign(J, {
    menuNews: menuNews,
    showNewsCached: showNewsCached,
  });
})(window.JARVIS);
