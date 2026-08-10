/* ============================================================
 * js/main.js
 * Точка входа: инициализация форм и загрузка экрана «Обзор» по умолчанию.
 * ============================================================
 * Модуль Фазы 1: выделен из jarvis.html без изменения поведения.
 * Паттерн: (function (J) { ... })(window.JARVIS); импорты —
 * алиасы из J, экспорты — Object.assign(J, {...}).
 */
(function (J) {
  "use strict";

  /* --- импорты из других модулей --- */
  var bindDepositWithdraw = J.bindDepositWithdraw;
  var bindNewTrade = J.bindNewTrade;
  var bindScreenshot = J.bindScreenshot;
  var bindShotsToolbar = J.bindShotsToolbar;
  var menuDashboard = J.menuDashboard;

  /* ===== тело модуля (перенесено 1:1 из jarvis.html) ===== */



  // Инициализация форм (однажды при старте)

  bindDepositWithdraw();

  bindNewTrade();

  bindScreenshot();

  bindShotsToolbar();



  // «Обзор» — экран по умолчанию: подгружаем его данные сразу при заходе,

  // иначе дашборд остаётся пустым до первого перехода по sidebar.

  menuDashboard();
})(window.JARVIS);
