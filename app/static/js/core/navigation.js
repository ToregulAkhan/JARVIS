/* ============================================================
 * js/navigation.js
 * SPA-навигация: экраны (SCREENS), стек переходов, sidebar, плавающий
JARVIS (открыть/свернуть), делегирование кликов по #content.
 * ============================================================
 * Модуль Фазы 1: выделен из jarvis.html без изменения поведения.
 * Паттерн: (function (J) { ... })(window.JARVIS); импорты —
 * алиасы из J, экспорты — Object.assign(J, {...}).
 */
(function (J) {
  "use strict";

  /* --- импорты из других модулей --- */
  var pttBtn = J.pttBtn;
  var setMenuLoading = J.setMenuLoading;
  var setMenuError = J.setMenuError;
  var menuDashboard = J.menuDashboard;
  var menuCalendarPnl = J.menuCalendarPnl;
  var menuAnalysis = J.menuAnalysis;
  var menuCalendar = J.menuCalendar;
  var menuStats = J.menuStats;
  var menuTradeHistory = J.menuTradeHistory;
  var menuPortfolio = J.menuPortfolio;
  var menuTradesOverview = J.menuTradesOverview;
  var initSimilarForm = J.initSimilarForm;
  var menuScreenshots = J.menuScreenshots;
  var menuNews = J.menuNews;
  var showNewsCached = J.showNewsCached;

  /* ===== тело модуля (перенесено 1:1 из jarvis.html) ===== */



  var contentEl = document.getElementById("content");

  // Плавающий ассистент: кнопка-круг + панель (состояние живёт в DOM, не

  // пересоздаётся при переходах — последние транскрипт/ответ сохраняются).

  var jarvisPanel = document.getElementById("jarvis-panel");

  var jarvisFab = document.getElementById("jarvis-fab");

  var jarvisClose = document.getElementById("jarvis-close");

  var jarvisBackdrop = document.getElementById("jarvis-backdrop");



  // ------------------------------------------------------- Страницы меню

  // SPA-навигация: каждая кнопка открывает отдельный экран (screen).

  // Back возвращает на предыдущий экран. Результаты НЕ выводятся в

  // главное меню — они появляются только на экранах-результатах.



  var NAV_STACK = ["main"];

  // "main" и "dashboard" — один и тот же экран (Обзор). Старые back-кнопки

  // ведут data-back="main", sidebar — data-nav="main": оба приходят сюда.

  var SCREENS = {
    "main":          document.getElementById("screen-dashboard"),
    "dashboard":     document.getElementById("screen-dashboard"),
    "bot-v2":        document.getElementById("screen-bot-v2"),
    "news":          document.getElementById("screen-news"),
    "news-result":   document.getElementById("screen-news-result"),
    "analysis":      document.getElementById("screen-analysis"),
    "calendar":      document.getElementById("screen-calendar"),
    "cot":           document.getElementById("screen-cot"),
    "similar":       document.getElementById("screen-similar"),
    "portfolio":     document.getElementById("screen-portfolio"),
    "portfolio-deposit":  document.getElementById("screen-portfolio-deposit"),
    "portfolio-withdraw": document.getElementById("screen-portfolio-withdraw"),
    "trades":        document.getElementById("screen-trades"),
    "trades-new":    document.getElementById("screen-trades-new"),
    "trades-history":document.getElementById("screen-trades-history"),
    "trades-stats":  document.getElementById("screen-trades-stats"),
    "trades-screenshot": document.getElementById("screen-trades-screenshot"),
    "screenshots":   document.getElementById("screen-screenshots"),
    "calendar-pnl":  document.getElementById("screen-calendar-pnl")
  };



  function isNewsResultEmpty() {
    var box = document.getElementById("news-result-content");
    if (!box) return true;
    return !box.querySelector(".news-grid, .empty-card");
  }

  function resolveInitialScreen() {
    var rawHash = (window.location.hash || "").replace(/^#/, "").trim();
    if (!rawHash) return "main";
    if (rawHash === "news-result" && isNewsResultEmpty()) return "news";
    return SCREENS[rawHash] ? rawHash : "main";
  }

  var initialScreen = resolveInitialScreen();
  NAV_STACK = [initialScreen];

  // Начальное состояние истории: у самой первой записи должен быть state,
  // иначе popstate на неё вернёт null и будет нечего восстанавливать.
  history.replaceState({ navStack: NAV_STACK.slice() }, "", "#" + initialScreen);

  function showScreen(id) {
    // Сравниваем ЭЛЕМЕНТЫ, а не ключи: "main" и "dashboard" — алиасы одного и
    // того же #screen-dashboard. При сравнении по ключу проход по SCREENS сначала
    // ставил .active на ключе "main", а затем снимал его на ключе "dashboard",
    // и Обзор открывался пустым.
    var target = SCREENS[id];
    for (var k in SCREENS) {
      if (!SCREENS[k]) continue;
      SCREENS[k].classList.toggle("active", SCREENS[k] === target);
    }
    // Подсветка активного пункта sidebar по текущему экрану.
    syncSidebar(id);
    // Скрываем общие индикаторы загрузки/ошибки при смене экрана.
    setMenuLoading(false);
    setMenuError(null);
  }



  // Автозагрузка данных для экранов-результатов (вызывается и при переходе,
  // и при возврате через popstate — чтобы экран, на который вернулись, не был
  // пустым или с протухшими данными).
  function loadScreenData(id) {
    if (id === "main" || id === "dashboard") { menuDashboard(); }
    else if (id === "news") { showNewsCached(); }
    else if (id === "calendar-pnl") { menuCalendarPnl(); }
    else if (id === "analysis") { menuAnalysis(); }
    else if (id === "calendar") { menuCalendar(); }
    else if (id === "cot") { J.menuCot(); }
    else if (id === "trades-stats") { menuStats(); }
    else if (id === "trades-history") { menuTradeHistory(); }
    else if (id === "portfolio") { menuPortfolio(); }
    else if (id === "trades") { menuTradesOverview(); }
    else if (id === "similar") { initSimilarForm(); }
    else if (id === "screenshots") { menuScreenshots(); }
  }



  // Кладём новую запись в историю браузера с полным снимком NAV_STACK и
  // виртуальным URL "#screen-id". Если состояние не изменилось (например
  // повторный клик по текущему разделу sidebar) — не плодим лишние записи.
  function pushNavState(id) {
    var prev = history.state;
    var same = prev && Array.isArray(prev.navStack) && prev.navStack.length === NAV_STACK.length;
    if (same) {
      for (var i = 0; i < prev.navStack.length; i++) {
        if (prev.navStack[i] !== NAV_STACK[i]) { same = false; break; }
      }
    }
    if (same) return;
    history.pushState({ navStack: NAV_STACK.slice() }, "", "#" + id);
  }



  function navigate(id) {
    if (NAV_STACK.length && NAV_STACK[NAV_STACK.length - 1] === id) return;
    NAV_STACK.push(id);
    showScreen(id);
    loadScreenData(id);
    pushNavState(id);
  }



  function goBack() {
    if (NAV_STACK.length > 1) {
      NAV_STACK.pop();
      showScreen(NAV_STACK[NAV_STACK.length - 1]);
    }
  }



  // Кнопки назад/вперёд браузера: восстанавливаем NAV_STACK из event.state
  // и показываем верхушку стека БЕЗ повторного pushState (иначе история
  // задублируется и «залипнет»). Данные экрана перезагружаем тем же
  // загрузчиком, что и при обычном переходе.
  window.addEventListener("popstate", function (e) {
    var st = e.state;
    var id = (st && Array.isArray(st.navStack) && st.navStack.length)
      ? st.navStack[st.navStack.length - 1]
      : (window.location.hash || "").replace(/^#/, "").trim();
    if (!id || !SCREENS[id]) return;
    if (id === "news-result" && isNewsResultEmpty()) {
      NAV_STACK = ["news"];
      showScreen("news");
      loadScreenData("news");
      history.replaceState({ navStack: NAV_STACK.slice() }, "", "#news");
      return;
    }
    NAV_STACK = (st && Array.isArray(st.navStack) && st.navStack.length) ? st.navStack.slice() : [id];
    showScreen(id);
    loadScreenData(id);
  });

  window.addEventListener("hashchange", function () {
    var id = (window.location.hash || "").replace(/^#/, "").trim();
    if (!id || !SCREENS[id]) return;
    if (id === "news-result" && isNewsResultEmpty()) {
      NAV_STACK = ["news"];
      showScreen("news");
      loadScreenData("news");
      history.replaceState({ navStack: NAV_STACK.slice() }, "", "#news");
      return;
    }
    if (NAV_STACK.length && NAV_STACK[NAV_STACK.length - 1] === id) return;
    NAV_STACK = [id];
    showScreen(id);
    loadScreenData(id);
  });



  // Подсветка активного пункта sidebar: какой экран открыт → тот и active.

  var _NAV_TO_SIDEBAR = {
    "bot-v2": "main",
    "news": "news", "news-result": "news",
    "analysis": "analysis",
    "calendar": "calendar",
    "cot": "cot",
    "similar": "similar",
    "portfolio": "portfolio", "portfolio-deposit": "portfolio", "portfolio-withdraw": "portfolio",
    "trades": "trades", "trades-new": "trades", "trades-history": "trades",
    "trades-stats": "trades", "trades-screenshot": "trades",
    "calendar-pnl": "calendar-pnl",
    "screenshots": "screenshots"
  };

  var _SCREEN_TO_DOCK_GROUP = {
    "main": "overview", "dashboard": "overview",
    "bot-v2": "bot",
    "trades": "trading", "trades-new": "trading", "trades-history": "trading",
    "trades-stats": "trading", "portfolio": "trading", "portfolio-deposit": "trading",
    "portfolio-withdraw": "trading", "calendar-pnl": "trading",
    "news": "market", "news-result": "market", "analysis": "market",
    "cot": "market", "calendar": "market",
    "screenshots": "media", "similar": "media", "trades-screenshot": "media"
  };

  var _SCREEN_TO_SUBTAB = {
    "news-result": "news",
    "portfolio-deposit": "portfolio",
    "portfolio-withdraw": "portfolio"
  };

  function syncTopDock(id) {
    var group = _SCREEN_TO_DOCK_GROUP[id] || "overview";
    var dockTabs = document.querySelectorAll("#top-dock .pill-tab[data-dock-group]");
    for (var i = 0; i < dockTabs.length; i++) {
      dockTabs[i].classList.toggle("active", dockTabs[i].getAttribute("data-dock-group") === group);
    }

    var subBar = document.getElementById("dock-subnav");
    if (!subBar) return;
    var activeSubScreen = _SCREEN_TO_SUBTAB[id] || id;
    var groups = subBar.querySelectorAll("[data-subnav-group]");
    var anyVisible = false;
    for (var g = 0; g < groups.length; g++) {
      var match = groups[g].getAttribute("data-subnav-group") === group;
      groups[g].hidden = !match;
      if (match) {
        anyVisible = true;
        var subBtns = groups[g].querySelectorAll(".pill-tab[data-dock-nav]");
        for (var b = 0; b < subBtns.length; b++) {
          subBtns[b].classList.toggle("active", subBtns[b].getAttribute("data-dock-nav") === activeSubScreen);
        }
      }
    }
    subBar.classList.toggle("visible", anyVisible);
  }

  function syncSidebar(id) {
    var nav = (id === "main" || id === "dashboard") ? "main" : (_NAV_TO_SIDEBAR[id] || null);
    var items = document.querySelectorAll(".sb-item");
    for (var i = 0; i < items.length; i++) {
      items[i].classList.toggle("active", items[i].getAttribute("data-nav") === nav);
    }
    syncTopDock(id);
  }

  var dockJarvisBtn = document.getElementById("dock-jarvis-btn");
  if (dockJarvisBtn) dockJarvisBtn.addEventListener("click", function () {
    toggleJarvis(true);
    var input = document.getElementById("text-input");
    if (input) { try { input.focus(); } catch (e) {} }
  });

  var dockNavBtns = document.querySelectorAll("[data-dock-nav]");
  for (var di = 0; di < dockNavBtns.length; di++) {
    (function (btn) {
      btn.addEventListener("click", function () {
        var target = btn.getAttribute("data-dock-nav");
        if (target) navigateToRoot(target);
      });
    })(dockNavBtns[di]);
  }



  // ── Плавающий JARVIS: кнопка-круг в углу открывает/сворачивает панель.

  // Панель одна на всю страницу и живёт в DOM — состояние (транскрипт, ответ,

  // tool-карточки) сохраняется при любых переходах по разделам.

  function toggleJarvis(force) {
    var isOpen = jarvisPanel.classList.contains("open");
    var open = (force === undefined) ? !isOpen : !!force;
    jarvisPanel.classList.toggle("open", open);
    // Затемнение фона (видно только на мобильном — на десктопе скрыто в CSS)
    if (jarvisBackdrop) jarvisBackdrop.classList.toggle("open", open);
    if (open) { try { pttBtn.focus(); } catch (e) {} }
  }

  if (jarvisFab) jarvisFab.addEventListener("click", function () { toggleJarvis(); });

  if (jarvisClose) jarvisClose.addEventListener("click", function () { toggleJarvis(false); });

  // Тап по затемнению и Escape — свернуть панель (содержимое при этом не теряется)

  if (jarvisBackdrop) jarvisBackdrop.addEventListener("click", function () { toggleJarvis(false); });

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && jarvisPanel.classList.contains("open")) toggleJarvis(false);
  });



  // ------------------------------------------------------- Навигация

  // Делегируем клики по контенту (#content):

  //  - .menu-card/.dash-btn с data-screen → открыть экран

  //  - .menu-card/.back-btn с data-back → вернуться на экран

  //  - .menu-card с data-action="news" и data-hours → запустить News Analysis

  // Sidebar: .sb-item с data-nav → открыть раздел (сброс стека — раздел главный).

  var sidebarItems = document.querySelectorAll(".sb-item");

  for (var si = 0; si < sidebarItems.length; si++) {
    (function (item) {
      item.addEventListener("click", function () {
        navigateToRoot(item.getAttribute("data-nav"));
      });
    })(sidebarItems[si]);
  }

  // Переход на главный раздел: сбрасываем стек, чтобы back вёл на Обзор,

  // а не на предыдущий подэкран (sidebar = верхний уровень навигации).

  function navigateToRoot(id) {
    if (!SCREENS[id]) return;
    // Повторный клик по уже открытому пункту sidebar не должен заново
    // грузить данные экрана (зеркалит ту же защиту, что у navigate()).
    if (NAV_STACK.length === 1 && NAV_STACK[0] === id) return;
    NAV_STACK = [id];
    showScreen(id);
    loadScreenData(id);
    pushNavState(id);
  }



  contentEl.addEventListener("click", function (e) {
    var askBtn = e.target.closest("[data-jarvis-ask]");
    if (askBtn && askBtn.getAttribute("data-jarvis-ask")) {
      var q = askBtn.getAttribute("data-jarvis-ask");
      toggleJarvis(true);
      var input = document.getElementById("text-input");
      var sendBtn = document.getElementById("text-send");
      if (input && sendBtn) {
        input.value = q;
        sendBtn.click();
      }
      return;
    }
    var card = e.target.closest("[data-screen]");
    if (card && card.getAttribute("data-screen")) {
      navigate(card.getAttribute("data-screen"));
      return;
    }
    var back = e.target.closest("[data-back]");
    if (back && back.getAttribute("data-back")) {
      navigate(back.getAttribute("data-back"));
      return;
    }
    var act = e.target.closest("[data-action]");
    if (act && act.getAttribute("data-action") === "news") {
      navigate("news-result");
      menuNews(parseInt(act.getAttribute("data-hours"), 10) || 24);
      return;
    }
  });

  if (initialScreen !== "main") {
    showScreen(initialScreen);
    loadScreenData(initialScreen);
  } else {
    syncSidebar("main");
  }

  /* --- экспорты для других модулей --- */
  Object.assign(J, {
    navigate: navigate,
  });
})(window.JARVIS);
