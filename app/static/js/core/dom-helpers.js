/* ============================================================
 * js/dom-helpers.js
 * Базовые DOM-хелперы и общее состояние меню: переиспользуемые функции
карточек, статусные индикаторы (загрузка/ошибка/ок), модалка
подтверждения, bindFileInput, formatStreak, pct/money/cls, MENU_ASSET,
resultContainers.
 * ============================================================
 * Модуль Фазы 1: выделен из jarvis.html без изменения поведения.
 * Паттерн: (function (J) { ... })(window.JARVIS); импорты —
 * алиасы из J, экспорты — Object.assign(J, {...}).
 */
window.JARVIS = window.JARVIS || {};
(function (J) {
  "use strict";

  /* ===== тело модуля (перенесено 1:1 из jarvis.html) ===== */



  // ---------------------------------------------------------------- Меню

  // Кнопочный интерфейс без LLM: каждый клик — прямой fetch() к REST-эндпоинту.

  // Ни один обработчик здесь не заходит в /api/voice.



  var MENU_ASSET = "XAUUSD";

  var menuLoading = document.getElementById("menu-loading");

  var menuError = document.getElementById("menu-error");

  var menuOk = document.getElementById("menu-ok");

  var menuOkTimer = null;



  // Контейнеры результатов на отдельных экранах (SPA-страницы)

  var resultContainers = {
    "news-result":   document.getElementById("news-result-content"),
    "analysis":      document.getElementById("analysis-content"),
    "calendar":      document.getElementById("calendar-content"),
    "similar":       document.getElementById("similar-content"),
    "portfolio":     document.getElementById("portfolio-content"),
    "deposit":       document.getElementById("deposit-result"),
    "withdraw":      document.getElementById("withdraw-result"),
    "trades":        document.getElementById("trades-content"),
    "new-trade":     document.getElementById("new-trade-result"),
    "trade-history": document.getElementById("trade-history-content"),
    "trade-stats":   document.getElementById("trade-stats-content"),
    "screenshot":    document.getElementById("screenshot-result"),
    "screenshots":   document.getElementById("screenshots-content")
  };



  function setMenuLoading(on) {
    menuLoading.style.display = on ? "flex" : "none";
  }

  function setMenuError(msg) {
    if (msg) { menuError.textContent = msg; menuError.style.display = "block"; }
    else { menuError.style.display = "none"; }
  }

  function setMenuOk(msg) {
    // Короткое зелёное подтверждение (удаление сделки и т.п.), само исчезает.
    if (msg) {
      menuOk.textContent = msg;
      menuOk.style.display = "block";
      if (menuOkTimer) clearTimeout(menuOkTimer);
      menuOkTimer = setTimeout(function () { menuOk.style.display = "none"; }, 4000);
    } else {
      menuOk.style.display = "none";
    }
  }



  function clearResultEl(el) {
    if (!el) return;
    el.style.display = "none";
    el.innerHTML = "";
  }



  // ── DOM-хелперы карточек «Меню» ─────────────────────────────────────────

  // Динамические значения (новости, отчёты, даты) вставляются через textContent,

  // поэтому innerHTML-санитайзер не требуется для статичных обёрток.

  function mkEl(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function panelCard() { return mkEl("div", "panel-card"); }



  // Иконка корзины (SVG, stroke=currentColor) для кнопки удаления сделки.

  // В отличие от эмодзи 🗑 рендерится одинаково на всех платформах и красится

  // в var(--red) через color у .tc-del.

  function trashIcon() {
    var NS = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(NS, "svg");
    svg.setAttribute("width", "16");
    svg.setAttribute("height", "16");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    var poly = document.createElementNS(NS, "polyline");
    poly.setAttribute("points", "3 6 5 6 21 6");
    var body = document.createElementNS(NS, "path");
    body.setAttribute("d", "M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2");
    var l1 = document.createElementNS(NS, "line");
    l1.setAttribute("x1", "10"); l1.setAttribute("y1", "11");
    l1.setAttribute("x2", "10"); l1.setAttribute("y2", "17");
    var l2 = document.createElementNS(NS, "line");
    l2.setAttribute("x1", "14"); l2.setAttribute("y1", "11");
    l2.setAttribute("x2", "14"); l2.setAttribute("y2", "17");
    svg.appendChild(poly);
    svg.appendChild(body);
    svg.appendChild(l1);
    svg.appendChild(l2);
    return svg;
  }



  // Отрисовать корневой узел в контейнер результата вместо markdown-строки.

  function renderInto(container, node) {
    container.innerHTML = "";
    container.appendChild(node);
    container.style.display = "block";
    container.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }



  // Meta-чип: [🕒 Анализ] [b]08.08.2026 14:30 GMT+5[/b]

  function chip(labelText, valueText) {
    var c = mkEl("div", "chip");
    c.appendChild(document.createTextNode(labelText + " "));
    c.appendChild(mkEl("b", null, valueText));
    return c;
  }



  // Однородная секция Market Analysis: иконка + заголовок + значение.

  function sectionBlock(icon, title, text) {
    var blk = mkEl("div", "section-block");
    if (icon) blk.appendChild(mkEl("span", "sb-icon", icon));
    var body = mkEl("div", "sb-body");
    if (title) body.appendChild(mkEl("div", "sb-title", title));
    body.appendChild(mkEl("div", "sb-text", text || "—"));
    blk.appendChild(body);
    return blk;
  }



  // Stat-плитка: label мелким серым сверху, крупное число снизу, цвет по знаку.

  function statTile(label, value, cls) {
    var t = mkEl("div", "stat-tile");
    t.appendChild(mkEl("div", "st-label", label));
    var v = mkEl("div", "st-value", value);
    if (cls) v.classList.add(cls);
    t.appendChild(v);
    return t;
  }



  // Пустое/ошибочное состояние: аккуратная карточка с иконкой и текстом.

  function emptyCard(icon, title, text) {
    var c = mkEl("div", "empty-card");
    c.appendChild(mkEl("div", "ec-icon", icon || "📭"));
    c.appendChild(mkEl("div", "ec-title", title || "Нет данных"));
    if (text) c.appendChild(mkEl("div", "ec-text", text));
    return c;
  }



  // ── Скриншоты: выбор файла, превью, галерея ──────────────────────────────

  // Клиентский лимит дублирует MAX_SCREENSHOT_BYTES из app/api/service.py.

  var MAX_SCREENSHOT_MB = 8;



  // Привязывает <input type="file" accept="image/*"> к блоку превью.

  // Возвращает { getFile(), clear() }. Ошибки (размер/тип) — в setMenuError.

  function bindFileInput(input, previewBox) {
    var current = null;
    input.addEventListener("change", function () {
      var f = input.files && input.files[0];
      if (!f) { clear(); return; }
      if (f.size > MAX_SCREENSHOT_MB * 1024 * 1024) {
        setMenuError("Файл слишком большой: максимум " + MAX_SCREENSHOT_MB + " MB.");
        input.value = ""; clear(); return;
      }
      if (f.type && f.type.indexOf("image/") !== 0) {
        setMenuError("Выберите изображение (PNG, JPG…).");
        input.value = ""; clear(); return;
      }
      current = f;
      previewBox.innerHTML = "";
      var wrap = mkEl("div", "file-preview");
      var im = document.createElement("img");
      im.src = URL.createObjectURL(f);
      im.alt = "Превью";
      wrap.appendChild(im);
      wrap.appendChild(mkEl("span", "fp-name", f.name));
      var rm = mkEl("button", "fp-remove", "✕");
      rm.type = "button";
      rm.title = "Убрать выбор";
      rm.addEventListener("click", function () {
        input.value = ""; clear();
      });
      wrap.appendChild(rm);
      previewBox.appendChild(wrap);
    });
    function clear() {
      current = null;
      previewBox.innerHTML = "";
    }
    return {
      getFile: function () { return current; },
      clear: clear
    };
  }



  // ── Модалка подтверждения (вместо нативного window.confirm) ──────────

  // Одна переиспользуемая функция на весь файл. Возвращает Promise<boolean>:

  // true — нажали «Да, удалить», false — «Отмена», клик по фону или Esc.

  // Если передан необязательный action() (async-функция), модалка НЕ

  // закрывается сразу: на время выполнения action() кнопка «Да» дизейблится

  // и показывает спиннер (нельзя подтвердить повторно). Потом модалка

  // закрывается, промис резолвится true при успехе (action вернул не-false)

  // и false — при ошибке/отмене. Без action() это обычный confirm: «Да» → true.

  var _confirmModal = null;



  function buildConfirmModal() {
    var overlay = mkEl("div", "confirm-overlay");
    var card = mkEl("div", "confirm-card");
    card.appendChild(mkEl("div", "confirm-icon", "🗑"));
    var msg = mkEl("div", "confirm-msg");
    var row = mkEl("div", "confirm-actions");
    var yesBtn = mkEl("button", "form-btn confirm-yes", "Да, удалить");
    yesBtn.type = "button";
    var cancelBtn = mkEl("button", "form-btn secondary confirm-cancel", "Отмена");
    cancelBtn.type = "button";
    row.appendChild(yesBtn);
    row.appendChild(cancelBtn);
    card.appendChild(msg);
    card.appendChild(row);
    overlay.appendChild(card);
    document.body.appendChild(overlay);
    return { overlay: overlay, msgEl: msg, yesBtn: yesBtn, cancelBtn: cancelBtn };
  }



  function showConfirmModal(message, action, busyText) {
    return new Promise(function (resolve) {
      if (!_confirmModal) _confirmModal = buildConfirmModal();
      var m = _confirmModal;
      m.msgEl.textContent = message;
      // Сброс в состояние «подтверждение» на случай повторного вызова.
      m.yesBtn.textContent = "Да, удалить";
      m.yesBtn.disabled = false;
      m.cancelBtn.disabled = false;
      m.overlay.classList.add("show");

      var settled = false;
      function close(result) {
        if (settled) return;
        settled = true;
        m.overlay.classList.remove("show");
        m.yesBtn.removeEventListener("click", onYes);
        m.cancelBtn.removeEventListener("click", onCancel);
        m.overlay.removeEventListener("click", onOverlay);
        document.removeEventListener("keydown", onKey);
        resolve(result);
      }
      function onYes() {
        if (m.yesBtn.disabled) return;
        if (!action) { close(true); return; }
        // Пока идёт запрос — кнопка «Да» дизейблится и крутит спиннер.
        m.yesBtn.disabled = true;
        m.yesBtn.textContent = "";
        m.yesBtn.appendChild(mkEl("span", "spin"));
        m.yesBtn.appendChild(document.createTextNode(" " + (busyText || "Удаляю…")));
        Promise.resolve()
          .then(action)
          .then(function (ok) { close(ok !== false); })
          .catch(function () { close(false); });
      }
      function onCancel() { close(false); }
      function onOverlay(e) { if (e.target === m.overlay) close(false); }
      function onKey(e) { if (e.key === "Escape") close(false); }

      m.yesBtn.addEventListener("click", onYes);
      m.cancelBtn.addEventListener("click", onCancel);
      m.overlay.addEventListener("click", onOverlay);
      document.addEventListener("keydown", onKey);
    });
  }



  // «3W» / «1L» из API — сырой формат, в интерфейсе не показываем.

  // Возвращает {text, cls}: «🟢 3 победы подряд» / «🔴 1 убыток подряд».

  // Всё, что не подходит под <N><W|L>, отдаём как есть (не выдумываем).

  function formatStreak(raw) {
    if (raw === null || raw === undefined || raw === "" || raw === "—") {
      return { text: "—", cls: "muted" };
    }
    var m = String(raw).trim().match(/^(\d+)\s*([WLwl])$/);
    if (!m) return { text: String(raw), cls: "" };
    var n = parseInt(m[1], 10);
    var win = m[2].toUpperCase() === "W";
    // Русские склонения: 1 победа / 2-4 победы / 5+ побед.
    var mod10 = n % 10, mod100 = n % 100;
    var word;
    if (win) {
      word = (mod10 === 1 && mod100 !== 11) ? "победа"
           : (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) ? "победы" : "побед";
    } else {
      word = (mod10 === 1 && mod100 !== 11) ? "убыток"
           : (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) ? "убытка" : "убытков";
    }
    return {
      text: (win ? "🟢 " : "🔴 ") + n + " " + word + " подряд",
      cls: win ? "pos" : "neg"
    };
  }

  function pct(v, digits) {
    if (v === null || v === undefined) return "—";
    return (v >= 0 ? "+" : "") + v.toFixed(digits === undefined ? 2 : digits) + "%";
  }

  function money(v) { return (v === null || v === undefined) ? "—" : Number(v).toFixed(2); }

  function cls(v) { return v > 0 ? "pos" : (v < 0 ? "neg" : ""); }

  // Profit Factor в долларах: сумма прибыльных result_amount / |сумма убыточных|.
  // Общая для Обзора и Портфеля, чтобы цифры совпадали. Сделки — закрытые
  // (их отбирает вызывающий экран). Нет убытков и есть прибыль → Infinity.
  function profitFactorUsd(closed) {
    var gross = 0, loss = 0;
    (closed || []).forEach(function (t) {
      var a = Number(t.result_amount);
      if (t.result_amount === null || t.result_amount === undefined || !isFinite(a)) return;
      if (a > 0) gross += a; else if (a < 0) loss += a;
    });
    loss = Math.abs(loss);
    return loss > 0 ? gross / loss : (gross > 0 ? Infinity : 0);
  }

  function fmtPf(pf) { return isFinite(pf) ? Number(pf).toFixed(2) : "∞"; }

  /* --- экспорты для других модулей --- */
  Object.assign(J, {
    MENU_ASSET: MENU_ASSET,
    resultContainers: resultContainers,
    MAX_SCREENSHOT_MB: MAX_SCREENSHOT_MB,
    mkEl: mkEl,
    panelCard: panelCard,
    trashIcon: trashIcon,
    renderInto: renderInto,
    chip: chip,
    sectionBlock: sectionBlock,
    statTile: statTile,
    emptyCard: emptyCard,
    clearResultEl: clearResultEl,
    setMenuLoading: setMenuLoading,
    setMenuError: setMenuError,
    setMenuOk: setMenuOk,
    showConfirmModal: showConfirmModal,
    bindFileInput: bindFileInput,
    formatStreak: formatStreak,
    pct: pct,
    money: money,
    cls: cls,
    profitFactorUsd: profitFactorUsd,
    fmtPf: fmtPf,
  });
})(window.JARVIS);
