/* ============================================================
 * js/trades.js
 * Страницы сделок: открытые сделки, Trade History (+пагинация), New Trade,
Statistics, удаление сделки, форматирование дат.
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
  var trashIcon = J.trashIcon;
  var renderInto = J.renderInto;
  var emptyCard = J.emptyCard;
  var clearResultEl = J.clearResultEl;
  var setMenuLoading = J.setMenuLoading;
  var setMenuError = J.setMenuError;
  var setMenuOk = J.setMenuOk;
  var showConfirmModal = J.showConfirmModal;
  var bindFileInput = J.bindFileInput;
  var statTile = J.statTile;
  var panelCard = J.panelCard;
  var formatStreak = J.formatStreak;
  var menuRequest = J.menuRequest;
  var menuRun = J.menuRun;
  var pct = J.pct;
  var cls = J.cls;

  /* ===== тело модуля (перенесено 1:1 из jarvis.html) ===== */

  var _historyPage = 0; // текущая страница Trade History — для перерисовки после удаления
  var _historyRequestSeq = 0; // отбрасываем запоздалый ответ страницы 0
  var _historyFilter = "all"; // клиентский фильтр на текущей странице ("all" | "win" | "loss")

  function applyHistoryFilter() {
    var box = resultContainers["trade-history"];
    if (!box || typeof box.querySelectorAll !== "function") return;
    var cards = box.querySelectorAll(".trade-card");
    for (var i = 0; i < cards.length; i++) {
      var c = cards[i];
      var match = _historyFilter === "all" ||
        (_historyFilter === "win" && c.classList.contains("win")) ||
        (_historyFilter === "loss" && c.classList.contains("loss"));
      c.hidden = !match;
    }
  }

  function bindHistoryFilters() {
    if (typeof document === "undefined" || typeof document.querySelectorAll !== "function") return;
    var btns = document.querySelectorAll("#hist-filter-tabs [data-hf]");
    for (var i = 0; i < btns.length; i++) {
      (function (b) {
        b.addEventListener("click", function () {
          _historyFilter = b.getAttribute("data-hf") || "all";
          for (var j = 0; j < btns.length; j++) {
            btns[j].classList.toggle("active", btns[j] === b);
          }
          applyHistoryFilter();
        });
      })(btns[i]);
    }
  }



  // Удалить сделку: модалка подтверждения → DELETE → убрать карточку на месте.

  // Если список опустел — перерисовать экран (пустое состояние/пагинация).

  function deleteTrade(tradeId, cardNode) {
    if (!cardNode || !tradeId) return;
    var listEl = cardNode.parentNode;
    var screenEl = cardNode.closest(".screen");
    showConfirmModal("Удалить сделку #" + tradeId + " безвозвратно?", function () {
      return menuRequest("/api/trades/" + tradeId, { method: "DELETE" }).then(function (res) {
        if (!res.ok) {
          setMenuError((res.data && res.data.detail) ? res.data.detail : ("Ошибка сервера: " + res.status));
          return false; // ошибка — модалка закроется, карточку из DOM не убираем
        }
        if (cardNode.parentNode) cardNode.parentNode.removeChild(cardNode);
        setMenuOk("Сделка #" + tradeId + " удалена.");
        if (listEl && listEl.querySelectorAll(".trade-card").length === 0) {
          if (screenEl && screenEl.id === "screen-trades-history") menuTradeHistory(_historyPage || 0);
          else if (screenEl && screenEl.id === "screen-trades") menuTradesOverview();
        }
        return true;
      }).catch(function () {
        setMenuError("Не удалось связаться с сервером.");
        return false;
      });
    });
  }



  // --- 📈 Trades страница (открытые сделки — карточки) ---

  function menuTradesOverview() {
    var el = resultContainers["trades"];
    if (!el) return;
    clearResultEl(el);
    menuRun("trades", function () { return menuRequest("/api/trades/open?asset=" + MENU_ASSET); }, function (d) {
      if (!d.count || !d.trades || !d.trades.length) {
        var empty = emptyCard("📭", "Открытых сделок нет",
          "По " + MENU_ASSET + " сейчас нет открытых позиций.");
        var cta = mkEl("button", "form-btn", "➕ Создать первую сделку");
        cta.type = "button";
        cta.style.marginTop = "var(--space-3)";
        cta.setAttribute("data-screen", "trades-new");
        empty.appendChild(cta);
        renderInto(el, empty);
        return;
      }
      var wrap = mkEl("div", "result-wrap");
      d.trades.forEach(function (t) { wrap.appendChild(tradeCard(t)); });
      renderInto(el, wrap);
    });
    renderTradesSummaryStrip();
  }



  // Нижняя строка статистики на странице «Сделки» (Всего/Прибыльных/Убыточных/
  // Средний RRR/Всего прибыль) — те же цифры, что и на экране Statistics,
  // из /api/trades/stats, просто в компактном виде.

  function renderTradesSummaryStrip() {
    var strip = document.getElementById("trades-summary");
    if (!strip) return;
    menuRequest("/api/trades/stats?asset=" + MENU_ASSET).then(function (res) {
      if (!res.ok || !res.data) { strip.innerHTML = ""; return; }
      var o = res.data.overall || {};
      var total = o.total_trades || 0;
      if (!total) { strip.innerHTML = ""; return; }
      var lossRate = (o.win_rate_pct === null || o.win_rate_pct === undefined) ? null : Math.max(0, 100 - o.win_rate_pct);
      strip.innerHTML = "";
      strip.appendChild(summaryTile("🧮", "Всего сделок", String(total), null, null));
      // Доля сделок — без знака «+» (это не результат, а процент от числа сделок).
      var share = function (v) { return v.toFixed(1) + "%"; };
      strip.appendChild(summaryTile("📈", "Прибыльных", String(o.wins || 0),
        (o.win_rate_pct === null || o.win_rate_pct === undefined) ? null : share(o.win_rate_pct), "pos"));
      strip.appendChild(summaryTile("📉", "Убыточных", String(o.losses || 0),
        lossRate === null ? null : share(lossRate), "neg"));
      strip.appendChild(summaryTile("⚖️", "Средний RRR", (o.avg_rr === null || o.avg_rr === undefined) ? "—" : ("1:" + o.avg_rr.toFixed(2)), null, null));
      strip.appendChild(summaryTile("💰", "Итог, % по движению цены", pct(o.net_profit_pct), null, cls(o.net_profit_pct)));
    }).catch(function () { strip.innerHTML = ""; });
  }

  function summaryTile(icon, label, value, subValue, valueCls) {
    var t = mkEl("div", "ts-tile");
    t.appendChild(mkEl("span", "ts-icon", icon));
    var body = mkEl("div", "ts-body");
    body.appendChild(mkEl("div", "ts-label", label));
    var row = mkEl("div", "ts-value-row");
    row.appendChild(mkEl("span", "ts-value" + (valueCls ? " " + valueCls : ""), value));
    if (subValue) row.appendChild(mkEl("span", "ts-sub " + (valueCls || ""), subValue));
    body.appendChild(row);
    t.appendChild(body);
    return t;
  }



  // Карточка сделки: полоса результата слева, направление/статус, Entry/Exit/Lot,

  // крупный P/L справа, дата — мелким серым.

  function tradeCard(t) {
    var isOpen = (t.status || "OPEN") === "OPEN";
    var pnlCls = "", pnlText = "—", amountText = "";
    if (!isOpen && t.result_pct !== null && t.result_pct !== undefined) {
      var num = Number(t.result_pct);
      pnlCls = num >= 0 ? "pos" : "neg";
      pnlText = (num >= 0 ? "+" : "") + num.toFixed(2) + "%";
    }
    // Result classification comes from the server's canonical domain model.
    if (!isOpen && t.result_amount !== null && t.result_amount !== undefined) {
      var amt = Number(t.result_amount);
      amountText = (amt >= 0 ? "+" : "") + amt.toFixed(2) + " $";
    }
    var kind = t.result_kind || "unknown";
    var card = mkEl("div", "trade-card " + (isOpen ? "open" : kind));
    card.setAttribute("data-trade-id", t.id);

    var main = mkEl("div", "tc-main");
    var head = mkEl("div", "tc-head");
    head.appendChild(mkEl("span", "tc-dir", "#" + (t.id || "") + " " + (t.direction || "—")));
    var st = mkEl("span", "tc-status", isOpen ? "Открыта" : "Закрыта");
    head.appendChild(st);
    if (t.strategy_tag) head.appendChild(mkEl("span", "tc-status", t.strategy_tag));
    head.appendChild(mkEl("span", "tc-date", _fmtDate(t.closed_at || t.opened_at)));
    main.appendChild(head);

    var kv = mkEl("div", "tc-kv");
    var lotStr = (t.lot_size !== null && t.lot_size !== undefined) ? String(t.lot_size) : "—";
    var mkKV = function (label, value) {
      var cell = mkEl("div");
      cell.appendChild(mkEl("div", "k", label));
      cell.appendChild(mkEl("div", "v", value));
      kv.appendChild(cell);
    };
    mkKV("Entry", String(t.entry_price));
    mkKV("Exit", t.exit_price !== null && t.exit_price !== undefined ? String(t.exit_price) : "—");
    mkKV("Lot", lotStr);
    main.appendChild(kv);
    card.appendChild(main);

    var pnl = mkEl("div", "tc-pnl");
    if (isOpen) {
      pnl.appendChild(mkEl("div", "p muted", "—"));
    } else {
      pnl.appendChild(mkEl("div", "p " + pnlCls, pnlText));
      if (amountText) pnl.appendChild(mkEl("div", "a", amountText));
    }
    card.appendChild(pnl);

    // 🗑 Удаление сделки: подтверждение обязательно, после успеха карточка
    // убирается из DOM на месте (без перезагрузки списка).
    if (t.id !== null && t.id !== undefined) {
      var del = mkEl("button", "tc-del");
      del.type = "button";
      del.appendChild(trashIcon());
      del.title = "Удалить сделку";
      del.setAttribute("aria-label", "Удалить сделку #" + t.id);
      del.addEventListener("click", function (ev) {
        ev.stopPropagation();
        deleteTrade(t.id, card);
      });
      card.appendChild(del);
    }

    return card;
  }



  // --- 📜 Trade History (карточки сделок + пагинация как компонент) ---

  function menuTradeHistory(page) {
    page = page || 0;
    _historyPage = page;
    var requestSeq = ++_historyRequestSeq;
    var el = resultContainers["trade-history"];
    menuRun("trade-history", function () { return menuRequest("/api/trades?asset=" + MENU_ASSET + "&page=" + page + "&limit=5"); }, function (d) {
      // Navigation initially requests page 0. If the screenshot lookup then
      // requests the real page, never let the slower page-0 response overwrite it.
      if (requestSeq !== _historyRequestSeq) return;
      if (!el) return;
      if (!d.count || !d.trades || !d.trades.length) {
        renderInto(el, emptyCard("📜", "Сделок пока нет",
          "По " + MENU_ASSET + " ещё не записано ни одной сделки."));
        return;
      }
      var wrap = mkEl("div", "result-wrap");

      // Список карточек сделок
      var list = mkEl("div", "result-wrap");
      d.trades.forEach(function (t) { list.appendChild(tradeCard(t)); });
      wrap.appendChild(list);

      // Пагинация — единый компонент снизу
      var pager = mkEl("div", "pager");
      if (d.has_prev) {
        var pb = mkEl("button", "back-btn", "⬅️ Prev");
        pb.type = "button";
        pb.onclick = function () { menuTradeHistory((d.page || 0) - 1); };
        pager.appendChild(pb);
      }
      pager.appendChild(mkEl("span", "page-info", "Page " + ((d.page || 0) + 1) + " / " + (d.total_pages || 1)));
      if (d.has_next) {
        var nb = mkEl("button", "back-btn", "Next ➡️");
        nb.type = "button";
        nb.onclick = function () { menuTradeHistory((d.page || 0) + 1); };
        pager.appendChild(nb);
      }
      wrap.appendChild(pager);

      renderInto(el, wrap);
      applyHistoryFilter();
    });
  }

  // Форматировать ISO-дату/время как DD.MM.YYYY (как в боте).

  function _fmtDate(iso) {
    if (!iso) return "—";
    var d = new Date(iso);
    if (isNaN(d.getTime())) return "—";
    var day = String(d.getDate()).padStart(2, "0");
    var month = String(d.getMonth() + 1).padStart(2, "0");
    var year = d.getFullYear();
    return day + "." + month + "." + year;
  }



  // "дд.мм.гггг чч:мм" — для галереи скриншотов и подписей.

  function fmtDateTime(iso) {
    if (!iso) return "—";
    var d = new Date(iso);
    if (isNaN(d.getTime())) return "—";
    var day = String(d.getDate()).padStart(2, "0");
    var month = String(d.getMonth() + 1).padStart(2, "0");
    var year = d.getFullYear();
    var hh = String(d.getHours()).padStart(2, "0");
    var mm = String(d.getMinutes()).padStart(2, "0");
    return day + "." + month + "." + year + " " + hh + ":" + mm;
  }



  // --- ➕ New Trade (запись уже закрытой сделки + опциональный скриншот) ---

  function bindNewTrade() {
    var btn = document.getElementById("new-trade-submit");
    if (!btn) return;
    var fileInput = document.getElementById("new-trade-shot");
    var previewBox = document.getElementById("new-trade-shot-preview");
    var picker = fileInput ? bindFileInput(fileInput, previewBox) : { getFile: function () { return null; }, clear: function () {} };

    var form = document.getElementById("new-trade-form");
    var dirEl = document.getElementById("new-trade-direction");
    var entryEl = document.getElementById("new-trade-entry");
    var exitEl = document.getElementById("new-trade-exit");
    var lotEl = document.getElementById("new-trade-lot");
    var strategyEl = document.getElementById("new-trade-strategy");
    var amountEl = document.getElementById("new-trade-result-amount");
    var previewEl = document.getElementById("new-trade-preview");
    var directionToggle = form.querySelector(".nt-direction");
    var syncDirectionButtons = function () {};
    if (directionToggle) {
      dirEl.hidden = true;
      directionToggle.hidden = false;
      var directionButtons = directionToggle.querySelectorAll("[data-direction]");
      syncDirectionButtons = function () {
        directionButtons.forEach(function (button) {
          button.setAttribute("aria-pressed", String(button.dataset.direction === dirEl.value));
        });
      };
      directionButtons.forEach(function (button) {
        button.addEventListener("click", function () {
          dirEl.value = button.dataset.direction;
          dirEl.dispatchEvent(new Event("input", { bubbles: true }));
        });
      });
      dirEl.addEventListener("input", syncDirectionButtons);
      syncDirectionButtons();
    }

    // Живое превью результата до отправки: BUY (exit-entry)/entry*100,
    // SELL (entry-exit)/entry*100 — та же формула, что считает journal_engine.
    // Показываем как небольшую подпись «≈ +1.92%» зелёным/красным.
    function updatePreview() {
      var dir = dirEl.value;
      var entry = parseFloat(entryEl.value);
      var exit = parseFloat(exitEl.value);
      if (isNaN(entry) || entry <= 0 || isNaN(exit) || exit <= 0) {
        previewEl.style.display = "none";
        previewEl.textContent = "";
        previewEl.className = "nt-preview";
        return;
      }
      var pct = (dir === "SELL") ? (entry - exit) / entry * 100 : (exit - entry) / entry * 100;
      var cls = pct >= 0 ? "pos" : "neg";
      var sign = pct >= 0 ? "+" : "-";
      previewEl.textContent = "≈ " + sign + pct.toFixed(2) + "%";
      previewEl.className = "nt-preview " + cls;
      previewEl.style.display = "block";
    }

    // Тоггл «Прибыль / Убыток»: знак суммы в $ и is_profit берём отсюда,
    // пользователь минус вручную не пишет.
    var plButtons = form.querySelectorAll(".pl-tab");
    var plValue = "profit"; // "profit" | "loss"
    function setPl(v) {
      plValue = v;
      var i, b;
      for (i = 0; i < plButtons.length; i++) {
        b = plButtons[i];
        var on = b.getAttribute("data-pl") === v;
        b.classList.toggle("active", on);
        b.setAttribute("aria-pressed", on ? "true" : "false");
      }
    }
    for (var pb = 0; pb < plButtons.length; pb++) {
      (function (b) {
        b.addEventListener("click", function () { setPl(b.getAttribute("data-pl")); });
      })(plButtons[pb]);
    }
    // Пересчёт превью при любом изменении значимых полей
    var previewInputs = [dirEl, entryEl, exitEl];
    for (var pI = 0; pI < previewInputs.length; pI++) {
      previewInputs[pI].addEventListener("input", updatePreview);
    }

    amountEl.addEventListener("wheel", function (e) {
      if (document.activeElement === amountEl) e.preventDefault();
    }, { passive: false });
    amountEl.addEventListener("keydown", function (e) {
      if (e.key === "ArrowUp" || e.key === "ArrowDown") e.preventDefault();
    });

    btn.addEventListener("click", function () {
      var el = resultContainers["new-trade"];
      var direction = dirEl.value;
      if (!lotEl.reportValidity()) return;
      var entry = parseFloat(entryEl.value);
      if (isNaN(entry) || entry <= 0) { setMenuError("Укажите корректную цену входа."); return; }
      var exit = parseFloat(exitEl.value);
      if (isNaN(exit) || exit <= 0) { setMenuError("Укажите корректную цену выхода."); return; }
      var rawAmt = parseFloat(amountEl.value);
      if (!amountEl.reportValidity()) return;
      if (!Number.isFinite(rawAmt) || rawAmt < 0) { amountEl.focus(); return; }
      var body = {
        asset: MENU_ASSET,
        direction: direction,
        entry_price: entry,
        exit_price: exit,
        status: "CLOSED",
        confirmed: true,
        // Сумма в $ обязательна: без неё result_amount = NULL, и Portfolio не
        // изменится — get_balance_stats суммирует только непустые result_amount.
        // Знак задаёт тоггл «Прибыль/Убыток», минус вручную не пишем.
        result_amount: (plValue === "loss") ? -Math.abs(rawAmt) : Math.abs(rawAmt),
        is_profit: (plValue === "profit")
      };
      var lot = lotEl.value;
      var strategy = strategyEl.value.trim();
      if (lot) body.lot_size = parseFloat(lot);
      if (strategy) body.strategy_tag = strategy;
      clearResultEl(el);
      setMenuLoading(true);
      menuRequest("/api/trades", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body)
      }).then(function (res) {
        setMenuLoading(false);
        if (!res.ok) {
          setMenuError((res.data && res.data.detail) ? res.data.detail : ("Ошибка сервера: " + res.status));
          return;
        }
        // Карточка результата — та же вёрстка, что в Trade History
        // (tradeCard), чтобы закрытая сделка сразу показывала %/$ как в журнале.
        var t = res.data.trade || {};
        var wrap = mkEl("div", "result-wrap");
        wrap.appendChild(mkEl("div", "nt-success", "✅ Сделка записана"));
        wrap.appendChild(tradeCard(t));
        renderInto(el, wrap);
        if (form && typeof form.reset === "function") form.reset();
        entryEl.value = ""; exitEl.value = ""; lotEl.value = "0.01";
        strategyEl.value = ""; amountEl.value = "";
        dirEl.value = "BUY";
        if (directionToggle) syncDirectionButtons();
        setPl("profit");
        updatePreview();

        // Если выбран скриншот — прикрепляем ПОСЛЕ создания сделки.
        // Неудача анализа НЕ откатывает сделку: только показываем пометку.
        var shot = picker.getFile();
        if (shot) {
          picker.clear();
          var fd = new FormData();
          fd.append("image", shot);
          var note = mkEl("div", "sb-text");
          note.style.marginTop = "8px";
          note.innerHTML = '<span class="shot-analysis-spinner" aria-hidden="true"></span> Анализирую скриншот…';
          el.appendChild(note);
          menuRequest("/api/trades/" + t.id + "/screenshot", { method: "POST", body: fd })
            .then(function (r2) {
              if (r2.ok && r2.data && r2.data.status === "ok") {
                note.textContent = "📷 Скриншот прикреплён";
                note.style.color = "var(--green)";
              } else {
                note.textContent = "⚠️ Скриншот не прикреплён: " +
                  ((r2.data && r2.data.detail) ? r2.data.detail : "ошибка анализа");
                note.style.color = "var(--red)";
              }
            })
            .catch(function () {
              note.textContent = "⚠️ Скриншот не прикреплён: сеть недоступна";
              note.style.color = "var(--red)";
            });
        }
      }).catch(function () {
        setMenuLoading(false);
        setMenuError("Не удалось связаться с сервером.");
      });
    });

    // Bind the core form first: optional quote/upload UI must not disable trading inputs.
    try {
      var screen = document.getElementById("screen-trades-new");
      var iconPaths = {
        trend: '<path d="M3 17l6-6 4 3 8-10M15 4h6v6M3 21h18"/>',
        gold: '<path d="M9 3h6l2 6H7zM3 13h6l2 7H1zM15 13h6l2 7H13z"/>',
        target: '<circle cx="11" cy="13" r="8"/><circle cx="11" cy="13" r="4"/><path d="M11 13L21 3m-5 0h5v5"/>',
        layers: '<path d="M3 7l9-5 9 5-9 5zM3 12l9 5 9-5M3 17l9 5 9-5"/>',
        tag: '<path d="M3 12L13 2h8v8L11 20z"/><circle cx="17" cy="6" r="1"/>',
        image: '<rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8" cy="8" r="1"/><path d="M3 17l6-6 4 4 3-3 5 5"/>',
        upload: '<path d="M7 18H5a4 4 0 010-8 7 7 0 0114 0 4 4 0 010 8h-2M12 20V10m-4 4 4-4 4 4"/>',
        save: '<path d="M4 3h13l4 4v14H3V3zM7 3v6h10V3M7 21v-8h10v8"/>',
        bulb: '<path d="M8 16a7 7 0 118 0l-1 3H9zM9 22h6"/>'
      };
      screen.querySelectorAll("[data-nt-icon]").forEach(function (node) {
        node.setAttribute("aria-hidden", "true");
        node.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' + (iconPaths[node.dataset.ntIcon] || '') + '</svg>';
      });
      document.getElementById("new-trade-pick").addEventListener("click", function () { fileInput.click(); });
      var drop = document.getElementById("new-trade-drop");
      ["dragover", "dragleave", "drop"].forEach(function (eventName) {
        drop.addEventListener(eventName, function (event) {
          event.preventDefault();
          drop.classList.toggle("drag-over", eventName === "dragover");
          if (eventName === "drop" && event.dataTransfer.files.length) {
            var transfer = new DataTransfer();
            transfer.items.add(event.dataTransfer.files[0]);
            fileInput.files = transfer.files;
            fileInput.dispatchEvent(new Event("change", { bubbles: true }));
          }
        });
      });
      // Use the shared picker for preview/size checking; narrow this screen to PNG/JPG.
      fileInput.addEventListener("change", function () {
        var file = picker.getFile();
        if (file && !["image/png", "image/jpeg"].includes(file.type)) {
          picker.clear(); fileInput.value = "";
          setMenuError("Выберите файл PNG или JPG.");
        }
      });
      // Не чаще TTL кэша отчёта на сервере (ASSET_REPORT_CACHE_TTL_SECONDS,
      // по умолчанию 300с) — опрос чаще просто бьёт по тому же кэшу без
      // новых данных, но каждый лишний запрос всё равно идёт в сеть.
      var QUOTE_REFRESH_MS = 300000;
      var quoteBusy = false, quoteUpdated = 0;
      function refreshQuote() {
        if (!screen.classList.contains("active") || document.visibilityState !== "visible" ||
            quoteBusy || Date.now() - quoteUpdated < QUOTE_REFRESH_MS) return;
        quoteBusy = true;
        var status = document.getElementById("new-trade-price-status");
        menuRequest("/api/asset/" + MENU_ASSET + "/report").then(function (res) {
          var quote = res.ok && res.data && res.data.technical;
          var price = quote && quote.last_price;
          var change = quote && quote.change_pct;
          if (!Number.isFinite(price) || price <= 0) throw new Error("no quote");
          document.getElementById("new-trade-price").textContent = price.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
          var delta = document.getElementById("new-trade-change");
          delta.className = "nt-change";
          delta.textContent = "—";
          if (Number.isFinite(change) && change > -100) {
            var usd = price - price / (1 + change / 100);
            delta.classList.add(change >= 0 ? "pos" : "neg");
            delta.textContent = (change >= 0 ? "↑ +" : "↓ −") + Math.abs(usd).toFixed(2) + " USD\n(" + (change >= 0 ? "+" : "") + change.toFixed(2) + "%)";
          }
          status.textContent = "Yahoo Finance · GC=F · к предыдущему дневному закрытию" + (res.data.cached ? " · из кэша отчёта" : "");
        }).catch(function () {
          document.getElementById("new-trade-price").textContent = "—";
          document.getElementById("new-trade-change").textContent = "—";
          status.textContent = "Котировка недоступна · повторим запрос автоматически";
        }).finally(function () { quoteBusy = false; quoteUpdated = Date.now(); });
      }
      new MutationObserver(refreshQuote).observe(screen, { attributes: true, attributeFilter: ["class"] });
      document.addEventListener("visibilitychange", refreshQuote);
      setInterval(refreshQuote, QUOTE_REFRESH_MS);
      refreshQuote();
    } catch (error) {
      console.error("New trade supplementary UI failed to initialize", error);
    }

  }



  // --- 📊 Statistics (Fluid Glass v3: Hero SVG Ring + Duel Bars + Seamless 6-col Hairline Ribbon) ---

  function buildWinRateRing(winRatePct) {
    var NS = "http://www.w3.org/2000/svg";
    var hasWr = typeof winRatePct === "number" && isFinite(winRatePct);
    var clamped = hasWr ? Math.max(0, Math.min(100, winRatePct)) : 0;
    var circumference = 364;
    var offset = Math.round(circumference * (1 - clamped / 100));

    var wrap = mkEl("div", "ring-wrap");
    if (document && typeof document.createElementNS === "function") {
      var svg = document.createElementNS(NS, "svg");
      svg.setAttribute("viewBox", "0 0 140 140");
      svg.setAttribute("aria-hidden", "true");

      var bg = document.createElementNS(NS, "circle");
      bg.setAttribute("cx", "70");
      bg.setAttribute("cy", "70");
      bg.setAttribute("r", "58");
      bg.setAttribute("fill", "none");
      bg.setAttribute("stroke", "var(--glass-border)");
      bg.setAttribute("stroke-width", "11");

      var fg = document.createElementNS(NS, "circle");
      fg.setAttribute("cx", "70");
      fg.setAttribute("cy", "70");
      fg.setAttribute("r", "58");
      fg.setAttribute("fill", "none");
      fg.setAttribute("stroke", clamped >= 50 ? "var(--profit)" : "var(--accent)");
      fg.setAttribute("stroke-width", "11");
      fg.setAttribute("stroke-linecap", "round");
      fg.setAttribute("stroke-dasharray", String(circumference));
      fg.setAttribute("stroke-dashoffset", String(offset));

      svg.appendChild(bg);
      svg.appendChild(fg);
      wrap.appendChild(svg);
    }

    var center = mkEl("div", "ring-center");
    center.appendChild(mkEl("div", "ring-val mono", hasWr ? (winRatePct.toFixed(1) + "%") : "—"));
    center.appendChild(mkEl("div", "ring-lbl", "Win Rate"));
    wrap.appendChild(center);
    return wrap;
  }

  function makeRibbonCell(label, value, valueCls) {
    var cell = mkEl("div", "ribbon-cell");
    cell.appendChild(mkEl("span", "r-label", label));
    cell.appendChild(mkEl("strong", "r-val mono" + (valueCls ? " " + valueCls : ""), value));
    return cell;
  }

  function makeDuelRow(title, rightNode, winPct, lossPct) {
    var box = mkEl("div", "duel-group");
    var head = mkEl("div", "duel-head");
    head.appendChild(mkEl("span", null, title));
    head.appendChild(rightNode);
    box.appendChild(head);
    var bar = mkEl("div", "duel-bar");
    var wEl = mkEl("div", "duel-win");
    wEl.style.width = Math.max(0, Math.min(100, winPct)) + "%";
    var lEl = mkEl("div", "duel-loss");
    lEl.style.width = Math.max(0, Math.min(100, lossPct)) + "%";
    bar.appendChild(wEl);
    bar.appendChild(lEl);
    box.appendChild(bar);
    return box;
  }

  function menuStats() {
    menuRun("trade-stats", function () { return menuRequest("/api/trades/stats?asset=" + MENU_ASSET); }, function (d) {
      var el0 = resultContainers["trade-stats"];
      if (!el0) return;
      var o = d.overall || {};
      var dd = d.drawdown || {};
      var wrap = mkEl("div", "result-wrap stats-v3-wrap");

      var wins = o.wins || 0;
      var losses = o.losses || 0;
      var total = o.total_trades || 0;
      var decided = wins + losses;
      var winShare = decided ? Math.round((wins / decided) * 100) : 50;
      var lossShare = decided ? (100 - winShare) : 50;

      var streakInfo = o.current_streak ? formatStreak(o.current_streak) : { text: "Нет серии", cls: "" };
      var cleanStreakText = String(streakInfo.text || "Нет серии").replace(/^[^A-Za-zА-Яа-яЁё0-9+\-]+/, "").trim() || "Нет серии";

      // Верхний ряд: 2 самостоятельные стеклянные карточки (s5 + s7) прямо на фоне
      var bento = mkEl("div", "stats-bento stats-bento-v3");

      // Левая: Hero SVG-кольцо Win Rate + бейдж серии
      var hero = mkEl("div", "glass-panel hero stats-hero-card");
      hero.appendChild(mkEl("div", "stats-kicker", "Точность входов"));
      var heroBody = mkEl("div", "stats-hero-body");
      heroBody.appendChild(buildWinRateRing(o.win_rate_pct));

      var heroMeta = mkEl("div", "stats-hero-meta");
      var streakBadge = mkEl("span", "stats-streak-badge " + (streakInfo.cls || ""));
      streakBadge.appendChild(mkEl("span", "stats-streak-dot"));
      streakBadge.appendChild(document.createTextNode(cleanStreakText));
      heroMeta.appendChild(streakBadge);
      heroMeta.appendChild(mkEl("div", "stats-hero-sub",
        total > 0 ? (wins + " прибыльных и " + losses + " убыточных сделок за весь период.") : "Закрытых сделок пока нет."));
      heroBody.appendChild(heroMeta);
      hero.appendChild(heroBody);
      bento.appendChild(hero);

      // Правая: Профиль риска и доходности с 2 визуальными полосами .duel-bar
      var riskCard = mkEl("div", "glass-panel stats-risk-card");
      riskCard.appendChild(mkEl("div", "stats-kicker", "Профиль риска и доходности"));

      var wlRight = mkEl("strong", "mono " + (wins >= losses ? "pos" : "neg"), wins + "W / " + losses + "L");
      riskCard.appendChild(makeDuelRow("Соотношение побед и убытков", wlRight, winShare, lossShare));

      var avgWinPct = (o.total_profit_pct != null && wins > 0) ? (Number(o.total_profit_pct) / wins) : null;
      var avgLossPct = (o.total_loss_pct != null && losses > 0) ? (Number(o.total_loss_pct) / losses) : null;
      var magWin = avgWinPct !== null ? Math.abs(avgWinPct) : 0;
      var magLoss = avgLossPct !== null ? Math.abs(avgLossPct) : 0;
      var magSum = magWin + magLoss;
      var avgWinBar = magSum > 0 ? Math.round((magWin / magSum) * 100) : 50;
      var avgLossBar = magSum > 0 ? (100 - avgWinBar) : 50;

      var avgPair = mkEl("strong", "mono duel-pair");
      avgPair.appendChild(mkEl("span", "pos", avgWinPct !== null ? pct(avgWinPct) : "—"));
      avgPair.appendChild(document.createTextNode(" / "));
      avgPair.appendChild(mkEl("span", "neg", avgLossPct !== null ? pct(avgLossPct) : "—"));
      riskCard.appendChild(makeDuelRow("Средний плюс vs Средний минус", avgPair, avgWinBar, avgLossBar));

      var tipText = (o.avg_rr != null && o.avg_rr >= 2.0)
        ? "Средний RRR соответствует дисциплине ≥ 1:2.0."
        : "Цель системы — держать средний стоп компактным и тянуть тейк к ≥ 2.0R по правилам Бота v2.";
      riskCard.appendChild(mkEl("p", "stats-risk-note", tipText));
      bento.appendChild(riskCard);
      wrap.appendChild(bento);

      // Нижний ряд: бесшовная 6-колоночная стеклянная лента (.glass-ribbon.cols-6) прямо на фоне
      var ribbon = mkEl("div", "glass-ribbon cols-6 stat-grid");
      ribbon.appendChild(makeRibbonCell("Всего сделок", String(total), null));
      ribbon.appendChild(makeRibbonCell("Чистый итог",
        (o.net_profit_pct !== undefined && o.net_profit_pct !== null) ? pct(o.net_profit_pct) : "—",
        (o.net_profit_pct !== undefined && o.net_profit_pct !== null) ? cls(o.net_profit_pct) : null));
      ribbon.appendChild(makeRibbonCell("Средняя сделка",
        (o.avg_trade_pct !== undefined && o.avg_trade_pct !== null) ? pct(o.avg_trade_pct) : "—",
        (o.avg_trade_pct !== undefined && o.avg_trade_pct !== null) ? cls(o.avg_trade_pct) : null));
      ribbon.appendChild(makeRibbonCell("Средний RRR",
        (o.avg_rr === null || o.avg_rr === undefined) ? "—" : ("1:" + o.avg_rr.toFixed(2)), "text-accent"));
      ribbon.appendChild(makeRibbonCell("Max просадка",
        (dd.max_drawdown_pct !== undefined && dd.max_drawdown_pct !== null) ? pct(dd.max_drawdown_pct) : "—",
        (dd.max_drawdown_pct !== undefined && dd.max_drawdown_pct !== null) ? "neg" : null));
      ribbon.appendChild(makeRibbonCell("Серия", cleanStreakText, streakInfo.cls || null));
      wrap.appendChild(ribbon);

      // Разбивка по стратегиям — однослойная стеклянная панель
      var wr = (d.by_strategy && d.by_strategy.win_rate) || [];
      if (wr.length) {
        var card = panelCard();
        card.appendChild(mkEl("div", "sb-title", "По стратегиям"));
        var table = document.createElement("table");
        table.className = "data-table";
        table.innerHTML = "<thead><tr><th>Стратегия</th><th class='num'>Сделок</th><th class='num'>Win-rate</th></tr></thead><tbody></tbody>";
        var tbody = table.querySelector("tbody");
        wr.forEach(function (r) {
          var tr = document.createElement("tr");
          var td1 = document.createElement("td");
          td1.textContent = r.strategy_tag || "—";
          var td2 = document.createElement("td");
          td2.className = "num mono";
          td2.textContent = String(r.trades || 0);
          var td3 = document.createElement("td");
          td3.className = "num mono";
          td3.textContent = pct(r.win_rate_pct, 1);
          tr.appendChild(td1); tr.appendChild(td2); tr.appendChild(td3);
          tbody.appendChild(tr);
        });
        card.appendChild(table);
        wrap.appendChild(card);
      }

      renderInto(el0, wrap);
    });
  }

  bindHistoryFilters();

  /* --- экспорты для других модулей --- */
  Object.assign(J, {
    menuTradesOverview: menuTradesOverview,
    menuTradeHistory: menuTradeHistory,
    menuStats: menuStats,
    bindNewTrade: bindNewTrade,
    _fmtDate: _fmtDate,
    fmtDateTime: fmtDateTime,
  });
})(window.JARVIS);
