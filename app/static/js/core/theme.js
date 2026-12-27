// Переключатель 3 тем оформления: obsidian (Gold Dark), swiss (Silk Light), carbon (Carbon).
// Поддерживает обратную совместимость с dark/light и старой кнопкой #theme-toggle.
// Атрибут data-theme выставляется до отрисовки инлайн-скриптом в <head>.
(function () {
  "use strict";

  var STORAGE_KEY = "jarvis-theme";
  var THEMES = ["obsidian", "swiss", "carbon"];
  var THEME_LABELS = {
    obsidian: "Тёмная тема",
    swiss: "Светлая тема",
    carbon: "Карбон",
  };
  var root = document.documentElement;

  function normalizeTheme(raw) {
    if (raw === "dark" || raw === "obsidian") return "obsidian";
    if (raw === "light" || raw === "swiss") return "swiss";
    if (raw === "carbon") return "carbon";
    return "obsidian";
  }

  function currentTheme() {
    return normalizeTheme(root.getAttribute("data-theme"));
  }

  function applyUI(theme) {
    var label = document.getElementById("theme-toggle-label");
    if (label) label.textContent = THEME_LABELS[theme] || "Тёмная тема";
    var legacyBtn = document.getElementById("theme-toggle");
    if (legacyBtn) legacyBtn.setAttribute("aria-pressed", theme === "swiss" ? "true" : "false");

    var pillBtns = document.querySelectorAll(".theme-btn[data-theme-set]");
    for (var i = 0; i < pillBtns.length; i++) {
      var active = pillBtns[i].getAttribute("data-theme-set") === theme;
      pillBtns[i].classList.toggle("active", active);
      pillBtns[i].setAttribute("aria-pressed", active ? "true" : "false");
    }
  }

  function setTheme(theme) {
    var norm = normalizeTheme(theme);
    root.setAttribute("data-theme", norm);
    try {
      localStorage.setItem(STORAGE_KEY, norm);
    } catch (e) { /* приватный режим — игнорируем */ }
    applyUI(norm);
  }

  function cycleTheme() {
    var cur = currentTheme();
    var idx = THEMES.indexOf(cur);
    var next = THEMES[(idx + 1) % THEMES.length];
    setTheme(next);
  }

  function init() {
    var cur = currentTheme();
    root.setAttribute("data-theme", cur);
    applyUI(cur);

    var pillBtns = document.querySelectorAll(".theme-btn[data-theme-set]");
    for (var i = 0; i < pillBtns.length; i++) {
      (function (btn) {
        btn.addEventListener("click", function () {
          setTheme(btn.getAttribute("data-theme-set"));
        });
      })(pillBtns[i]);
    }

    var legacyBtn = document.getElementById("theme-toggle");
    if (legacyBtn) {
      legacyBtn.addEventListener("click", cycleTheme);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
