/* ============================================================
 * js/calendar.js
 * Economic Calendar: таймлайн событий.
 * ============================================================
 * Модуль Фазы 1: выделен из jarvis.html без изменения поведения.
 * Паттерн: (function (J) { ... })(window.JARVIS); импорты —
 * алиасы из J, экспорты — Object.assign(J, {...}).
 */
(function (J) {
  "use strict";

  /* --- импорты из других модулей --- */
  var resultContainers = J.resultContainers;
  var mkEl = J.mkEl;
  var panelCard = J.panelCard;
  var emptyCard = J.emptyCard;
  var renderInto = J.renderInto;
  var menuRequest = J.menuRequest;
  var menuRun = J.menuRun;

  /* ===== тело модуля (перенесено 1:1 из jarvis.html) ===== */



  // --- 📅 Economic Calendar (таймлайн событий) ---

  // Парсит «3.2%», «1.5K», «-0.4» и т.п. в число для сравнения.
  function _parseCalNum(v) {
    if (v === null || v === undefined || v === "") return null;
    var s = String(v).replace(",", ".").replace(/[^0-9.\-]/g, "");
    if (!s || s === "-" || s === ".") return null;
    var n = parseFloat(s);
    return isNaN(n) ? null : n;
  }

  // Рендерит label + значение и, если передан forecast, окрашивает Actual.
  function _valueCell(label, value, compareTo) {
    var cell = mkEl("div", "tl-value");
    cell.appendChild(mkEl("span", "tl-value-label", label));
    var valEl = mkEl("span", "tl-value-num",
      (value === "" || value === null || value === undefined) ? "—" : String(value));
    if (compareTo !== null && compareTo !== undefined) {
      var actual = _parseCalNum(value);
      var forecast = _parseCalNum(compareTo);
      // Упрощённое правило: actual > forecast = зелёный, ниже = красный.
      // Для claims и некоторых других индикаторов смысл обратный, уточнить позже.
      if (actual !== null && forecast !== null) {
        if (actual > forecast) valEl.classList.add("tl-value-num--up");
        else if (actual < forecast) valEl.classList.add("tl-value-num--down");
        else valEl.classList.add("tl-value-num--neutral");
      }
    }
    cell.appendChild(valEl);
    return cell;
  }

  // --- 📅 Economic Calendar (таймлайн событий) ---

  function menuCalendar() {
    menuRun("calendar", function () { return menuRequest("/api/calendar/today"); }, function (d) {
      var el0 = resultContainers["calendar"];
      if (!el0) return;
      var wrap = mkEl("div", "result-wrap");

      var head = panelCard();
      head.appendChild(mkEl("div", "sb-title", "🕐 Таймзона"));
      head.appendChild(mkEl("div", "sb-text", d.tz_label || "GMT"));
      wrap.appendChild(head);

      if (!d.events || !d.events.length) {
        wrap.appendChild(emptyCard("📅", "Событий на сегодня нет",
          "Экономический календарь пуст. Загляните позже — новые события появятся по мере публикации."));
      } else {
        var tl = mkEl("div", "timeline");
        d.events.forEach(function (e) {
          var item = mkEl("div", "tl-item");
          var row = mkEl("div", "tl-row");
          row.appendChild(mkEl("span", "tl-time", e.time || "—"));
          if (e.currency) row.appendChild(mkEl("span", "tl-currency", e.currency));
          row.appendChild(mkEl("span", "tl-event", e.event || "—"));
          var imp = String(e.importance || "").toLowerCase();
          if (imp === "high" || imp === "medium") {
            row.appendChild(mkEl("span", "imp-badge " + imp, imp === "high" ? "🔴 High" : "🟡 Medium"));
          } else if (e.importance) {
            row.appendChild(mkEl("span", "imp-badge", e.importance));
          }
          item.appendChild(row);
          if (e.impact) item.appendChild(mkEl("div", "tl-impact", "🥇 " + e.impact));
          tl.appendChild(item);
        });
        wrap.appendChild(tl);
      }
      renderInto(el0, wrap);
    });
  }

  /* --- экспорты для других модулей --- */
  Object.assign(J, {
    menuCalendar: menuCalendar,
  });
})(window.JARVIS);
