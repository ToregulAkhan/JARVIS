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

  function makeAeEyebrow(text, tone) {
    return mkEl("span", "ae-eyebrow" + (tone ? " " + tone : ""), text);
  }

  function makeAeBadge(text, variant, isMono) {
    return mkEl("span", "ae-badge ae-badge-" + (variant || "muted") + (isMono ? " mono" : ""), text);
  }

  function fmtPriceUsd(v) {
    if (typeof v !== "number" || !isFinite(v)) return "—";
    return "$" + v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  // Блок 5 «Какие новости впереди» — та же группировка одновременных
  // релизов и тот же порядок (calendarDisplayItemsJs), компактная карточка .ae-panel.
  function buildNewsBlock(a) {
    var card = mkEl("section", "ae-panel ae-compact");
    var cal = a.calendar_impact;
    var head = mkEl("div", "ae-verdict-head");
    head.appendChild(makeAeEyebrow("Какие новости впереди"));
    if (cal && cal.week_start_local && cal.week_end_local) {
      head.appendChild(makeAeBadge(cal.week_start_local + " – " + cal.week_end_local, "muted", true));
    }
    card.appendChild(head);

    if (!cal) {
      card.appendChild(mkEl("p", "ae-cal-lead ans", "Календарь событий недоступен"));
      card.appendChild(mkEl("p", "ae-cal-sub sub", "Новостной риск: " + newsRiskRu(a.news_risk || "—")));
      return card;
    }
    var events = cal.events || [];
    var manual = cal.manual_events || [];

    if (!events.length && !manual.length) {
      card.appendChild(mkEl("p", "ae-cal-lead ans", (cal.feed_has_week_data === false)
        ? "Календарь этой недели ещё не загружен"
        : "Важных событий на этой неделе нет"));
    } else {
      var next = firstUpcomingTitle(events, manual);
      card.appendChild(mkEl("p", "ae-cal-lead ans", next ? ("Ближайшее — " + next + ".") : "Все события недели уже вышли."));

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
        card.appendChild(mkEl("p", "ae-cal-foot foot", "Это мнение рынка по новостям, не прогноз Jarvis"));
      }
    }

    if (cal.week_start_local && cal.week_end_local) {
      card.appendChild(mkEl("p", "ae-cal-foot foot", "Неделя " + cal.week_start_local + " – " + cal.week_end_local + " · время Казахстана (GMT+5)"));
    }
    if (cal.feed_stale && cal.feed_as_of_local) {
      card.appendChild(mkEl("p", "ae-cal-foot foot", "Календарь от " + cal.feed_as_of_local + " (по Казахстану)"));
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

  // Поддерживаем и price (реальный API), и current_price (алиас).
  function analysisPrice(a) {
    if (typeof a.price === "number" && isFinite(a.price)) return a.price;
    if (typeof a.current_price === "number" && isFinite(a.current_price)) return a.current_price;
    return null;
  }

  // Поддерживаем и atr (реальный API), и atr_d1 (алиас).
  function analysisAtr(a) {
    if (typeof a.atr === "number" && isFinite(a.atr)) return a.atr;
    if (typeof a.atr_d1 === "number" && isFinite(a.atr_d1)) return a.atr_d1;
    return null;
  }

  // Разбирает текст market_closed_banner на последнюю цену и время свечи,
  // чтобы не дублировать устаревший price и не рисовать огромный оранжевый овал.
  function parseClosedBanner(banner) {
    var clean = String(banner || "").replace(/^[^A-Za-zА-Яа-яЁё0-9]+/, "").trim();
    var m = clean.match(/Последняя свеча:\s*([0-9]+(?:\.[0-9]+)?)\s*(?:·\s*(.+))?$/);
    if (m) {
      var parsedNum = parseFloat(m[1]);
      return {
        price: isFinite(parsedNum) ? parsedNum : null,
        candleTime: m[2] ? m[2].trim() : null,
        clean: clean
      };
    }
    return { price: null, candleTime: null, clean: clean };
  }

  // Зона, внутри которой стоит цена (low ≤ price ≤ high), если есть.
  function zoneAtPrice(a) {
    var cur = analysisPrice(a);
    if (typeof cur !== "number") return null;
    var zs = a.zones || [];
    for (var i = 0; i < zs.length; i++) {
      if (zs[i].low <= cur && cur <= zs[i].high) return zs[i];
    }
    return null;
  }

  var STRENGTH_GEN_RU = { "сильная": "сильной", "средняя": "средней", "слабая": "слабой" };

  // СЕКЦИЯ 1 (слева, 7 колонок) — Hero «Что сейчас с золотом» + визуальная шкала диапазона.
  function buildNowBlock(a) {
    var isGold = !a.asset || a.asset === "XAUUSD";
    var card = mkEl("section", "ae-panel ae-hero ae-span-7 now");
    var head = mkEl("div", "ae-verdict-head");
    head.appendChild(makeAeEyebrow("Что сейчас с " + (isGold ? "золотом" : a.asset)));

    var closedInfo = a.market_closed_banner ? parseClosedBanner(a.market_closed_banner) : null;
    if (closedInfo) {
      var closedBadge = makeAeBadge("Рынок закрыт · Выходные", "warn", false);
      closedBadge.className += " closed";
      head.appendChild(closedBadge);
    } else {
      var srcBadgeText = a.data_source === "yfinance" ? "Онлайн · Yahoo GC=F" : "Онлайн · Twelve Data";
      head.appendChild(makeAeBadge(srcBadgeText, "profit", false));
    }
    card.appendChild(head);

    var curPrice = analysisPrice(a);
    var displayPrice = closedInfo ? closedInfo.price : curPrice;

    var priceRow = mkEl("div", "ae-hero-price-row");
    var priceWrap = mkEl("div", "ae-hero-price-col");
    if (displayPrice !== null) {
      priceWrap.appendChild(mkEl("div", "ae-big-price mono", fmtPriceUsd(displayPrice)));
    } else if (closedInfo) {
      priceWrap.appendChild(mkEl("div", "ae-closed-banner", closedInfo.clean));
    } else {
      priceWrap.appendChild(mkEl("div", "ae-big-price mono", "—"));
    }

    // Одна читаемая строка под ценой: свеча / текущая зона + структура D1 и 1H.
    var parts = [];
    if (closedInfo) {
      parts.push(closedInfo.candleTime
        ? ("Рынок закрыт (выходные) · последняя свеча " + closedInfo.candleTime + ". ")
        : (closedInfo.clean + " "));
    } else if (a.price_time_utc) {
      parts.push("Последняя свеча " + a.price_time_utc + " · ");
    }

    var z = zoneAtPrice(a);
    if (z) {
      var strength = STRENGTH_GEN_RU[z.strength] ? STRENGTH_GEN_RU[z.strength] + " " : "";
      parts.push("цена стоит ", { b: "внутри " + strength + "зоны" },
        (z.timeframe ? " (" + tfLabelRu(z.timeframe) + ")" : "") + " " + fmtPrice(z.low) + "–" + fmtPrice(z.high) + ". ");
    }
    var st = a.structures || {};
    var tfBits = [];
    if (st.Daily) tfBits.push("День — " + structureLabelRu(st.Daily));
    if (st["1H"]) tfBits.push("1H — " + structureLabelRu(st["1H"]));
    if (tfBits.length) parts.push(tfBits.join(", ") + ".");
    if (!parts.length) parts.push("Подробный разбор — в блоках ниже.");
    priceWrap.appendChild(richP("ae-big-price-sub say", parts));
    priceRow.appendChild(priceWrap);
    card.appendChild(priceRow);

    // Визуальная шкала диапазона (.ae-range-box), если есть границы сценариев и цена.
    var scenarios = a.scenarios || [];
    var bounds = scenarioBoundaries(scenarios);
    var gaugePrice = displayPrice !== null ? displayPrice : curPrice;
    if (bounds && gaugePrice !== null && bounds.hi > bounds.lo) {
      var hasBull = scenarios.some(function (s) { return s.bias === "bullish"; });
      var hasBear = scenarios.some(function (s) { return s.bias === "bearish"; });
      var rawPct = ((gaugePrice - bounds.lo) / (bounds.hi - bounds.lo)) * 100;
      var clampedPct = Math.max(2, Math.min(98, rawPct));
      var pctRound = Math.max(0, Math.min(100, Math.round(rawPct)));

      var rangeBox = mkEl("div", "ae-range-box");
      var labels = mkEl("div", "ae-range-labels mono");
      labels.appendChild(mkEl("span", "ae-text-profit", "Поддержка " + fmtPrice(bounds.lo)));
      labels.appendChild(mkEl("span", "ae-text-accent", "Внутри диапазона · " + pctRound + "%"));
      labels.appendChild(mkEl("span", "ae-text-loss", "Сопротивление " + fmtPrice(bounds.hi)));
      rangeBox.appendChild(labels);

      var track = mkEl("div", "ae-range-track");
      if (z && z.high >= bounds.lo && z.low <= bounds.hi) {
        var zLeft = Math.max(0, Math.min(100, ((z.low - bounds.lo) / (bounds.hi - bounds.lo)) * 100));
        var zRight = Math.max(0, Math.min(100, ((z.high - bounds.lo) / (bounds.hi - bounds.lo)) * 100));
        var band = mkEl("div", "ae-range-zone-band");
        band.style.left = zLeft.toFixed(1) + "%";
        band.style.width = Math.max(4, zRight - zLeft).toFixed(1) + "%";
        track.appendChild(band);
      }
      var pin = mkEl("div", "ae-range-pin");
      pin.style.left = clampedPct.toFixed(1) + "%";
      track.appendChild(pin);
      rangeBox.appendChild(track);

      var trigs = mkEl("div", "ae-range-triggers mono");
      trigs.appendChild(mkEl("span", null, "↓ Закрытие ниже " + fmtPrice(bounds.lo) + (hasBear ? " → медвежий" : " → выход вниз")));
      trigs.appendChild(mkEl("span", null, "↑ Закрытие выше " + fmtPrice(bounds.hi) + (hasBull ? " → бычий" : " → выход вверх")));
      rangeBox.appendChild(trigs);
      card.appendChild(rangeBox);
    }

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

  function makeKvRow(key, val, valCls) {
    var row = mkEl("div", "ae-kv-row");
    row.appendChild(mkEl("span", "ae-kv-key", key));
    row.appendChild(mkEl("span", "ae-kv-val" + (valCls ? " " + valCls : ""), val));
    return row;
  }

  // СЕКЦИЯ 1 (справа, 5 колонок) — Карточка вердикта «Что делать».
  function buildTodoBlock(a) {
    var card = mkEl("section", "ae-panel ae-span-5");
    var vCls = verdictClass(a.verdict_label);
    var eyebrowTone = vCls === "good" ? "profit" : "warn";

    var head = mkEl("div", "ae-verdict-head");
    head.appendChild(makeAeEyebrow("Что делать", eyebrowTone));
    var pill = mkEl("span", "ae-verdict-pill badge " + vCls, verdictBadgeText(a.verdict_label));
    head.appendChild(pill);
    card.appendChild(head);

    if (a.verdict_reason) {
      card.appendChild(mkEl("h2", "ae-verdict-title ans", capitalizeRu(a.verdict_reason)));
    }

    var kv = mkEl("div", "ae-kv-list why");
    var hasKv = false;

    if (a.alignment_text) {
      var overallBias = overallBiasFromAlignmentText(a.alignment_text);
      var alignFull = alignmentTextRu(a.alignment_text) + alignmentBreakdownSuffixRu(a.structures, overallBias);
      var alignCls = overallBias === "bullish" ? "mono ae-text-profit" : (overallBias === "bearish" ? "mono ae-text-loss" : "mono ae-text-warn");
      kv.appendChild(makeKvRow("Согласованность ТФ", alignFull, alignCls));
      hasKv = true;
    }

    if (a.premium_discount || a.momentum_label) {
      var pdRu = PREMIUM_DISCOUNT_RU[a.premium_discount] || a.premium_discount || "—";
      if (a.premium_discount_source_tf) {
        pdRu = pdRu + " (" + a.premium_discount_source_tf + ", от последнего импульса)";
      }
      var pdKey = a.premium_discount_source_tf ? ("Контекст (" + a.premium_discount_source_tf + ")") : "Контекст";
      kv.appendChild(makeKvRow(pdKey, capitalizeRu(pdRu), ""));

      var momRu = MOMENTUM_RU[a.momentum_label] || a.momentum_label || "—";
      var momFull = capitalizeRu(momRu) + (a.divergence_text ? (" · " + divergenceLabelRu(a.divergence_text)) : "");
      var momCls = /bullish/i.test(a.momentum_label || "") ? "ae-text-profit" : (/bearish/i.test(a.momentum_label || "") ? "ae-text-loss" : "");
      kv.appendChild(makeKvRow("Импульс и дивергенция", momFull, momCls));

      var confVal = a.confluence_text ? "Есть подтверждение" : "Нет подтверждения";
      kv.appendChild(makeKvRow("Confluence зоны", confVal, a.confluence_text ? "ae-text-profit" : "ae-text-muted"));
      hasKv = true;
    }

    var eventLine = nearestEventLine(a.calendar_impact, Date.now());
    if (eventLine) {
      kv.appendChild(makeKvRow("Ближайшее событие", eventLine, "ae-text-warn"));
      hasKv = true;
    }

    if (hasKv) {
      card.appendChild(kv);
    } else if (!a.verdict_reason) {
      card.appendChild(mkEl("p", "empty-note", "Причины вердикта в ответе анализа не указаны."));
    }
    return card;
  }

  // СЕКЦИЯ 2 — Горизонтальная лента таймфреймов (1W..15M) + ATR (D1).
  var TF_META_LIST = [
    { key: "Weekly", name: "Неделя", code: "1W" },
    { key: "Daily",  name: "День",   code: "1D" },
    { key: "4H",     name: "4 часа", code: "4H" },
    { key: "1H",     name: "1 час",  code: "1H" },
    { key: "15M",    name: "15 мин", code: "15M" }
  ];

  function buildTimeframeRibbon(a) {
    var atrVal = analysisAtr(a);
    var hasAtr = atrVal !== null;
    var ribbon = mkEl("div", "ae-tf-ribbon" + (hasAtr ? "" : " no-atr"));

    TF_META_LIST.forEach(function (tf) {
      var raw = (a.structures && a.structures[tf.key]) || "Range";
      var tone = structureTone(raw);
      var cellCls = "ae-tf-cell" + (tone === "bear" ? " bear" : (tone === "bull" ? " bull" : ""));
      var cell = mkEl("div", cellCls);

      var top = mkEl("div", "ae-tf-top");
      top.appendChild(mkEl("span", null, tf.name));
      top.appendChild(mkEl("span", "mono" + (tone === "bear" ? " ae-text-loss" : (tone === "bull" ? " ae-text-profit" : "")), tf.code));
      cell.appendChild(top);

      var arrow = tone === "bull" ? "↑ " : (tone === "bear" ? "↓ " : "— ");
      var stateCls = "ae-tf-state" + (tone === "bear" ? " ae-text-loss" : (tone === "bull" ? " ae-text-profit" : ""));
      cell.appendChild(mkEl("div", stateCls, arrow + capitalizeRu(structureLabelRu(raw))));

      var ago = (a.recency && a.recency[tf.key]) || 0;
      cell.appendChild(mkEl("div", "ae-tf-meta mono", recencyRu(ago)));
      ribbon.appendChild(cell);
    });

    if (hasAtr) {
      var atrCell = mkEl("div", "ae-tf-cell atr");
      var atrTop = mkEl("div", "ae-tf-top");
      atrTop.appendChild(mkEl("span", null, "ATR (D1)"));
      atrTop.appendChild(mkEl("span", "ae-text-accent", "Волат."));
      atrCell.appendChild(atrTop);
      atrCell.appendChild(mkEl("div", "ae-tf-state mono ae-text-accent", "$" + atrVal.toFixed(2)));
      atrCell.appendChild(mkEl("div", "ae-tf-meta", "средний дневной ход"));
      ribbon.appendChild(atrCell);
    }

    return ribbon;
  }

  // --- Сопоставление OB/FVG/ликвидности с зонами (п.3): попадает в зону
  // (или в пределах 0.3xATR) -> инлайн-метка; иначе -> отдельная строка.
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

  // Метки зоны (общие для лестницы и строки «цена здесь»).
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

  // Чистая 3-колоночная строка лестницы уровней (.ae-ladder-row).
  function buildLadderRow(cls, rangeText, descLine, miniTags, distText, isStrong) {
    var row = mkEl("div", "ae-ladder-row " + cls);
    row.appendChild(mkEl("div", "ae-ladder-price mono", rangeText));

    var descCol = mkEl("div", "ae-ladder-desc");
    descCol.appendChild(mkEl("div", "ae-ladder-desc-main", descLine));
    if (miniTags && miniTags.length) {
      var tagsWrap = mkEl("div", "ae-ladder-tags");
      miniTags.forEach(function (t) {
        var isStrongTag = isStrong && t === "Сильная";
        tagsWrap.appendChild(mkEl("span", "ae-mini-tag" + (isStrongTag ? " strong" : ""), t));
      });
      descCol.appendChild(tagsWrap);
    }
    row.appendChild(descCol);

    var badgeVariant = cls === "res" ? "loss" : "profit";
    row.appendChild(makeAeBadge(distText || "", badgeVariant, true));
    return row;
  }

  function buildExtraRow(item, currentPrice, atr, cls) {
    var rng = (item.low === item.high) ? fmtPrice(item.low) : (fmtPrice(item.low) + "–" + fmtPrice(item.high));
    var desc = (item.icon ? item.icon + " " : "") + item.label + (item.timeframe ? " · " + tfLabelRu(item.timeframe) : "");
    var inside = item.low <= currentPrice && currentPrice <= item.high;
    return buildLadderRow(cls, rng, desc, [], formatDistanceSegment(zoneDistance(item, currentPrice), currentPrice, atr, inside), false);
  }

  function buildZoneRow(z, currentPrice, isReversal, tags, atr, cls) {
    var isStrong = String(z.strength || "").toLowerCase() === "сильная";
    var baseDesc = [capitalizeRu(z.strength) + " зона"];
    if (z.timeframe) baseDesc.push(tfLabelRu(z.timeframe));
    baseDesc.push(touchesRu(z.touches));

    var miniTags = [];
    if (isStrong) miniTags.push("Сильная");
    var tfConfirmations = z.tf_confirmations || 1;
    if (tfConfirmations >= 2) miniTags.push(tfConfirmations + " ТФ");
    if (z.retested) miniTags.push("flip");
    if (tags && tags.length) miniTags = miniTags.concat(tags);
    if (isReversal) miniTags.push("🔄");

    var inside = z.low <= currentPrice && currentPrice <= z.high;
    return buildLadderRow(
      cls,
      fmtPrice(z.low) + "–" + fmtPrice(z.high),
      baseDesc.join(" · "),
      miniTags,
      formatDistanceSegment(zoneDistance(z, currentPrice), currentPrice, atr, inside),
      isStrong
    );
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

  // Сценарий с наибольшим весом (первый при равенстве).
  function leadScenario(scenarios) {
    var lead = null;
    scenarios.forEach(function (s) {
      if (typeof s.probability !== "number") return;
      if (!lead || s.probability > lead.probability) lead = s;
    });
    return lead;
  }

  function buildScenarioCard(s, isLead, isDominant, maxProb) {
    var domCls = "";
    if (isDominant) {
      if (s.bias === "bearish") domCls = " dominant-bear";
      else if (s.bias === "bullish") domCls = " dominant-bull";
      else if (s.bias === "range") domCls = " dominant-range";
    }
    var card = mkEl("article", "ae-sc-card" + domCls + (isLead ? " lead" : ""));

    var top = mkEl("div", "ae-sc-top");
    top.appendChild(mkEl("div", "ae-sc-name", s.name || "—"));
    var pctTone = s.bias === "bearish" ? "ae-text-loss"
      : (s.bias === "bullish" ? "ae-text-profit"
      : (s.bias === "range" ? "ae-text-warn" : "ae-text-muted"));
    top.appendChild(mkEl("div", "ae-sc-pct mono " + pctTone, (s.probability != null ? s.probability : "—") + "%"));
    card.appendChild(top);

    var barTrack = mkEl("div", "ae-sc-bar-track");
    var barFill = mkEl("div", "ae-sc-bar-fill " + (s.bias || "alt"));
    var barPct = (typeof s.probability === "number" && maxProb > 0)
      ? Math.max(12, Math.min(100, Math.round((s.probability / maxProb) * 100)))
      : 0;
    barFill.style.width = barPct + "%";
    barTrack.appendChild(barFill);
    card.appendChild(barTrack);

    var meta = mkEl("div", "ae-sc-meta");
    meta.appendChild(richP(null, ["Триггер: ", { b: s.trigger || "—" }]));
    if (s.bias === "range") {
      meta.appendChild(richP(null, ["Границы: ", { b: fmtPrice(s.range_low) + "–" + fmtPrice(s.range_high) }]));
      meta.appendChild(mkEl("p", null,
        "Отмена сценария: закрытие ниже " + fmtPrice(s.range_low) + " или выше " + fmtPrice(s.range_high)));
    } else {
      meta.appendChild(richP(null, ["Цель 1: ", { b: fmtTarget(s.target1, s.target1_by_atr) },
        " · Цель 2: ", { b: fmtTarget(s.target2, s.target2_by_atr) }]));
      meta.appendChild(mkEl("p", null, "Отмена сценария: " + fmtPrice(s.invalidation)));
    }
    card.appendChild(meta);
    return card;
  }

  // СЕКЦИЯ 3 (справа, 6 колонок) — «Что может произойти» (2×2 матрица сценариев).
  function buildScenariosBlock(a) {
    var card = mkEl("section", "ae-panel ae-span-6");
    var head = mkEl("div", "ae-verdict-head");
    head.appendChild(makeAeEyebrow("Что может произойти"));
    head.appendChild(makeAeBadge("Вес сценариев", "muted", false));
    card.appendChild(head);

    var scenarios = a.scenarios || [];
    if (!scenarios.length) {
      card.appendChild(mkEl("p", "ae-subhead ans", "Сценарии пока не сформированы"));
      return card;
    }

    var lead = leadScenario(scenarios);
    var maxProb = lead && typeof lead.probability === "number" ? lead.probability : 0;
    var tiedLeaders = maxProb > 0
      ? scenarios.filter(function (s) { return s.probability === maxProb; })
      : [];

    if (tiedLeaders.length === 2) {
      card.appendChild(mkEl("p", "ae-subhead ans",
        "Больший вес делят «" + (tiedLeaders[0].name || "—") + "» и «" + (tiedLeaders[1].name || "—") +
        "» (по " + maxProb + "%)."));
    } else if (lead) {
      card.appendChild(mkEl("p", "ae-subhead ans",
        "Больший вес — «" + (lead.name || "—") + "» (" + lead.probability + "%)" +
        (lead.trigger ? ": " + lead.trigger : "") + "."));
    }

    var grid = mkEl("div", "ae-scenarios-grid");
    scenarios.forEach(function (s) {
      var isDom = maxProb > 0 && s.probability === maxProb;
      grid.appendChild(buildScenarioCard(s, s === lead, isDom, maxProb));
    });
    card.appendChild(grid);

    card.appendChild(mkEl("p", "ae-sc-foot foot", "Проценты — оценка веса сценария, не статистическая вероятность."));
    if (a.scenarios_ai_summary) card.appendChild(mkEl("p", "ae-sc-summary sub", a.scenarios_ai_summary));
    return card;
  }

  // СЕКЦИЯ 3 (слева, 6 колонок) — «Где важные уровни» (чистая лестница уровней).
  function buildLevelsBlock(a) {
    var card = mkEl("section", "ae-panel ae-span-6");
    var zones = a.zones || [];
    var vulnerable = a.vulnerable_zones || [];
    var reversal = a.reversal_zones || [];
    var scen = a.scenarios || [];
    var bounds = scenarioBoundaries(scen);
    var hasBull = scen.some(function (s) { return s.bias === "bullish"; });
    var hasBear = scen.some(function (s) { return s.bias === "bearish"; });

    var head = mkEl("div", "ae-verdict-head");
    head.appendChild(makeAeEyebrow("Где важные уровни"));
    if (bounds) {
      head.appendChild(makeAeBadge(fmtPrice(bounds.lo) + " — " + fmtPrice(bounds.hi), "muted", true));
    }
    card.appendChild(head);

    if (bounds) {
      card.appendChild(mkEl("p", "ae-subhead ans",
        "Две границы решают всё: " + fmtPrice(bounds.lo) + " снизу и " + fmtPrice(bounds.hi) + " сверху."));
    } else if (zones.length) {
      card.appendChild(mkEl("p", "ae-subhead ans", "Ближайшие зоны выше и ниже цены."));
    }
    if (!zones.length && !bounds) {
      card.appendChild(mkEl("p", "ae-subhead ans", "Зон рядом с ценой нет"));
      return card;
    }

    var currentPrice = analysisPrice(a) || 0;
    var atr = analysisAtr(a);
    var reversalKeys = {};
    reversal.forEach(function (z) { reversalKeys[zoneKey(z)] = true; });
    var vulnerableKeys = {};
    vulnerable.forEach(function (z) { vulnerableKeys[zoneKey(z)] = true; });

    var maxListDist = atr ? 5 * atr : currentPrice * 0.05;
    var nearby = zones.filter(function (z) { return Math.abs(zoneDistance(z, currentPrice)) <= maxListDist; });

    var matched = matchObFvgLiquidity(nearby, a, atr);
    var extras = matched.extras.filter(function (e) { return Math.abs(zoneDistance(e, currentPrice)) <= maxListDist; });

    var here = zoneAtPrice(a);
    var hereKey = here ? zoneKey(here) : null;
    var listed = hereKey ? nearby.filter(function (z) { return zoneKey(z) !== hereKey; }) : nearby;

    var pool = listed.map(function (z) { return { kind: "zone", item: z }; })
      .concat(extras.map(function (e) { return { kind: "extra", item: e }; }));

    function zoneTags(z) {
      var tags = (matched.tagMap[zoneKey(z)] || []).slice();
      if (vulnerableKeys[zoneKey(z)]) tags.push("⚠️уязвимая");
      return tags;
    }

    function renderPoolRow(entry, cls) {
      if (entry.kind === "zone") {
        return buildZoneRow(entry.item, currentPrice, !!reversalKeys[zoneKey(entry.item)], zoneTags(entry.item), atr, cls);
      }
      return buildExtraRow(entry.item, currentPrice, atr, cls);
    }

    var above = pool.filter(function (e) { return e.item.mid > currentPrice; })
      .sort(function (x, y) { return Math.abs(zoneDistance(x.item, currentPrice)) - Math.abs(zoneDistance(y.item, currentPrice)); }).slice(0, 4);
    var below = pool.filter(function (e) { return e.item.mid < currentPrice; })
      .sort(function (x, y) { return Math.abs(zoneDistance(x.item, currentPrice)) - Math.abs(zoneDistance(y.item, currentPrice)); }).slice(0, 4);

    var lad = mkEl("div", "ae-ladder-wrap lad");
    if (above.length) {
      lad.appendChild(mkEl("div", "ae-ladder-group-label ae-text-loss", "Выше цены — сопротивление (там продают)"));
      var resList = mkEl("div", "ae-ladder-list");
      above.slice().reverse().forEach(function (entry) { resList.appendChild(renderPoolRow(entry, "res")); });
      lad.appendChild(resList);
    }
    if (bounds) {
      lad.appendChild(richP("ae-trigger-line trg", ["↑ закрытие выше ", { b: fmtPrice(bounds.hi) },
        hasBull ? " → бычий сценарий" : " → выход из диапазона вверх"]));
    }

    // Светящаяся полоса текущей цены (.ae-price-here-band)
    var hereBand = mkEl("div", "ae-price-here-band here");
    var hereLeft = mkEl("div", "ae-price-here-left");
    hereLeft.appendChild(mkEl("span", "ae-pulse-dot"));
    hereLeft.appendChild(mkEl("strong", "mono ae-here-price", fmtPrice(currentPrice)));
    var hereText = "цена здесь" + (here ? (" · внутри зоны " + fmtPrice(here.low) + "–" + fmtPrice(here.high) +
      " · " + zoneMetaParts(here, !!reversalKeys[hereKey], zoneTags(here)).join(" · ")) : "");
    hereLeft.appendChild(mkEl("span", "ae-here-meta", hereText));
    hereBand.appendChild(hereLeft);
    if (here) {
      var badgeBits = [touchesRu(here.touches)];
      if (here.retested) badgeBits.push("flip");
      hereBand.appendChild(makeAeBadge(badgeBits.join(" · "), "accent", true));
    }
    lad.appendChild(hereBand);

    if (bounds) {
      lad.appendChild(richP("ae-trigger-line trg", ["↓ закрытие ниже ", { b: fmtPrice(bounds.lo) },
        hasBear ? " → медвежий сценарий" : " → выход из диапазона вниз"]));
    }
    if (below.length) {
      lad.appendChild(mkEl("div", "ae-ladder-group-label ae-text-profit", "Ниже цены — поддержка (там покупают)"));
      var supList = mkEl("div", "ae-ladder-list");
      below.forEach(function (entry) { supList.appendChild(renderPoolRow(entry, "sup")); });
      lad.appendChild(supList);
    }
    card.appendChild(lad);
    return card;
  }

  // --- 📈 Market Analysis (полный технический анализ) ---
  var ANALYSIS_CACHE_KEY = "cache:analysis";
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

  // Разбивает длинный AI-текст на читаемые абзацы; >380 символов — первые 2 абзаца видны,
  // остаток сворачивается в нативный <details class="ae-details">.
  function splitAiParagraphs(raw) {
    var text = String(raw || "").trim();
    if (!text) return { visible: ["AI-разбор недоступен."], rest: [] };
    var paras = text.split(/\n+/).map(function (s) { return s.trim(); }).filter(Boolean);
    if (paras.length === 1 && text.length > 380) {
      var sentences = text.split(/(?<=[.!?])\s+(?=[А-ЯЁA-Z0-9«"(\[])/);
      if (sentences.length >= 3) {
        var first = sentences.slice(0, Math.ceil(sentences.length / 3)).join(" ");
        var second = sentences.slice(Math.ceil(sentences.length / 3), Math.ceil((sentences.length * 2) / 3)).join(" ");
        var tail = sentences.slice(Math.ceil((sentences.length * 2) / 3)).join(" ");
        return {
          visible: [first, second].filter(Boolean),
          rest: tail ? [tail] : []
        };
      }
    }
    if (text.length > 380 && paras.length > 2) {
      return { visible: paras.slice(0, 2), rest: paras.slice(2) };
    }
    return { visible: paras, rest: [] };
  }

  // СЕКЦИЯ 5 (слева, 7 колонок) — «Разбор AI» + телеметрия времени сборки.
  function buildAiReviewBlock(a) {
    var card = mkEl("section", "ae-panel ae-span-7");
    var head = mkEl("div", "ae-verdict-head");
    head.appendChild(makeAeEyebrow("Разбор AI"));
    head.appendChild(makeAeBadge("Структура + Ликвидность", "accent", false));
    card.appendChild(head);

    var prose = mkEl("div", "ae-ai-prose");
    var split = splitAiParagraphs(a.ai_summary);
    split.visible.forEach(function (p) { prose.appendChild(mkEl("p", null, p)); });
    if (split.rest.length) {
      var det = document.createElement("details");
      det.className = "ae-details";
      var sum = document.createElement("summary");
      sum.textContent = "Читать полный разбор ▸";
      det.appendChild(sum);
      split.rest.forEach(function (p) { det.appendChild(mkEl("p", null, p)); });
      prose.appendChild(det);
    }
    card.appendChild(prose);

    if (a.timings_text) {
      card.appendChild(mkEl("div", "ae-telemetry-foot mono timings", a.timings_text));
    }
    return card;
  }

  // СЕКЦИЯ 5 (справа, карточка 2) — «COT · отчёт».
  function buildCotBlock(a) {
    var cotText = cotLineJs(a.cot_summary);
    if (!cotText) return null;
    var card = mkEl("section", "ae-panel ae-compact");
    var head = mkEl("div", "ae-verdict-head");
    var dateSuffix = (a.cot_summary && a.cot_summary.report_date)
      ? (" · отчёт " + a.cot_summary.report_date.split("-").reverse().slice(0, 2).join("."))
      : "";
    head.appendChild(makeAeEyebrow("COT" + dateSuffix));

    var dir = a.cot_summary && a.cot_summary.direction;
    var badgeLabel = dir === "accumulating_longs" ? "Рост лонгов"
      : (dir === "reducing_longs" ? "Осторожность"
      : (dir === "flat" ? "Без изменений" : "Нет динамики"));
    var badgeTone = dir === "accumulating_longs" ? "profit" : (dir === "reducing_longs" ? "warn" : "muted");
    head.appendChild(makeAeBadge(badgeLabel, badgeTone, false));
    card.appendChild(head);

    card.appendChild(mkEl("p", "ae-cot-body", cotText.replace(/^🏦 COT: /, "")));
    return card;
  }

  // СЕКЦИЯ 4 — Интерактивная панель графиков с вкладками (4H / 1H, D1, Оба рядом).
  function buildChartsBlock(d, a) {
    var has4h = !!d.chart_4h_b64;
    var hasD1 = !!d.chart_d1_b64;
    var hasLegacy = !has4h && !hasD1 && !!d.chart_b64;
    if (!has4h && !hasD1 && !hasLegacy) return null;

    var assetName = a.asset || MENU_ASSET || "XAUUSD";
    var card = mkEl("section", "ae-panel charts");
    var head = mkEl("div", "ae-chart-head");
    var headLeft = mkEl("div", "ae-chart-head-left");
    headLeft.appendChild(makeAeEyebrow("Графики " + assetName + " с зонами"));
    var subParts = [];
    if (a.data_source) subParts.push(dataSourceRu(a.data_source).replace(/^[^A-Za-zА-Яа-яЁё0-9]+/, ""));
    if (a.price_time_utc) subParts.push(a.price_time_utc);
    if (subParts.length) headLeft.appendChild(mkEl("div", "ae-chart-sub mono", subParts.join(" · ")));
    head.appendChild(headLeft);

    function makeChartFrame(b64, title, capLabel, isHidden) {
      var fig = mkEl("figure", "ae-chart-frame chart");
      if (isHidden) fig.hidden = true;
      var fHead = mkEl("div", "ae-chart-frame-head mono");
      fHead.appendChild(mkEl("strong", null, title));
      fig.appendChild(fHead);
      var im = document.createElement("img");
      im.src = "data:image/png;base64," + b64;
      im.alt = (a.emoji || "🥇") + " " + (a.name || a.asset || "Gold") + " — " + capLabel;
      fig.appendChild(im);
      fig.appendChild(mkEl("figcaption", "ae-chart-cap", capLabel));
      return fig;
    }

    var grid = mkEl("div", "ae-chart-grid chart-grid");

    if (has4h && hasD1) {
      var tabs = mkEl("div", "ae-seg-tabs");
      if (typeof tabs.setAttribute === "function") {
        tabs.setAttribute("role", "group");
        tabs.setAttribute("aria-label", "Выбор таймфрейма графика");
      }
      var tabDefs = [
        { mode: "4h",   label: "4H / 1H" },
        { mode: "d1",   label: "D1 (Дневной)" },
        { mode: "both", label: "Оба рядом" }
      ];
      var f4h = makeChartFrame(d.chart_4h_b64, assetName + " — 4H / 1H", "График 4H / 1H", false);
      var fD1 = makeChartFrame(d.chart_d1_b64, assetName + " — D1 (Дневной)", "График Daily", true);
      var btns = [];

      function setMode(mode) {
        btns.forEach(function (item) {
          var on = item.mode === mode;
          if (item.el.classList) item.el.classList.toggle("active", on);
          else item.el.className = "ae-seg-btn" + (on ? " active" : "");
        });
        if (grid.classList) grid.classList.toggle("split", mode === "both");
        else grid.className = "ae-chart-grid chart-grid" + (mode === "both" ? " split" : "");
        f4h.hidden = (mode === "d1");
        fD1.hidden = (mode === "4h");
      }

      tabDefs.forEach(function (td) {
        var b = mkEl("button", "ae-seg-btn" + (td.mode === "4h" ? " active" : ""), td.label);
        b.type = "button";
        if (typeof b.setAttribute === "function") b.setAttribute("data-chart", td.mode);
        if (typeof b.addEventListener === "function") {
          b.addEventListener("click", function () { setMode(td.mode); });
        }
        btns.push({ mode: td.mode, el: b });
        tabs.appendChild(b);
      });

      head.appendChild(tabs);
      grid.appendChild(f4h);
      grid.appendChild(fD1);
    } else if (has4h) {
      grid.appendChild(makeChartFrame(d.chart_4h_b64, assetName + " — 4H / 1H", "График 4H / 1H", false));
    } else if (hasD1) {
      grid.appendChild(makeChartFrame(d.chart_d1_b64, assetName + " — D1 (Дневной)", "График Daily", false));
    } else {
      grid.appendChild(makeChartFrame(d.chart_b64, assetName + " — График цены", "График цены", false));
    }

    card.appendChild(head);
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

  // 5-секционная редакционная структура (.ae-root) по эталону jarvis_analysis_editorial_v1.html.
  function renderAnalysis(d, fetchedAt) {
    var el0 = resultContainers["analysis"];
    if (!el0) return;
    var a = d.analysis || {};

    var meta = document.getElementById("analysis-meta");
    if (meta) meta.textContent = analysisMetaText(a, fetchedAt || Date.now());

    var root = mkEl("div", "ae-root");

    // СЕКЦИЯ 1 — Верхний ряд (7 + 5): Hero цены/диапазона + Карточка вердикта
    var row1 = mkEl("div", "ae-bento");
    row1.appendChild(buildNowBlock(a));
    row1.appendChild(buildTodoBlock(a));
    root.appendChild(row1);

    // СЕКЦИЯ 2 — Горизонтальная лента таймфреймов (1W..15M) + ATR (D1)
    root.appendChild(buildTimeframeRibbon(a));

    // СЕКЦИЯ 3 — Важные уровни (6) + Сценарии (6)
    var row3 = mkEl("div", "ae-bento");
    row3.appendChild(buildLevelsBlock(a));
    row3.appendChild(buildScenariosBlock(a));
    root.appendChild(row3);

    // СЕКЦИЯ 4 — Интерактивная панель графиков с вкладками (4H / D1 / Оба рядом)
    var charts = buildChartsBlock(d, a);
    if (charts) root.appendChild(charts);

    // СЕКЦИЯ 5 — Нижний ряд (7 + 5): Разбор AI + стек Календарь и COT
    var row5 = mkEl("div", "ae-bento");
    row5.appendChild(buildAiReviewBlock(a));
    var sideStack = mkEl("div", "ae-span-5 ae-side-stack");
    sideStack.appendChild(buildNewsBlock(a));
    var cotCard = buildCotBlock(a);
    if (cotCard) sideStack.appendChild(cotCard);
    row5.appendChild(sideStack);
    root.appendChild(row5);

    renderInto(el0, root);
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
