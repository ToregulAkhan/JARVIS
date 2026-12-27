/* ============================================================
 * js/screens/news.js
 * AI News Analysis: редакционный отчёт (.ne-root) за выбранный период.
 * ============================================================
 * Паттерн: (function (J) { ... })(window.JARVIS); импорты —
 * алиасы из J, экспорты — Object.assign(J, {...}).
 * Все DOM-узлы собираются безопасно (textContent / mkEl), без innerHTML.
 */
(function (J) {
  "use strict";

  /* --- импорты из других модулей --- */
  var MENU_ASSET = J.MENU_ASSET;
  var resultContainers = J.resultContainers;
  var mkEl = J.mkEl;
  var emptyCard = J.emptyCard;
  var renderInto = J.renderInto;
  var menuRequest = J.menuRequest;
  var menuRun = J.menuRun;

  function pad2(n) { return (n < 10 ? "0" : "") + n; }

  // Склонение «новость/новости/новостей» — совпадает с app.news_market_context.plural_news().
  function pluralNews(count) {
    count = Number(count) || 0;
    var mod100 = count % 100, mod10 = count % 10, word;
    if (mod100 >= 11 && mod100 <= 14) word = "новостей";
    else if (mod10 === 1) word = "новость";
    else if (mod10 >= 2 && mod10 <= 4) word = "новости";
    else word = "новостей";
    return count + " " + word;
  }

  function pluralRu(count, one, few, many) {
    count = Number(count) || 0;
    var mod100 = count % 100, mod10 = count % 10, word;
    if (mod100 >= 11 && mod100 <= 14) word = many;
    else if (mod10 === 1) word = one;
    else if (mod10 >= 2 && mod10 <= 4) word = few;
    else word = many;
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

  function makeEyebrow(text, tone) {
    return mkEl("span", "ne-eyebrow" + (tone ? " " + tone : ""), text);
  }

  function makeBadge(text, variant, isMono) {
    return mkEl("span", "ne-badge ne-badge-" + (variant || "muted") + (isMono ? " mono" : ""), text);
  }

  // Безопасно делит текст на первое предложение (заголовок) и остаток (абзац),
  // не разрывая десятичные числа вроде $3,632.41 или +32.1%.
  function splitHeadlineAndLead(raw) {
    var clean = String(raw || "").replace(/\s+/g, " ").trim();
    if (!clean) {
      return { headline: null, lead: "Недостаточно данных для развёрнутого анализа." };
    }
    var m = clean.match(/^(.{18,}?[.!?])\s+([А-ЯЁA-Z0-9«"(\[].+)$/);
    if (m && m[1] && m[2]) {
      return { headline: m[1].trim(), lead: m[2].trim() };
    }
    return { headline: null, lead: clean };
  }

  // Если до первого «:» не более maxLen символов — выделяем заголовок.
  function splitColonTitle(raw, maxLen) {
    var clean = String(raw || "").replace(/\s+/g, " ").trim();
    var limit = maxLen || 95;
    var idx = clean.indexOf(":");
    if (idx > 0 && idx <= limit) {
      var title = clean.slice(0, idx).trim();
      var body = clean.slice(idx + 1).trim();
      if (title && body) return { title: title, body: body };
    }
    return { title: null, body: clean };
  }

  // Делит длинный абзац (>220 символов) на 1–2 первых предложения и скрытое продолжение.
  function splitLongBody(raw) {
    var clean = String(raw || "").replace(/\s+/g, " ").trim();
    if (clean.length <= 220) return { summary: clean, rest: null };
    var cutIdx = -1;
    var re = /[.!?](?=\s+)/g;
    var match;
    while ((match = re.exec(clean)) !== null) {
      var endPos = match.index + 1;
      if (endPos >= 140 && endPos <= 220) {
        cutIdx = endPos;
        break;
      }
      if (endPos > 220 && cutIdx === -1 && endPos <= 300) {
        cutIdx = endPos;
        break;
      }
      if (endPos >= 80 && endPos < 140) {
        cutIdx = endPos;
      }
    }
    if (cutIdx === -1) return { summary: clean, rest: null };
    var summary = clean.slice(0, cutIdx).trim();
    var rest = clean.slice(cutIdx).trim();
    if (rest.length < 20) return { summary: clean, rest: null };
    return { summary: summary, rest: rest };
  }

  // Вертикальный список источников (без эмодзи 🔗):
  // ≤24ч — имя + ссылка (до 8 + кнопка «…и ещё N» / «Свернуть»), дольше — уникальные имена.
  function buildSourceChips(selected, hours) {
    selected = selected || [];
    var list = mkEl("div", "ne-sources-list");
    if (!selected.length) {
      list.appendChild(mkEl("div", "ne-empty-line", "Источники не указаны"));
      return { node: list, count: 0 };
    }

    var makeSourceItem = function (labelText, href) {
      var el;
      if (href) {
        el = document.createElement("a");
        el.className = "ne-source-item";
        el.href = href;
        el.target = "_blank";
        el.rel = "noopener noreferrer";
      } else {
        el = mkEl("div", "ne-source-item ne-source-item-static");
      }
      el.appendChild(mkEl("span", "ne-source-name", labelText));
      el.appendChild(mkEl("span", "ne-source-arrow mono", href ? "↗" : "·"));
      return el;
    };

    if (hours <= 24) {
      var MAX_SOURCES = 8;
      var shown = selected.slice(0, MAX_SOURCES);
      var hidden = selected.slice(MAX_SOURCES);
      var toggle = null;
      shown.forEach(function (n) {
        list.appendChild(makeSourceItem(n.source || "Источник", n.link || null));
      });
      if (hidden.length) {
        var hiddenNodes = [];
        toggle = mkEl("button", "ne-source-toggle", "…и ещё " + hidden.length);
        toggle.type = "button";
        if (typeof toggle.addEventListener === "function") {
          toggle.addEventListener("click", function () {
            var collapsed = hiddenNodes.length === 0;
            if (collapsed) {
              hidden.forEach(function (n) {
                var item = makeSourceItem(n.source || "Источник", n.link || null);
                list.insertBefore(item, toggle);
                hiddenNodes.push(item);
              });
              toggle.textContent = "Свернуть";
            } else {
              hiddenNodes.forEach(function (item) {
                if (item.parentNode) item.parentNode.removeChild(item);
              });
              hiddenNodes = [];
              toggle.textContent = "…и ещё " + hidden.length;
            }
          });
        }
        list.appendChild(toggle);
      }
      return { node: list, count: selected.length };
    }

    var seen = {}, unique = [];
    selected.forEach(function (n) {
      var src = n.source || "Источник";
      if (!seen[src]) { seen[src] = true; unique.push(src); }
    });
    unique.forEach(function (name) {
      list.appendChild(makeSourceItem(name, null));
    });
    return { node: list, count: unique.length };
  }

  function highlightActivePeriod(hours) {
    if (!document || typeof document.querySelectorAll !== "function") return;
    var buttons = document.querySelectorAll('#screen-news .seg button[data-action="news"]');
    var target = String(hours);
    for (var i = 0; i < buttons.length; i++) {
      var b = buttons[i];
      var hVal = (b.dataset && b.dataset.hours) ? String(b.dataset.hours) : String(b.getAttribute("data-hours") || "");
      var isAct = hVal === target;
      if (b.classList) b.classList.toggle("active", isAct);
    }
  }

  // Кэш отчётов по периодам в sessionStorage (ключи "cache:news:24h/5d/15d/30d",
  // последний выбранный период — "cache:news:last").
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

  var SEVERITY_BADGE = { CRITICAL: "loss", HIGH: "loss", MEDIUM: "accent", LOW: "muted" };

  function buildFactorColumn(tone, title, items) {
    var isBull = tone === "bull";
    var panel = mkEl("section", "ne-panel ne-span-6");
    var head = mkEl("div", "ne-card-head");
    head.appendChild(makeEyebrow(title, isBull ? "profit" : "loss"));
    var arr = Array.isArray(items) ? items : [];
    head.appendChild(makeBadge(pluralRu(arr.length, "фактор", "фактора", "факторов"), isBull ? "profit" : "loss", false));
    panel.appendChild(head);

    var list = mkEl("div", "ne-factors-list");
    if (!arr.length) {
      list.appendChild(mkEl("p", "ne-empty-line", "Факторы за выбранный период не выделены."));
    } else {
      arr.forEach(function (rawText) {
        var item = mkEl("div", "ne-factor-item " + (isBull ? "bull" : "bear"));
        var parts = splitColonTitle(rawText, 95);
        if (parts.title) {
          item.appendChild(mkEl("div", "ne-factor-title", parts.title));
        }
        var bodySplit = splitLongBody(parts.body);
        item.appendChild(mkEl("p", "ne-factor-summary", bodySplit.summary));
        if (bodySplit.rest) {
          var details = document.createElement("details");
          details.className = "ne-factor-more";
          var summary = document.createElement("summary");
          summary.textContent = "Читать полный разбор ▸";
          details.appendChild(summary);
          details.appendChild(mkEl("p", null, bodySplit.rest));
          item.appendChild(details);
        }
        list.appendChild(item);
      });
    }
    panel.appendChild(list);
    return panel;
  }

  function formatReactionLine(n) {
    var reaction = n.market_reaction || {};
    var reactionLabels = {
      consistent: "совпало",
      amplified: "усилилось",
      dampened: "ослабло (уже в цене)",
      inverse: "обратная реакция",
      unknown: "нет ожидаемого направления",
      neutral: "нейтральное ожидание"
    };
    if (reaction.status !== "ok") return "Реакция: нет данных";
    var line = "Реакция: " + (reaction.windows || []).map(function (w) {
      return (w.change_pct >= 0 ? "+" : "") + w.change_pct.toFixed(2) + "% за " + w.hours + "ч";
    }).join(" / ") + " · " + (reactionLabels[reaction.reaction_type] || "нет данных");
    if (reaction.from_market_open) line += " · от открытия рынка";
    if (reaction.shared_news_count > 1) line += " · реакция общая для " + pluralNews(reaction.shared_news_count);
    if ((reaction.windows || []).some(function (w) { return w.possible_contract_roll; })) {
      line += " · возможное искажение из-за смены контракта GC=F";
    }
    return line;
  }

  function renderNewsReport(d, hours, container) {
    highlightActivePeriod(hours);
    var el0 = container || resultContainers["news-result"];
    if (!el0) return;
    if (d.empty) {
      renderInto(el0, emptyCard("📭", "Новостей за период нет",
        d.message || "Пока нечего анализировать по золоту за выбранный период."));
      return;
    }

    var rep = d.report || {};
    var periodLabel = periodLabels[hours] || ("Последние " + hours + " часов");

    // Время анализа в таймзоне пользователя (GMT+5).
    var now = new Date();
    var utcMs = now.getTime() + now.getTimezoneOffset() * 60000;
    var gmt5 = new Date(utcMs + 5 * 3600 * 1000);
    var timeStr = pad2(gmt5.getUTCDate()) + "." + pad2(gmt5.getUTCMonth() + 1) + "." + gmt5.getUTCFullYear() +
                  " " + pad2(gmt5.getUTCHours()) + ":" + pad2(gmt5.getUTCMinutes());

    var sentiment = String(rep.sentiment || "NEUTRAL").toUpperCase();
    var sentimentArrow = { BULLISH: "↗", NEUTRAL: "→", BEARISH: "↘" }[sentiment] || "→";
    var sentimentCls = { BULLISH: "bull", NEUTRAL: "neut", BEARISH: "bear" }[sentiment] || "neut";
    var sentimentTone = { BULLISH: "profit", NEUTRAL: "", BEARISH: "loss" }[sentiment] || "";
    var sentimentLabel = { BULLISH: "Бычье", NEUTRAL: "Нейтральное", BEARISH: "Медвежье" }[sentiment] || "Нейтральное";

    // Класс news-grid сохранён рядом с .ne-root для проверки непустого отчёта в navigation.js
    var root = mkEl("div", "ne-root news-grid");

    // ═══════════════════════════════════════════════════════════════
    // СЕКЦИЯ 1 — Верхняя 12-колоночная сетка (.ne-bento: 8 + 4)
    // ═══════════════════════════════════════════════════════════════
    var topBento = mkEl("div", "ne-bento");

    // Левая колонка (.ne-panel.ne-hero.ne-span-8) — Главный AI-бриф
    var hero = mkEl("section", "ne-panel ne-hero ne-span-8");
    var heroTop = mkEl("div", "ne-hero-top");

    var sentChip = mkEl("div", "ne-sent-chip");
    sentChip.appendChild(mkEl("div", "ne-sent-icon " + sentimentCls, sentimentArrow));
    var sentMeta = mkEl("div", "ne-sent-meta");
    sentMeta.appendChild(makeEyebrow("Настроение рынка", sentimentTone));
    sentMeta.appendChild(mkEl("div", "ne-sent-label", sentimentLabel));
    sentChip.appendChild(sentMeta);
    heroTop.appendChild(sentChip);

    var heroBadges = mkEl("div", "ne-hero-badges");
    heroBadges.appendChild(makeBadge(periodLabel, "accent", false));
    heroBadges.appendChild(makeBadge(pluralNews(d.selected_count || 0) + " · " + timeStr + " GMT+5", "muted", true));
    heroTop.appendChild(heroBadges);
    hero.appendChild(heroTop);

    var brief = splitHeadlineAndLead(rep.general_analysis);
    if (brief.headline) {
      hero.appendChild(mkEl("h2", "ne-headline", brief.headline));
    }
    hero.appendChild(mkEl("p", "ne-lead", brief.lead));

    // Полоса баланса драйверов
    var posFactors = Array.isArray(rep.positive_factors) ? rep.positive_factors : [];
    var negFactors = Array.isArray(rep.negative_factors) ? rep.negative_factors : [];
    var totalBal = posFactors.length + negFactors.length;
    var bullPct = totalBal ? Math.round((posFactors.length / totalBal) * 100) : 50;
    var bearPct = totalBal ? (100 - bullPct) : 50;

    var balance = mkEl("div", "ne-balance");
    var balLabels = mkEl("div", "ne-balance-labels mono");
    balLabels.appendChild(mkEl("span", "ne-text-profit", "Драйверы роста · " + bullPct + "%"));
    balLabels.appendChild(mkEl("span", "ne-text-loss", "Риски давления · " + bearPct + "%"));
    balance.appendChild(balLabels);

    var balTrack = mkEl("div", "ne-balance-track");
    var balBull = mkEl("div", "ne-balance-bull");
    balBull.style.width = bullPct + "%";
    var balBear = mkEl("div", "ne-balance-bear");
    balBear.style.width = bearPct + "%";
    balTrack.appendChild(balBull);
    balTrack.appendChild(balBear);
    balance.appendChild(balTrack);
    hero.appendChild(balance);
    topBento.appendChild(hero);

    // Правая колонка (.ne-span-4.ne-side-stack): 2 отдельные карточки
    var sideStack = mkEl("div", "ne-span-4 ne-side-stack");

    // Карточка 1: Контекст рынков
    var ctxCard = mkEl("aside", "ne-panel ne-compact");
    var cross = rep.cross_asset || {};
    var tech = rep.technical_period || {};
    var marketDefs = [
      { key: "DXY", label: "DXY (Доллар)", suffix: "%", empty: "нет свежих торгов" },
      { key: "US10Y", label: "US10Y (Доходн.)", suffix: " б.п.", empty: "—" },
      { key: "VIX", label: "VIX (Риск)", suffix: "%", empty: "—" },
      { key: "oil", label: "Нефть", suffix: "%", empty: "—" },
      { key: "silver", label: "Серебро", suffix: "%", empty: "—" },
      { key: "SP500", label: "S&P 500", suffix: "%", empty: "—" }
    ];
    var anyOnline = (tech.status === "ok") || marketDefs.some(function (m) {
      var q = cross[m.key];
      return q && q.status === "ok" && Number.isFinite(q.change);
    });

    var ctxHead = mkEl("div", "ne-card-head");
    ctxHead.appendChild(makeEyebrow("Контекст рынков"));
    ctxHead.appendChild(makeBadge(anyOnline ? "Онлайн" : "Выходные", anyOnline ? "profit" : "muted", false));
    ctxCard.appendChild(ctxHead);

    var ctxList = mkEl("div", "ne-ctx-list");
    // Первая строка — GC=F (Золото)
    var gcRow = mkEl("div", "ne-ctx-row");
    gcRow.appendChild(mkEl("span", "ne-ctx-label", "GC=F (Золото)"));
    if (tech.status === "ok" && Number.isFinite(tech.change_pct)) {
      var gcText = (tech.change_pct >= 0 ? "+" : "") + tech.change_pct.toFixed(2) + "%";
      if (Number.isFinite(tech.low) && Number.isFinite(tech.high)) {
        gcText += " · $" + tech.low.toFixed(0) + "–$" + tech.high.toFixed(0);
      }
      gcRow.appendChild(mkEl("strong", "ne-ctx-val mono " + (tech.change_pct >= 0 ? "ne-text-profit" : "ne-text-loss"), gcText));
    } else {
      gcRow.appendChild(mkEl("strong", "ne-ctx-val mono ne-text-muted", "рынок закрыт"));
    }
    ctxList.appendChild(gcRow);

    marketDefs.forEach(function (m) {
      var row = mkEl("div", "ne-ctx-row");
      row.appendChild(mkEl("span", "ne-ctx-label", m.label));
      var q = cross[m.key] || {};
      if (q.status === "ok" && Number.isFinite(q.change)) {
        var valStr = (q.change >= 0 ? "+" : "") + q.change.toFixed(2) + m.suffix;
        var valCls = q.change > 0 ? "ne-text-profit" : (q.change < 0 ? "ne-text-loss" : "");
        row.appendChild(mkEl("strong", "ne-ctx-val mono " + valCls, valStr));
      } else {
        row.appendChild(mkEl("strong", "ne-ctx-val mono ne-text-muted", m.empty));
      }
      ctxList.appendChild(row);
    });
    ctxCard.appendChild(ctxList);

    if (tech.status === "ok" && tech.possible_contract_roll) {
      ctxCard.appendChild(mkEl("p", "ne-ctx-note ne-ctx-warn",
        "Возможное искажение изменения из-за смены контракта GC=F за период."));
    }
    ctxCard.appendChild(mkEl("p", "ne-ctx-note",
      "Часовые свечи GC=F; котировки обновляются с открытием торговой сессии."));
    sideStack.appendChild(ctxCard);

    // Карточка 2: Источники
    var srcCard = mkEl("aside", "ne-panel ne-compact");
    var srcBuilt = buildSourceChips(d.selected_news, hours);
    var srcHead = mkEl("div", "ne-card-head");
    srcHead.appendChild(makeEyebrow("Источники"));
    srcHead.appendChild(makeBadge(pluralRu(srcBuilt.count, "лента", "ленты", "лент"), "muted", true));
    srcCard.appendChild(srcHead);
    srcCard.appendChild(srcBuilt.node);
    sideStack.appendChild(srcCard);

    topBento.appendChild(sideStack);
    root.appendChild(topBento);

    // ═══════════════════════════════════════════════════════════════
    // СЕКЦИЯ 2 — «Главные факторы по силе влияния» (3-col .ne-drivers-grid)
    // ═══════════════════════════════════════════════════════════════
    if (rep.factors && rep.factors.length) {
      var driversSec = mkEl("div", "ne-section");
      var driversHead = mkEl("div", "ne-section-head");
      driversHead.appendChild(makeEyebrow("Главные факторы по силе влияния"));
      var breadthLine = "Широта относится ко всему периоду.";
      if (rep.factors.some(function (f) { return !f.horizon_from_ai; })) {
        breadthLine += " Без AI горизонт принят как разовый.";
      }
      driversHead.appendChild(mkEl("span", "ne-section-sub", breadthLine));
      driversSec.appendChild(driversHead);

      var maxScore = 0;
      rep.factors.forEach(function (f) {
        if (Number.isFinite(f.score)) {
          var absVal = Math.abs(f.score);
          if (absVal > maxScore) maxScore = absVal;
        }
      });
      if (maxScore <= 0) maxScore = 1;

      var driversGrid = mkEl("div", "ne-drivers-grid");
      rep.factors.forEach(function (f, idx) {
        var card = mkEl("article", "ne-driver-card");
        var top = mkEl("div", "ne-driver-top");
        var isNeg = Number.isFinite(f.score) && f.score < 0;
        top.appendChild(mkEl("span", "ne-rank-num mono" + (isNeg ? " ne-text-loss" : ""), "#" + pad2(idx + 1)));

        var meter = mkEl("div", "ne-impact-meter");
        var hasScore = Number.isFinite(f.score);
        meter.appendChild(mkEl("span", "ne-impact-val mono" + (isNeg ? " ne-text-loss" : " ne-text-profit"),
          hasScore ? String(f.score) : "—"));
        if (hasScore) {
          var track = mkEl("div", "ne-impact-track");
          var bar = mkEl("div", "ne-impact-bar" + (isNeg ? " neg" : ""));
          var pctWidth = Math.max(14, Math.min(100, Math.round((Math.abs(f.score) / maxScore) * 100)));
          bar.style.width = pctWidth + "%";
          track.appendChild(bar);
          meter.appendChild(track);
        }
        top.appendChild(meter);
        card.appendChild(top);

        var split = splitColonTitle(f.text, 95);
        if (split.title) {
          card.appendChild(mkEl("h3", "ne-driver-title", split.title));
          if (split.body) card.appendChild(mkEl("p", "ne-driver-body", split.body));
        } else {
          card.appendChild(mkEl("p", "ne-driver-body", split.body));
        }
        driversGrid.appendChild(card);
      });
      driversSec.appendChild(driversGrid);
      root.appendChild(driversSec);
    }

    // ═══════════════════════════════════════════════════════════════
    // СЕКЦИЯ 3 — «Позитивные факторы» vs «Негативные факторы» (6 + 6)
    // ═══════════════════════════════════════════════════════════════
    var factorsBento = mkEl("div", "ne-bento");
    factorsBento.appendChild(buildFactorColumn("bull", "Позитивные факторы", posFactors));
    factorsBento.appendChild(buildFactorColumn("bear", "Негативные факторы", negFactors));
    root.appendChild(factorsBento);

    // ═══════════════════════════════════════════════════════════════
    // СЕКЦИЯ 4 — «Основные причины» (5) + «Отобранные новости» (7)
    // ═══════════════════════════════════════════════════════════════
    var hasSelected = Array.isArray(d.selected_news) && d.selected_news.length > 0;
    var bottomBento = mkEl("div", "ne-bento");

    var reasonsPanel = mkEl("section", "ne-panel " + (hasSelected ? "ne-span-5" : "ne-span-12"));
    reasonsPanel.appendChild(makeEyebrow("Основные причины"));
    var reasonsList = mkEl("div", "ne-takeaways-list");
    var reasons = Array.isArray(rep.main_reasons) ? rep.main_reasons : [];
    if (!reasons.length) {
      reasonsList.appendChild(mkEl("p", "ne-empty-line", "Основные причины за период не выделены."));
    } else {
      reasons.forEach(function (reason, idx) {
        var row = mkEl("div", "ne-takeaway-row");
        row.appendChild(mkEl("span", "ne-tk-num mono", pad2(idx + 1)));
        row.appendChild(mkEl("p", "ne-tk-text", reason));
        reasonsList.appendChild(row);
      });
    }
    reasonsPanel.appendChild(reasonsList);
    bottomBento.appendChild(reasonsPanel);

    if (hasSelected) {
      var newsPanel = mkEl("section", "ne-panel ne-span-7");
      var newsHead = mkEl("div", "ne-card-head");
      newsHead.appendChild(makeEyebrow("Отобранные новости"));
      newsHead.appendChild(makeBadge(pluralNews(d.selected_news.length), "muted", true));
      newsPanel.appendChild(newsHead);

      var newsList = mkEl("div", "ne-news-list");
      d.selected_news.forEach(function (n) {
        var row = mkEl("div", "ne-news-row");
        var mainCol = mkEl("div", "ne-news-main");
        mainCol.appendChild(mkEl("div", "ne-news-title", n.translated_title || n.title || ""));

        var meta = mkEl("div", "ne-news-meta");
        var sev = String(n.severity || "MEDIUM").toUpperCase();
        meta.appendChild(makeBadge(n.severity || "—", SEVERITY_BADGE[sev] || "muted", true));
        if (n.source) {
          meta.appendChild(mkEl("span", "ne-news-source", n.source));
        }
        if (sev === "CRITICAL" || sev === "HIGH") {
          meta.appendChild(mkEl("span", "ne-news-reaction mono", formatReactionLine(n)));
        }
        mainCol.appendChild(meta);
        row.appendChild(mainCol);

        if (n.link) {
          var lnk = document.createElement("a");
          lnk.className = "ne-src-link";
          lnk.href = n.link;
          lnk.target = "_blank";
          lnk.rel = "noopener noreferrer";
          lnk.textContent = "Открыть ↗";
          row.appendChild(lnk);
        }
        newsList.appendChild(row);
      });
      newsPanel.appendChild(newsList);
      bottomBento.appendChild(newsPanel);
    }

    root.appendChild(bottomBento);
    renderInto(el0, root);
  }

  // Показ последнего выбранного периода при заходе на экран news.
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
