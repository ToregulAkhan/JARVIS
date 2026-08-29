// Переключатель темы: тёмная (по умолчанию) / светлая.
// Атрибут data-theme уже выставлен инлайн-скриптом в <head> (без мигания).
// Здесь — сохранение выбора и обновление подписи под кнопкой.
(function () {
  "use strict";

  var STORAGE_KEY = "jarvis-theme";
  var root = document.documentElement;

  function currentTheme() {
    return root.getAttribute("data-theme") === "light" ? "light" : "dark";
  }

  function applyLabel(theme) {
    var label = document.getElementById("theme-toggle-label");
    if (label) label.textContent = theme === "light" ? "Светлая тема" : "Тёмная тема";
    var btn = document.getElementById("theme-toggle");
    if (btn) btn.setAttribute("aria-pressed", theme === "light" ? "true" : "false");
  }

  function setTheme(theme) {
    root.setAttribute("data-theme", theme);
    try { localStorage.setItem(STORAGE_KEY, theme); } catch (e) { /* приватный режим — игнорируем */ }
    applyLabel(theme);
  }

  function init() {
    applyLabel(currentTheme());
    var btn = document.getElementById("theme-toggle");
    if (!btn) return;
    btn.addEventListener("click", function () {
      setTheme(currentTheme() === "light" ? "dark" : "light");
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
