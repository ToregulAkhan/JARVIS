/* ============================================================
 * js/voice.js
 * Голосовой PTT, запись с микрофона, отправка на /api/voice, отрисовка
ответа ассистента (render*), рендер tool-карточек, статусы.
 * ============================================================
 * Модуль Фазы 1: выделен из jarvis.html без изменения поведения.
 * Паттерн: (function (J) { ... })(window.JARVIS); импорты —
 * алиасы из J, экспорты — Object.assign(J, {...}).
 */
(function (J) {
  "use strict";

  /* --- импорты из других модулей --- */
  var formatStreak = J.formatStreak;
  var pct = J.pct;
  var money = J.money;
  var cls = J.cls;

  /* ===== тело модуля (перенесено 1:1 из jarvis.html) ===== */



  var SESSION_ID = (function () {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return "s-" + Math.random().toString(36).slice(2) + Date.now().toString(36);
  })();



  var pttBtn = document.getElementById("ptt");

  var statusEl = document.getElementById("ptt-status");

  var orbWrap = document.getElementById("jw-orb-wrap");

  var jwBody = document.getElementById("jw-body");

  var userMsg = document.getElementById("user-msg");

  var userText = document.getElementById("user-text");

  var answerEl = document.getElementById("answer");

  var errorEl = document.getElementById("error");

  var toolsEl = document.getElementById("tools");

  var textInput = document.getElementById("text-input");

  var textSend = document.getElementById("text-send");

  var attachBtn = document.getElementById("jw-attach-btn");

  var attachFile = document.getElementById("jw-attach-file");



  // Орб микрофона: по центру, пока говоришь или ответа ещё нет;
  // сжимается в правый верхний угол тела, как только показан ответ.
  function setOrbCenter(center) {
    if (!orbWrap) return;
    orbWrap.classList.toggle("orb-center", center);
    orbWrap.classList.toggle("orb-corner", !center);
  }

  function markHasContent() {
    if (jwBody) jwBody.classList.add("has-content");
  }



  var mediaRecorder = null;

  var chunks = [];

  var busy = false;

  var isRecording = false;

  var audioEl = null;

  var currentRequestController = null;

  // Время начала записи и флаг "отменить отправку" (короткое касание < 3с).

  var recordingStartTime = 0;

  var discardRecording = false;



  // ---------------------------------------------------------------- recording



  function _stopPlayback() {
    if (audioEl) { audioEl.pause(); audioEl = null; }
    _stopPulse();
  }



  function startRecording() {
    hideError();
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
    recordingStartTime = Date.now();
    discardRecording = false;
    maxVolumeDuringRecording = 0;
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      chunks = [];
      mediaRecorder = new MediaRecorder(stream, { mimeType: "audio/webm" });

      // Подключаем AnalyserNode к микрофонному потоку для измерения громкости.
      // Используем тот же audioCtx, что и для пульсации (если ещё не создан).
      // ВАЖНО: НЕ подключаем к destination — иначе микрофон летит в динамики
      // в реальном времени, создавая эхо (обратную связь). Для getByteFrequencyData
      // достаточно цепочки source → analyser, выход не нужен.
      if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      if (audioCtx) {
        audioSource = audioCtx.createMediaStreamSource(stream);
        recordAnalyser = audioCtx.createAnalyser();
        recordAnalyser.fftSize = 256;
        recordAnalyser.smoothingTimeConstant = 0.4;
        audioSource.connect(recordAnalyser);

        // Цикл сбора громкости каждые ~100мс через requestAnimationFrame.
        var volumeData = new Uint8Array(recordAnalyser.frequencyBinCount);
        var _tickVolume = function () {
          if (!recordAnalyser || !isRecording) return;
          recordAnalyser.getByteFrequencyData(volumeData);
          var sum = 0, n = volumeData.length;
          for (var i = 0; i < n; i++) sum += volumeData[i];
          var avg = sum / n;
          if (avg > maxVolumeDuringRecording) maxVolumeDuringRecording = avg;
          recordRAF = requestAnimationFrame(_tickVolume);
        };
        recordRAF = requestAnimationFrame(_tickVolume);
      } else {
        console.log("[silence-detect] AudioContext unavailable, skipping volume tracking");
      }
      mediaRecorder.ondataavailable = function (e) {
        if (e.data && e.data.size) chunks.push(e.data);
      };
      mediaRecorder.onstop = function () {
        stream.getTracks().forEach(function (t) { t.stop(); });
        isRecording = false;
        // Останавливаем цикл сбора громкости во время записи.
        if (recordRAF) { cancelAnimationFrame(recordRAF); recordRAF = null; }
        if (recordAnalyser && audioSource) {
          try { audioSource.disconnect(); } catch (e) {}
          try { recordAnalyser.disconnect(); } catch (e) {}
        }
        recordAnalyser = null;
        audioSource = null;
        // Короткое случайное касание — отменяем без сетевого запроса.
        if (discardRecording) return;
        var blob = new Blob(chunks, { type: mediaRecorder.mimeType || "audio/webm" });
        sendVoice(blob, null);
      };
      mediaRecorder.start();
      isRecording = true;
      setStatus("Говорите…", "recording");
      pttBtn.classList.add("recording");
      setOrbCenter(true);
    }).catch(function () {
      showError("Нет доступа к микрофону. Разрешите доступ или используйте текстовый ввод.");
    });
  }



  function resetToIdleState() {
    pttBtn.classList.remove("recording");
    setStatus("Зажмите кнопку и говорите");
    // Если запись отменилась (короткое/тихое нажатие) и ответ уже был
    // показан раньше — орб не должен зависать по центру поверх него.
    if (jwBody && jwBody.classList.contains("has-content")) {
      setOrbCenter(false);
    }
  }



  function stopRecording() {
    if (mediaRecorder && mediaRecorder.state !== "inactive") {
      // Запись короче 3 секунд — случайное касание/опечатка, тихо отменяем.
      var duration = (Date.now() - recordingStartTime) / 1000;
      if (duration < 3) {
        console.log("[silence-detect] Discarded: recording too short (" + duration.toFixed(1) + "s < 3s)");
        discardRecording = true;
      }
      // ДОПОЛНИТЕЛЬНАЯ проверка: если за всю запись максимальная громкость
      // оказалась ниже порога — это тишина, запрос не отправляем вообще
      // (не тратим даже на STT-вызов). Это покрывает случай "держал долго,
      // но молчал".
      if (!discardRecording && maxVolumeDuringRecording < SILENCE_VOLUME_THRESHOLD) {
        console.log("[silence-detect] Discarded: silence detected " +
                    "(maxVolume=" + maxVolumeDuringRecording.toFixed(1) +
                    " < threshold=" + SILENCE_VOLUME_THRESHOLD + ")");
        discardRecording = true;
      }
      mediaRecorder.stop();
      resetToIdleState();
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
    // Середина панели снова пустая (готовимся к новому запросу) — орб должен
    // вернуться в центр и увеличиться, как в самом начале, а не оставаться
    // маленьким в углу от предыдущего ответа.
    setOrbCenter(true);
    if (jwBody) jwBody.classList.remove("has-content");
  }



  // ------------------------------------------------------------- markdown



  function renderMarkdown(src) {
    if (window.marked && typeof window.marked.parse === "function") {
      return window.marked.parse(src);
    }
    return null;
  }

  // markdown для меню-ответов: переносы строк важны (trade history, portfolio).

  function renderMenuMarkdown(src) {
    if (window.marked && typeof window.marked.parse === "function") {
      return window.marked.parse(src, { breaks: true, gfm: true });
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

    if (d.transcript || d.answer) {
      setOrbCenter(false);
      markHasContent();
    }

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
    // Скроллим КОНТЕЙНЕР (не последнюю карточку): у #tools/.answer есть
    // padding-bottom, поэтому последний блок остаётся с «воздухом» снизу,
    // а не прилипает к нижней кромке экрана.
    var scrollTarget = toolsEl.lastElementChild ? toolsEl : answerEl;
    if (scrollTarget && scrollTarget.scrollIntoView) {
      scrollTarget.scrollIntoView({ behavior: "smooth", block: "nearest" });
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



  // --- Выявление тишины во время записи (до отправки на STT) ---

  // Whisper на тишине выдаёт "галлюцинации" — связные фразы из-за обучения

  // на субтитрах YouTube. Ловим тишину по громкости ПРЯМО на клиенте,

  // чтобы не тратить даже на STT-вызов.

  var audioSource = null;

  var recordAnalyser = null;

  var recordRAF = null;

  var maxVolumeDuringRecording = 0;

  // Порог: если максимальная средняя громкость за всю запись ниже этого

  // значения (0–255) — считаем, что речь не была, запрос не отправляем.

  // Подбирается эмпирически: тихая реча обычно >30, тишина/фон ~5-10.

  var SILENCE_VOLUME_THRESHOLD = 18;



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
    if (o.current_streak) {
      var stKv = formatStreak(o.current_streak);
      kv(body, "Серия", stKv.text, stKv.cls);
    }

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



  // Секция «заголовок + маркированный список» (main_reasons / позитив / негатив).

  function bullets(body, label, items) {
    items = items || [];
    if (label) {
      var h = document.createElement("div");
      h.style.cssText = "font-weight:600; margin:10px 0 4px;";
      h.textContent = label;
      body.appendChild(h);
    }
    if (!items.length) {
      var empty = document.createElement("div");
      empty.className = "muted";
      empty.textContent = "• —";
      body.appendChild(empty);
      return;
    }
    var ul = document.createElement("ul");
    ul.className = "dots";
    items.forEach(function (s) {
      var li = document.createElement("li");
      li.textContent = s;
      ul.appendChild(li);
    });
    body.appendChild(ul);
  }



  // PeriodReport (app/ai_schemas.py): sentiment / main_reasons / positive_factors

  // / negative_factors / general_analysis. Полей direction/confidence/reasoning/

  // news_summary в этом отчёте НЕТ — они у AssetReport.

  function renderNews(body, data) {
    if (data.empty) { body.innerHTML = '<span class="muted">' + (data.message || "Новостей за период нет.") + "</span>"; return; }
    var rep = data.report || {};

    // Бейдж настроения — как в format_news_period_report(): эмодзи + русская подпись.
    var sentiment = String(rep.sentiment || "NEUTRAL").toUpperCase();
    var sentimentIcon = { BULLISH: "🟢", NEUTRAL: "🟡", BEARISH: "🔴" }[sentiment] || "🟡";
    var sentimentLabel = { BULLISH: "Бычье", NEUTRAL: "Нейтральное", BEARISH: "Медвежье" }[sentiment] || "Нейтральное";
    var d = document.createElement("div");
    d.style.marginBottom = "8px";
    var badge = document.createElement("span");
    badge.className = "badge " + sentiment.toLowerCase();
    badge.textContent = sentimentIcon + " " + sentimentLabel;
    d.appendChild(badge);
    body.appendChild(d);

    bullets(body, "📌 Основные причины", rep.main_reasons);
    bullets(body, "🟢 Позитивные факторы", rep.positive_factors);
    bullets(body, "🔴 Негативные факторы", rep.negative_factors);

    if (rep.general_analysis) {
      var h = document.createElement("div");
      h.style.cssText = "font-weight:600; margin:10px 0 4px;";
      h.textContent = "🧠 Общий анализ новостей";
      body.appendChild(h);
      var p = document.createElement("p");
      p.style.marginBottom = "8px";
      p.textContent = rep.general_analysis;
      body.appendChild(p);
    }

    (data.selected_news || []).slice(0, 6).forEach(function (n) {
      var li = document.createElement("div");
      li.style.cssText = "font-size:13px; margin-top:6px;";
      var sev = document.createElement("span");
      sev.className = "pill " + String(n.severity || "MEDIUM").toLowerCase();
      sev.textContent = n.severity || "—";
      li.appendChild(sev);
      var span = document.createElement("span");
      span.textContent = n.translated_title || n.title || "";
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
    if (data.status === "ai_error") {
      body.innerHTML = '<span class="muted">⚠️ ' + (data.message || "AI-сервис сейчас недоступен. Попробуйте позже.") + "</span>";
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

  function hideError() {
    errorEl.style.display = "none";
  }



  function sendText() {
    if (busy) return;
    if (pendingScreenshotFile) {
      submitPendingScreenshot();
      return;
    }
    var t = textInput.value.trim();
    if (!t) return;
    textInput.value = "";
    sendVoice(null, t);
  }

  textSend.addEventListener("click", sendText);

  textInput.addEventListener("keydown", function (e) { if (e.key === "Enter") sendText(); });

  // Чипы с готовыми вопросами — клик сразу отправляет вопрос тем же путём, что и ручной ввод.
  document.querySelectorAll(".jw-chip").forEach(function (chip) {
    chip.addEventListener("click", function () {
      if (busy) return;
      var q = chip.getAttribute("data-q");
      if (!q) return;
      sendVoice(null, q);
    });
  });

  // Скриншот графика: выбираем файл → показываем чип-превью у поля ввода,
  // но НЕ отправляем сразу. Реальная отправка — только по клику на стрелку
  // (см. sendText()), как и с обычным текстом.
  var pendingScreenshotFile = null;
  var pendingScreenshotChip = null;

  function clearPendingScreenshot() {
    pendingScreenshotFile = null;
    if (pendingScreenshotChip) {
      pendingScreenshotChip.remove();
      pendingScreenshotChip = null;
    }
  }

  function stagePendingScreenshot(file) {
    clearPendingScreenshot();
    pendingScreenshotFile = file;
    pendingScreenshotChip = document.createElement("div");
    pendingScreenshotChip.className = "jw-pending-chip";
    var label = document.createElement("span");
    label.textContent = "📷 " + file.name;
    var removeBtn = document.createElement("button");
    removeBtn.type = "button";
    removeBtn.textContent = "✕";
    removeBtn.title = "Убрать скриншот";
    removeBtn.addEventListener("click", function () { clearPendingScreenshot(); });
    pendingScreenshotChip.appendChild(label);
    pendingScreenshotChip.appendChild(removeBtn);
    var chatForm = document.querySelector("#jarvis-panel .chat-form");
    chatForm.parentNode.insertBefore(pendingScreenshotChip, chatForm);
  }

  function submitPendingScreenshot() {
    var file = pendingScreenshotFile;
    if (!file || busy) return;
    clearPendingScreenshot();

    busy = true;
    clearOld();
    userText.textContent = "📷 Скриншот графика";
    userMsg.style.display = "block";
    setStatus("Анализирую скриншот…");

    var fd = new FormData();
    fd.append("image", file);

    fetch("/api/screenshots/analyze", { method: "POST", body: fd })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        busy = false;
        var d = res.d;
        if (!res.ok || d.status === "ai_error") {
          showError((d && d.message) || "Не удалось распознать скриншот.");
          setStatus("Готов. Зажмите кнопку и говорите");
          return;
        }
        setOrbCenter(false);
        markHasContent();
        toolsEl.appendChild(renderToolCard("Анализ скриншота", d.analysis || {}));
        setStatus("Готов. Зажмите кнопку и говорите");
        var scrollTarget = toolsEl.lastElementChild || answerEl;
        if (scrollTarget && scrollTarget.scrollIntoView) {
          scrollTarget.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
      })
      .catch(function () {
        busy = false;
        showError("Не удалось связаться с сервером.");
        setStatus("Готов. Зажмите кнопку и говорите");
      });
  }

  if (attachBtn && attachFile) {
    attachBtn.addEventListener("click", function () {
      if (busy) return;
      attachFile.click();
    });

    attachFile.addEventListener("change", function () {
      var file = attachFile.files && attachFile.files[0];
      attachFile.value = "";
      if (!file || busy) return;
      stagePendingScreenshot(file);
    });
  }


  function showText(el, text) {
    if (!el) return;
    var md = renderMenuMarkdown(text);
    if (md !== null) el.innerHTML = sanitizeHtml(md);
    else el.textContent = text;
    el.style.display = "block";
    el.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }


  /* --- экспорты для других модулей -- */
  Object.assign(J, {
    pttBtn: pttBtn,
    renderMenuMarkdown: renderMenuMarkdown,
    sanitizeHtml: sanitizeHtml,
    showText: showText,
  });
})(window.JARVIS);