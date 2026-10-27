/* ============================================================
 * js/api.js
 * Обёртки над fetch для меню: menuRequest (fetch -> {ok,status,data}) и
menuRun (спиннер -> запрос -> рендер/ошибка).
 * ============================================================
 * Модуль Фазы 1: выделен из jarvis.html без изменения поведения.
 * Паттерн: (function (J) { ... })(window.JARVIS); импорты —
 * алиасы из J, экспорты — Object.assign(J, {...}).
 */
(function (J) {
  "use strict";

  /* --- импорты из других модулей --- */
  var resultContainers = J.resultContainers;
  var clearResultEl = J.clearResultEl;
  var setMenuLoading = J.setMenuLoading;
  var setMenuError = J.setMenuError;

  /* ===== тело модуля (перенесено 1:1 из jarvis.html) ===== */





  // fetch → { ok, status, data }. Сеть отвечает JSON всегда (даже ошибки —

  // FastAPI detail), но на случай пустого тела не роняемся.

  // Local requests do not require a key. Retain optional production credentials.
  function authFetch(url, options) {
    var opts = Object.assign({}, options || {});
    if (["POST", "PUT", "PATCH", "DELETE"].includes((opts.method || "GET").toUpperCase())) {
      var key = sessionStorage.getItem("jarvis-api-key");
      opts.headers = Object.assign({}, opts.headers || {});
      if (key) opts.headers["X-API-Key"] = key;
    }
    if ((opts.method || "GET").toUpperCase() === "POST" && /\/api\/(trades|portfolio\/balance)$/.test(url)) {
      // Reuse the options object on retries to retain the same operation identity.
      if (options) {
        options.headers = Object.assign({}, options.headers || {});
        options.headers["Idempotency-Key"] = options.headers["Idempotency-Key"] || crypto.randomUUID();
        opts.headers["Idempotency-Key"] = options.headers["Idempotency-Key"];
      }
    }
    return fetch(url, opts).then(function (response) {
      if (response.status === 401) sessionStorage.removeItem("jarvis-api-key");
      return response;
    });
  }

  function menuRequest(url, options) {
    var opts = options || {};
    // Без кэша: Portfolio/журнал всегда отдают свежие цифры (на случай любого
    // промежуточного кэша). Для POST/DELETE это не влияет, для GET — страховка.
    opts.cache = "no-store";
    return authFetch(url, opts).then(function (r) {
      return r.json().then(function (d) {
        return { ok: r.ok, status: r.status, data: d };
      }).catch(function () {
        return { ok: r.ok, status: r.status, data: null };
      });
    });
  }



  // Общий прогон запроса: спиннер → запрос → рендер/ошибка в контейнер экрана.

  // In-flight guard по containerKey: повторный вызов для того же экрана,
  // пока первый ещё не завершился (двойной клик, навигация + popstate,
  // и т.п.), просто игнорируется — не плодит второй параллельный запрос
  // к серверу (который для Market Analysis означает повторный поход в
  // Twelve Data на 5 таймфреймов).
  var _menuRunInFlight = {};

  function menuRun(containerKey, request, render) {
    var el = resultContainers[containerKey];
    if (!el) return;
    if (_menuRunInFlight[containerKey]) return;
    _menuRunInFlight[containerKey] = true;
    clearResultEl(el);
    setMenuLoading(true);
    request().then(function (res) {
      setMenuLoading(false);
      if (!res.ok) {
        setMenuError((res.data && res.data.detail) ? res.data.detail : ("Ошибка сервера: " + res.status));
        return;
      }
      try { render(res.data); }
      catch (e) { setMenuError("Не удалось отобразить результат."); }
    }).catch(function () {
      setMenuLoading(false);
      setMenuError("Не удалось связаться с сервером.");
    }).finally(function () {
      _menuRunInFlight[containerKey] = false;
    });
  }

  /* --- экспорты для других модулей --- */
  Object.assign(J, {
    authFetch: authFetch,
    menuRequest: menuRequest,
    menuRun: menuRun,
  });
})(window.JARVIS);
