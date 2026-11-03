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

  // ── Разметка макета: только вид, данные — /api/calendar/today как раньше ──

  function hasActual(e) {
    return !(e.actual === null || e.actual === undefined || String(e.actual).trim() === "");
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

  // Важность: тег рядом с событием (High / Medium — как в ленте календаря).
  function importanceTag(e) {
    var imp = String(e.importance || "").toLowerCase();
    if (imp === "high") return mkEl("span", "tag red", "High");
    if (imp === "medium") return mkEl("span", "tag gold", "Medium");
    return e.importance ? mkEl("span", "tag mute", String(e.importance)) : null;
  }

  function factsLine(e, withActual) {
    var parts = [];
    if (withActual && hasActual(e)) parts.push("Факт " + e.actual);
    if (e.forecast) parts.push("Прогноз " + e.forecast);
    if (e.previous) parts.push("Пред. " + e.previous);
    return parts.join(" · ");
  }

  function eventRow(e, withActual, tag) {
    var row = mkEl("div", "ev");
    row.appendChild(mkEl("span", "tm", e.time || "—"));
    var nm = mkEl("span", "nm", (e.currency ? e.currency + " · " : "") + (e.event || "—"));
    var facts = factsLine(e, withActual);
    if (facts) nm.appendChild(mkEl("small", null, facts));
    if (e.impact) nm.appendChild(mkEl("small", null, "🥇 " + e.impact));
    row.appendChild(nm);
    if (tag) row.appendChild(tag);
    return row;
  }

  function pluralEvents(n) {
    var mod10 = n % 10, mod100 = n % 100;
    if (mod10 === 1 && mod100 !== 11) return "событие";
    if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return "события";
    return "событий";
  }

  function eventsCard(num, title, list, emptyText, withActual) {
    var card = qCard(num, title);
    card.appendChild(mkEl("p", "ans", list.length ? list.length + " " + pluralEvents(list.length) : emptyText));
    if (list.length) {
      var days = mkEl("div", "days");
      var box = mkEl("div", "day");
      list.forEach(function (e) { box.appendChild(eventRow(e, withActual, importanceTag(e))); });
      days.appendChild(box);
      card.appendChild(days);
    }
    return card;
  }

  function menuCalendar() {
    menuRun("calendar", function () { return menuRequest("/api/calendar/today"); }, function (d) {
      var el0 = resultContainers["calendar"];
      if (!el0) return;
      var meta = document.getElementById("calendar-meta");
      if (meta) meta.textContent = "События на сегодня · время: " + (d.tz_label || "GMT");

      var events = d.events || [];
      var upcoming = events.filter(function (e) { return !hasActual(e); });
      var released = events.filter(hasActual);
      var grid = mkEl("div", "grid");

      // 1 Что дальше — первое событие без факта.
      var next = upcoming[0];
      var nowCard = qCard(1, "Что дальше", "s6 now");
      if (next) {
        var price = mkEl("div", "price md", (next.event || "—") + (next.time ? " · " + next.time : ""));
        price.appendChild(mkEl("small", null, "сегодня" + (next.currency ? " · " + next.currency : "") +
          (next.importance ? " · " + next.importance : "")));
        nowCard.appendChild(price);
        var facts = factsLine(next, false);
        nowCard.appendChild(mkEl("p", "say", (facts ? facts + "." : "Прогноз не опубликован.") +
          (next.impact ? " " + next.impact : "")));
      } else {
        nowCard.appendChild(mkEl("div", "price md", events.length ? "Всё вышло" : "Событий нет"));
        nowCard.appendChild(mkEl("p", "say", events.length
          ? "Все события сегодняшнего календаря уже вышли."
          : "Экономический календарь на сегодня пуст. Новые события появятся по мере публикации."));
      }
      grid.appendChild(nowCard);

      // 2 Как читать события — пояснение из утверждённого макета.
      var how = qCard(2, "Как читать события");
      how.appendChild(mkEl("p", "ans", "Сильная экономика США — обычно плохо для золота."));
      var ul = mkEl("ul", "why");
      ["Факт выше прогноза по росту, зарплатам, вакансиям → доллар вверх → золото вниз.",
       "Факт ниже прогноза → золото обычно поддерживается.",
       "Безработица наоборот: рост безработицы хорош для золота.",
       "Политика (выборы, ФРС) — без вердикта, смотрим на реакцию."].forEach(function (t) {
        ul.appendChild(mkEl("li", null, t));
      });
      how.appendChild(ul);
      grid.appendChild(how);

      // 3 Что впереди / 4 Что уже вышло (реакция золота здесь скрыта — она в Аналитике).
      grid.appendChild(eventsCard(3, "Что впереди", upcoming, "Сегодня больше событий не ожидается.", false));
      grid.appendChild(eventsCard(4, "Что уже вышло", released, "Сегодня ещё ничего не вышло.", true));

      renderInto(el0, grid);
    });
  }

  /* --- экспорты для других модулей --- */
  Object.assign(J, {
    menuCalendar: menuCalendar,
  });
})(window.JARVIS);
