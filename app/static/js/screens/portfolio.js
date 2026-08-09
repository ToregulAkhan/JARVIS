/* ============================================================
 * js/portfolio.js
 * Portfolio: статистика stat-плитками и балансовые транзакции.
 * ============================================================
 * Модуль Фазы 1: выделен из jarvis.html без изменения поведения.
 * Паттерн: (function (J) { ... })(window.JARVIS); импорты —
 * алиасы из J, экспорты — Object.assign(J, {...}).
 */
(function (J) {
  "use strict";

  /* --- импорты из других модулей --- */
  var MENU_ASSET = J.MENU_ASSET;
  var resultContainers = J.resultContainers;
  var mkEl = J.mkEl;
  var statTile = J.statTile;
  var panelCard = J.panelCard;
  var renderInto = J.renderInto;
  var clearResultEl = J.clearResultEl;
  var setMenuLoading = J.setMenuLoading;
  var setMenuError = J.setMenuError;
  var menuRequest = J.menuRequest;
  var menuRun = J.menuRun;
  var money = J.money;
  var pct = J.pct;
  var cls = J.cls;
  var showText = J.showText;

  /* ===== тело модуля (перенесено 1:1 из jarvis.html) ===== */



  // --- 💼 Portfolio статистика (сетка stat-плиток вместо markdown) ---

  function menuPortfolio() {
    menuRun("portfolio", function () { return menuRequest("/api/portfolio?asset=" + MENU_ASSET + "&days=30"); }, function (d) {
      var el0 = resultContainers["portfolio"];
      if (!el0) return;
      var p = d.portfolio || {}, b = d.balance || {}, m = d.mentor || {};
      var wrap = mkEl("div", "result-wrap");

      // Stat-плитки: баланс и P&L первыми, затем статистика портфеля.
      var grid = mkEl("div", "stat-grid");
      grid.appendChild(statTile("💰 Баланс", money(b.current_balance) + " $"));
      if (b.today_pnl !== undefined) grid.appendChild(statTile("Сегодня", money(b.today_pnl) + " $", cls(b.today_pnl)));
      if (b.week_pnl !== undefined) grid.appendChild(statTile("Неделя", money(b.week_pnl) + " $", cls(b.week_pnl)));
      grid.appendChild(statTile("Всего сделок", String(p.total_trades || 0)));
      grid.appendChild(statTile("Win-rate", pct(p.win_rate_pct, 1)));
      if (p.avg_result_pct !== null && p.avg_result_pct !== undefined) {
        grid.appendChild(statTile("Средний результат", pct(p.avg_result_pct), cls(p.avg_result_pct)));
      }
      if (p.best_trade_pct !== null && p.best_trade_pct !== undefined) {
        grid.appendChild(statTile("Лучшая сделка", pct(p.best_trade_pct), "pos"));
      }
      if (p.worst_trade_pct !== null && p.worst_trade_pct !== undefined) {
        grid.appendChild(statTile("Худшая сделка", pct(p.worst_trade_pct), "neg"));
      }
      if (p.max_drawdown_pct !== null && p.max_drawdown_pct !== undefined) {
        grid.appendChild(statTile("Max просадка", pct(p.max_drawdown_pct), "neg"));
      }
      if (p.best_strategy_tag) grid.appendChild(statTile("Лучшая стратегия", p.best_strategy_tag));
      if (p.best_hour_utc !== null && p.best_hour_utc !== undefined) {
        grid.appendChild(statTile("Best Hour (UTC)", String(p.best_hour_utc)));
      }
      wrap.appendChild(grid);

      // Mentor — карточка-совет
      if (m.message) {
        var card = panelCard();
        card.appendChild(mkEl("div", "sb-title", "🤖 JARVIS Mentor"));
        card.appendChild(mkEl("div", "sb-text", m.message));
        if (m.trades_today !== undefined) {
          var note = mkEl("div", "sb-text");
          note.style.marginTop = "8px";
          note.textContent = "Сделок сегодня: " + m.trades_today;
          card.appendChild(note);
        }
        wrap.appendChild(card);
      }

      renderInto(el0, wrap);
    });
  }



  // --- 💼 Пополнить / Снять (балансовые транзакции через существующий движок) ---

  function bindDepositWithdraw() {
    var depBtn = document.getElementById("deposit-submit");
    var depInput = document.getElementById("deposit-amount");
    if (depBtn && depInput) depBtn.addEventListener("click", function () {
      submitBalanceTx("DEPOSIT", depInput, "deposit");
    });
    var wdBtn = document.getElementById("withdraw-submit");
    var wdInput = document.getElementById("withdraw-amount");
    if (wdBtn && wdInput) wdBtn.addEventListener("click", function () {
      submitBalanceTx("WITHDRAWAL", wdInput, "withdraw");
    });
  }

  function submitBalanceTx(txType, input, containerKey) {
    var el = resultContainers[containerKey];
    if (!el) return;
    var amount = parseFloat(input.value);
    if (isNaN(amount) || amount <= 0) {
      setMenuError("Введите корректную сумму больше 0.");
      return;
    }
    clearResultEl(el);
    setMenuLoading(true);
    menuRequest("/api/portfolio/balance", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ asset: MENU_ASSET, tx_type: txType, amount: amount })
    }).then(function (res) {
      setMenuLoading(false);
      if (!res.ok) {
        setMenuError((res.data && res.data.detail) ? res.data.detail : ("Ошибка сервера: " + res.status));
        return;
      }
      showText(el, "✅ Операция выполнена.\n\nТекущий баланс: **" + money(res.data.current_balance) + "**");
    }).catch(function () {
      setMenuLoading(false);
      setMenuError("Не удалось связаться с сервером.");
    });
  }

  /* --- экспорты для других модулей --- */
  Object.assign(J, {
    menuPortfolio: menuPortfolio,
    bindDepositWithdraw: bindDepositWithdraw,
  });
})(window.JARVIS);
