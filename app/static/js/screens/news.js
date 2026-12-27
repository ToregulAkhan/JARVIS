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

  // Склонение «новость/новости/новостей» — должно совпадать с
  // app.news_market_context.plural_news().
  function pluralNews(count) {
    count = Number(count) || 0;
    var mod100 = count % 100, mod10 = count % 10, word;
    if (mod100 >= 11 && mod100 <= 14) word = "новостей";
    else if (mod10 === 1) word = "новость";
    else if (mod10 >= 2 && mod10 <= 4) word = "новости";
    else word = "новостей";
    return count + " " + word;
  }

  // Asia/Qyzylorda (PORTFOLIO_TIMEZONE) — фиксированный UTC+5, без DST.
  function formatLocalTime(iso) {
    if (!iso) return "нет данных";
    var utcMs = new Date(iso).getTime();
    var local = new Date(utcMs + 5 * 3600 * 1000);
    return pad2(local.getUTCDate()) + "." + pad2(local.getUTCMonth() + 1) + " " +
           pad2(local.getUTCHours()) + ":" + pad2(local.getUTCMinutes()) + " (GMT+5)";
  }

  // Блок факторов: заголовок + маркированный список. tone — цвет полосы.

  function factorBlock(tone, title, items, cardCls, num) {
    var blk = newsCard(num, title, "factor-block" + (tone ? " " + tone : "") + " " + (cardCls || "s12"));
    var ul = mkEl("ul", "why");
    (items || []).forEach(function (s) { ul.appendChild(mkEl("li", null, s)); });
    if (!items || !items.length) ul.appendChild(mkEl("li", "muted", "—"));
    blk.appendChild(ul);
    return blk;
  }

  // Карточка-вопрос макета: «N  Заголовок» (только вид).
  function newsCard(num, title, cls) {
    var sec = mkEl("section", "q " + (cls || "s12"));
    var h = mkEl("h2");
    h.appendChild(mkEl("span", "n", String(num)));
    h.appendChild(document.createTextNode(title));
    sec.appendChild(h);
    return sec;
  }

  var SEVERITY_TAG = { CRITICAL: "red", HIGH: "red", MEDIUM: "gold", LOW: "mute" };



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
    var sentimentArrow = { BULLISH: "↗", NEUTRAL: "→", BEARISH: "↘" }[sentiment] || "→";
    var sentimentOrbCls = { BULLISH: "bull", NEUTRAL: "neut", BEARISH: "bear" }[sentiment] || "neut";
    var sentimentLabel = { BULLISH: "Бычье", NEUTRAL: "Нейтральное", BEARISH: "Медвежье" }[sentiment] || "Нейтральное";

    // Сетка макета: те же блоки в том же порядке, в современном виде Fluid Glass v2.
    var wrap = mkEl("div", "grid news-grid");
    var num = 0;

    // 1. Настроение рынка — современный hero-блок со стеклянным индикатором и мета-пиллами
    var nowCard = newsCard(++num, "Настроение рынка", "s6 now sentiment-card " + sentiment.toLowerCase());
    var heroRow = mkEl("div", "sentiment-hero");
    var heroMain = mkEl("div", "sentiment-hero-main");
    heroMain.appendChild(mkEl("div", "sentiment-orb " + sentimentOrbCls, sentimentArrow));
    var heroCopy = mkEl("div", "sentiment-hero-copy");
    heroCopy.appendChild(mkEl("div", "sentiment-title", sentimentLabel));
    heroCopy.appendChild(mkEl("div", "sentiment-sub", "AI-оценка фона XAUUSD · " + periodLabel));
    heroMain.appendChild(heroCopy);
    heroRow.appendChild(heroMain);
    nowCard.appendChild(heroRow);

    var chipsRow = mkEl("div", "meta-chips");
    chipsRow.appendChild(chip("Период", periodLabel));
    chipsRow.appendChild(chip("Проанализировано", pluralNews(d.selected_count || 0)));
    chipsRow.appendChild(chip("Анализ", timeStr + " GMT+5"));
    nowCard.appendChild(chipsRow);
    wrap.appendChild(nowCard);

    // 2. Источники — карточка с чипами
    var srcCard = newsCard(++num, "Источники", "s6");
    srcCard.appendChild(buildSourceChips(d.selected_news, hours));
    wrap.appendChild(srcCard);

    if (rep.cross_asset || rep.technical_period) {
      var markets = newsCard(++num, "Другие рынки", "s12");
      var marketNames = { DXY: "DXY", US10Y: "US10Y", VIX: "VIX", oil: "нефть", silver: "серебро", SP500: "S&P 500" };
      var ribbon = mkEl("div", "ticker-ribbon");
      Object.keys(marketNames).forEach(function (key) {
        var q = (rep.cross_asset || {})[key] || {};
        var hasVal = q.status === "ok" && Number.isFinite(q.change);
        var toneCls = !hasVal ? "muted" : (q.change > 0 ? "pos" : (q.change < 0 ? "neg" : ""));
        var text = marketNames[key] + (hasVal
          ? " " + (q.change >= 0 ? "+" : "") + q.change.toFixed(2) + (key === "US10Y" ? " б.п." : "%")
          : ": нет данных");
        var pill = mkEl("div", "ticker-pill " + toneCls);
        pill.appendChild(mkEl("span", "tp-line mono", text));
        ribbon.appendChild(pill);
      });
      var tech = rep.technical_period || {};
      var gcTone = tech.status !== "ok" ? "muted" : (tech.change_pct >= 0 ? "pos" : "neg");
      var gcPill = mkEl("div", "ticker-pill ticker-pill-gold " + gcTone);
      gcPill.appendChild(mkEl("span", "tp-line mono", tech.status === "ok"
        ? "GC=F " + (tech.change_pct >= 0 ? "+" : "") + tech.change_pct.toFixed(2) + "%"
        : "GC=F: нет данных"));
      ribbon.appendChild(gcPill);
      markets.appendChild(ribbon);

      var goldBox = mkEl("div", "gc-period-box");
      goldBox.appendChild(mkEl("h3", "sb-title", "Золото за выбранный период (GC=F)"));
      goldBox.appendChild(mkEl("p", "mono gc-period-line", tech.status === "ok"
        ? "Изменение: " + tech.change_pct.toFixed(2) + "% · диапазон $" + tech.low.toFixed(2) + "–$" + tech.high.toFixed(2) +
          " · положение: " + tech.range_position_pct.toFixed(1) + "%"
        : "нет данных"));
      if (tech.status === "ok") goldBox.appendChild(mkEl("p", "n-source", formatLocalTime(tech.start_at) + " — " + formatLocalTime(tech.end_at)));
      if (tech.status === "ok" && tech.possible_contract_roll) {
        goldBox.appendChild(mkEl("p", "n-source", "⚠️ Возможное искажение изменения из-за смены контракта GC=F за период"));
      }
      goldBox.appendChild(mkEl("p", "n-source", "Часовые свечи GC=F; реакция приблизительная и не доказывает причинность."));
      markets.appendChild(goldBox);
      wrap.appendChild(markets);
    }

    if (rep.factors && rep.factors.length) {
      var ranked = newsCard(++num, "Факторы по влиянию", "s12");
      var breadthLine = "Широта относится ко всему периоду.";
      if (rep.factors.some(function (f) { return !f.horizon_from_ai; })) {
        breadthLine += " Без AI горизонт принят как разовый.";
      }
      ranked.appendChild(mkEl("p", "n-source", breadthLine));
      var flist = mkEl("div", "factor-list");
      rep.factors.forEach(function (f) {
        var row = mkEl("div", "factor-row");
        var left = mkEl("div", "factor-main");
        left.appendChild(mkEl("span", "factor-dot"));
        left.appendChild(mkEl("p", "factor-text", f.text));
        row.appendChild(left);

        var right = mkEl("div", "factor-score-col");
        var hasScore = Number.isFinite(f.score);
        right.appendChild(mkEl("p", "n-source mono factor-score-txt", "⚡ Влияние: " + (hasScore ? f.score : "нет данных")));
        if (hasScore) {
          var bar = mkEl("div", "impact-bar");
          var fill = mkEl("div", "impact-fill");
          fill.style.width = Math.max(12, Math.min(100, Math.round(Math.abs(f.score) * 3.5))) + "%";
          bar.appendChild(fill);
          right.appendChild(bar);
        }
        row.appendChild(right);
        flist.appendChild(row);
      });
      ranked.appendChild(flist);
      wrap.appendChild(ranked);
    }

    // 4. Факторы — два блока рядом (пара 6/6) + причины на всю ширину
    wrap.appendChild(factorBlock("green", "Позитивные факторы", rep.positive_factors, "s6", ++num));
    wrap.appendChild(factorBlock("red", "Негативные факторы", rep.negative_factors, "s6", ++num));
    wrap.appendChild(factorBlock("", "Основные причины", rep.main_reasons, "s12", ++num));

    // 5. Общий анализ
    var quote = newsCard(++num, "Общий анализ новостей", "s12 analysis-quote");
    quote.appendChild(mkEl("p", "sub", rep.general_analysis || "Недостаточно данных для развёрнутого анализа."));
    wrap.appendChild(quote);

    // 6. Отобранные новости — стеклянные карточки-строки с тегом важности
    if (d.selected_news && d.selected_news.length) {
      var listCard = newsCard(++num, "Отобранные новости", "s12");
      var list = mkEl("div", "news-list");
      d.selected_news.forEach(function (n) {
        var item = mkEl("div", "news-item news-feed-item");
        var sev = String(n.severity || "MEDIUM").toUpperCase();
        item.appendChild(mkEl("span", "tag " + (SEVERITY_TAG[sev] || "mute") + " n-sev", n.severity || "—"));
        var body = mkEl("div", "news-feed-body");
        body.appendChild(mkEl("div", "n-title", n.translated_title || n.title || ""));
        if (n.severity === "CRITICAL" || n.severity === "HIGH") {
          var reaction = n.market_reaction || {};
          var reactionLabels = { consistent: "совпало", amplified: "усилилось", dampened: "ослабло (уже в цене)",
            inverse: "обратная реакция", unknown: "нет ожидаемого направления", neutral: "нейтральное ожидание" };
          var reactionLine = "📊 Реакция: нет данных";
          if (reaction.status === "ok") {
            reactionLine = "📊 Реакция: " + (reaction.windows || []).map(function (w) {
              return (w.change_pct >= 0 ? "+" : "") + w.change_pct.toFixed(2) + "% за " + w.hours + "ч";
            }).join(" / ") + " · " + (reactionLabels[reaction.reaction_type] || "нет данных");
            if (reaction.from_market_open) reactionLine += " · от открытия рынка";
            if (reaction.shared_news_count > 1) reactionLine += " · реакция общая для " + pluralNews(reaction.shared_news_count);
            if ((reaction.windows || []).some(function (w) { return w.possible_contract_roll; })) {
              reactionLine += " · возможное искажение из-за смены контракта GC=F";
            }
          }
          body.appendChild(mkEl("p", "n-source news-reaction-pill", reactionLine));
        }
        if (n.source || n.link) {
          var srcLine = mkEl("div", "n-source news-feed-meta", n.source || "");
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
      listCard.appendChild(list);
      wrap.appendChild(listCard);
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
