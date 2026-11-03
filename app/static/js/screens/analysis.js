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
  var panelCard = J.panelCard;
  var sectionBlock = J.sectionBlock;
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

  // Mirrors app.news_market_context.REACTION_LABELS.
  var REACTION_LABELS_RU = {
    consistent: "совпало", amplified: "усилилось", dampened: "ослабло (уже в цене)",
    inverse: "обратная реакция", unknown: "нет ожидаемого направления", neutral: "нейтральное ожидание"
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
  function calendarEventLineJs(ev, nowMs) {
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
    if (ev.released) {
      var parts = [];
      if (ev.actual) {
        var fact = "Факт " + ev.actual;
        if (ev.actual_source === "news_regex" || ev.actual_source === "news_ai") {
          var feed = sourceFeedLabelJs(ev.actual_source_title);
          fact += feed ? (" (по " + feed + ")") : " (по новостям)";
        }
        parts.push(fact);
      }
      if (ev.forecast) parts.push("Прогноз " + ev.forecast);
      if (ev.previous) parts.push("Пред. " + ev.previous);
      if (parts.length) lines.push("   " + parts.join(" · "));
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
        : (REACTION_LABELS_RU[anchor.reaction.reaction_type] || "нет данных");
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
  function calendarDisplayItemsJs(events, manual) {
    var items = [];
    var pending = (manual || []).slice().sort(function (a, b) {
      return (a.date_key || "") < (b.date_key || "") ? -1 : (a.date_key || "") > (b.date_key || "") ? 1 : 0;
    });
    var i = 0;
    while (i < events.length) {
      var ev = events[i];
      var j = i;
      if (ev.released) {
        while (j + 1 < events.length && events[j + 1].released && events[j + 1].time_utc === ev.time_utc) {
          j++;
        }
      } else {
        while (pending.length && (pending[0].date_key || "") < (ev.date_key || "")) {
          items.push({ kind: "manual", ev: pending.shift() });
        }
      }
      items.push({ kind: "group", group: events.slice(i, j + 1) });
      i = j + 1;
    }
    pending.forEach(function (m) { items.push({ kind: "manual", ev: m }); });
    return items;
  }

  // Manual event as text — mirrors _format_manual_event_lines. Display
  // only: no time, countdown, numbers, expectation, verdict or reaction.
  function manualEventLineJs(ev) {
    var starPrefix = STAR_EMOJI[ev.stars] ? (STAR_EMOJI[ev.stars] + " ") : "";
    var lines = [starPrefix + "⏳ ⚪ " + ev.title + " — " + ev.date_local];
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

  // Одна строка (.ma-row) на событие — та же логика, что в
  // calendarEventLineJs (не меняется, остаётся для текстового формата),
  // просто строится как разметка, а не склеенная строка. Факт/прогноз/
  // пред. и механизм — отдельной .ma-row-sub под заголовком; справа —
  // плашка вердикта (вышедшее) или обратный отсчёт (ожидаемое).
  function buildCalendarEventRow(ev, nowMs) {
    var row = mkEl("div", "ma-row");
    var main = mkEl("div", "ma-row-main");
    var starPrefix = STAR_EMOJI[ev.stars] ? (STAR_EMOJI[ev.stars] + " ") : "";
    main.appendChild(mkEl("div", "ma-row-title", starPrefix + ev.title + " (" + ev.country + ")"));

    var side = mkEl("div", "ma-row-side");

    if (ev.released) {
      var parts = ["вышло " + ev.date_local + " " + ev.time_local];
      if (ev.actual) {
        var fact = "Факт " + ev.actual;
        if (ev.actual_source === "news_regex" || ev.actual_source === "news_ai") {
          var feed = sourceFeedLabelJs(ev.actual_source_title);
          fact += feed ? (" (по " + feed + ")") : " (по новостям)";
        }
        parts.push(fact);
      }
      if (ev.forecast) parts.push("Прогноз " + ev.forecast);
      if (ev.previous) parts.push("Пред. " + ev.previous);
      main.appendChild(mkEl("div", "ma-row-sub", parts.join(" · ")));

      var emoji = ev.verdict_emoji || "⚪";
      if (!ev.available) {
        main.appendChild(mkEl("div", "ma-row-sub", "⚪ " + ev.verdict_text));
        side.appendChild(mkEl("span", "ma-pill mute", "Без вердикта"));
      } else {
        // A bare ⚪ verdict ("в рамках ожиданий") with no mechanism would
        // just repeat the pill's own text — show it once, in the pill.
        if (emoji !== "⚪" || ev.mechanism) {
          var prefixLower = emoji === "🔴" ? "плохо для золота" : emoji === "🟢" ? "хорошо для золота" : ev.verdict_text;
          var mechLine = emoji + " " + prefixLower;
          if (ev.mechanism) mechLine += ": " + ev.mechanism;
          main.appendChild(mkEl("div", "ma-row-sub", mechLine));
        }
        var pillClass = emoji === "🔴" ? "red" : emoji === "🟢" ? "green" : "mute";
        var pillLabel = emoji === "🔴" ? "Плохо для золота" : emoji === "🟢" ? "Хорошо для золота" : ev.verdict_text;
        side.appendChild(mkEl("span", "ma-pill " + pillClass, pillLabel));
      }
    } else {
      var preParts = [];
      if (ev.forecast) preParts.push("Прогноз " + ev.forecast);
      if (ev.previous) preParts.push("Пред. " + ev.previous);
      if (preParts.length) main.appendChild(mkEl("div", "ma-row-sub", preParts.join(" · ")));
      (ev.expectation_lines || []).forEach(function (line) {
        main.appendChild(mkEl("div", "ma-row-sub", line));
      });
      if (ev.pre_hint) main.appendChild(mkEl("div", "ma-row-sub", ev.pre_hint));
      var deltaSeconds = Math.max(0, (new Date(ev.time_utc).getTime() - nowMs) / 1000);
      side.appendChild(mkEl("span", "ma-pill accent", formatCountdownRu(deltaSeconds)));
    }

    row.appendChild(main);
    row.appendChild(side);
    return row;
  }

  // Ручное событие (app/manual_events.py) — только отображение: заголовок
  // со звёздами, дата и заметка, справа серая плашка «без вердикта».
  // Без времени, обратного отсчёта, чисел, ожидания и реакции.
  function buildManualEventRow(ev) {
    var row = mkEl("div", "ma-row");
    var main = mkEl("div", "ma-row-main");
    var starPrefix = STAR_EMOJI[ev.stars] ? (STAR_EMOJI[ev.stars] + " ") : "";
    main.appendChild(mkEl("div", "ma-row-title", starPrefix + ev.title));
    var sub = ev.date_local + (ev.note ? " · " + ev.note : "");
    main.appendChild(mkEl("div", "ma-row-sub", sub));
    var side = mkEl("div", "ma-row-side");
    side.appendChild(mkEl("span", "ma-pill mute", ev.verdict_label));
    row.appendChild(main);
    row.appendChild(side);
    return row;
  }

  // Окно «События недели» (.ma-card.ma-win) — та же группировка
  // одновременных релизов, что в calendarImpactTextJs (копия цикла, не
  // вызов — тут строится разметка, а не строки). Трейлер группы
  // (реакция/общий вердикт) берётся из calendarGroupTrailerLinesJs как
  // есть — он уже готовые самостоятельные строки, подходящие для .ma-note.
  function buildCalendarEventsWindow(calBlock) {
    var win = mkEl("div", "ma-card ma-win");
    var head = mkEl("div", "ma-win-head");
    var title = mkEl("div", "ma-win-title", "События недели");
    if (calBlock.week_start_local && calBlock.week_end_local) {
      title.appendChild(mkEl("small", null, calBlock.week_start_local + " – " + calBlock.week_end_local));
    }
    head.appendChild(title);
    win.appendChild(head);

    var body = mkEl("div", "ma-win-body");
    var events = calBlock.events || [];
    var manual = calBlock.manual_events || [];

    if (!events.length && !manual.length) {
      var msg = (calBlock.feed_has_week_data === false)
        ? "Календарь этой недели ещё не загружен"
        : "Важных событий на этой неделе нет";
      body.appendChild(mkEl("div", "ma-note", msg));
    } else {
      var now = Date.now();
      var shownExpectedLabel = false;
      calendarDisplayItemsJs(events, manual).forEach(function (item) {
        var upcoming = item.kind === "manual" || !item.group[0].released;
        if (upcoming && !shownExpectedLabel) {
          body.appendChild(mkEl("div", "ma-group-label", "Ожидаются"));
          shownExpectedLabel = true;
        }
        if (item.kind === "manual") {
          body.appendChild(buildManualEventRow(item.ev));
          return;
        }
        var group = item.group;
        group.forEach(function (member) {
          body.appendChild(buildCalendarEventRow(member, now));
          if (!member.released) {
            var crowdLine = formatCrowdLineRu(member.crowd_sentiment);
            if (crowdLine) body.appendChild(mkEl("div", "ma-crowd", crowdLine));
          }
        });
        calendarGroupTrailerLinesJs(group).forEach(function (line) {
          body.appendChild(mkEl("div", "ma-note", line.replace(/^\s+/, "")));
        });
      });
      var hasCrowdSentiment = events.some(function (ev) { return !!ev.crowd_sentiment; });
      if (hasCrowdSentiment) {
        body.appendChild(mkEl("div", "ma-note", "💬 Это мнение рынка по новостям, не прогноз Jarvis"));
      }
    }

    if (calBlock.feed_stale && calBlock.feed_as_of_local) {
      body.appendChild(mkEl("div", "ma-note", "Календарь от " + calBlock.feed_as_of_local + " (по Казахстану)"));
    }

    win.appendChild(body);
    return win;
  }

  // "🏦 COT" — зеркалит format_cot_line_ru (app/cot_service.py).
  var COT_DIRECTION_RU = {
    accumulating_longs: "наращивают лонги → ждут роста",
    reducing_longs: "сокращают лонги → осторожность",
    flat: "позиция почти не изменилась",
    unknown: "динамика недоступна"
  };

  function cotLineJs(summary) {
    if (!summary) return null;
    var direction = COT_DIRECTION_RU[summary.direction] || COT_DIRECTION_RU.unknown;
    var dateParts = (summary.report_date || "").split("-");
    var reportDate = dateParts.length === 3 ? dateParts[2] + "." + dateParts[1] : "";
    var verb = summary.direction === "accumulating_longs" ? "нарастили лонги"
      : summary.direction === "reducing_longs" ? "сократили лонги"
      : summary.direction === "flat" ? "сохраняют позицию без изменений"
      : "изменение позиции неизвестно";
    return "🏦 COT: крупные спекулянты " + verb + " (отчёт " + reportDate + ") → " + direction.split("→").pop().trim();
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

  // Карточки «Цена» (тонкая полоска в одну строку) и «Вердикт» (во всю
  // ширину, под ценой) — .ma-hero теперь колонка, не ряд. Та же логика
  // классов (good/caution/warn) и те же поля (dataSourceRu вызывается
  // отдельно выше в renderAnalysis); market_closed_banner заменяет цену
  // целиком (одна плашка, не отдельная крупная цена), как и раньше.
  function buildPriceVerdictHero(a) {
    var hero = mkEl("div", "ma-hero");

    var priceCard = mkEl("div", "ma-card ma-price-card");
    priceCard.appendChild(mkEl("div", "ma-eyebrow", a.asset || MENU_ASSET));
    if (a.market_closed_banner) {
      priceCard.appendChild(mkEl("span", "ma-pill amber", a.market_closed_banner));
    } else if (a.price != null) {
      priceCard.appendChild(mkEl("div", "ma-price", fmtPrice(a.price)));
      if (a.price_time_utc) priceCard.appendChild(mkEl("div", "ma-row-sub", a.price_time_utc));
    }
    hero.appendChild(priceCard);

    // Классификация цвета по ОРИГИНАЛЬНОЙ (английской) метке — внутренний
    // ключ не меняется, переводится только отображаемый текст.
    var verdict_label = String(a.verdict_label || "");
    var class_name = "warn";  // default: gray/neutral
    if (verdict_label.indexOf("✅ Conditions Favorable") !== -1) {
      class_name = "good";  // green
    } else if (verdict_label.indexOf("⚠️ Favorable Bias, Wait") !== -1) {
      class_name = "caution";  // yellow/orange
    }
    var verdictCard = mkEl("div", "ma-card ma-verdict " + class_name);
    verdictCard.appendChild(mkEl("div", "ma-eyebrow", "Вердикт"));
    verdictCard.appendChild(mkEl("div", "ma-verdict-title", verdictLabelRu(a.verdict_label) || "—"));
    if (a.verdict_reason) verdictCard.appendChild(mkEl("div", "ma-verdict-reason", a.verdict_reason));
    var chips = mkEl("div", "ma-chips");
    buildContextChips(a).forEach(function (c) { chips.appendChild(mkEl("span", "ma-chip", c)); });
    verdictCard.appendChild(chips);
    hero.appendChild(verdictCard);

    return hero;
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

    matchRange(a.bullish_ob, "🏦", "OB", "OB", "4H");
    matchRange(a.bearish_ob, "🏦", "OB", "OB", "4H");
    matchRange(a.bullish_fvg, "⚡", "FVG", "FVG", "4H");
    matchRange(a.bearish_fvg, "⚡", "FVG", "FVG", "4H");
    matchPoint(a.buy_liquidity, "💧", "ликвидность", "Ликвидность", "1H");
    matchPoint(a.sell_liquidity, "💧", "ликвидность", "Ликвидность", "1H");

    return { tagMap: tagMap, extras: extras };
  }

  // $/% дистанция, или «📍 цена в зоне»/«📍 цена у зоны». «в зоне» —
  // когда цена буквально внутри [low, high]; «у зоны» — когда снаружи,
  // но в пределах 0.3xATR(D1) от ближнего края (настолько малая
  // дистанция сама по себе шум, не полезное число, п.3). Проценты <
  // 0.1% — 2 знака, иначе 1. Зеркалит _format_distance_segment из
  // market_analysis.py.
  function formatDistanceSegment(delta, currentPrice, atr, inside) {
    if (inside) return "📍 цена в зоне";
    var atZoneThreshold = atr ? 0.3 * atr : currentPrice * 0.0008;
    if (Math.abs(delta) < atZoneThreshold) return "📍 цена у зоны";
    var pct = currentPrice ? (delta / currentPrice * 100) : 0;
    var sign = delta >= 0 ? "+" : "-";
    var pctStr = Math.abs(pct) < 0.1 ? Math.abs(pct).toFixed(2) : Math.abs(pct).toFixed(1);
    return sign + "$" + Math.abs(delta).toFixed(1) + " (" + sign + pctStr + "%)";
  }

  // Строка для OB/FVG/ликвидности, не попавших ни в одну зону — тот же
  // .ma-row, что и у обычной зоны (п.3), чтобы сортировалась и читалась
  // рядом с ними.
  function buildExtraRow(item, currentPrice, atr) {
    var row = mkEl("div", "ma-row");
    var main = mkEl("div", "ma-row-main");
    var rng = (item.low === item.high) ? fmtPrice(item.low) : (fmtPrice(item.low) + "–" + fmtPrice(item.high));
    main.appendChild(mkEl("div", "ma-row-title", item.icon + " " + item.label + " " + rng));
    if (item.timeframe) main.appendChild(mkEl("div", "ma-row-sub", tfLabelRu(item.timeframe)));
    row.appendChild(main);

    var side = mkEl("div", "ma-row-side");
    var inside = item.low <= currentPrice && currentPrice <= item.high;
    side.appendChild(mkEl("span", "ma-dist",
      formatDistanceSegment(zoneDistance(item, currentPrice), currentPrice, atr, inside)));
    row.appendChild(side);
    return row;
  }

  function zoneStrengthPillClass(strength) {
    if (strength === "сильная") return "green";
    if (strength === "средняя") return "amber";
    return "mute";
  }

  function capitalizeRu(word) {
    return word ? (word.charAt(0).toUpperCase() + word.slice(1)) : "—";
  }

  // Одна строка (.ma-row) на зону (п.9): диапазон в заголовке, таймфрейм/
  // касания/N-ТФ/flip/теги/🔄 в подстроке, дистанция от цены (от ближнего
  // края, п.2) и сила зоны справа. Зоны разворота получают инлайн 🔄
  // вместо отдельной секции (п.8).
  function buildZoneRow(z, currentPrice, isReversal, tags, atr) {
    var row = mkEl("div", "ma-row");
    var main = mkEl("div", "ma-row-main");
    main.appendChild(mkEl("div", "ma-row-title", fmtPrice(z.low) + "–" + fmtPrice(z.high)));

    var subParts = [];
    if (z.timeframe) subParts.push(tfLabelRu(z.timeframe));
    subParts.push(touchesRu(z.touches));
    var tfConfirmations = z.tf_confirmations || 1;
    if (tfConfirmations >= 2) subParts.push(tfConfirmations + " ТФ");
    if (z.retested) subParts.push("flip");
    if (tags && tags.length) subParts = subParts.concat(tags);
    if (isReversal) subParts.push("🔄");
    main.appendChild(mkEl("div", "ma-row-sub", subParts.join(" · ")));
    row.appendChild(main);

    var side = mkEl("div", "ma-row-side");
    var inside = z.low <= currentPrice && currentPrice <= z.high;
    side.appendChild(mkEl("span", "ma-dist",
      formatDistanceSegment(zoneDistance(z, currentPrice), currentPrice, atr, inside)));
    side.appendChild(mkEl("span", "ma-pill " + zoneStrengthPillClass(z.strength), capitalizeRu(z.strength)));
    row.appendChild(side);
    return row;
  }

  function scenarioBiasClass(bias) {
    if (bias === "bullish" || bias === "bearish" || bias === "reversal") return bias;
    return "range";
  }

  function buildScenarioCard(s) {
    var card = mkEl("div", "scenario-card " + scenarioBiasClass(s.bias));
    var head = mkEl("div", "scenario-head");
    head.appendChild(mkEl("span", "scenario-name", s.name || "—"));
    head.appendChild(mkEl("span", "scenario-prob", (s.probability != null ? s.probability : "—") + "%"));
    card.appendChild(head);
    card.appendChild(mkEl("div", "scenario-row", "Триггер: " + (s.trigger || "—")));
    if (s.bias === "range") {
      // Диапазон: только границы, никаких "целей" — текущая цена не
      // должна показываться как цель (п.2).
      card.appendChild(mkEl("div", "scenario-row", "Границы: " + fmtPrice(s.range_low) + "–" + fmtPrice(s.range_high)));
      card.appendChild(mkEl("div", "scenario-row",
        "Отмена сценария: закрытие ниже " + fmtPrice(s.range_low) + " или выше " + fmtPrice(s.range_high)));
    } else {
      card.appendChild(mkEl("div", "scenario-row", "Цель 1: " + fmtTarget(s.target1, s.target1_by_atr) + "   ·   Цель 2: " + fmtTarget(s.target2, s.target2_by_atr)));
      card.appendChild(mkEl("div", "scenario-row", "Отмена сценария: " + fmtPrice(s.invalidation)));
    }
    return card;
  }

  // Окно «Зоны интереса» (.ma-card.ma-win) — зоны выше/ниже цены (с
  // силой/уязвимостью/разворотом инлайн) и строка текущей цены между
  // ними. Те же данные/фильтр/сортировка/лимит, что были в
  // buildZonesScenariosSection — сценарии теперь отдельным блоком, см.
  // buildScenariosSection. Всё через mkEl/textContent — нет innerHTML.
  function buildZonesWindow(a) {
    var zones = a.zones || [];
    if (!zones.length) return null;
    var vulnerable = a.vulnerable_zones || [];
    var reversal = a.reversal_zones || [];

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

    var pool = nearby.map(function (z) { return { kind: "zone", item: z }; })
      .concat(extras.map(function (e) { return { kind: "extra", item: e }; }));

    function renderPoolRow(entry) {
      if (entry.kind === "zone") {
        var tags = (matched.tagMap[zoneKey(entry.item)] || []).slice();
        // Инлайн-метка «⚠️уязвимая» вместо отдельной секции (п.3).
        if (vulnerableKeys[zoneKey(entry.item)]) tags.push("⚠️уязвимая");
        return buildZoneRow(entry.item, currentPrice, !!reversalKeys[zoneKey(entry.item)], tags, atr);
      }
      return buildExtraRow(entry.item, currentPrice, atr);
    }

    // Разделение выше/ниже цены (п.10), ближайший край первым, максимум 4 на сторону.
    var above = pool.filter(function (e) { return e.item.mid > currentPrice; })
      .sort(function (x, y) { return Math.abs(zoneDistance(x.item, currentPrice)) - Math.abs(zoneDistance(y.item, currentPrice)); }).slice(0, 4);
    var below = pool.filter(function (e) { return e.item.mid < currentPrice; })
      .sort(function (x, y) { return Math.abs(zoneDistance(x.item, currentPrice)) - Math.abs(zoneDistance(y.item, currentPrice)); }).slice(0, 4);

    var win = mkEl("div", "ma-card ma-win");
    var head = mkEl("div", "ma-win-head");
    head.appendChild(mkEl("div", "ma-win-title", "Зоны интереса"));
    win.appendChild(head);

    var body = mkEl("div", "ma-win-body");
    if (above.length) {
      body.appendChild(mkEl("div", "ma-group-label res", "Сопротивление выше"));
      above.forEach(function (entry) { body.appendChild(renderPoolRow(entry)); });
    }
    var priceLine = mkEl("div", "ma-price-line");
    priceLine.appendChild(mkEl("span", null, "Текущая цена"));
    priceLine.appendChild(mkEl("span", null, fmtPrice(currentPrice)));
    body.appendChild(priceLine);
    if (below.length) {
      body.appendChild(mkEl("div", "ma-group-label sup", "Поддержка ниже"));
      below.forEach(function (entry) { body.appendChild(renderPoolRow(entry)); });
    }
    win.appendChild(body);
    return win;
  }

  // Блок «Сценарии» + AI-пояснение — оставлен в прежнем виде (panel-card,
  // карточки сценариев), только отделён от зон в свой собственный блок.
  function buildScenariosSection(a) {
    var scenarios = a.scenarios || [];
    if (!scenarios.length) return null;

    var card = panelCard();
    card.appendChild(mkEl("div", "sb-title", "🎭 Сценарии (оценка веса сценария, не статистическая вероятность)"));
    var sList = mkEl("div", "scenarios-list");
    scenarios.forEach(function (s) { sList.appendChild(buildScenarioCard(s)); });
    card.appendChild(sList);

    if (a.scenarios_ai_summary) {
      var aiBlock = mkEl("div", "sb-text");
      aiBlock.style.marginTop = "12px";
      aiBlock.textContent = "🧠 " + a.scenarios_ai_summary;
      card.appendChild(aiBlock);
    }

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
    btn.textContent = on ? "⏳ Собираю анализ…" : "🔄 Обновить";
  }

  function renderAnalysis(d, fetchedAt) {
    var el0 = resultContainers["analysis"];
    if (!el0) return;
    var a = d.analysis || {};
    var wrap = mkEl("div", "result-wrap");

    wrap.appendChild(mkEl("div", "sb-text analysis-age", formatAnalysisAge(fetchedAt || Date.now())));

    // 0. Источник данных — единая current_price, использованная во всём
    // отчёте (расстояния до зон, сценарии, контекст), п.1/5.
    if (a.data_source) {
      wrap.appendChild(mkEl("div", "sb-text", dataSourceRu(a.data_source)));
    }

    // 1. Цена + вердикт — .ma-hero (две карточки в ряд). market_closed_banner
    // (если есть) заменяет цену целиком внутри карточки цены (см.
    // buildPriceVerdictHero) — то же поведение, что было раньше у
    // отдельной строки "💲 Цена: ...".
    wrap.appendChild(buildPriceVerdictHero(a));

    // 2. Market Structure — плитки по таймфреймам + alignment
    var tfs = ["Weekly", "Daily", "4H", "1H", "15M"];
    var tfCard = panelCard();
    tfCard.appendChild(mkEl("div", "sb-title", "📈 Структура рынка"));
    var tfGrid = mkEl("div", "tf-grid");
    tfs.forEach(function (tf) {
      var label = (a.structures && a.structures[tf]) || "Range";
      var ago = (a.recency && a.recency[tf]) || 0;
      var tile = mkEl("div", "tf-tile");
      tile.appendChild(mkEl("span", "tf-name", tfLabelRu(tf)));
      tile.appendChild(mkEl("span", "tf-structure " + structureTone(label), structureLabelRu(label)));
      tile.appendChild(mkEl("span", "tf-ago", recencyRu(ago)));
      tfGrid.appendChild(tile);
    });
    tfCard.appendChild(tfGrid);
    if (a.alignment_text) {
      var align = mkEl("div", "sb-text");
      align.style.marginTop = "10px";
      var overallBias = overallBiasFromAlignmentText(a.alignment_text);
      align.textContent = "Согласованность ТФ: " + alignmentTextRu(a.alignment_text) +
        alignmentBreakdownSuffixRu(a.structures, overallBias);
      tfCard.appendChild(align);
    }
    wrap.appendChild(tfCard);

    // 3. Остальные секции — Liquidity/Order Blocks/Fair Value Gap/
    // Confluence/Premium-Discount/Momentum свёрнуты в контекстную строку
    // под вердиктом выше; OB/FVG/ликвидность показаны инлайн в зонах.
    if (a.calendar_impact) {
      wrap.appendChild(buildCalendarEventsWindow(a.calendar_impact));
      var cotText = cotLineJs(a.cot_summary);
      if (cotText) wrap.appendChild(sectionBlock("🏦", "COT", cotText));
    } else {
      wrap.appendChild(sectionBlock("⚠", "Новостной риск", newsRiskRu(a.news_risk || "—")));
    }
    wrap.appendChild(sectionBlock("🧠", "AI-резюме", a.ai_summary || "—"));

    // 3b. Зоны интереса (.ma-win) и сценарии (panel-card) — теперь два
    // отдельных блока на месте бывшего совместного buildZonesScenariosSection.
    var zonesWin = buildZonesWindow(a);
    if (zonesWin) wrap.appendChild(zonesWin);
    var scenariosBlock = buildScenariosSection(a);
    if (scenariosBlock) wrap.appendChild(scenariosBlock);

    // 4. Графики — 4H/1H и Daily, с зонами/OB/FVG/сценариями
    function appendChart(b64, label) {
      if (!b64) return;
      var chartCard = panelCard();
      chartCard.appendChild(mkEl("div", "sb-title", "📊 " + label));
      var im = document.createElement("img");
      im.src = "data:image/png;base64," + b64;
      im.style.cssText = "width:100%; border-radius:8px; border:1px solid var(--border); display:block;";
      im.alt = (a.emoji || "🥇") + " " + (a.name || a.asset || "Gold") + " — " + label;
      chartCard.appendChild(im);
      wrap.appendChild(chartCard);
    }
    if (d.chart_4h_b64 || d.chart_d1_b64) {
      appendChart(d.chart_4h_b64, "График 4H / 1H");
      appendChart(d.chart_d1_b64, "График Daily");
    } else if (d.chart_b64) {
      // Старый формат ответа (один график) — обратная совместимость.
      appendChart(d.chart_b64, "График цены");
    }

    renderInto(el0, wrap);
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
  });
})(window.JARVIS);
