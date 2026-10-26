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

  // --- Zones & Scenarios helpers ---

  function fmtPrice(v) {
    return (typeof v === "number") ? v.toFixed(2) : (v === null || v === undefined ? "—" : String(v));
  }

  function zoneStrengthClass(strength) {
    if (strength === "сильная") return "strong";
    if (strength === "средняя") return "medium";
    return "weak";
  }

  function buildZoneRow(z, variant) {
    var cls = "zone-row";
    if (z.type) cls += " " + z.type;
    if (variant) cls += " " + variant;
    var row = mkEl("div", cls);

    var left = mkEl("div", "zone-left");
    left.appendChild(mkEl("div", "zone-range", fmtPrice(z.low) + "–" + fmtPrice(z.high)));
    var metaParts = [];
    if (z.timeframe) metaParts.push(z.timeframe);
    metaParts.push((z.touches || 0) + " touch");
    if (z.retested) metaParts.push("пробой+ретест");
    left.appendChild(mkEl("div", "zone-meta", metaParts.join(" · ")));
    if (z.reason) left.appendChild(mkEl("div", "zone-reason", z.reason));
    row.appendChild(left);

    row.appendChild(mkEl("span", "zone-strength " + zoneStrengthClass(z.strength), z.strength || "—"));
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
    card.appendChild(mkEl("div", "scenario-row", "Цель 1: " + fmtPrice(s.target1) + "   ·   Цель 2: " + fmtPrice(s.target2)));
    card.appendChild(mkEl("div", "scenario-row", "Отмена сценария: " + fmtPrice(s.invalidation)));
    return card;
  }

  // Полный блок «Zones & Scenarios» — зоны (с силой/уязвимостью/разворотом),
  // сценарии (цели/отмена/вероятность) и AI-пояснение. Всё через
  // mkEl/textContent (как остальные секции этого экрана), поэтому
  // отдельный вызов sanitizeHtml не нужен — нет innerHTML-присваиваний.
  function buildZonesScenariosSection(a) {
    var zones = a.zones || [];
    var vulnerable = a.vulnerable_zones || [];
    var reversal = a.reversal_zones || [];
    var scenarios = a.scenarios || [];
    if (!zones.length && !scenarios.length) return null;

    var card = panelCard();
    card.appendChild(mkEl("div", "sb-title", "🗺 Zones & Scenarios"));

    if (zones.length) {
      card.appendChild(mkEl("div", "zs-subtitle", "📍 Key Zones"));
      var zList = mkEl("div", "zones-list");
      zones.forEach(function (z) { zList.appendChild(buildZoneRow(z)); });
      card.appendChild(zList);
    }

    if (vulnerable.length) {
      card.appendChild(mkEl("div", "zs-subtitle", "⚠️ Vulnerable Zones"));
      var vList = mkEl("div", "zones-list");
      vulnerable.forEach(function (z) { vList.appendChild(buildZoneRow(z, "vulnerable")); });
      card.appendChild(vList);
    }

    if (reversal.length) {
      card.appendChild(mkEl("div", "zs-subtitle", "🔄 Possible Trend-Reversal Zones"));
      var rList = mkEl("div", "zones-list");
      reversal.forEach(function (z) { rList.appendChild(buildZoneRow(z, "reversal")); });
      card.appendChild(rList);
    }

    if (scenarios.length) {
      card.appendChild(mkEl("div", "zs-subtitle", "🎭 Scenarios"));
      var sList = mkEl("div", "scenarios-list");
      scenarios.forEach(function (s) { sList.appendChild(buildScenarioCard(s)); });
      card.appendChild(sList);
    }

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

  function readAnalysisCache() {
    try { return JSON.parse(sessionStorage.getItem(ANALYSIS_CACHE_KEY) || "null"); }
    catch (e) { return null; }
  }

  function writeAnalysisCache(d) {
    try { sessionStorage.setItem(ANALYSIS_CACHE_KEY, JSON.stringify(d)); }
    catch (e) { /* кэш недоступен — не сохраняем, заходы будут слать запросы */ }
  }

  function renderAnalysis(d) {
    var el0 = resultContainers["analysis"];
    if (!el0) return;
    var a = d.analysis || {};
    var wrap = mkEl("div", "result-wrap");

    // 1. Verdict — акцентный баннер (зелёный для Favorable, жёлтый для Wait)
    // Verdict status: green for Conditions Favorable, yellow for Wait for Confirmation, gray for Better to Wait
    var verdict_label = String(a.verdict_label || "");
    var class_name = "warn";  // default: gray/neutral
    if (verdict_label.indexOf("✅ Conditions Favorable") !== -1) {
        class_name = "good";  // green
    } else if (verdict_label.indexOf("⚠️ Favorable Bias, Wait") !== -1) {
        class_name = "caution";  // yellow/orange
    }
    var verdict = mkEl("div", "verdict-banner " + class_name);

    verdict.appendChild(mkEl("div", "vb-title", a.verdict_label || "—"));
    if (a.verdict_reason) verdict.appendChild(mkEl("div", "vb-reason", a.verdict_reason));
    wrap.appendChild(verdict);

    // 2. Market Structure — плитки по таймфреймам + alignment
    var tfs = ["Weekly", "Daily", "4H", "1H", "15M"];
    var tfCard = panelCard();
    tfCard.appendChild(mkEl("div", "sb-title", "📈 Market Structure"));
    var tfGrid = mkEl("div", "tf-grid");
    tfs.forEach(function (tf) {
      var label = (a.structures && a.structures[tf]) || "Range";
      var ago = (a.recency && a.recency[tf]) || 0;
      var tile = mkEl("div", "tf-tile");
      tile.appendChild(mkEl("span", "tf-name", tf));
      tile.appendChild(mkEl("span", "tf-structure " + structureTone(label), label));
      tile.appendChild(mkEl("span", "tf-ago", ago === 0 ? "now" : ago + "c ago"));
      tfGrid.appendChild(tile);
    });
    tfCard.appendChild(tfGrid);
    if (a.alignment_text) {
      var align = mkEl("div", "sb-text");
      align.style.marginTop = "10px";
      align.textContent = "Timeframe Alignment: " + a.alignment_text;
      tfCard.appendChild(align);
    }
    wrap.appendChild(tfCard);

    // 3. Остальные секции — единообразные блоки с иконкой и заголовком
    wrap.appendChild(sectionBlock("📍", "Liquidity",
      "Buy Side: " + (a.buy_liquidity || "—") + "\nSell Side: " + (a.sell_liquidity || "—")));
    wrap.appendChild(sectionBlock("🏦", "Order Blocks",
      "Bullish: " + (a.bullish_ob || "—") + "\nBearish: " + (a.bearish_ob || "—")));
    wrap.appendChild(sectionBlock("⚡", "Fair Value Gap",
      "Bullish: " + (a.bullish_fvg || "—") + "\nBearish: " + (a.bearish_fvg || "—")));
    wrap.appendChild(sectionBlock("⭐", "Confluence", a.confluence_text || "No significant confluence detected"));
    wrap.appendChild(sectionBlock("💰", "Premium / Discount", a.premium_discount || "—"));
    var momentumText = (a.momentum_label || "—") + (a.divergence_text ? "\n" + a.divergence_text : "");
    wrap.appendChild(sectionBlock("📈", "Momentum", momentumText));
    wrap.appendChild(sectionBlock("⚠", "News Risk", a.news_risk || "—"));
    wrap.appendChild(sectionBlock("🧠", "AI Technical Summary", a.ai_summary || "—"));

    // 3b. Zones & Scenarios — новый блок (зоны/силa/уязвимость/разворот + сценарии)
    var zsBlock = buildZonesScenariosSection(a);
    if (zsBlock) wrap.appendChild(zsBlock);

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
      if (cached) {
        renderAnalysis(cached);
        return;
      }
    }
    menuRun("analysis", function () { return menuRequest("/api/market-analysis?asset=" + MENU_ASSET); }, function (d) {
      writeAnalysisCache(d);
      renderAnalysis(d);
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
