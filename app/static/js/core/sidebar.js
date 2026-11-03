// Сворачиваемое меню: кнопка #sb-toggle в шапке меню.
// Класс sb-collapsed на <html> уже выставлен инлайн-скриптом в <head>
// (без мигания). Здесь — переключение, подписи кнопки и сохранение выбора.
// На ширине ≤820px кнопка скрыта CSS, а свёрнутые стили не действуют.
(function () {
  "use strict";

  var STORAGE_KEY = "jarvis-sidebar";
  var root = document.documentElement;

  function isCollapsed() {
    return root.classList.contains("sb-collapsed");
  }

  function applyLabel(collapsed) {
    var btn = document.getElementById("sb-toggle");
    if (!btn) return;
    var text = collapsed ? "Развернуть меню" : "Свернуть меню";
    btn.setAttribute("aria-expanded", collapsed ? "false" : "true");
    btn.setAttribute("aria-label", text);
    btn.title = text;
  }

  function setCollapsed(collapsed) {
    root.classList.toggle("sb-collapsed", collapsed);
    try { localStorage.setItem(STORAGE_KEY, collapsed ? "1" : "0"); } catch (e) { /* приватный режим — игнорируем */ }
    applyLabel(collapsed);
  }

  function init() {
    applyLabel(isCollapsed());
    var btn = document.getElementById("sb-toggle");
    if (!btn) return;
    btn.addEventListener("click", function () { setCollapsed(!isCollapsed()); });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
