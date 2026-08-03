
(function () {
  "use strict";

  var SESSION_ID = (function () {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return "s-" + Math.random().toString(36).slice(2) + Date.now().toString(36);
  })();

  var pttBtn = document.getElementById("ptt");
  var statusEl = document.getElementById("ptt-status");
  var userMsg = document.getElementById("user-msg");
  var userText = document.getElementById("user-text");
  var answerEl = document.getElementById("answer");
  var errorEl = document.getElementById("error");
  var toolsEl = document.getElementById("tools");
  var textInput = document.getElementById("text-input");
  var textSend = document.getElementById("text-send");

  var mediaRecorder = null;
  var chunks = [];
  var busy = false;
  var isRecording = false;
  var audioEl = null;
  var currentRequestController = null;

  // ---------------------------------------------------------------- recording

  function _stopPlayback() {
    if (audioEl) { audioEl.pause(); audioEl = null; }
    _stopPulse();
  }

  function startRecording() {
    // Если уже идёт обработка предыдущего запроса — прерываем его,
    // чтобы пользователь мог начать новую запись немедленно.
    if (currentRequestController) {
      currentRequestController.abort();
      currentRequestController = null;
      busy = false;
    }
    _stopPlayback();
    // Плавно скроллимся к кнопке JARVIS — пользователь видит, что запись началась.
    pttBtn.scrollIntoView({ behavior: "smooth", block: "center" });
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      chunks = [];
      mediaRecorder = new MediaRecorder(stream, { mimeType: "audio/webm" });
      mediaRecorder.ondataavailable = function (e) {
        if (e.data && e.data.size) chunks.push(e.data);
      };
      mediaRecorder.onstop = function () {
        stream.getTracks().forEach(function (t) { t.stop(); });
        isRecording = false;
        var blob = new Blob(chunks, { type: mediaRecorder.mimeType || "audio/webm" });
        sendVoice(blob, null);
      };
      mediaRecorder.start();
      isRecording = true;
      setStatus("Говорите…", "recording");
      pttBtn.classList.add("recording");
    }).catch(function () {
      showError("Нет доступа к микрофону. Разрешите доступ или используйте текстовый ввод.");
    });
  }

  function stopRecording() {
    if (mediaRecorder && mediaRecorder.state !== "inactive") {
      mediaRecorder.stop();
      pttBtn.classList.remove("recording");
    }
  }

  pttBtn.addEventListener("mousedown", startRecording);
  pttBtn.addEventListener("mouseup", stopRecording);
  pttBtn.addEventListener("mouseleave", stopRecording);
  pttBtn.addEventListener("touchstart", function (e) { e.preventDefault(); startRecording(); }, { passive: false });
  pttBtn.addEventListener("touchend", function (e) { e.preventDefault(); stopRecording(); }, { passive: false });

  // --- Push-to-talk на клавише End (в дополнение к мыши) ---
  // Обработчики на window — не блокируются фокусом на других элементах.
  window.addEventListener("keydown", function (e) {
    if (e.code === "End" && !isRecording) {
      e.preventDefault(); // блокируем нативный scroll-to-bottom
      startRecording();
    }
  });
  window.addEventListener("keyup", function (e) {
    if (e.code === "End" && isRecording) {
      stopRecording();
    }
  });

  // ------------------------------------------------------------------ send

  function sendVoice(blob, text) {
    if (busy) return;
    busy = true;
    setStatus("Слушаю…", "listening");
    clearOld();

    // AbortController для прерывания запроса при новом нажатии на круг.
    if (currentRequestController) {
      currentRequestController.abort();
    }
    var controller = new AbortController();
    currentRequestController = controller;

    var fd = new FormData();
    if (blob) fd.append("audio", blob, "voice.webm");
    if (text) fd.append("text", text);
    fd.append("session_id", SESSION_ID);

    fetch("/api/voice", { method: "POST", body: fd, signal: controller.signal })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        // Если запрос был прерван пользователем — тихо выходим.
        if (controller.signal.aborted) return;
        busy = false;
        currentRequestController = null;
        var d = res.d;
        if (!res.ok || d.error) {
          showError(d.error || ("Ошибка сервера: " + (res.statusText || res.status)));
          setStatus("Готов. Зажмите кнопку и говорите");
          return;
        }
        render(d);
        if (d.audio_b64) playAudio(d);
        else if (d.answer) setStatus("Готов. Зажмите кнопку и говорите");
      })
      .catch(function (err) {
        // AbortError — пользователь прервал запрос, ничего не показываем.
        if (err.name === "AbortError") {
          busy = false;
          currentRequestController = null;
          return;
        }
        busy = false;
        currentRequestController = null;
        showError("Не удалось связаться с сервером.");
        setStatus("Готов. Зажмите кнопку и говорите");
      });
  }

  function clearOld() {
    _stopPlayback();
    userMsg.style.display = "none";
    answerEl.style.display = "none";
    answerEl.innerHTML = "";
    answerEl.classList.remove("text-mode");
    errorEl.style.display = "none";
    toolsEl.innerHTML = "";
  }

  // ------------------------------------------------------------- markdown

  function renderMarkdown(src) {
    if (window.marked && typeof window.marked.parse === "function") {
      return window.marked.parse(src);
    }
    return null;
  }

  // Ответы модели — это данные, а не код: убираем script/iframe/style и любые
  // on* / javascript: атрибуты, прежде чем вставить HTML в документ.
  function sanitizeHtml(html) {
    var doc = new DOMParser().parseFromString(html, "text/html");
    var strip = function (node) {
      Array.prototype.slice.call(node.childNodes || []).forEach(function (ch) {
        if (ch.nodeType === 1) {
          var tag = ch.tagName.toLowerCase();
          if (tag === "script" || tag === "style" || tag === "iframe" ||
              tag === "object" || tag === "embed" || tag === "link") {
            ch.remove(); return;
          }
          Array.prototype.slice.call(ch.attributes || []).forEach(function (a) {
            var aName = a.name.toLowerCase();
            var val = (a.value || "").trim().toLowerCase();
            if (aName.indexOf("on") === 0 ||
                ((aName === "href" || aName === "src") && val.indexOf("javascript:") === 0)) {
              ch.removeAttribute(a.name);
            }
          });
        }
        strip(ch);
      });
    };
    strip(doc.body);
    return doc.body.innerHTML;
  }

  function render(d) {
    userText.textContent = d.transcript || "";
    userMsg.style.display = d.transcript ? "block" : "none";

    if (d.answer) {
      var md = renderMarkdown(d.answer);
      if (md !== null) {
        answerEl.innerHTML = sanitizeHtml(md);
      } else {
        // Нет markdown-парсера — показываем как чистый текст, без HTML.
        answerEl.textContent = d.answer;
      }
      answerEl.classList.add("text-mode");
      answerEl.style.display = "block";
    }
    if (d.pending_confirmation) {
      // JARVIS ждёт подтверждения сделки — даём кнопку для голоса-без-микрофона
      var c = document.createElement("div");
      c.style.cssText = "margin-top:10px;";
      var b = document.createElement("button");
      b.textContent = "Да, подтверждаю";
      b.style.cssText = "background:var(--green); color:#000; border:none; border-radius:8px; padding:8px 14px; font-weight:600; cursor:pointer;";
      b.addEventListener("click", function () { sendVoice(null, "подтверждаю"); });
      c.appendChild(b);
      answerEl.appendChild(c);
    }

    (d.tool_results || []).forEach(function (tr) {
      toolsEl.appendChild(renderToolCard(tr.name, tr.data));
    });

    if (d.similar_situations_images && d.similar_situations_images.length) {
      renderSimilarImages(d.similar_situations_images, d.tool_results).forEach(function (card) {
        toolsEl.appendChild(card);
      });
    }

    if (d.chart_b64) {
      toolsEl.appendChild(renderPriceChart(d.chart_b64));
    }

    // Автоскролл к низу нового контента — пользователь видит конец ответа.
    // Не конфликтует со скроллом к PTT: этот scroll срабатывает один раз
    // при рендере, а scroll к PTT — только при начале записи (следующий клик).
    var lastChild = toolsEl.lastElementChild || answerEl;
    if (lastChild && lastChild.scrollIntoView) {
      lastChild.scrollIntoView({ behavior: "smooth", block: "end" });
    }
  }

  function renderPriceChart(b64) {
    var card = document.createElement("div");
    card.className = "card";
    var h = document.createElement("h3");
    h.textContent = "📈 График";
    card.appendChild(h);
    var body = document.createElement("div");
    body.className = "body";
    var im = document.createElement("img");
    im.src = "data:image/png;base64," + b64;
    im.style.cssText = "width:100%; border-radius:6px; border:1px solid var(--border);";
    im.alt = "График цены";
    body.appendChild(im);
    card.appendChild(body);
    return card;
  }

  // ----------------------------------------------- hidden audio + PTT pulse

  var audioCtx = null;
  var analyser = null;
  var pulseRAF = null;
  var pulseFallbackTimer = null;

  function _startPulse() {
    if (!audioCtx || !analyser) return;
    pttBtn.classList.add("speaking");
    var data = new Uint8Array(analyser.frequencyBinCount);
    var _tick = function () {
      if (!analyser || !pttBtn.classList.contains("speaking")) return;
      analyser.getByteFrequencyData(data);
      var sum = 0, n = data.length;
      for (var i = 0; i < n; i++) sum += data[i];
      var avg = sum / n; // 0–255
      var scale = 1 + (avg / 255) * 0.15;
      var glow = (avg / 255) * 0.9;
      pttBtn.style.setProperty("--pulse-scale", scale);
      pttBtn.style.setProperty("--glow-intensity", glow);
      pulseRAF = requestAnimationFrame(_tick);
    };
    pulseRAF = requestAnimationFrame(_tick);
  }

  function _stopPulse() {
    if (pulseRAF) { cancelAnimationFrame(pulseRAF); pulseRAF = null; }
    if (pulseFallbackTimer) { clearTimeout(pulseFallbackTimer); pulseFallbackTimer = null; }
    pttBtn.classList.remove("speaking");
    pttBtn.style.animation = "";
    pttBtn.style.removeProperty("--pulse-scale");
    pttBtn.style.removeProperty("--glow-intensity");
    if (audioCtx) {
      try { audioCtx.close(); } catch (e) {}
      audioCtx = null; analyser = null;
    }
  }

  function _startFallbackPulse(durationSec) {
    pttBtn.classList.add("speaking");
    pttBtn.style.animation = "speak-pulse 0.6s ease-in-out infinite";
    pulseFallbackTimer = setTimeout(_stopPulse, Math.max(0, durationSec - 0.2) * 1000);
  }

  function playAudio(d) {
    // Не вызываем clearOld() — ответ уже отрендерен в render().
    // Только останавливаем предыдущее аудио и сбрасываем пульсацию.
    if (audioEl) { audioEl.pause(); audioEl = null; }
    _stopPulse();
    var src = "data:audio/" + (d.audio_format || "mp3") + ";base64," + d.audio_b64;
    audioEl = document.createElement("audio");
    audioEl.preload = "auto";
    audioEl.src = src;
    answerEl.appendChild(audioEl);
    setStatus("JARVIS говорит…", "speaking");

    audioEl.onended = function () {
      setStatus("Готов. Зажмите кнопку и говорите");
      _stopPulse();
    };

    audioEl.play().then(function () {
      try {
        if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
        if (audioCtx) {
          analyser = audioCtx.createAnalyser();
          analyser.fftSize = 256;
          analyser.smoothingTimeConstant = 0.4;
          var src2 = audioCtx.createMediaElementSource(audioEl);
          src2.connect(analyser).connect(audioCtx.destination);
          _startPulse();
        } else {
          _startFallbackPulse(audioEl.duration || 3);
        }
      } catch (e) {
        _startFallbackPulse(audioEl.duration || 3);
      }
    }).catch(function () {
      // Браузер заблокировал автовоспроизведение — даём явную кнопку.
      setStatus("Готов. Зажмите кнопку и говорите");
      var b = document.createElement("button");
      b.textContent = "▶ Воспроизвести";
      b.style.cssText = "background:var(--accent); color:#000; border:none; border-radius:8px; padding:8px 14px; font-weight:600; cursor:pointer; margin-top:8px;";
      b.addEventListener("click", function () {
        b.remove();
        audioEl.play().catch(function () {});
      });
      answerEl.appendChild(b);
    });
  }

  // ----------------------------------------------------------- tool rendering

  function renderToolCard(name, data) {
    var card = document.createElement("div");
    card.className = "card";
    var h = document.createElement("h3");
    h.textContent = name;
    card.appendChild(h);
    var body = document.createElement("div");
    body.className = "body";

    try {
      if (name === "get_portfolio") renderPortfolio(body, data);
      else if (name === "get_trade_stats") renderTradeStats(body, data);
      else if (name === "get_news_analysis") renderNews(body, data);
      else if (name === "get_asset_report") renderAssetReport(body, data);
      else if (name === "get_sentiment") renderSentiment(body, data);
      else if (name === "propose_new_trade") renderTradeProposal(body, data);
      else if (name === "get_similar_situations") renderSimilarSituations(body, data);
      else renderGeneric(body, data);
    } catch (e) {
      renderGeneric(body, data);
    }
    card.appendChild(body);
    return card;
  }

  function pct(v, digits) {
    if (v === null || v === undefined) return "—";
    return (v >= 0 ? "+" : "") + v.toFixed(digits === undefined ? 2 : digits) + "%";
  }
  function money(v) { return (v === null || v === undefined) ? "—" : Number(v).toFixed(2); }
  function cls(v) { return v > 0 ? "pos" : (v < 0 ? "neg" : ""); }

  function kv(body, k, v, valueClass) {
    var row = document.createElement("div");
    row.className = "kv";
    row.innerHTML = '<span class="k"></span><span class="v"></span>';
    row.children[0].textContent = k;
    row.children[1].textContent = v;
    if (valueClass) row.children[1].className = "v " + valueClass;
    body.appendChild(row);
  }

  function renderPortfolio(body, data) {
    var p = data.portfolio || {}, b = data.balance || {}, m = data.mentor || {};
    kv(body, "Сделок", p.total_trades || 0);
    kv(body, "Win-rate", pct(p.win_rate_pct, 1));
    kv(body, "Средний результат", pct(p.avg_result_pct), cls(p.avg_result_pct));
    kv(body, "Лучшая сделка", pct(p.best_trade_pct), cls(p.best_trade_pct));
    kv(body, "Худшая сделка", pct(p.worst_trade_pct), cls(p.worst_trade_pct));
    kv(body, "Max просадка", pct(p.max_drawdown_pct), "neg");
    if (p.best_strategy_tag) kv(body, "Лучшая стратегия", p.best_strategy_tag);
    if (p.note) kv(body, "Заметка", p.note);
    if (b.current_balance !== undefined) kv(body, "Баланс", money(b.current_balance));
    if (b.today_pnl !== undefined) kv(body, "Сегодня", pct(b.today_pnl), cls(b.today_pnl));
    if (b.week_pnl !== undefined) kv(body, "Неделя", pct(b.week_pnl), cls(b.week_pnl));
    if (m.trades_today !== undefined) kv(body, "Сделок сегодня", m.trades_today);
  }

  function renderTradeStats(body, data) {
    var o = data.overall || {};
    kv(body, "Всего сделок", o.total_trades || 0);
    kv(body, "Win-rate", pct(o.win_rate_pct, 1));
    kv(body, "Чистый результат", pct(o.net_profit_pct), cls(o.net_profit_pct));
    kv(body, "Средний RR", o.avg_rr === null || o.avg_rr === undefined ? "—" : o.avg_rr.toFixed(2));
    if (o.current_streak) kv(body, "Серия", o.current_streak);

    var bs = data.by_strategy || {}, wr = bs.win_rate || [], rr = bs.avg_rr || [];
    if (wr.length) {
      var t = document.createElement("table");
      t.innerHTML = "<thead><tr><th>Стратегия</th><th class='num'>Сделок</th><th class='num'>Win-rate</th></tr></thead><tbody></tbody>";
      wr.forEach(function (r) {
        var tr = document.createElement("tr");
        tr.innerHTML = "<td></td><td class='num'></td><td class='num'></td>";
        tr.children[0].textContent = r.strategy_tag || "—";
        tr.children[1].textContent = r.trades || 0;
        tr.children[2].textContent = pct(r.win_rate_pct, 1);
        tr.children[2].className = "num " + cls(r.win_rate_pct - 50);
        t.querySelector("tbody").appendChild(tr);
      });
      body.appendChild(t);
    }
    var dd = data.drawdown || {};
    if (dd.max_drawdown_pct !== undefined) kv(body, "Max просадка", pct(dd.max_drawdown_pct), "neg");
  }

  function renderNews(body, data) {
    if (data.empty) { body.innerHTML = '<span class="muted">' + (data.message || "Новостей за период нет.") + "</span>"; return; }
    var rep = data.report || {};
    if (rep.direction) {
      var d = document.createElement("div");
      d.style.marginBottom = "8px";
      var badge = document.createElement("span");
      badge.className = "badge " + String(rep.direction).toLowerCase();
      badge.textContent = rep.direction === "NEUTRAL" ? "Нейтрально" : (rep.direction === "UP" ? "Бычий фон" : "Медвежий фон");
      d.appendChild(badge);
      if (rep.confidence !== undefined) {
        var span = document.createElement("span");
        span.className = "muted";
        span.textContent = "  ·  уверенность " + rep.confidence + "%";
        d.appendChild(span);
      }
      body.appendChild(d);
    }
    if (rep.reasoning) {
      var r = document.createElement("p");
      r.style.marginBottom = "8px";
      r.textContent = rep.reasoning;
      body.appendChild(r);
    }
    (rep.news_summary || []).forEach(function (s) {
      var ul = document.createElement("ul"); ul.className = "dots";
      var li = document.createElement("li"); li.textContent = s;
      ul.appendChild(li); body.appendChild(ul);
    });
    (data.selected_news || []).slice(0, 6).forEach(function (n) {
      var li = document.createElement("div");
      li.style.cssText = "font-size:13px; margin-top:6px;";
      var sev = document.createElement("span");
      sev.className = "pill " + ((n.severity || "low").toLowerCase());
      sev.textContent = n.severity || "—";
      li.appendChild(sev);
      var span = document.createElement("span");
      span.textContent = n.title || "";
      li.appendChild(span);
      body.appendChild(li);
    });
  }

  function renderAssetReport(body, data) {
    if (data.empty) { body.innerHTML = '<span class="muted">' + (data.message || "Нет данных.") + "</span>"; return; }
    var top = document.createElement("div");
    top.style.marginBottom = "8px";
    var pill = document.createElement("span");
    pill.className = "pill " + String(data.recommendation || "").toLowerCase();
    pill.textContent = data.recommendation || "—";
    top.appendChild(pill);
    var d = document.createElement("span");
    d.className = "muted";
    d.textContent = " · " + (data.ticker || "") + " · " + String(data.direction || "") + " · conf " + (data.confidence !== undefined ? data.confidence + "%" : "—") + " · риск " + (data.risk_level || "—");
    top.appendChild(d);
    body.appendChild(top);
    if (data.reasoning) {
      var r = document.createElement("p");
      r.style.marginBottom = "8px";
      r.textContent = data.reasoning;
      body.appendChild(r);
    }
    (data.news_summary || []).forEach(function (s) {
      var ul = document.createElement("ul"); ul.className = "dots";
      var li = document.createElement("li"); li.textContent = s;
      ul.appendChild(li); body.appendChild(ul);
    });
  }

  function renderSentiment(body, data) {
    var badge = document.createElement("span");
    badge.className = "badge " + String(data.sentiment || "").toLowerCase();
    badge.textContent = data.sentiment || "—";
    body.appendChild(badge);
    var bar = document.createElement("div");
    bar.style.cssText = "display:flex; height:10px; border-radius:5px; overflow:hidden; margin:10px 0; background:var(--border);";
    bar.innerHTML = "<div style='width:" + (data.bullish_pct||0) + "%; background:var(--green);'></div>" +
                    "<div style='width:" + (data.bearish_pct||0) + "%; background:var(--red);'></div>";
    body.appendChild(bar);
    kv(body, "Bullish", (data.bullish_pct||0).toFixed(0) + "%", "pos");
    kv(body, "Bearish", (data.bearish_pct||0).toFixed(0) + "%", "neg");
    kv(body, "Neutral", (data.neutral_pct||0).toFixed(0) + "%");
    kv(body, "По сигналам", data.based_on_signals || 0);
  }

  function renderTradeProposal(body, data) {
    if (data.status === "need_more_info") {
      body.innerHTML = '<span class="muted">' + (data.message || "") + "</span>";
      return;
    }
    if (data.status === "stale") {
      body.innerHTML = '<span class="muted">' + (data.message || "Заявка устарела.") + "</span>";
      return;
    }
    var prev = data.preview || (data.trade || {});
    var p = document.createElement("div");
    p.style.marginBottom = "8px";
    var pill = document.createElement("span");
    pill.className = "pill " + String(prev.direction || "").toLowerCase();
    pill.textContent = (prev.direction || "") + " " + (prev.asset || "");
    p.appendChild(pill);
    body.appendChild(p);
    kv(body, "Вход", prev.entry_price);
    if (prev.stop_loss) kv(body, "Стоп", prev.stop_loss);
    if (prev.take_profit) kv(body, "Тейк", prev.take_profit);
    if (prev.lot_size) kv(body, "Лот", prev.lot_size);
    if (prev.strategy_tag) kv(body, "Стратегия", prev.strategy_tag);
    if (prev.reason) kv(body, "Причина", prev.reason);
    var note = document.createElement("p");
    note.className = "muted";
    note.style.marginTop = "8px";
    note.textContent = data.status === "created"
      ? ("Сделка №" + (data.trade && data.trade.id) + " создана.")
      : "Ожидает вашего подтверждения.";
    body.appendChild(note);
  }

  function renderSimilarSituations(body, data) {
    if (data.status === "insufficient_history") {
      body.innerHTML = '<span class="muted">Пока недостаточно данных в истории (нужно минимум ' +
        (data.min_required || 5) + " завершённых ситуаций, сейчас " +
        (data.count || 0) + ").</span>";
      return;
    }
    if (data.status === "no_results") {
      body.innerHTML = '<span class="muted">' + (data.message || "Похожих ситуаций не найдено.") + "</span>";
      return;
    }
    if (data.status === "need_description") {
      body.innerHTML = '<span class="muted">' + (data.message || "Опишите ситуацию словами.") + "</span>";
      return;
    }
    (data.situations || []).forEach(function (s) {
      var card = document.createElement("div");
      card.style.cssText = "border-bottom:1px solid var(--border); padding:8px 0;";
      var h = document.createElement("div");
      h.style.cssText = "display:flex; align-items:center; gap:8px; margin-bottom:4px;";
      var date = document.createElement("span");
      date.className = "muted";
      date.textContent = s.date || "—";
      h.appendChild(date);
      if (s.direction) {
        var pill = document.createElement("span");
        pill.className = "pill " + String(s.direction).toLowerCase();
        pill.textContent = s.direction;
        h.appendChild(pill);
      }
      if (s.has_screenshot) {
        var cam = document.createElement("span");
        cam.textContent = "📷";
        cam.title = "Есть сохранённый скриншот";
        h.appendChild(cam);
      }
      card.appendChild(h);
      if (s.outcome) {
        var out = document.createElement("div");
        var outCls = "";
        if (typeof s.result_pct === "number") outCls = cls(s.result_pct);
        else if (s.was_correct === true) outCls = "pos";
        else if (s.was_correct === false) outCls = "neg";
        out.className = outCls || "muted";
        out.textContent = s.outcome;
        card.appendChild(out);
      }
      if (s.similarity_reason) {
        var why = document.createElement("div");
        why.className = "muted";
        why.textContent = "💡 " + s.similarity_reason;
        card.appendChild(why);
      }
      if (s.notes) {
        var n = document.createElement("div");
        n.className = "muted";
        n.textContent = "📌 " + s.notes;
        card.appendChild(n);
      }
      body.appendChild(card);
    });
  }

  function renderSimilarImages(list, toolResults) {
    var situations = null;
    (toolResults || []).forEach(function (tr) {
      if (tr.name === "get_similar_situations" && tr.data && tr.data.situations) {
        situations = tr.data.situations;
      }
    });
    return (list || []).map(function (img) {
      var card = document.createElement("div");
      card.className = "card";
      var h = document.createElement("h3");
      h.textContent = "📷 Скриншот — " + (img.date || "—");
      card.appendChild(h);
      var body = document.createElement("div");
      body.className = "body";
      var im = document.createElement("img");
      im.src = "data:image/jpeg;base64," + img.image_b64;
      im.style.cssText = "width:100%; border-radius:6px; margin-bottom:8px; border:1px solid var(--border);";
      body.appendChild(im);
      var s = situations && situations[img.index];
      if (s && (s.direction || s.outcome)) {
        var line = document.createElement("div");
        line.textContent = (s.direction || "") + (s.direction && s.outcome ? " · " : "") + (s.outcome || "");
        if (typeof s.result_pct === "number") line.className = cls(s.result_pct);
        else line.className = "muted";
        body.appendChild(line);
      }
      card.appendChild(body);
      return card;
    });
  }

  function renderGeneric(body, data) {
    if (data && data.status === "unknown_asset") {
      body.innerHTML = '<span class="muted">' + (data.message || "") + "</span>";
      return;
    }
    if (data && data.status === "tool_error") {
      body.innerHTML = '<span class="muted">' + (data.message || "") + "</span>";
      return;
    }
    body.textContent = JSON.stringify(data, null, 2);
    body.style.cssText = "font-family:ui-monospace,Consolas,monospace; font-size:12px; white-space:pre-wrap; color:var(--muted);";
  }

  // ---------------------------------------------------------------- helpers

  function setStatus(text, state) {
    statusEl.textContent = text;
    statusEl.className = "ptt-status" + (state ? " " + state : "");
  }
  function showError(msg) {
    errorEl.textContent = msg;
    errorEl.style.display = "block";
  }

  function sendText() {
    var t = textInput.value.trim();
    if (!t || busy) return;
    textInput.value = "";
    sendVoice(null, t);
  }
  textSend.addEventListener("click", sendText);
  textInput.addEventListener("keydown", function (e) { if (e.key === "Enter") sendText(); });
})();
