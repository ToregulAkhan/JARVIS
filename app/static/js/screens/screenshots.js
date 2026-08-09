/* ============================================================
 * js/screenshots.js
 * Скриншоты: выбор файла, анализ картинки, галерея, удаление,
переход к сделке из скриншота.
 * ============================================================
 * Модуль Фазы 1: выделен из jarvis.html без изменения поведения.
 * Паттерн: (function (J) { ... })(window.JARVIS); импорты —
 * алиасы из J, экспорты — Object.assign(J, {...}).
 */
(function (J) {
  "use strict";

  /* --- импорты из других модулей --- */
  var resultContainers = J.resultContainers;
  var MENU_ASSET = J.MENU_ASSET;
  var mkEl = J.mkEl;
  var emptyCard = J.emptyCard;
  var panelCard = J.panelCard;
  var sectionBlock = J.sectionBlock;
  var renderInto = J.renderInto;
  var trashIcon = J.trashIcon;
  var showConfirmModal = J.showConfirmModal;
  var setMenuError = J.setMenuError;
  var setMenuOk = J.setMenuOk;
  var bindFileInput = J.bindFileInput;
  var menuRequest = J.menuRequest;
  var menuRun = J.menuRun;
  var fmtDateTime = J.fmtDateTime;
  var renderSimilarResults = J.renderSimilarResults;

  /* ===== тело модуля (перенесено 1:1 из jarvis.html) ===== */



  // Рендер ответа POST /api/screenshots/analyze карточками (не markdown).

  function renderScreenshotAnalysis(container, d) {
    if (!container) return;
    var wrap = mkEl("div", "result-wrap");
    if (d.status === "ai_error") {
      wrap.appendChild(emptyCard("⚠️", "Анализ не удался",
        d.message || "AI-сервис недоступен или изображение не распознано. Попробуйте позже."));
      renderInto(container, wrap);
      return;
    }
    var a = d.analysis || {};
    var card = panelCard();
    card.appendChild(mkEl("div", "sb-title", "📷 Chart Screenshot Analysis"));
    [
      ["📈", "Trend", a.trend],
      ["🏗", "Market Structure", a.market_structure],
      ["💧", "Liquidity", a.liquidity],
      ["🧱", "Order Blocks", a.order_blocks],
      ["⚡", "Fair Value Gaps", a.fair_value_gaps],
      ["🎯", "Entry Idea", a.entry_idea],
      ["🛑", "Stop Loss", a.stop_loss],
      ["✅", "Take Profit", a.take_profit],
      ["⚠️", "Risk", a.risk]
    ].forEach(function (f) {
      card.appendChild(sectionBlock(f[0], f[1], f[2]));
    });
    wrap.appendChild(card);
    renderInto(container, wrap);
  }



  // Короткая подпись анализа для карточки галереи.

  function screenshotSummary(raw) {
    if (!raw) return "";
    return raw.market_structure || raw.trend || "";
  }



  // Лёгкий лайтбокс: картинка поверх экрана, закрытие по клику/✕/Esc.

  function openScreenshotModal(url, title) {
    var overlay = mkEl("div", "shot-modal");
    var box = mkEl("div", "shot-modal-box");
    var close = mkEl("button", "shot-modal-close", "✕");
    close.type = "button";
    close.title = "Закрыть (Esc)";
    var onKey = function (e) {
      if (e.key === "Escape" || e.key === "Esc") closeModal();
    };
    function closeModal() {
      document.removeEventListener("keydown", onKey);
      overlay.remove();
    }
    close.addEventListener("click", closeModal);
    var im = document.createElement("img");
    im.src = url;
    im.alt = title || "Скриншот";
    im.addEventListener("error", function () {
      if (im.parentNode) im.remove();
      box.appendChild(mkEl("div", "shot-modal-fallback", "🖼 Не удалось загрузить изображение."));
    });
    box.appendChild(close);
    box.appendChild(im);
    overlay.appendChild(box);
    overlay.addEventListener("click", function (e) {
      if (e.target === overlay) closeModal();
    });
    document.addEventListener("keydown", onKey);
    document.body.appendChild(overlay);
  }



  // --- 🖼 Галерея сохранённых скриншотов ---

  function menuScreenshots() {
    menuRun("screenshots", function () { return menuRequest("/api/screenshots?limit=20"); }, function (d) {
      var el0 = resultContainers["screenshots"];
      if (!el0) return;
      var wrap = mkEl("div", "result-wrap");
      var items = d.items || [];
      if (!items.length) {
        wrap.appendChild(emptyCard("📷", "Пока нет сохранённых скриншотов",
          "Добавить скриншот можно через «📷 Analyze Screenshot», «🧠 Похожие ситуации» или приложив его к новой сделке в «➕ New Trade»."));
        renderInto(el0, wrap);
        return;
      }
      var grid = mkEl("div", "shot-grid");
      items.forEach(function (it) { grid.appendChild(screenshotCard(it)); });
      wrap.appendChild(grid);
      renderInto(el0, wrap);
    });
  }



  function screenshotCard(it) {
    var card = mkEl("div", "shot-card");
    var imgUrl = "/api/screenshots/" + it.id + "/image";

    // Превью в обёртке 16:9: высоту держит обёртка (min-height + aspect-ratio),
    // поэтому при ошибке загрузки карточка не «плющится», а показывает заглушку.
    var wrap = mkEl("div", "shot-thumb-wrap");
    var im = document.createElement("img");
    im.className = "shot-thumb";
    im.src = imgUrl;
    im.alt = "Скриншот #" + it.id;
    im.loading = "lazy";
    im.addEventListener("error", function () {
      if (im.parentNode) im.remove();
      var fb = mkEl("div", "shot-thumb-fallback");
      fb.appendChild(mkEl("div", "stf-icon", "🖼"));
      fb.appendChild(mkEl("div", "stf-text", "Не удалось загрузить"));
      wrap.appendChild(fb);
    });
    wrap.appendChild(im);

    // Оверлей-бейдж источника поверх картинки (а не строкой под датой).
    var srcKey = it.source === "trade_journal" ? "journal"
      : (it.source === "market_history" ? "history" : "analyze");
    var srcText = it.source === "trade_journal" ? "Журнал"
      : (it.source === "market_history" ? "История" : "Анализ");
    wrap.appendChild(mkEl("span", "shot-badge shot-badge--" + srcKey, srcText));
    card.appendChild(wrap);

    var body = mkEl("div", "shot-body");
    var summary = it.pattern_summary || screenshotSummary(it.raw_analysis);
    if (summary) body.appendChild(mkEl("div", "shot-summary", summary));

    // Кликабельный чип сделки — переводит на Trade History и подсвечивает сделку.
    if (it.trade_id) {
      (function (tid) {
        var chip = mkEl("button", "shot-trade", "🔗 Сделка #" + tid);
        chip.type = "button";
        chip.title = "Открыть сделку в журнале";
        chip.addEventListener("click", function (e) {
          e.stopPropagation();
          openTradeFromScreenshot(tid);
        });
        body.appendChild(chip);
      })(it.trade_id);
    }

    body.appendChild(mkEl("div", "shot-date", fmtDateTime(it.created_at)));
    card.appendChild(body);

    // 🗑 Удаление скриншота: подтверждение обязательно, после успеха карточка
    // убирается из DOM на месте. Связанная сделка не затрагивается.
    var del = mkEl("button", "shot-del");
    del.type = "button";
    del.appendChild(trashIcon());
    del.title = "Удалить скриншот";
    del.setAttribute("aria-label", "Удалить скриншот #" + it.id);
    del.addEventListener("click", function (ev) {
      ev.stopPropagation();
      deleteScreenshot(it.id, card);
    });
    card.appendChild(del);

    // Клик по карточке (не по чипу сделки) — лайтбокс с полным изображением.
    card.addEventListener("click", function () {
      openScreenshotModal(imgUrl, "Скриншот #" + it.id);
    });
    return card;
  }



  // Перейти на Trade History и подсветить сделку #id, если она на текущей странице

  // (пока история грузится, опрашиваем DOM пару секунд).

  function openTradeFromScreenshot(tradeId) {
    J.navigate("trades-history");
    var attempts = 0;
    var timer = setInterval(function () {
      attempts += 1;
      var el = document.querySelector('.trade-card[data-trade-id="' + tradeId + '"]');
      if (el) {
        clearInterval(timer);
        el.scrollIntoView({ behavior: "smooth", block: "center" });
        el.classList.add("flash-highlight");
        setTimeout(function () { el.classList.remove("flash-highlight"); }, 1700);
      } else if (attempts >= 15) {
        clearInterval(timer);
      }
    }, 150);
  }



  // 🗑 Удаление скриншота из галереи. Сделку не трогаем: удаляется только

  // сам ScreenshotAnalysis (файл + запись). Та же модалка, что в Trade History.

  function deleteScreenshot(screenshotId, cardNode) {
    if (!cardNode || !screenshotId) return;
    var listEl = cardNode.parentNode;
    var screenEl = cardNode.closest(".screen");
    showConfirmModal("Удалить скриншот безвозвратно?", function () {
      return menuRequest("/api/screenshots/" + screenshotId, { method: "DELETE" }).then(function (res) {
        if (!res.ok) {
          setMenuError((res.data && res.data.detail) ? res.data.detail : ("Ошибка сервера: " + res.status));
          return false; // ошибка — модалка закроется, карточку из DOM не убираем
        }
        if (cardNode.parentNode) cardNode.parentNode.removeChild(cardNode);
        setMenuOk("Скриншот #" + screenshotId + " удалён.");
        if (listEl && listEl.querySelectorAll(".shot-card").length === 0) {
          if (screenEl && screenEl.id === "screen-screenshots") menuScreenshots();
        }
        return true;
      }).catch(function () {
        setMenuError("Не удалось связаться с сервером.");
        return false;
      });
    });
  }



  // --- 📷 Analyze Screenshot (анализ картинки или поиск похожих по тексту) ---

  function bindScreenshot() {
    var btn = document.getElementById("screenshot-submit");
    if (!btn) return;
    var fileInput = document.getElementById("screenshot-file");
    var previewBox = document.getElementById("screenshot-file-preview");
    var picker = fileInput ? bindFileInput(fileInput, previewBox) : { getFile: function () { return null; }, clear: function () {} };
    btn.addEventListener("click", function () {
      var el = resultContainers["screenshot"];
      var file = picker.getFile();
      var desc = document.getElementById("screenshot-desc").value.trim();
      if (file) {
        // Есть файл — AI-анализ скриншота (POST /api/screenshots/analyze).
        var fd = new FormData();
        fd.append("image", file);
        menuRun("screenshot", function () {
          return menuRequest("/api/screenshots/analyze", { method: "POST", body: fd });
        }, function (d) {
          renderScreenshotAnalysis(el, d);
        });
        picker.clear();
        return;
      }
      if (!desc) { setMenuError("Выберите скриншот или опишите ситуацию текстом."); return; }
      var q = "/api/similar-situations?asset=" + encodeURIComponent(MENU_ASSET) + "&description=" + encodeURIComponent(desc);
      menuRun("screenshot", function () { return menuRequest(q); }, function (d) {
        renderSimilarResults(el, d);
      });
    });
  }

  /* --- экспорты для других модулей --- */
  Object.assign(J, {
    menuScreenshots: menuScreenshots,
    bindScreenshot: bindScreenshot,
  });
})(window.JARVIS);
