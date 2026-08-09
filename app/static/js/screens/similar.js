/* ============================================================
 * js/similar.js
 * Похожие ситуации: форма (текст/скриншот) и отрисовка результатов.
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
  var emptyCard = J.emptyCard;
  var renderInto = J.renderInto;
  var clearResultEl = J.clearResultEl;
  var setMenuError = J.setMenuError;
  var bindFileInput = J.bindFileInput;
  var menuRequest = J.menuRequest;
  var menuRun = J.menuRun;
  var pct = J.pct;

  /* ===== тело модуля (перенесено 1:1 из jarvis.html) ===== */



  // Карточка одной похожей ситуации: дата + направление, заметный итог,

  // «похоже по» и заметка — вторичным текстом.

  function situationCard(sit, index) {
    var card = mkEl("div", "situation-card");

    var head = mkEl("div", "sc-head");
    head.appendChild(mkEl("span", "sc-date", "#" + (index + 1) + " · " + (sit.date || "—")));
    if (sit.direction) head.appendChild(mkEl("span", "pill " + String(sit.direction).toLowerCase(), sit.direction));
    if (sit.has_screenshot) head.appendChild(mkEl("span", "pill", "📷"));
    card.appendChild(head);

    // Итог: ✅/❌ с цветом и % результата
    var out = mkEl("div", "sc-outcome");
    if (typeof sit.result_pct === "number") {
      var ok = sit.result_pct > 0;
      var pctTxt = pct(sit.result_pct);
      out.appendChild(mkEl("span", null, ok ? "✅" : "❌"));
      out.appendChild(mkEl("span", "sc-result " + (ok ? "pos" : "neg"), pctTxt));
      if (sit.outcome) out.appendChild(mkEl("span", "sc-meta", sit.outcome));
    } else if (sit.was_correct === true) {
      out.appendChild(mkEl("span", null, "✅"));
      out.appendChild(mkEl("span", "sc-result pos", "Верно"));
      if (sit.outcome) out.appendChild(mkEl("span", "sc-meta", sit.outcome));
    } else if (sit.was_correct === false) {
      out.appendChild(mkEl("span", null, "❌"));
      out.appendChild(mkEl("span", "sc-result neg", "Ошибка"));
      if (sit.outcome) out.appendChild(mkEl("span", "sc-meta", sit.outcome));
    } else if (sit.outcome) {
      out.appendChild(mkEl("span", "sc-meta", sit.outcome));
    }
    card.appendChild(out);

    if (sit.similarity_reason) {
      card.appendChild(mkEl("div", "sc-meta", "💡 Похоже по: " + sit.similarity_reason));
    }
    if (sit.notes) {
      card.appendChild(mkEl("div", "sc-notes", "📌 " + sit.notes));
    }
    return card;
  }



  // Отрисовка ответа /api/similar-situations: все статусы — карточками.

  function renderSimilarResults(container, d) {
    if (!container) return;
    var wrap = mkEl("div", "result-wrap");
    if (d.status === "need_description") {
      wrap.appendChild(emptyCard("✍️", "Нужно описание", d.message || "Опишите ситуацию словами."));
    } else if (d.status === "insufficient_history") {
      wrap.appendChild(emptyCard("📉", "Недостаточно истории",
        "Нужно минимум " + (d.min_required || 5) + " завершённых ситуаций, сейчас " + (d.count || 0) + "."));
    } else if (d.status === "ai_error") {
      wrap.appendChild(emptyCard("⚠️", "AI-сервис недоступен", d.message || "Попробуйте позже."));
    } else if (d.status === "no_results") {
      wrap.appendChild(emptyCard("🔍", "Ничего не найдено", d.message || "Похожих ситуаций нет."));
    } else if (d.situations && d.situations.length) {
      d.situations.forEach(function (sit, i) { wrap.appendChild(situationCard(sit, i)); });
    } else {
      wrap.appendChild(emptyCard("🔍", "Ничего не найдено", "Похожих ситуаций нет."));
    }
    renderInto(container, wrap);
  }



  // --- 🧠 Похожие ситуации (текст и/или скриншот) ---

  function initSimilarForm() {
    var el = resultContainers["similar"];
    if (!el) return;
    clearResultEl(el);
    var p = document.createElement("p");
    p.style.marginBottom = "8px";
    p.textContent = "Опишите словами текущую ситуацию на рынке:";
    el.appendChild(p);
    var ta = document.createElement("textarea");
    ta.style.cssText = "width:100%; background:var(--panel-2); border:1px solid var(--border); color:var(--text); border-radius:8px; padding:10px 12px; font-size:14px; resize:vertical; min-height:70px; font-family:inherit;";
    ta.placeholder = "Например: золото пробило сопротивление 2450 и держится выше него…";
    el.appendChild(ta);

    // Скриншот текущего графика — опционально, уходит в multipart POST.
    var fl = document.createElement("label");
    fl.className = "file-label";
    fl.textContent = "📷 Или прикрепите скриншот текущего графика:";
    el.appendChild(fl);
    var fileInput = document.createElement("input");
    fileInput.type = "file";
    fileInput.accept = "image/*";
    fileInput.className = "form-field";
    el.appendChild(fileInput);
    var previewBox = document.createElement("div");
    previewBox.className = "file-preview-box";
    el.appendChild(previewBox);
    var picker = bindFileInput(fileInput, previewBox);

    var btn = document.createElement("button");
    btn.textContent = "🔎 Найти похожие";
    btn.style.cssText = "background:var(--accent); color:#000; border:none; border-radius:8px; padding:8px 14px; font-weight:600; cursor:pointer; margin-top:8px;";
    el.appendChild(btn);
    el.style.display = "block";
    ta.focus();

    btn.addEventListener("click", function () {
      var desc = ta.value.trim();
      var file = picker.getFile();
      if (file) {
        var fd = new FormData();
        fd.append("asset", MENU_ASSET);
        if (desc) fd.append("description", desc);
        fd.append("image", file);
        menuRun("similar", function () {
          return menuRequest("/api/similar-situations", { method: "POST", body: fd });
        }, function (d) {
          renderSimilarResults(el, d);
        });
        picker.clear();
        return;
      }
      if (!desc) { setMenuError("Опишите ситуацию текстом или прикрепите скриншот."); return; }
      var q = "/api/similar-situations?asset=" + encodeURIComponent(MENU_ASSET) + "&description=" + encodeURIComponent(desc);
      menuRun("similar", function () { return menuRequest(q); }, function (d) {
        renderSimilarResults(el, d);
      });
    });
  }

  /* --- экспорты для других модулей --- */
  Object.assign(J, {
    initSimilarForm: initSimilarForm,
    renderSimilarResults: renderSimilarResults,
  });
})(window.JARVIS);
