/* ============================================================
 * js/similar.js
 * Похожие ситуации: форма (текст/скриншот) и отрисовка результатов.
 * ============================================================
 * Фаза 2 (редизайн): форма теперь статична в jarvis.html (не создаётся
 * JS-ом), этот модуль только привязывает обработчики один раз и рендерит
 * результаты в #similar-content. Паттерн модуля не изменён:
 * (function (J) { ... })(window.JARVIS); импорты — алиасы из J,
 * экспорты — Object.assign(J, {...}).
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

  /* ===== тело модуля ===== */



  // Карточка одной похожей ситуации — строка со значком актива, бейджем
  // направления, датой, описанием совпадения и результатом сделки.
  // Использует только реальные поля ответа /api/similar-situations —
  // никаких выдуманных RRR/похожести%, которых бэкенд не отдаёт.

  function situationCard(sit, index) {
    var card = mkEl("div", "situation-card");

    // Превью скриншота сделки: реальная картинка (как в галерее скриншотов),
    // а не просто эмодзи-иконка. Клик открывает её крупно в модалке.
    // Если картинка не загрузилась (файл удалён/недоступен) — тихо
    // откатываемся на иконку 📈, чтобы карточка не выглядела сломанной.
    if (sit.has_screenshot && sit.screenshot_id) {
      (function (shotId) {
        var thumbWrap = mkEl("div", "sc-thumb-wrap");
        thumbWrap.title = "Посмотреть скриншот этой сделки";
        var im = document.createElement("img");
        im.className = "sc-thumb";
        im.src = "/api/screenshots/" + shotId + "/image";
        im.alt = "Скриншот #" + shotId;
        im.loading = "lazy";
        im.addEventListener("error", function () {
          if (im.parentNode) im.remove();
          thumbWrap.classList.add("sc-thumb-fallback");
          thumbWrap.appendChild(mkEl("div", "sc-asset-icon", "📈"));
        });
        thumbWrap.appendChild(im);
        thumbWrap.addEventListener("click", function (e) {
          e.stopPropagation();
          var imgUrl = "/api/screenshots/" + shotId + "/image";
          J.openScreenshotModal(imgUrl, "Скриншот #" + shotId, sit.raw_analysis);
        });
        card.appendChild(thumbWrap);
      })(sit.screenshot_id);
    } else {
      var icon = mkEl("div", "sc-asset-icon", "📈");
      card.appendChild(icon);
    }

    var body = mkEl("div", "sc-body");

    var head = mkEl("div", "sc-head");
    if (sit.direction) head.appendChild(mkEl("span", "pill " + String(sit.direction).toLowerCase(), sit.direction === "BUY" ? "Покупка" : (sit.direction === "SELL" ? "Продажа" : sit.direction)));
    head.appendChild(mkEl("span", "sc-date", (sit.date || "—")));
    var similarity = Number(sit.similarity_pct) || 0;
    var similarityTone = similarity >= 70 ? "high" : (similarity >= 40 ? "medium" : "low");
    var similarityBadge = mkEl("span", "sc-similarity " + similarityTone,
      similarity > 0 ? "Схожесть: " + similarity + "%" : "по смыслу");
    similarityBadge.title = similarity > 0
      ? "Совпадение признаков по весам; при противоположном направлении сделки — штраф 60%"
      : "AI нашёл сходство по описанию, без подтверждённого совпадения тегов";
    head.appendChild(similarityBadge);
    if (sit.has_screenshot && !sit.screenshot_id) {
      // Без screenshot_id нельзя построить безопасную ссылку на изображение.
      head.appendChild(mkEl("span", "sc-shot-badge", "📷"));
    }
    body.appendChild(head);

    if (sit.similarity_reason) {
      body.appendChild(mkEl("div", "sc-desc", sit.similarity_reason));
    } else if (sit.notes) {
      body.appendChild(mkEl("div", "sc-desc", sit.notes));
    }

    if (Array.isArray(sit.matched_tags) && sit.matched_tags.length) {
      var tags = mkEl("div", "sc-head");
      tags.appendChild(mkEl("span", "sc-date", "Совпало:"));
      sit.matched_tags.forEach(function (tag) {
        var label = String(tag).split(":").pop().replace(/_/g, " ");
        label = label.charAt(0).toUpperCase() + label.slice(1);
        label = label.replace(/\bbos\b/ig, "BOS").replace(/\bchoch\b/ig, "CHoCH");
        tags.appendChild(mkEl("span", "pill", label));
      });
      body.appendChild(tags);
    }

    card.appendChild(body);

    var stats = mkEl("div", "sc-stats");

    if (typeof sit.result_pct === "number") {
      var ok = sit.result_pct > 0;
      var st1 = mkEl("div", "sc-stat");
      st1.appendChild(mkEl("div", "sc-stat-label", "Результат"));
      st1.appendChild(mkEl("div", "sc-stat-value " + (ok ? "pos" : "neg"), pct(sit.result_pct)));
      stats.appendChild(st1);
    }

    var outcomeText = null, outcomeCls = "";
    if (sit.was_correct === true) { outcomeText = "✅ Верно"; outcomeCls = "pos"; }
    else if (sit.was_correct === false) { outcomeText = "❌ Ошибка"; outcomeCls = "neg"; }
    else if (sit.outcome) { outcomeText = sit.outcome; }
    if (outcomeText) {
      var st2 = mkEl("div", "sc-stat");
      st2.appendChild(mkEl("div", "sc-stat-label", "Итог"));
      st2.appendChild(mkEl("div", "sc-stat-value " + outcomeCls, outcomeText));
      stats.appendChild(st2);
    }

    card.appendChild(stats);

    if (sit.notes && sit.similarity_reason) {
      var moreBtn = mkEl("button", "sc-more-btn", "Подробнее →");
      moreBtn.type = "button";
      var notesBox = mkEl("div", "sc-notes-full", "📌 " + sit.notes);
      notesBox.style.display = "none";
      moreBtn.addEventListener("click", function () {
        var open = notesBox.style.display !== "none";
        notesBox.style.display = open ? "none" : "block";
        moreBtn.textContent = open ? "Подробнее →" : "Свернуть ↑";
      });
      body.appendChild(notesBox);
      card.appendChild(moreBtn);
    }

    return card;
  }



  // Счётчик найденных ситуаций — бейдж рядом с заголовком «Найденные похожие сделки».

  function setCountBadge(n) {
    var badge = document.getElementById("sim-count-badge");
    if (!badge) return;
    if (typeof n === "number" && n > 0) {
      badge.textContent = String(n);
      badge.style.display = "inline-flex";
    } else {
      badge.style.display = "none";
    }
  }



  // Отрисовка ответа /api/similar-situations: все статусы — карточками.

  function renderSimilarResults(container, d) {
    if (!container) return;
    var wrap = mkEl("div", "result-wrap");
    if (d.status === "need_description") {
      setCountBadge(0);
      wrap.appendChild(emptyCard("✍️", "Нужно описание", d.message || "Опишите ситуацию словами."));
    } else if (d.status === "insufficient_history") {
      setCountBadge(0);
      wrap.appendChild(emptyCard("📉", "Недостаточно истории",
        "Нужно минимум " + (d.min_required || 5) + " завершённых ситуаций, сейчас " + (d.count || 0) + "."));
    } else if (d.status === "ai_error") {
      setCountBadge(0);
      wrap.appendChild(emptyCard("⚠️", "AI-сервис недоступен", d.message || "Попробуйте позже."));
    } else if (d.status === "no_results") {
      setCountBadge(0);
      wrap.appendChild(emptyCard("🔍", "Ничего не найдено", d.message || "Похожих ситуаций нет."));
    } else if (d.situations && d.situations.length) {
      setCountBadge(d.situations.length);
      d.situations.forEach(function (sit, i) { wrap.appendChild(situationCard(sit, i)); });
    } else {
      setCountBadge(0);
      wrap.appendChild(emptyCard("🔍", "Ничего не найдено", "Похожих ситуаций нет."));
    }
    renderInto(container, wrap);
  }



  // --- 🧠 Похожие ситуации: привязка статичной формы (jarvis.html) ---
  // Разметка теперь фиксирована в HTML — этот модуль только один раз
  // навешивает обработчики (drag&drop, счётчик символов, отправка).

  var _bound = false;

  function initSimilarForm() {
    if (_bound) return;
    _bound = true;

    var el = resultContainers["similar"];
    var ta = document.getElementById("sim-desc");
    var counter = document.getElementById("sim-desc-count");
    var submitBtn = document.getElementById("sim-submit");
    var fileInput = document.getElementById("sim-file");
    var dropzone = document.getElementById("sim-dropzone");
    var previewBox = document.getElementById("sim-file-preview");
    if (!el || !ta || !submitBtn || !fileInput) return;

    var picker = bindFileInput(fileInput, previewBox);

    // Счётчик символов «0 / 1000»
    function updateCounter() {
      if (counter) counter.textContent = ta.value.length + " / 1000";
    }
    ta.addEventListener("input", updateCounter);
    updateCounter();

    // Drag & drop на зоне загрузки скриншота
    if (dropzone) {
      ["dragenter", "dragover"].forEach(function (evt) {
        dropzone.addEventListener(evt, function (e) {
          e.preventDefault(); e.stopPropagation();
          dropzone.classList.add("dragover");
        });
      });
      ["dragleave", "drop"].forEach(function (evt) {
        dropzone.addEventListener(evt, function (e) {
          e.preventDefault(); e.stopPropagation();
          dropzone.classList.remove("dragover");
        });
      });
      dropzone.addEventListener("drop", function (e) {
        var files = e.dataTransfer && e.dataTransfer.files;
        if (files && files.length) {
          fileInput.files = files;
          fileInput.dispatchEvent(new Event("change"));
        }
      });
    }

    // Загрузка скриншота сразу запускает анализ (текст, если есть, уходит вместе).
    fileInput.addEventListener("change", function () {
      var file = picker.getFile();
      if (!file) return;
      runAnalysis(file);
    });

    function runAnalysis(file) {
      var desc = ta.value.trim();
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
    }

    submitBtn.addEventListener("click", function () { runAnalysis(picker.getFile()); });
  }

  /* --- экспорты для других модулей --- */
  Object.assign(J, {
    initSimilarForm: initSimilarForm,
    renderSimilarResults: renderSimilarResults,
  });
})(window.JARVIS);
