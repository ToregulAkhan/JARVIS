/* ============================================================
 * js/screenshots.js
 * Скриншоты: выбор файла, анализ картинки, галерея (шапка-статистика,
 * поиск/фильтры/сортировка/вид), удаление, переход к сделке из скриншота.
 * ============================================================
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
  var _fmtDate = J._fmtDate;
  var renderSimilarResults = J.renderSimilarResults;

  /* Кэш последней загруженной галереи + текущее состояние фильтров —
     чтобы поиск/фильтр/сортировка/вид работали без повторного запроса. */
  var _shotsCache = [];
  var _shotsView = "grid-lg";

  /* ===== тело модуля ===== */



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



  // Лайтбокс: полная картинка слева и полный AI-анализ справа.
  // raw_analysis приходит из /api/screenshots и не обрезается карточкой галереи.

  function renderModalAnalysis(box, raw) {
    if (!raw || typeof raw !== "object") return;
    var fields = [
      ["📈", "Trend", raw.trend],
      ["🏗", "Market Structure", raw.market_structure],
      ["💧", "Liquidity", raw.liquidity],
      ["🧱", "Order Blocks", raw.order_blocks],
      ["⚡", "Fair Value Gaps", raw.fair_value_gaps],
      ["🎯", "Entry Idea", raw.entry_idea],
      ["🛑", "Stop Loss", raw.stop_loss],
      ["✅", "Take Profit", raw.take_profit],
      ["⚠️", "Risk", raw.risk]
    ];
    var visible = fields.filter(function (f) { return f[2] !== null && f[2] !== undefined && String(f[2]).trim(); });
    if (!visible.length) return;
    var panel = mkEl("aside", "shot-modal-analysis");
    panel.appendChild(mkEl("div", "shot-modal-analysis-title", "🤖 Полный AI-анализ"));
    visible.forEach(function (f) {
      var section = mkEl("section", "shot-modal-analysis-section");
      section.appendChild(mkEl("div", "shot-modal-analysis-label", f[0] + " " + f[1]));
      section.appendChild(mkEl("div", "shot-modal-analysis-text", String(f[2])));
      panel.appendChild(section);
    });
    box.appendChild(panel);
  }

  function openScreenshotModal(url, title, rawAnalysis) {
    var overlay = mkEl("div", "shot-modal");
    var box = mkEl("div", "shot-modal-box");
    var content = mkEl("div", "shot-modal-content");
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
    content.appendChild(im);
    renderModalAnalysis(content, rawAnalysis);
    box.appendChild(close);
    box.appendChild(content);
    overlay.appendChild(box);
    overlay.addEventListener("click", function (e) {
      if (e.target === overlay) closeModal();
    });
    document.addEventListener("keydown", onKey);
    document.body.appendChild(overlay);
  }



  // --- 🖼 Галерея сохранённых скриншотов ---

  function menuScreenshots() {
    menuRun("screenshots", function () { return menuRequest("/api/screenshots?limit=100"); }, function (d) {
      _shotsCache = d.items || [];
      renderShotsHeader(_shotsCache);
      applyShotsFilters();
    });
  }



  // Шапка со статистикой: всего / за этот месяц / инструмент / последний.

  function renderShotsHeader(items) {
    var el = document.getElementById("shots-stats");
    if (!el) return;
    el.innerHTML = "";
    var now = new Date();
    var thisMonth = items.filter(function (it) {
      var d = it.created_at ? new Date(it.created_at) : null;
      return d && !isNaN(d.getTime()) && d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth();
    }).length;
    var last = items.length ? items.slice().sort(function (a, b) {
      return new Date(b.created_at || 0) - new Date(a.created_at || 0);
    })[0] : null;

    el.appendChild(shotsStatCard("Всего скриншотов", String(items.length), "c-purple", "🗂"));
    el.appendChild(shotsStatCard("Этот месяц", String(thisMonth), "c-blue", "📅"));
    el.appendChild(shotsStatCard("Инструмент", MENU_ASSET, "c-amber", "🥇"));
    el.appendChild(shotsStatCard("Последний скриншот", last ? fmtDateTime(last.created_at) : "—", "c-green", "🕒"));

    // Инструмент-фильтр — единственный актив приложения, но выпадашка
    // остаётся расширяемой на будущее (несколько активов в журнале).
    var sel = document.getElementById("shots-filter-asset");
    if (sel && !sel.dataset.filled) {
      sel.innerHTML = '<option value="">Все инструменты</option><option value="' + MENU_ASSET + '">' + MENU_ASSET + '</option>';
      sel.dataset.filled = "1";
    }
  }

  function shotsStatCard(label, value, iconClass, icon) {
    var card = mkEl("div", "dash-stat");
    var top = mkEl("div", "ds-top");
    var body = mkEl("div", "ds-body");
    body.appendChild(mkEl("div", "ds-label", label.toUpperCase()));
    body.appendChild(mkEl("div", "ds-value", value));
    top.appendChild(body);
    top.appendChild(mkEl("div", "ds-icon-box " + iconClass, icon));
    card.appendChild(top);
    return card;
  }



  // Применяет поиск/фильтр по инструменту/фильтр по метке/сортировку
  // к закэшированному списку и перерисовывает сетку — без повторного fetch.

  function applyShotsFilters() {
    var el0 = resultContainers["screenshots"];
    if (!el0) return;
    var search = (document.getElementById("shots-search-input") || {}).value || "";
    var tagFilter = (document.getElementById("shots-filter-tag") || {}).value || "";
    var sortMode = (document.getElementById("shots-sort") || {}).value || "new";
    search = search.trim().toLowerCase();

    var items = _shotsCache.filter(function (it) {
      if (tagFilter && it.source !== tagFilter) return false;
      if (search) {
        var text = ((it.pattern_summary || "") + " " + screenshotSummary(it.raw_analysis)).toLowerCase();
        if (text.indexOf(search) === -1) return false;
      }
      return true;
    });
    items.sort(function (a, b) {
      var da = new Date(a.created_at || 0), db = new Date(b.created_at || 0);
      return sortMode === "old" ? (da - db) : (db - da);
    });

    var wrap = mkEl("div", "result-wrap");
    if (!items.length) {
      wrap.appendChild(emptyCard("📷", _shotsCache.length ? "Ничего не найдено" : "Пока нет сохранённых скриншотов",
        _shotsCache.length ? "Попробуйте изменить поиск или фильтры." :
        "Добавить скриншот можно через «📷 Analyze Screenshot», «🧠 Похожие ситуации» или приложив его к новой сделке в «➕ New Trade»."));
      renderInto(el0, wrap);
      return;
    }
    var grid = mkEl("div", "shot-grid view-" + _shotsView);
    items.forEach(function (it) { grid.appendChild(screenshotCard(it)); });
    wrap.appendChild(grid);
    renderInto(el0, wrap);
  }



  // Привязка панели поиска/фильтров/сортировки/переключателя вида.
  // Вызывается один раз при инициализации (main.js).

  function bindShotsToolbar() {
    var search = document.getElementById("shots-search-input");
    if (search) search.addEventListener("input", debounce(applyShotsFilters, 200));
    ["shots-filter-asset", "shots-filter-tag", "shots-sort"].forEach(function (id) {
      var elx = document.getElementById(id);
      if (elx) elx.addEventListener("change", applyShotsFilters);
    });
    var toggle = document.getElementById("shots-view-toggle");
    if (toggle) toggle.addEventListener("click", function (e) {
      var btn = e.target.closest(".svt-btn");
      if (!btn) return;
      toggle.querySelectorAll(".svt-btn").forEach(function (b) { b.classList.remove("active"); });
      btn.classList.add("active");
      _shotsView = btn.getAttribute("data-view");
      var grid = document.querySelector("#screenshots-content .shot-grid");
      if (grid) grid.className = "shot-grid view-" + _shotsView;
    });
  }

  function debounce(fn, ms) {
    var t = null;
    return function () {
      var args = arguments;
      clearTimeout(t);
      t = setTimeout(function () { fn.apply(null, args); }, ms);
    };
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

    // Оверлей-бейдж источника поверх картинки.
    var srcKey = it.source === "trade_journal" ? "journal"
      : (it.source === "market_history" ? "history" : "analyze");
    var srcText = it.source === "trade_journal" ? "Журнал"
      : (it.source === "market_history" ? "История" : "Анализ");
    wrap.appendChild(mkEl("span", "shot-badge shot-badge--" + srcKey, srcText));
    card.appendChild(wrap);

    var body = mkEl("div", "shot-body");

    // Строка «инструмент — дата» над заметкой (инструмент фиксирован — в
    // приложении сейчас торгуется только один актив).
    var toprow = mkEl("div", "shot-toprow");
    toprow.appendChild(mkEl("span", "shot-asset", MENU_ASSET));
    toprow.appendChild(mkEl("span", "shot-date2", _fmtDate(it.created_at)));
    body.appendChild(toprow);

    var summary = it.pattern_summary || screenshotSummary(it.raw_analysis);
    if (summary) body.appendChild(mkEl("div", "shot-summary", summary));

    var footer = mkEl("div", "shot-footer");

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
        footer.appendChild(chip);
      })(it.trade_id);
    } else {
      footer.appendChild(mkEl("span", "shot-date", fmtDateTime(it.created_at)));
    }

    var actions = mkEl("div", "shot-footer-actions");

    // «⋯» меню: Открыть / Удалить (та же логика, что у отдельной корзины,
    // но собранная в компактное выпадающее меню, как в референсе).
    var more = mkEl("button", "shot-more", "⋯");
    more.type = "button";
    more.title = "Действия";
    more.addEventListener("click", function (e) {
      e.stopPropagation();
      closeAllShotMenus();
      var menu = mkEl("div", "shot-menu");
      var openBtn = mkEl("button", null, "🖼 Открыть");
      openBtn.type = "button";
      openBtn.addEventListener("click", function (e2) {
        e2.stopPropagation();
        openScreenshotModal(imgUrl, "Скриншот #" + it.id, it.raw_analysis);
        menu.remove();
      });
      var delBtn = mkEl("button", "danger", "🗑 Удалить");
      delBtn.type = "button";
      delBtn.addEventListener("click", function (e2) {
        e2.stopPropagation();
        menu.remove();
        deleteScreenshot(it.id, card);
      });
      menu.appendChild(openBtn);
      menu.appendChild(delBtn);
      more.appendChild(menu);
      document.addEventListener("click", closeAllShotMenus, { once: true });
    });
    actions.appendChild(more);

    // 🗑 Удаление скриншота: подтверждение обязательно.
    var del = mkEl("button", "shot-del");
    del.type = "button";
    del.appendChild(trashIcon());
    del.title = "Удалить скриншот";
    del.setAttribute("aria-label", "Удалить скриншот #" + it.id);
    del.addEventListener("click", function (ev) {
      ev.stopPropagation();
      deleteScreenshot(it.id, card);
    });
    actions.appendChild(del);

    footer.appendChild(actions);
    body.appendChild(footer);
    card.appendChild(body);

    // Клик по карточке (не по чипу/меню/корзине) — лайтбокс с полным изображением.
    card.addEventListener("click", function () {
      openScreenshotModal(imgUrl, "Скриншот #" + it.id, it.raw_analysis);
    });
    return card;
  }

  function closeAllShotMenus() {
    document.querySelectorAll(".shot-menu").forEach(function (m) { m.remove(); });
  }



  // Перейти на Trade History и подсветить сделку #id, если она на текущей странице
  // (пока история грузится, опрашиваем DOM пару секунд).

  function openTradeFromScreenshot(tradeId) {
    // Resolve the page BEFORE rendering the history. This avoids the old
    // page-0 flash and lets the history module render only the target page.
    menuRequest("/api/trades/" + tradeId + "/page?limit=5").then(function (res) {
      var page = res.ok && res.data ? (Number(res.data.page) || 0) : 0;
      J.navigate("trades-history");
      if (J.menuTradeHistory) J.menuTradeHistory(page);

      var attempts = 0;
      var timer = setInterval(function () {
        attempts += 1;
        var el = document.querySelector('.trade-card[data-trade-id="' + tradeId + '"]');
        if (el) {
          clearInterval(timer);
          el.scrollIntoView({ behavior: "smooth", block: "center" });
          el.classList.add("flash-highlight");
          setTimeout(function () { el.classList.remove("flash-highlight"); }, 1700);
        } else if (attempts >= 20) {
          clearInterval(timer);
        }
      }, 150);
    }).catch(function () {
      // Keep navigation usable even if the lookup endpoint is temporarily down.
      J.navigate("trades-history");
    });
  }


  // 🗑 Удаление скриншота из галереи. Сделку не трогаем: удаляется только
  // сам ScreenshotAnalysis (файл + запись).

  function deleteScreenshot(screenshotId, cardNode) {
    if (!cardNode || !screenshotId) return;
    showConfirmModal("Удалить скриншот безвозвратно?", function () {
      return menuRequest("/api/screenshots/" + screenshotId, { method: "DELETE" }).then(function (res) {
        if (!res.ok) {
          setMenuError((res.data && res.data.detail) ? res.data.detail : ("Ошибка сервера: " + res.status));
          return false;
        }
        _shotsCache = _shotsCache.filter(function (it) { return it.id !== screenshotId; });
        renderShotsHeader(_shotsCache);
        if (cardNode.parentNode) cardNode.parentNode.removeChild(cardNode);
        setMenuOk("Скриншот #" + screenshotId + " удалён.");
        if (!_shotsCache.length) applyShotsFilters();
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
    bindShotsToolbar: bindShotsToolbar,
    openScreenshotModal: openScreenshotModal,
  });
})(window.JARVIS);
