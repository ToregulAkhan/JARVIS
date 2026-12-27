/* ============================================================
 * js/analysis.js
 * Market Analysis: полный технический анализ актива.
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
  var renderInto = J.renderInto;
  var menuRequest = J.menuRequest;
  var menuRun = J.menuRun;

  /* ===== тело модуля (перенесено 1:1 из jarvis.html) ===== */



  // Тон структуры: "Bullish Trend/Pullback" → зелёный, "Bearish ..." → красный.

  function structureTone(label) {
    if (/bullish/i.test(label || "")) return "bull";
    if (/bearish/i.test(label || "")) return "bear";
    return "";
  }

  // Перевод подписи структуры на русский (п.5) — только для отображения,
  // внутренний label/ключ не меняется.
  var STRUCTURE_LABEL_RU = {
    "Bullish Trend": "бычий тренд",
    "Bearish Trend": "медвежий тренд",
    "Bullish Pullback": "бычий откат",
    "Bearish Pullback": "медвежий откат",
    "Range": "боковик"
  };

  function structureLabelRu(label) {
    return STRUCTURE_LABEL_RU[label] || label;
  }

  var TF_LABEL_RU = { "Weekly": "Неделя", "Daily": "День" };

  function tfLabelRu(tf) {
    return TF_LABEL_RU[tf] || tf;
  }

  // Та же плюрализация, что и touchesRu, но для "свеча/свечи/свечей";
  // на пределе lookback (60) показывает "60+", зеркалит _recency_ru.
  function recencyRu(ago) {
    ago = ago || 0;
    if (ago >= 60) return "смена 60+ свечей назад";
    if (ago === 0) return "смена на последней свече";
    var nAbs = Math.abs(ago);
    var word;
    if (nAbs % 100 >= 11 && nAbs % 100 <= 14) {
      word = "свечей";
    } else {
      var last = nAbs % 10;
      if (last === 1) word = "свеча";
      else if (last >= 2 && last <= 4) word = "свечи";
      else word = "свечей";
    }
    return "смена " + ago + " " + word + " назад";
  }

  // --- Zones & Scenarios helpers ---

  function fmtPrice(v) {
    return (typeof v === "number") ? v.toFixed(2) : (v === null || v === undefined ? "—" : String(v));
  }

  // Цель сценария, ограниченная 3xATR(D1) от триггера на стороне Python —
  // null означает "следующая цель не определена" (не изобретённое число).
  // byAtr: нет зон в пределах лимита -> цель = триггер ± N×ATR(D1).
  function fmtTarget(v, byAtr) {
    if (typeof v !== "number") return "следующая цель не определена";
    return byAtr ? v.toFixed(2) + " (по ATR)" : v.toFixed(2);
  }

  // Русская плюрализация "касание/касания/касаний" (1 / 2-4 / 5+, с
  // исключением 11-14), зеркалит _ru_plural/_touches_ru из market_analysis.py.
  function touchesRu(n) {
    n = n || 0;
    var nAbs = Math.abs(n);
    var word;
    if (nAbs % 100 >= 11 && nAbs % 100 <= 14) {
      word = "касаний";
    } else {
      var last = nAbs % 10;
      if (last === 1) word = "касание";
      else if (last >= 2 && last <= 4) word = "касания";
      else word = "касаний";
    }
    return n + " " + word;
  }

  function zoneKey(z) {
    return Math.round(z.low * 100) + ":" + Math.round(z.high * 100);
  }

  // Расстояние от цены до БЛИЖНЕГО края зоны (п.2), не до середины —
  // середина завышает реальную дистанцию, которую нужно пройти цене.
  // Зеркалит _zone_near_edge/_zone_distance из market_analysis.py.
  function zoneNearEdge(z, currentPrice) {
    var mid = z.mid != null ? z.mid : (z.low + z.high) / 2;
    return mid >= currentPrice ? z.low : z.high;
  }

  function zoneDistance(z, currentPrice) {
    return zoneNearEdge(z, currentPrice) - currentPrice;
  }

  // --- Контекстная строка (заменяет блоки Liquidity/OB/FVG/Confluence/
  // Premium-Discount/Momentum одной строкой под вердиктом), зеркалит
  // _context_line_ru из market_analysis.py. Чисто отображение — никакие
  // расчёты не меняются.
  var PREMIUM_DISCOUNT_RU = { "Discount Zone": "дисконт", "Premium Zone": "премиум", "Equilibrium": "равновесие" };
  var MOMENTUM_RU = {
    "Strong Bullish": "бычий (сильный)",
    "Weak Bullish": "бычий (слабый)",
    "Strong Bearish": "медвежий (сильный)",
    "Weak Bearish": "медвежий (слабый)",
    "Neutral": "нейтральный"
  };

  function divergenceLabelRu(text) {
    var labels = [];
    if (/Bearish/.test(text)) labels.push("медвежья");
    if (/Bullish/.test(text)) labels.push("бычья");
    return labels.length ? "дивергенция (" + labels.join("/") + ")" : "дивергенция";
  }

  // Остальные подписи (п.4) — только отображение, внутренние ключи
  // (verdict_label/alignment_text/news_risk) не меняются.
  var VERDICT_LABEL_RU = {
    "✅ Conditions Favorable": "✅ Условия благоприятны",
    "⚠️ Favorable Bias, Wait for Confirmation": "⚠️ Смещение благоприятно, ждём подтверждения",
    "⏳ Better to Wait": "⏳ Лучше подождать"
  };

  function verdictLabelRu(label) {
    return VERDICT_LABEL_RU[label] || label;
  }

  var ALIGNMENT_BIAS_RU = { "Neutral": "нейтрально", "Bullish": "бычье", "Bearish": "медвежье" };
  var ALIGNMENT_DESC_RU = {
    "strong agreement": "сильное согласие",
    "mixed, transitional phase": "смешанная, переходная фаза",
    "weak / divergent": "слабое / разнонаправленное"
  };

  function alignmentTextRu(text) {
    Object.keys(ALIGNMENT_BIAS_RU).forEach(function (en) {
      text = text.split(en).join(ALIGNMENT_BIAS_RU[en]);
    });
    Object.keys(ALIGNMENT_DESC_RU).forEach(function (en) {
      text = text.split(en).join(ALIGNMENT_DESC_RU[en]);
    });
    return text;
  }

  // alignment_text's raw (untranslated) format is "N/5 Bearish — desc" --
  // pull the lowercase bias token back out of it so the breakdown suffix
  // below can be computed without needing a separate overall_bias field.
  function overallBiasFromAlignmentText(text) {
    var left = String(text || "").split(" — ")[0];
    var parts = left.trim().split(/\s+/);
    return (parts[parts.length - 1] || "").toLowerCase();
  }

  // "(N из них без подтверждения EMA)" when some of the AGREEING
  // timeframes are a "Pullback" variant -- mirrors
  // _alignment_breakdown_suffix_ru from app/market_analysis.py.
  function alignmentBreakdownSuffixRu(structures, overallBias) {
    if (overallBias !== "bullish" && overallBias !== "bearish") return "";
    var pullbackLabel = overallBias === "bullish" ? "Bullish Pullback" : "Bearish Pullback";
    var n = 0;
    for (var tf in (structures || {})) {
      if (structures[tf] === pullbackLabel) n++;
    }
    return n > 0 ? (" (" + n + " из них без подтверждения EMA)") : "";
  }

  function newsRiskRu(text) {
    return text === "No High Impact News" ? "Важных новостей нет" : text;
  }

  // "📅 Важные события" — зеркалит _format_calendar_event_line из
  // app/market_analysis.py (Telegram), но строит текст из JSON (calendar_impact),
  // а не из уже отрендеренной строки.
  // Mirrors app.calendar_actuals.source_feed_label — actual_source_title is
  // stored as "<Feed>: <headline>" when the fact came from RSS, not the feed.
  var SOURCE_FEED_LABELS = ["FXStreet", "InvestingLive", "ForexLive", "ФРС"];
  function sourceFeedLabelJs(actualSourceTitle) {
    if (!actualSourceTitle) return null;
    for (var i = 0; i < SOURCE_FEED_LABELS.length; i++) {
      if (actualSourceTitle.indexOf(SOURCE_FEED_LABELS[i] + ": ") === 0) return SOURCE_FEED_LABELS[i];
    }
    return null;
  }

  // Mirrors app.news_market_context.CALENDAR_REACTION_LABELS (sync is tested).
  var CALENDAR_REACTION_LABELS_RU = {
    matched: "совпало", matched_weak: "совпало, слабо",
    against: "против ожидания", against_weak: "против ожидания, слабо",
    faded: "откатилось", flat: "нейтрально",
    neutral: "нейтральное ожидание", unknown: "нет ожидаемого направления"
  };

  // Genitive case — mirrors _plural_events_ru: always used after "для"
  // ("для N событий"), which takes genitive singular for 1 ("события")
  // and genitive PLURAL for everything else, including 2-4 ("событий"),
  // not the nominative-plural "события" count-agreement normally uses.
  function pluralEventsRu(count) {
    count = Number(count);
    var word = (count % 10 === 1 && count % 100 !== 11) ? "события" : "событий";
    return count + " " + word;
  }

  function formatReactionHoursRu(hours) {
    if (hours < 1) return Math.round(hours * 60) + "м";
    return (Number.isInteger(hours) ? hours : hours) + "ч";
  }

  var STAR_EMOJI = { 3: "⭐⭐⭐", 2: "⭐⭐" };

  function formatCountdownRu(deltaSeconds) {
    var totalMinutes = Math.floor(deltaSeconds / 60);
    var hours = Math.floor(totalMinutes / 60), minutes = totalMinutes % 60;
    if (hours >= 24) {
      var days = Math.floor(hours / 24);
      return "через " + days + " дн " + (hours % 24) + "ч";
    }
    return "через " + hours + "ч " + minutes + "м";
  }

  // Header + facts + this event's OWN verdict only — never the shared
  // group reaction/combined-verdict trailer (see calendarGroupTrailerLinesJs),
  // which must print once, after every member of a simultaneous-release
  // group, not under the first one. Mirrors _format_calendar_event_line.
  // Preview-only calendar (CALENDAR_ACTUALS_ENABLED=false): mirrors
  // _preview_event_head / _format_preview_event_lines. The lines themselves
  // (ev.preview_lines) are built once on the server.
  var UNKNOWN_HIGH_LABEL = "важное по ForexFactory";

  // ❗ instead of stars: important by ForexFactory, no gold rule of ours.
  function previewMarkJs(ev) {
    return ev.unknown_high ? "❗" : (STAR_EMOJI[ev.stars] || "");
  }

  function previewEventHeadJs(ev) {
    var parts = [ev.date_local + " " + ev.time_local];
    if (previewMarkJs(ev)) parts.push(previewMarkJs(ev));
    parts.push(ev.title + " (" + ev.country + ")");
    return parts.join(" ");
  }

  // «🎯 Все ждут» — built on the server (ev.outlook {head, text}), only shown here.
  function outlookTextJs(outlook) {
    return outlook.head + (outlook.text ? " " + outlook.text : "");
  }

  function outlookElement(outlook) {
    var el = mkEl("small", "outlook");
    el.appendChild(mkEl("b", null, outlook.head));
    if (outlook.text) el.appendChild(document.createTextNode(" " + outlook.text));
    return el;
  }

  function isPreviewUpcoming(ev) {
    return !ev.released && Array.isArray(ev.preview_lines);
  }

  // Released event in the preview-only calendar: no fact/verdict/reaction,
  // only a pointer to ForexFactory.
  var FOREXFACTORY_CALENDAR_URL = "https://www.forexfactory.com/calendar";
  var RELEASED_TEXT = "✅ вышло, факт смотри на";
  function isPreviewReleased(ev) {
    return !!ev.released && Array.isArray(ev.preview_lines);
  }

  function calendarEventLineJs(ev, nowMs) {
    if (isPreviewReleased(ev)) {
      return previewEventHeadJs(ev) + " — " + RELEASED_TEXT + " ForexFactory";
    }
    if (isPreviewUpcoming(ev)) {
      var secondsLeft = Math.max(0, (new Date(ev.time_utc).getTime() - nowMs) / 1000);
      return [previewEventHeadJs(ev) + (ev.unknown_high ? " · " + UNKNOWN_HIGH_LABEL : "") +
        " · " + formatCountdownRu(secondsLeft)]
        .concat(ev.outlook ? ["   " + outlookTextJs(ev.outlook)] : [])
        .concat(ev.preview_lines.map(function (line) { return "   " + line; })).join("\n");
    }
    var emoji = ev.verdict_emoji || "⚪";
    var starPrefix = STAR_EMOJI[ev.stars] ? (STAR_EMOJI[ev.stars] + " ") : "";
    var status = ev.released ? "✅" : "⏳";
    var header = starPrefix + status + " " + emoji + " " + ev.title + " (" + ev.country + ")";
    if (ev.released) {
      header += " — вышло " + ev.date_local + " " + ev.time_local;
    } else {
      var deltaSeconds = Math.max(0, (new Date(ev.time_utc).getTime() - nowMs) / 1000);
      header += " — " + ev.date_local + " " + ev.time_local + " · " + formatCountdownRu(deltaSeconds);
    }
    var lines = [header];
    // «🎯 Все ждут» right under the header (built on the server).
    if (!ev.released && ev.outlook) lines.push("   " + outlookTextJs(ev.outlook));
    if (ev.released) {
      var parts = [];
      if (ev.actual) {
        var fact = "Факт " + ev.actual;
        if (ev.actual_source === "news_regex" || ev.actual_source === "news_ai") {
          var feed = sourceFeedLabelJs(ev.actual_source_title);
          fact += feed ? (" (по " + feed + ")") : " (по новостям)";
        } else if (ev.actual_source === "manual") {
          fact += " (вручную)";
        }
        parts.push(fact);
      }
      if (ev.forecast) parts.push("Прогноз " + ev.forecast);
      if (ev.previous) parts.push("Пред. " + ev.previous);
      if (parts.length) lines.push("   " + parts.join(" · "));
      if (ev.member_facts_line) lines.push("   " + ev.member_facts_line);
      if (!ev.available) {
        lines.push("   ⚪ " + ev.verdict_text);
      } else {
        var prefix = emoji === "🔴" ? "плохо для золота" : emoji === "🟢" ? "хорошо для золота" : ev.verdict_text;
        var text = "   " + emoji + " " + prefix;
        if (ev.mechanism) text += ": " + ev.mechanism;
        lines.push(text);
      }
    } else {
      var preParts = [];
      if (ev.forecast) preParts.push("Прогноз " + ev.forecast);
      if (ev.previous) preParts.push("Пред. " + ev.previous);
      if (preParts.length) lines.push("   " + preParts.join(" · "));
      (ev.expectation_lines || []).forEach(function (line) { lines.push("   " + line); });
      if (ev.pre_hint) lines.push("   " + ev.pre_hint);
      var crowdLine = formatCrowdLineRu(ev.crowd_sentiment);
      if (crowdLine) lines.push("   " + crowdLine);
      (ev.news_preview_lines || []).forEach(function (line) { lines.push("   " + line); });
    }
    return lines.join("\n");
  }

  // The shared reaction (printed ONCE, not once per member) and the
  // combined verdict for a simultaneous-release group, both printed AFTER
  // every member's own line. The combined-verdict line is shown only when
  // it adds information beyond each member's own verdict: suppressed when
  // all participants agree (group_verdict.emoji set), shown only when
  // verdicts genuinely differ or a neutral ⚪ mixes with 🔴/🟢
  // (group_verdict.emoji is null for exactly that case). Mirrors
  // _format_calendar_group_trailer_lines.
  function calendarGroupTrailerLinesJs(group) {
    var lines = [];
    var anchor = group.find(function (e) { return e.reaction; }) || group[0];
    if (anchor.reaction && anchor.reaction.status === "ok" && anchor.reaction.windows && anchor.reaction.windows.length) {
      var changes = anchor.reaction.windows.map(function (w) {
        return (w.change_pct >= 0 ? "+" : "") + w.change_pct.toFixed(2) + "% за " + formatReactionHoursRu(w.hours);
      }).join(" / ");
      var anchorEmoji = anchor.verdict_emoji || "⚪";
      // "neutral" + a ⚪ verdict means there was no expectation to react
      // to in the first place -- use "без вердикта" instead of the
      // shared "нейтральное ожидание" label (which fits a genuinely
      // neutral-expected News item, not a calendar event with no verdict).
      var label = (anchor.reaction.reaction_type === "neutral" && anchorEmoji === "⚪")
        ? "без вердикта"
        : (CALENDAR_REACTION_LABELS_RU[anchor.reaction.reaction_type] || "нет данных");
      var reactionLine = "   📊 Реакция золота: " + changes + " · " + label;
      if (anchor.reaction.shared_news_count > 1) {
        reactionLine += " · общая реакция для " + pluralEventsRu(anchor.reaction.shared_news_count);
      }
      lines.push(reactionLine);
    }
    var groupVerdict = null;
    for (var i = 0; i < group.length; i++) {
      if (group[i].group_verdict) { groupVerdict = group[i].group_verdict; break; }
    }
    if (groupVerdict && !groupVerdict.emoji) {
      lines.push("   📌 Общий вердикт для " + pluralEventsRu(groupVerdict.size) + ": ⚪ неоднозначно");
    }
    return lines;
  }

  // Mirrors app.calendar_crowd_sentiment.format_crowd_line_ru.
  function formatCrowdLineRu(result) {
    if (!result) return null;
    if (result.gold_direction === "MIXED") return "🗣 Толпа ждёт: ⚪ мнения разделились";
    var arrow = result.gold_direction === "UP" ? "🟢↑" : "🔴↓";
    var line = "🗣 Толпа ждёт: золото " + arrow + " — " + result.reason +
      " (" + result.agree_count + " из " + result.materials_count + ")";
    if (result.materials_count && (result.agree_count / result.materials_count) >= 0.8) {
      line += " · всё в цене?";
    }
    return line;
  }

  // Display order — mirrors _calendar_display_items (app/market_analysis.py):
  // feed events keep their own order (released simultaneous releases
  // grouped); display-only manual events (app/manual_events.py) go into
  // the upcoming part by date, after every feed event of the same date.
  // A manual event whose date is already past (дата прошла, hide_after ещё
  // нет — «итоги подводятся») goes into the released part instead.
  function manualIsPast(m) {
    if (m.past === true) return true;
    // Запасной вариант для ответа старого бэкенда/кэша без поля past.
    return m.past === undefined && /^\d{4}-\d{2}-\d{2}$/.test(m.date_key || "") &&
      m.date_key < kzDateKey(Date.now());
  }

  function calendarDisplayItemsJs(events, manual) {
    var items = [];
    var ordered = (manual || []).slice().sort(function (a, b) {
      return (a.date_key || "") < (b.date_key || "") ? -1 : (a.date_key || "") > (b.date_key || "") ? 1 : 0;
    });
    var past = ordered.filter(manualIsPast);
    var pending = ordered.filter(function (m) { return !manualIsPast(m); });
    var i = 0;
    while (i < events.length) {
      var ev = events[i];
      var j = i;
      if (ev.released) {
        while (past.length && (past[0].date_key || "") < (ev.date_key || "")) {
          items.push({ kind: "manual", ev: past.shift() });
        }
        while (j + 1 < events.length && events[j + 1].released && events[j + 1].time_utc === ev.time_utc) {
          j++;
        }
      } else {
        while (past.length) items.push({ kind: "manual", ev: past.shift() });
        while (pending.length && (pending[0].date_key || "") < (ev.date_key || "")) {
          items.push({ kind: "manual", ev: pending.shift() });
        }
      }
      items.push({ kind: "group", group: events.slice(i, j + 1) });
      i = j + 1;
    }
    past.forEach(function (m) { items.push({ kind: "manual", ev: m }); });
    pending.forEach(function (m) { items.push({ kind: "manual", ev: m }); });
    return items;
  }

  // Manual event as text — mirrors _format_manual_event_lines. Display
  // only: no time, countdown, numbers, expectation, verdict or reaction.
  function manualEventLineJs(ev) {
    var starPrefix = STAR_EMOJI[ev.stars] ? (STAR_EMOJI[ev.stars] + " ") : "";
    var lines = [manualIsPast(ev)
      ? starPrefix + "⚪ " + ev.title + " — " + ev.date_local + " · " + (ev.status_label || "итоги подводятся")
      : starPrefix + "⏳ ⚪ " + ev.title + " — " + ev.date_local];
    if (ev.note) lines.push("   " + ev.note);
    lines.push("   ⚪ " + ev.verdict_label);
    return lines.join("\n");
  }

  function calendarImpactTextJs(block) {
    var manual = (block && block.manual_events) || [];
    if (!block || ((!block.events || !block.events.length) && !manual.length)) {
      if (block && block.feed_has_week_data === false) return "календарь этой недели ещё не загружен";
      return "Важных событий на этой неделе нет";
    }
    var now = Date.now();
    var events = block.events || [];
    var lines = [];
    calendarDisplayItemsJs(events, manual).forEach(function (item) {
      if (item.kind === "manual") {
        lines.push(manualEventLineJs(item.ev));
        return;
      }
      for (var k = 0; k < item.group.length; k++) {
        lines.push(calendarEventLineJs(item.group[k], now));
      }
      lines = lines.concat(calendarGroupTrailerLinesJs(item.group));
    });
    var hasCrowdSentiment = events.some(function (ev) { return !!ev.crowd_sentiment; });
    if (hasCrowdSentiment) {
      lines.push("💬 Это мнение рынка по новостям, не прогноз Jarvis");
    }
    return lines.join("\n");
  }

  // ===== Разметка по макету (design/jarvis_all_pages.html, «Аналитика») =====
  // Только вид: все тексты и числа берутся из ответа анализа, логика
  // группировки/порядка/вердиктов та же, что и раньше.

  // Казахстан — GMT+5 без перехода на летнее время.
  var KZ_OFFSET_MS = 5 * 3600 * 1000;
  function kzDateKey(ms) { return new Date(ms + KZ_OFFSET_MS).toISOString().slice(0, 10); }

  var WEEKDAY_RU = ["Воскресенье", "Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота"];
  function dayTitleRu(dateKey, dateLocal) {
    var wd = /^\d{4}-\d{2}-\d{2}$/.test(dateKey || "")
      ? WEEKDAY_RU[new Date(dateKey + "T00:00:00Z").getUTCDay()] + " " : "";
    return wd + (dateLocal || "");
  }

  // Абзац с выделенными кусками: parts — строки или {b: "жирный кусок"}.
  function richP(cls, parts) {
    var p = mkEl("p", cls);
    parts.forEach(function (x) {
      if (x === null || x === undefined || x === "") return;
      if (typeof x === "string") p.appendChild(document.createTextNode(x));
      else p.appendChild(mkEl("b", null, x.b));
    });
    return p;
  }

  // Карточка-вопрос макета: «N  Заголовок».
  function qCard(num, title, cls) {
    var sec = mkEl("section", "q " + (cls || "s6"));
    var h = mkEl("h2");
    h.appendChild(mkEl("span", "n", String(num)));
    h.appendChild(document.createTextNode(title));
    sec.appendChild(h);
    return sec;
  }

  // Строка события (.ev): время · название с подстроками · тег справа.
  function evRow(tm, title, subs, tag) {
    var row = mkEl("div", "ev");
    row.appendChild(mkEl("span", "tm", tm || "—"));
    var nm = mkEl("span", "nm", title);
    subs.forEach(function (s) {
      if (s) nm.appendChild(typeof s === "string" ? mkEl("small", null, s) : s);
    });
    row.appendChild(nm);
    if (tag) row.appendChild(tag);
    return row;
  }

  // Событие ленты — те же подстроки и вердикт, что раньше (факт/прогноз/
  // пред., механизм; для ожидаемых — ожидание по прогнозу и подсказка),
  // справа тег вердикта (вышедшее) или обратный отсчёт (ожидаемое).
  function buildCalendarEventRow(ev, nowMs) {
    var starPrefix = STAR_EMOJI[ev.stars] ? (STAR_EMOJI[ev.stars] + " ") : "";
    var title = starPrefix + ev.title + (ev.country ? " (" + ev.country + ")" : "");
    var subs = [];
    var tag;

    if (isPreviewReleased(ev)) {
      var releasedMark = previewMarkJs(ev);
      var row = mkEl("div", "ev");
      row.appendChild(mkEl("span", "tm", ev.time_local || "—"));
      var nm = mkEl("span", "nm", (releasedMark ? releasedMark + " " : "") + ev.title +
        (ev.country ? " (" + ev.country + ")" : ""));
      var note = mkEl("small", null, RELEASED_TEXT + " ");
      var link = mkEl("a", null, "ForexFactory");
      link.href = FOREXFACTORY_CALENDAR_URL;
      link.target = "_blank";
      link.rel = "noopener";
      note.appendChild(link);
      nm.appendChild(note);
      row.appendChild(nm);
      return row;
    }
    if (isPreviewUpcoming(ev)) {
      var left = Math.max(0, (new Date(ev.time_utc).getTime() - nowMs) / 1000);
      var mark = previewMarkJs(ev);
      var previewTitle = (mark ? mark + " " : "") + ev.title + (ev.country ? " (" + ev.country + ")" : "");
      var previewSubs = (ev.unknown_high ? [UNKNOWN_HIGH_LABEL] : [])
        .concat(ev.outlook ? [outlookElement(ev.outlook)] : [])
        .concat(ev.preview_lines);
      return evRow(ev.time_local, previewTitle, previewSubs, mkEl("span", "tag when", formatCountdownRu(left)));
    }

    if (ev.released) {
      var parts = ["вышло " + ev.date_local + " " + ev.time_local];
      if (ev.actual) {
        var fact = "Факт " + ev.actual;
        if (ev.actual_source === "news_regex" || ev.actual_source === "news_ai") {
          var feed = sourceFeedLabelJs(ev.actual_source_title);
          fact += feed ? (" (по " + feed + ")") : " (по новостям)";
        } else if (ev.actual_source === "manual") {
          fact += " (вручную)";
        }
        parts.push(fact);
      }
      if (ev.forecast) parts.push("Прогноз " + ev.forecast);
      if (ev.previous) parts.push("Пред. " + ev.previous);
      subs.push(parts.join(" · "));
      if (ev.member_facts_line) subs.push(ev.member_facts_line);

      var emoji = ev.verdict_emoji || "⚪";
      if (!ev.available) {
        subs.push(ev.verdict_text);
        tag = mkEl("span", "tag mute", "Без вердикта");
      } else {
        // Голый ⚪ («в рамках ожиданий») без механизма повторил бы текст
        // тега — показываем его один раз, в теге.
        if (emoji !== "⚪" || ev.mechanism) {
          var prefixLower = emoji === "🔴" ? "плохо для золота" : emoji === "🟢" ? "хорошо для золота" : ev.verdict_text;
          var mechLine = prefixLower;
          if (ev.mechanism) mechLine += ": " + ev.mechanism;
          subs.push(mechLine);
        }
        var tagClass = emoji === "🔴" ? "red" : emoji === "🟢" ? "green" : "mute";
        var tagLabel = emoji === "🔴" ? "Плохо для золота" : emoji === "🟢" ? "Хорошо для золота" : ev.verdict_text;
        tag = mkEl("span", "tag " + tagClass, tagLabel);
      }
    } else {
      if (ev.outlook) subs.push(outlookElement(ev.outlook));
      var preParts = [];
      if (ev.forecast) preParts.push("Прогноз " + ev.forecast);
      if (ev.previous) preParts.push("Пред. " + ev.previous);
      if (preParts.length) subs.push(preParts.join(" · "));
      (ev.expectation_lines || []).forEach(function (line) { subs.push(line); });
      if (ev.pre_hint) subs.push(ev.pre_hint);
      (ev.news_preview_lines || []).forEach(function (line) { subs.push(line); });
      var deltaSeconds = Math.max(0, (new Date(ev.time_utc).getTime() - nowMs) / 1000);
      tag = mkEl("span", "tag when", formatCountdownRu(deltaSeconds));
    }
    return evRow(ev.time_local, title, subs, tag);
  }

  // Ручное событие (app/manual_events.py) — только отображение: звёзды,
  // дата и заметка, справа серый тег «без вердикта». Без времени,
  // обратного отсчёта, чисел, ожидания и реакции.
  function buildManualEventRow(ev) {
    var starPrefix = STAR_EMOJI[ev.stars] ? (STAR_EMOJI[ev.stars] + " ") : "";
    var sub = ev.date_local + (ev.note ? " · " + ev.note : "");
    if (manualIsPast(ev)) {
      // Дата прошла, итоги ещё подводятся: строка среди прошедших событий.
      return evRow("—", starPrefix + ev.title, [sub, ev.verdict_label],
        mkEl("span", "tag mute", ev.status_label || "итоги подводятся"));
    }
    return evRow("—", starPrefix + ev.title, [sub], mkEl("span", "tag mute", ev.verdict_label));
  }

  // Первое ожидаемое событие ленты (или ручное, если лент нет) — для крупной фразы.
  function firstUpcomingTitle(events, manual) {
    for (var i = 0; i < events.length; i++) {
      var ev = events[i];
      if (!ev.released) return ev.title + " " + ev.date_local + " в " + ev.time_local;
    }
    var upcomingManual = manual.filter(function (m) { return !manualIsPast(m); });
    return upcomingManual.length ? (upcomingManual[0].title + " " + upcomingManual[0].date_local) : null;
  }

  // Блок 5 «Какие новости впереди» — та же группировка одновременных
  // релизов и тот же порядок (calendarDisplayItemsJs), что и раньше; события
  // разложены по дням. Трейлер группы (реакция/общий вердикт) и «Толпа ждёт» —
  // отдельными строками под событием.
  function buildNewsBlock(a) {
    var card = qCard(5, "Какие новости впереди");
    var cal = a.calendar_impact;
    if (!cal) {
      card.appendChild(mkEl("p", "ans", "Календарь событий недоступен"));
      card.appendChild(mkEl("p", "sub", "Новостной риск: " + newsRiskRu(a.news_risk || "—")));
      return card;
    }
    var events = cal.events || [];
    var manual = cal.manual_events || [];

    if (!events.length && !manual.length) {
      card.appendChild(mkEl("p", "ans", (cal.feed_has_week_data === false)
        ? "Календарь этой недели ещё не загружен"
        : "Важных событий на этой неделе нет"));
    } else {
      var next = firstUpcomingTitle(events, manual);
      card.appendChild(mkEl("p", "ans", next ? ("Ближайшее — " + next + ".") : "Все события недели уже вышли."));

      var now = Date.now();
      var todayKey = kzDateKey(now);
      var days = mkEl("div", "days");
      var shownExpectedLabel = false;
      var dayEl = null, dayKey = null;

      var ensureDay = function (key, dateLocal, released) {
        var k = (released ? "r:" : "u:") + (key || dateLocal || "");
        if (dayEl && dayKey === k) return dayEl;
        dayKey = k;
        dayEl = mkEl("div", "day" + (key && key === todayKey ? " today" : ""));
        dayEl.appendChild(mkEl("h3", null, dayTitleRu(key, dateLocal) + (released ? " · уже вышло" : "")));
        days.appendChild(dayEl);
        return dayEl;
      };

      calendarDisplayItemsJs(events, manual).forEach(function (item) {
        var upcoming = item.kind === "manual" ? !manualIsPast(item.ev) : !item.group[0].released;
        if (upcoming && !shownExpectedLabel) {
          days.appendChild(mkEl("div", "lad-h", "Ожидаются"));
          shownExpectedLabel = true;
          dayEl = null;
        }
        if (item.kind === "manual") {
          ensureDay(item.ev.date_key, item.ev.date_local, !upcoming).appendChild(buildManualEventRow(item.ev));
          return;
        }
        var group = item.group;
        var host = ensureDay(group[0].date_key, group[0].date_local, !upcoming);
        group.forEach(function (member) {
          host.appendChild(buildCalendarEventRow(member, now));
          if (!member.released) {
            var crowdLine = formatCrowdLineRu(member.crowd_sentiment);
            if (crowdLine) host.appendChild(mkEl("div", "ev-note crowd", crowdLine));
          }
        });
        calendarGroupTrailerLinesJs(group).forEach(function (line) {
          host.appendChild(mkEl("div", "ev-note", line.replace(/^[^A-Za-zА-Яа-яЁё0-9]+/, "")));
        });
      });
      card.appendChild(days);

      if (events.some(function (ev) { return !!ev.crowd_sentiment; })) {
        card.appendChild(mkEl("p", "foot", "Это мнение рынка по новостям, не прогноз Jarvis"));
      }
    }

    if (cal.week_start_local && cal.week_end_local) {
      card.appendChild(mkEl("p", "foot", "Неделя " + cal.week_start_local + " – " + cal.week_end_local + " · время Казахстана (GMT+5)"));
    }
    if (cal.feed_stale && cal.feed_as_of_local) {
      card.appendChild(mkEl("p", "foot", "Календарь от " + cal.feed_as_of_local + " (по Казахстану)"));
    }
    return card;
  }

  // Ближайшее событие ⭐⭐+ в ближайшие 24 часа — строка для списка причин.
  function nearestEventLine(cal, nowMs) {
    var best = null;
    ((cal && cal.events) || []).forEach(function (ev) {
      if (ev.released || (ev.stars || 0) < 2) return;
      var t = new Date(ev.time_utc).getTime();
      if (isNaN(t) || t < nowMs || t - nowMs > 24 * 3600 * 1000) return;
      if (!best || t < best.t) best = { ev: ev, t: t };
    });
    if (!best) return null;
    var day = kzDateKey(best.t) === kzDateKey(nowMs) ? "Сегодня" : "Завтра";
    return day + " в " + best.ev.time_local + " " + best.ev.title + " — возможен резкий ход";
  }

  // "🏦 COT" — зеркалит format_cot_line_ru (app/cot_service.py).
  var COT_DIRECTION_RU = {
    accumulating_longs: "наращивают лонги → ждут роста",
    reducing_longs: "сокращают лонги → осторожность",
    flat: "позиция почти не изменилась",
    unknown: "динамика недоступна"
  };

  // Числа как в Python: "6 100", знак "+"/"-".
  function cotGroup(v) { return String(Math.abs(v)).replace(/\B(?=(\d{3})+(?!\d))/g, " "); }
  function cotSigned(v) { return (v > 0 ? "+" : v < 0 ? "-" : "") + cotGroup(v); }

  // Что сдвинуло нетто: лонги, шорты или оба (по фактам, не по знаку нетто).
  function cotLongShortWhat(change, dL, dS) {
    var parts = change < 0
      ? (dL < 0 ? ["сократили лонги"] : []).concat(dS > 0 ? ["нарастили шорты"] : [])
      : (dL > 0 ? ["нарастили лонги"] : []).concat(dS < 0 ? ["сократили шорты"] : []);
    return parts.length ? parts.join(" и ") : "изменили позиции";
  }

  function cotLineJs(summary) {
    if (!summary) return null;
    var direction = COT_DIRECTION_RU[summary.direction] || COT_DIRECTION_RU.unknown;
    var conclusion = direction.split("→").pop().trim();
    var dateParts = (summary.report_date || "").split("-");
    var reportDate = dateParts.length === 3 ? dateParts[2] + "." + dateParts[1] : "";
    var change = summary.change_net_position;
    var dL = summary.change_long, dS = summary.change_short;
    if (summary.direction === "flat") {
      return "🏦 COT: чистая позиция крупных спекулянтов не изменилась (отчёт " + reportDate + ")";
    }
    if (summary.direction === "unknown" || !change) {
      return "🏦 COT: изменение позиции крупных спекулянтов неизвестно (отчёт " + reportDate + ") → " + conclusion;
    }
    var body;
    if (dL !== null && dL !== undefined && dS !== null && dS !== undefined) {
      body = "крупные спекулянты " + cotLongShortWhat(change, dL, dS) + ": лонги " + cotSigned(dL) +
        ", шорты " + cotSigned(dS) + ", нетто " + cotSigned(change);
    } else {
      body = "чистая позиция крупных спекулянтов " + (change < 0 ? "снизилась" : "выросла") + " на " + cotGroup(change);
    }
    return "🏦 COT: " + body + " (отчёт " + reportDate + ") → " + conclusion;
  }

  // Та же подпись источника данных, что и в Telegram (зеркалит source_label
  // из _format_core_report), п.5 — только отображение.
  var DATA_SOURCE_RU = {
    "twelvedata": "🛰 Источник: Twelve Data (реальные котировки)",
    "yfinance": "⚠️ Источник: Yahoo (фьючерс GC=F, не цены брокера)",
    "unknown": "⚠️ Источник данных недоступен"
  };

  function dataSourceRu(source) {
    return DATA_SOURCE_RU[source] || "⚠️ Источник данных неизвестен";
  }

  function buildContextLine(a) {
    var pdRu = PREMIUM_DISCOUNT_RU[a.premium_discount] || a.premium_discount || "—";
    // Labelled with its source timeframe so it's never read as based on
    // the same Weekly/Daily/4H zone range the "боковик" scenario uses --
    // mirrors _context_line_ru's premium_discount_source_tf handling.
    if (a.premium_discount_source_tf) {
      pdRu = pdRu + " (" + a.premium_discount_source_tf + ", от последнего импульса)";
    }
    var momentumRu = MOMENTUM_RU[a.momentum_label] || a.momentum_label || "—";
    var confluenceRu = a.confluence_text ? "есть" : "нет";
    var line = "📊 Контекст: " + pdRu + " · импульс " + momentumRu + " · confluence " + confluenceRu;
    if (a.divergence_text) line += " · " + divergenceLabelRu(a.divergence_text);
    return line;
  }

  // Разбирает buildContextLine на чипы для .ma-chip: убирает префикс
  // «📊 Контекст: » и делит по « · », которым buildContextLine САМА
  // склеивает свои части — тот же разделитель, никаких новых данных.
  // Если разбор не дал ни одной части (разделитель не найден) — отдаёт
  // исходную строку целиком одним элементом, ничего не теряя.
  function buildContextChips(a) {
    var line = buildContextLine(a);
    var prefix = "📊 Контекст: ";
    var body = line.indexOf(prefix) === 0 ? line.slice(prefix.length) : line;
    var parts = body.split(" · ").map(function (s) { return s.trim(); }).filter(Boolean);
    return parts.length ? parts : [line];
  }

  // Зона, внутри которой стоит цена (low ≤ price ≤ high), если есть.
  function zoneAtPrice(a) {
    if (typeof a.price !== "number") return null;
    var zs = a.zones || [];
    for (var i = 0; i < zs.length; i++) {
      if (zs[i].low <= a.price && a.price <= zs[i].high) return zs[i];
    }
    return null;
  }

  var STRENGTH_GEN_RU = { "сильная": "сильной", "средняя": "средней", "слабая": "слабой" };

  // Блок 1 «Что сейчас» — тёмная карточка. market_closed_banner заменяет
  // цену целиком (одна плашка, без отдельной крупной цены), как и раньше.
  function buildNowBlock(a) {
    var isGold = !a.asset || a.asset === "XAUUSD";
    var card = qCard(1, "Что сейчас с " + (isGold ? "золотом" : a.asset), "s6 now");

    if (a.market_closed_banner) {
      card.appendChild(mkEl("div", "closed", a.market_closed_banner));
    } else {
      var price = mkEl("div", "price", a.price != null ? fmtPrice(a.price) : "—");
      var small = (a.asset || MENU_ASSET) + (a.price_time_utc ? " · свеча " + a.price_time_utc : "");
      price.appendChild(mkEl("small", null, small));
      card.appendChild(price);
    }

    // Фраза из существующих полей: зона под ценой + структура D1 и 1H.
    var parts = [];
    var z = zoneAtPrice(a);
    if (z) {
      var strength = STRENGTH_GEN_RU[z.strength] ? STRENGTH_GEN_RU[z.strength] + " " : "";
      parts.push("Цена стоит ", { b: "внутри " + strength + "зоны" },
        (z.timeframe ? " (" + tfLabelRu(z.timeframe) + ")" : "") + " " + fmtPrice(z.low) + "–" + fmtPrice(z.high) + ". ");
    }
    var st = a.structures || {};
    var tfBits = [];
    if (st.Daily) tfBits.push("День — " + structureLabelRu(st.Daily));
    if (st["1H"]) tfBits.push("1H — " + structureLabelRu(st["1H"]));
    if (tfBits.length) parts.push(tfBits.join(", ") + ".");
    if (!parts.length) parts.push("Подробный разбор — в блоках ниже.");
    card.appendChild(richP("say", parts));
    return card;
  }

  // Цвет бейджа — по ОРИГИНАЛЬНОЙ (английской) метке, как и раньше.
  function verdictClass(label) {
    label = String(label || "");
    if (label.indexOf("✅ Conditions Favorable") !== -1) return "good";
    if (label.indexOf("⚠️ Favorable Bias, Wait") !== -1) return "caution";
    return "warn";
  }

  // Бейдж без ведущего emoji: «⏳ Лучше подождать» → «Лучше подождать».
  function verdictBadgeText(label) {
    var ru = verdictLabelRu(label) || "";
    return ru.replace(/^[^A-Za-zА-Яа-яЁё0-9]+/, "") || "—";
  }

  // Блок 2 «Что делать»: бейдж вердикта, причина крупно и список причин
  // из существующих полей (согласованность ТФ, контекст, ближайшее событие).
  function buildTodoBlock(a) {
    var card = qCard(2, "Что делать");
    var todo = mkEl("div", "todo");
    todo.appendChild(mkEl("div", "badge " + verdictClass(a.verdict_label), verdictBadgeText(a.verdict_label)));
    var body = mkEl("div");
    if (a.verdict_reason) body.appendChild(mkEl("p", "ans", a.verdict_reason));

    var reasons = [];
    if (a.alignment_text) {
      reasons.push("Согласованность ТФ: " + alignmentTextRu(a.alignment_text) +
        alignmentBreakdownSuffixRu(a.structures, overallBiasFromAlignmentText(a.alignment_text)));
    }
    if (a.premium_discount || a.momentum_label) {
      reasons.push("Контекст: " + buildContextChips(a).join(" · "));
    }
    var eventLine = nearestEventLine(a.calendar_impact, Date.now());
    if (eventLine) reasons.push(eventLine);

    if (reasons.length) {
      var ul = mkEl("ul", "why");
      reasons.forEach(function (r) { ul.appendChild(mkEl("li", null, r)); });
      body.appendChild(ul);
    } else if (!a.verdict_reason) {
      body.appendChild(mkEl("p", "empty-note", "Причины вердикта в ответе анализа не указаны."));
    }
    todo.appendChild(body);
    card.appendChild(todo);
    return card;
  }

  // --- Сопоставление OB/FVG/ликвидности с зонами (п.3): попадает в зону
  // (или в пределах 0.3xATR) -> инлайн-метка; иначе -> отдельная строка.
  // Зеркалит _match_ob_fvg_liquidity из market_analysis.py.
  function rangeNearZone(zone, lo, hi, atr) {
    var pad = atr ? 0.3 * atr : 0;
    return !(zone.high + pad < lo || zone.low - pad > hi);
  }

  function pointNearZone(zone, point, atr) {
    var pad = atr ? 0.3 * atr : 0;
    return zone.low - pad <= point && point <= zone.high + pad;
  }

  function parseRange(rng) {
    if (!rng || typeof rng !== "string") return null;
    var parts = rng.split("-");
    if (parts.length !== 2) return null;
    var lo = parseFloat(parts[0]), hi = parseFloat(parts[1]);
    if (isNaN(lo) || isNaN(hi)) return null;
    return [Math.min(lo, hi), Math.max(lo, hi)];
  }

  function matchObFvgLiquidity(zones, a, atr) {
    var tagMap = {};
    var extras = [];

    function addTag(zone, tag) {
      var key = zoneKey(zone);
      if (!tagMap[key]) tagMap[key] = [];
      if (tagMap[key].indexOf(tag) === -1) tagMap[key].push(tag);
    }

    function matchRange(rng, icon, inlineLabel, extraLabel, tfLabel) {
      var r = parseRange(rng);
      if (!r) return;
      var matched = false;
      zones.forEach(function (z) {
        if (rangeNearZone(z, r[0], r[1], atr)) { addTag(z, icon + inlineLabel); matched = true; }
      });
      if (!matched) {
        extras.push({ low: r[0], high: r[1], mid: (r[0] + r[1]) / 2, icon: icon, label: extraLabel, timeframe: tfLabel });
      }
    }

    function matchPoint(pointStr, icon, inlineLabel, extraLabel, tfLabel) {
      if (!pointStr || pointStr === "—") return;
      var point = parseFloat(pointStr);
      if (isNaN(point)) return;
      var matched = false;
      zones.forEach(function (z) {
        if (pointNearZone(z, point, atr)) { addTag(z, icon + inlineLabel); matched = true; }
      });
      if (!matched) {
        extras.push({ low: point, high: point, mid: point, icon: icon, label: extraLabel, timeframe: tfLabel });
      }
    }

    matchRange(a.bullish_ob, "", "OB", "OB", "4H");
    matchRange(a.bearish_ob, "", "OB", "OB", "4H");
    matchRange(a.bullish_fvg, "", "FVG", "FVG", "4H");
    matchRange(a.bearish_fvg, "", "FVG", "FVG", "4H");
    matchPoint(a.buy_liquidity, "", "ликвидность", "Ликвидность", "1H");
    matchPoint(a.sell_liquidity, "", "ликвидность", "Ликвидность", "1H");

    return { tagMap: tagMap, extras: extras };
  }

  // $/% дистанция, или «📍 цена в зоне»/«📍 цена у зоны». «в зоне» —
  // когда цена буквально внутри [low, high]; «у зоны» — когда снаружи,
  // но в пределах 0.3xATR(D1) от ближнего края (настолько малая
  // дистанция сама по себе шум, не полезное число, п.3). Проценты <
  // 0.1% — 2 знака, иначе 1. Зеркалит _format_distance_segment из
  // market_analysis.py.
  function formatDistanceSegment(delta, currentPrice, atr, inside) {
    if (inside) return "цена в зоне";
    var atZoneThreshold = atr ? 0.3 * atr : currentPrice * 0.0008;
    if (Math.abs(delta) < atZoneThreshold) return "цена у зоны";
    var pct = currentPrice ? (delta / currentPrice * 100) : 0;
    var sign = delta >= 0 ? "+" : "-";
    var pctStr = Math.abs(pct) < 0.1 ? Math.abs(pct).toFixed(2) : Math.abs(pct).toFixed(1);
    return sign + "$" + Math.abs(delta).toFixed(1) + " (" + sign + pctStr + "%)";
  }

  function capitalizeRu(word) {
    return word ? (word.charAt(0).toUpperCase() + word.slice(1)) : "—";
  }

  // Строка лесенки уровней (.lv + .zone-row): цена · пояснение · дистанция.
  function lvRow(cls, p, w, d) {
    var extra = (cls ? " " + cls : "") + (cls === "here" ? " spot" : "");
    var row = mkEl("div", "lv zone-row" + extra);
    row.appendChild(mkEl("span", "p mono", p));
    row.appendChild(mkEl("span", "w", w));
    row.appendChild(mkEl("span", "d mono", d || ""));
    return row;
  }

  // OB/FVG/ликвидность, не попавшие ни в одну зону — та же строка, что у
  // зоны, чтобы сортировалась и читалась рядом с ними.
  function buildExtraRow(item, currentPrice, atr, cls) {
    var rng = (item.low === item.high) ? fmtPrice(item.low) : (fmtPrice(item.low) + "–" + fmtPrice(item.high));
    var w = (item.icon ? item.icon + " " : "") + item.label + (item.timeframe ? " · " + tfLabelRu(item.timeframe) : "");
    var inside = item.low <= currentPrice && currentPrice <= item.high;
    return lvRow(cls, rng, w, formatDistanceSegment(zoneDistance(item, currentPrice), currentPrice, atr, inside));
  }

  // Зона: диапазон; сила + таймфрейм/касания/N-ТФ/flip/теги/🔄 в пояснении;
  // дистанция от ближнего края справа. Зоны разворота — инлайн 🔄.
  // Метки зоны: сила, ТФ, касания, N ТФ, flip, OB/FVG/ликвидность,
  // ⚠️уязвимая, 🔄 — общие для строки зоны и строки «цена здесь».
  function zoneMetaParts(z, isReversal, tags) {
    var subParts = [capitalizeRu(z.strength) + " зона"];
    if (z.timeframe) subParts.push(tfLabelRu(z.timeframe));
    subParts.push(touchesRu(z.touches));
    var tfConfirmations = z.tf_confirmations || 1;
    if (tfConfirmations >= 2) subParts.push(tfConfirmations + " ТФ");
    if (z.retested) subParts.push("flip");
    if (tags && tags.length) subParts = subParts.concat(tags);
    if (isReversal) subParts.push("🔄");
    return subParts;
  }

  function buildZoneRow(z, currentPrice, isReversal, tags, atr, cls) {
    var subParts = zoneMetaParts(z, isReversal, tags);
    var inside = z.low <= currentPrice && currentPrice <= z.high;
    return lvRow(cls, fmtPrice(z.low) + "–" + fmtPrice(z.high), subParts.join(" · "),
      formatDistanceSegment(zoneDistance(z, currentPrice), currentPrice, atr, inside));
  }

  // Границы развилки: range_low/range_high сценария боковика; если его нет —
  // числовые цены отмены медвежьего (верх) и бычьего (низ) сценариев.
  function scenarioBoundaries(scenarios) {
    var num = function (v) { return typeof v === "number" && isFinite(v); };
    var range = scenarios.filter(function (s) { return s.bias === "range" && num(s.range_low) && num(s.range_high); })[0];
    if (range) return { lo: Math.min(range.range_low, range.range_high), hi: Math.max(range.range_low, range.range_high) };
    var bear = scenarios.filter(function (s) { return s.bias === "bearish" && num(s.invalidation); })[0];
    var bull = scenarios.filter(function (s) { return s.bias === "bullish" && num(s.invalidation); })[0];
    if (bear && bull && bull.invalidation < bear.invalidation) return { lo: bull.invalidation, hi: bear.invalidation };
    return null;
  }

  var BIAS_CLASS = { bearish: "bear", bullish: "bull", range: "flat", reversal: "alt" };

  // Сценарий с наибольшим весом (первый при равенстве).
  function leadScenario(scenarios) {
    var lead = null;
    scenarios.forEach(function (s) {
      if (typeof s.probability !== "number") return;
      if (!lead || s.probability > lead.probability) lead = s;
    });
    return lead;
  }

  function buildScenarioCard(s, isLead) {
    var card = mkEl("div", "if scenario-card " + (BIAS_CLASS[s.bias] || "flat") + (isLead ? " lead top-pick" : ""));
    var h = mkEl("div", "h");
    h.appendChild(mkEl("b", null, s.name || "—"));
    h.appendChild(mkEl("span", "mono", (s.probability != null ? s.probability : "—") + "%"));
    card.appendChild(h);
    var meter = mkEl("div", "meter prob-track");
    var bar = mkEl("i", "prob-fill");
    bar.style.width = (typeof s.probability === "number" ? Math.max(0, Math.min(100, s.probability)) : 0) + "%";
    meter.appendChild(bar);
    card.appendChild(meter);
    card.appendChild(mkEl("p", null, "Триггер: " + (s.trigger || "—")));
    if (s.bias === "range") {
      // Диапазон: только границы, никаких «целей» — текущая цена не
      // должна показываться как цель.
      card.appendChild(richP(null, ["Границы: ", { b: fmtPrice(s.range_low) + "–" + fmtPrice(s.range_high) }]));
      card.appendChild(mkEl("p", null,
        "Отмена сценария: закрытие ниже " + fmtPrice(s.range_low) + " или выше " + fmtPrice(s.range_high)));
    } else {
      card.appendChild(richP(null, ["Цель 1: ", { b: fmtTarget(s.target1, s.target1_by_atr) },
        " · Цель 2: ", { b: fmtTarget(s.target2, s.target2_by_atr) }]));
      card.appendChild(mkEl("p", null, "Отмена сценария: " + fmtPrice(s.invalidation)));
    }
    return card;
  }

  // Блок 4 «Что может произойти» — сценарии с весами, лидер выделен.
  function buildScenariosBlock(a) {
    var card = qCard(4, "Что может произойти");
    var scenarios = a.scenarios || [];
    if (!scenarios.length) {
      card.appendChild(mkEl("p", "ans", "Сценарии пока не сформированы"));
      return card;
    }
    var lead = leadScenario(scenarios);
    if (lead) {
      card.appendChild(mkEl("p", "ans", "Больший вес — «" + (lead.name || "—") + "» (" + lead.probability + "%)" +
        (lead.trigger ? ": " + lead.trigger : "") + "."));
    }
    var ifs = mkEl("div", "ifs scenario-grid");
    scenarios.forEach(function (s) { ifs.appendChild(buildScenarioCard(s, s === lead)); });
    card.appendChild(ifs);
    card.appendChild(mkEl("p", "foot", "Проценты — оценка веса сценария, не статистическая вероятность."));
    if (a.scenarios_ai_summary) card.appendChild(mkEl("p", "sub", a.scenarios_ai_summary));
    return card;
  }

  // Блок 3 «Где важные уровни» — лесенка: сопротивления выше, границы
  // развилки, текущая цена, поддержки ниже. Те же данные/фильтр (5×ATR)/
  // сортировка/лимит 4 на сторону, что и раньше. Всё через mkEl/textContent.
  function buildLevelsBlock(a) {
    var card = qCard(3, "Где важные уровни");
    var zones = a.zones || [];
    var vulnerable = a.vulnerable_zones || [];
    var reversal = a.reversal_zones || [];
    var bounds = scenarioBoundaries(a.scenarios || []);
    var scen = a.scenarios || [];
    var hasBull = scen.some(function (s) { return s.bias === "bullish"; });
    var hasBear = scen.some(function (s) { return s.bias === "bearish"; });

    if (bounds) {
      card.appendChild(mkEl("p", "ans", "Две границы решают всё: " + fmtPrice(bounds.lo) + " снизу и " + fmtPrice(bounds.hi) + " сверху."));
    } else if (zones.length) {
      card.appendChild(mkEl("p", "ans", "Ближайшие зоны выше и ниже цены."));
    }
    if (!zones.length && !bounds) {
      card.appendChild(mkEl("p", "ans", "Зон рядом с ценой нет"));
      return card;
    }

    var currentPrice = a.price || 0;
    var atr = a.atr;
    var reversalKeys = {};
    reversal.forEach(function (z) { reversalKeys[zoneKey(z)] = true; });
    var vulnerableKeys = {};
    vulnerable.forEach(function (z) { vulnerableKeys[zoneKey(z)] = true; });

    // Только зоны в пределах 5xATR(D1) от цены (п.3) — несколько близких
    // уровней лучше стены далёких (например -13%), не имеющих значения.
    var maxListDist = atr ? 5 * atr : currentPrice * 0.05;
    var nearby = zones.filter(function (z) { return Math.abs(zoneDistance(z, currentPrice)) <= maxListDist; });

    // OB/FVG/ликвидность, попавшие в зону/рядом — инлайн-метка; остальные —
    // отдельная строка, в общем пуле с зонами для сортировки и лимита 4/сторона.
    var matched = matchObFvgLiquidity(nearby, a, atr);
    var extras = matched.extras.filter(function (e) { return Math.abs(zoneDistance(e, currentPrice)) <= maxListDist; });

    // Зона, внутри которой цена, показывается только в строке «цена здесь»
    // ниже — в списках сопротивлений/поддержек её не дублируем.
    var here = zoneAtPrice(a);
    var hereKey = here ? zoneKey(here) : null;
    var listed = hereKey ? nearby.filter(function (z) { return zoneKey(z) !== hereKey; }) : nearby;

    var pool = listed.map(function (z) { return { kind: "zone", item: z }; })
      .concat(extras.map(function (e) { return { kind: "extra", item: e }; }));

    function zoneTags(z) {
      var tags = (matched.tagMap[zoneKey(z)] || []).slice();
      // Инлайн-метка «⚠️уязвимая» вместо отдельной секции.
      if (vulnerableKeys[zoneKey(z)]) tags.push("⚠️уязвимая");
      return tags;
    }

    function renderPoolRow(entry, cls) {
      if (entry.kind === "zone") {
        return buildZoneRow(entry.item, currentPrice, !!reversalKeys[zoneKey(entry.item)], zoneTags(entry.item), atr, cls);
      }
      return buildExtraRow(entry.item, currentPrice, atr, cls);
    }

    // Разделение выше/ниже цены, ближайший край первым, максимум 4 на сторону.
    // Выше цены — сверху вниз от дальней к ближней, как на графике.
    var above = pool.filter(function (e) { return e.item.mid > currentPrice; })
      .sort(function (x, y) { return Math.abs(zoneDistance(x.item, currentPrice)) - Math.abs(zoneDistance(y.item, currentPrice)); }).slice(0, 4);
    var below = pool.filter(function (e) { return e.item.mid < currentPrice; })
      .sort(function (x, y) { return Math.abs(zoneDistance(x.item, currentPrice)) - Math.abs(zoneDistance(y.item, currentPrice)); }).slice(0, 4);

    var lad = mkEl("div", "lad zone-ladder");
    if (above.length) {
      lad.appendChild(mkEl("div", "lad-h r", "Выше цены — сопротивление (там продают)"));
      above.slice().reverse().forEach(function (entry) { lad.appendChild(renderPoolRow(entry, "res")); });
    }
    if (bounds) {
      lad.appendChild(richP("trg", ["закрытие выше ", { b: fmtPrice(bounds.hi) },
        hasBull ? " → бычий сценарий" : " → выход из диапазона вверх"]));
    }
    // Зона под ценой убрана из списков — её метки показываем здесь.
    var hereText = "цена здесь" + (here ? " · внутри зоны " + fmtPrice(here.low) + "–" + fmtPrice(here.high) +
      " · " + zoneMetaParts(here, !!reversalKeys[hereKey], zoneTags(here)).join(" · ") : "");
    lad.appendChild(lvRow("here", fmtPrice(currentPrice), hereText, ""));
    if (bounds) {
      lad.appendChild(richP("trg", ["закрытие ниже ", { b: fmtPrice(bounds.lo) },
        hasBear ? " → медвежий сценарий" : " → выход из диапазона вниз"]));
    }
    if (below.length) {
      lad.appendChild(mkEl("div", "lad-h g", "Ниже цены — поддержка (там покупают)"));
      below.forEach(function (entry) { lad.appendChild(renderPoolRow(entry, "sup")); });
    }
    card.appendChild(lad);
    return card;
  }



  // --- 📈 Market Analysis (полный технический анализ как в Telegram-боте) ---

  // Кэш последнего результата в sessionStorage (ключ "cache:analysis"):
  // переживает переходы между разделами и перезагрузку страницы (F5),
  // очищается браузером при закрытии вкладки/окна. Чтение/запись обёрнуты
  // в try/catch — в приватном режиме или при переполнении квоты кэш просто
  // отключается (каждый заход шлёт запрос), экран не роняется.
  var ANALYSIS_CACHE_KEY = "cache:analysis";
  // Старше этого — при обычном заходе (не кнопка «Обновить») экран сам
  // шлёт свежий запрос вместо показа устаревшего кэша.
  var ANALYSIS_STALE_MS = 15 * 60 * 1000;

  function readAnalysisCache() {
    try { return JSON.parse(sessionStorage.getItem(ANALYSIS_CACHE_KEY) || "null"); }
    catch (e) { return null; }
  }

  function writeAnalysisCache(d) {
    try { sessionStorage.setItem(ANALYSIS_CACHE_KEY, JSON.stringify({ payload: d, fetchedAt: Date.now() })); }
    catch (e) { /* кэш недоступен — не сохраняем, заходы будут слать запросы */ }
  }

  function formatAnalysisAge(fetchedAt) {
    var ageMin = Math.max(0, Math.round((Date.now() - fetchedAt) / 60000));
    var d = new Date(fetchedAt);
    var hh = String(d.getHours()).padStart(2, "0");
    var mm = String(d.getMinutes()).padStart(2, "0");
    var ageLabel = ageMin <= 0 ? "только что" : (ageMin === 1 ? "1 мин назад" : ageMin + " мин назад");
    return "Анализ от " + hh + ":" + mm + " (" + ageLabel + ")";
  }

  function setAnalysisRefreshLoading(on) {
    var btn = document.getElementById("analysis-refresh");
    if (!btn) return;
    btn.disabled = on;
    btn.textContent = on ? "Собираю анализ…" : "Обновить";
  }

  // Строка таймфрейма для таблицы «Структура»: стрелка + перевод + свежесть.
  var TONE_ARROW = { bull: "↑ ", bear: "↓ ", "": "— " };
  var TONE_CLASS = { bull: "up", bear: "dn", "": "" };

  // Блок «Подробности для проверки»: структура по ТФ, COT, разбор AI, ATR (D1).
  function buildDetailsBlock(a) {
    var det = mkEl("details", "more");
    det.open = true;
    var summary = mkEl("summary", null, "Подробности для проверки");
    summary.appendChild(mkEl("span", null, "структура, COT, разбор AI"));
    det.appendChild(summary);
    var grid = mkEl("div", "mgrid");

    var structure = mkEl("div", "tf-section");
    structure.appendChild(mkEl("h3", null, "Структура по таймфреймам"));
    var tfStrip = mkEl("div", "tf-strip");
    ["Weekly", "Daily", "4H", "1H", "15M"].forEach(function (tf) {
      var label = (a.structures && a.structures[tf]) || "Range";
      var tone = structureTone(label);
      var pill = mkEl("div", "tf-pill " + (TONE_CLASS[tone] || ""));
      pill.appendChild(mkEl("span", "tf-name", tfLabelRu(tf)));
      pill.appendChild(mkEl("strong", "tf-dir " + (TONE_CLASS[tone] || ""), TONE_ARROW[tone] + structureLabelRu(label)));
      pill.appendChild(mkEl("span", "tf-rec mono", recencyRu((a.recency && a.recency[tf]) || 0)));
      tfStrip.appendChild(pill);
    });
    structure.appendChild(tfStrip);
    grid.appendChild(structure);

    var cotText = cotLineJs(a.cot_summary);
    if (cotText) {
      var cot = mkEl("div");
      cot.appendChild(mkEl("h3", null, "COT" + (a.cot_summary && a.cot_summary.report_date
        ? " · отчёт " + a.cot_summary.report_date.split("-").reverse().slice(0, 2).join(".") : "")));
      cot.appendChild(mkEl("p", null, cotText.replace(/^🏦 COT: /, "")));
      grid.appendChild(cot);
    }

    var ai = mkEl("div");
    ai.appendChild(mkEl("h3", null, "Разбор AI"));
    ai.appendChild(mkEl("p", null, a.ai_summary || "AI-разбор недоступен."));
    grid.appendChild(ai);

    if (typeof a.atr === "number" && isFinite(a.atr)) {
      var atr = mkEl("div");
      atr.appendChild(mkEl("h3", null, "ATR (D1)"));
      atr.appendChild(mkEl("p", null, "ATR (D1): " + a.atr.toFixed(2) + " — средний дневной ход"));
      grid.appendChild(atr);
    }

    det.appendChild(grid);
    // «Анализ собран за X с: …» — the server builds the line (timings_text).
    if (a.timings_text) det.appendChild(mkEl("p", "dim timings", a.timings_text));
    return det;
  }

  // Графики внизу во всю ширину: 4H (или 1H, если 4H пуст — решает бэкенд) и Daily.
  function buildChartsBlock(d, a) {
    var charts = [];
    if (d.chart_4h_b64 || d.chart_d1_b64) {
      if (d.chart_4h_b64) charts.push({ b64: d.chart_4h_b64, label: "График 4H / 1H" });
      if (d.chart_d1_b64) charts.push({ b64: d.chart_d1_b64, label: "График Daily" });
    } else if (d.chart_b64) {
      // Старый формат ответа (один график) — обратная совместимость.
      charts.push({ b64: d.chart_b64, label: "График цены" });
    }
    if (!charts.length) return null;
    var card = qCard("·", "Графики", "s12 charts");
    var grid = mkEl("div", "chart-grid");
    charts.forEach(function (c) {
      var fig = mkEl("figure", "chart");
      var im = document.createElement("img");
      im.src = "data:image/png;base64," + c.b64;
      im.alt = (a.emoji || "🥇") + " " + (a.name || a.asset || "Gold") + " — " + c.label;
      fig.appendChild(im);
      fig.appendChild(mkEl("figcaption", null, c.label));
      grid.appendChild(fig);
    });
    card.appendChild(grid);
    return card;
  }

  // Подпись под заголовком экрана: время анализа · свеча · источник данных.
  function analysisMetaText(a, fetchedAt) {
    var parts = [formatAnalysisAge(fetchedAt)];
    if (a.price_time_utc && !a.market_closed_banner) parts.push("по свече " + a.price_time_utc);
    if (a.data_source) parts.push(dataSourceRu(a.data_source).replace(/^[^A-Za-zА-Яа-яЁё0-9]+/, ""));
    return parts.join(" · ");
  }

  function renderAnalysis(d, fetchedAt) {
    var el0 = resultContainers["analysis"];
    if (!el0) return;
    var a = d.analysis || {};

    // Подпись под заголовком: время анализа, свеча, источник данных.
    var meta = document.getElementById("analysis-meta");
    if (meta) meta.textContent = analysisMetaText(a, fetchedAt || Date.now());

    // Сетка макета 6/6: пары блоков одной высоты, графики во всю ширину.
    var grid = mkEl("div", "grid");
    grid.appendChild(buildNowBlock(a));        // 1 Что сейчас
    grid.appendChild(buildTodoBlock(a));       // 2 Что делать
    grid.appendChild(buildLevelsBlock(a));     // 3 Где важные уровни
    grid.appendChild(buildScenariosBlock(a));  // 4 Что может произойти
    grid.appendChild(buildNewsBlock(a));       // 5 Какие новости впереди
    // Пара к блоку 5 — «Подробности» (одной высоты с ним).
    var details = buildDetailsBlock(a);
    details.className += " s6";
    grid.appendChild(details);
    // Под парой — «Графики» во всю ширину: каждый график на всю ширину,
    // друг под другом (4H/1H, затем Daily).
    var charts = buildChartsBlock(d, a);
    if (charts) grid.appendChild(charts);

    renderInto(el0, grid);
  }

  function menuAnalysis(force) {
    if (!force) {
      var cached = readAnalysisCache();
      if (cached && (Date.now() - cached.fetchedAt) < ANALYSIS_STALE_MS) {
        renderAnalysis(cached.payload, cached.fetchedAt);
        return;
      }
      // Нет кэша или он старше 15 минут — ведём себя как явный свежий запрос.
    }
    setAnalysisRefreshLoading(true);
    menuRun("analysis", function () {
      return menuRequest("/api/market-analysis?asset=" + MENU_ASSET).finally(function () {
        setAnalysisRefreshLoading(false);
      });
    }, function (d) {
      writeAnalysisCache(d);
      renderAnalysis(d, Date.now());
    });
  }

  // Кнопка «Обновить»: явный свежий запрос к ИИ, минуя кэш.
  var refreshBtn = document.getElementById("analysis-refresh");
  if (refreshBtn) refreshBtn.addEventListener("click", function () { menuAnalysis(true); });

  /* --- экспорты для других модулей --- */
  Object.assign(J, {
    menuAnalysis: menuAnalysis,
    calendarImpactText: calendarImpactTextJs,  // text render; Telegram sync test
  });
})(window.JARVIS);
