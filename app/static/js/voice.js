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

  var jarvisPanel = document.getElementById("jarvis-panel");

  var jwBody = document.getElementById("jw-body");

  var newChatBtn = document.getElementById("jarvis-new-chat");

  var inlineMicBtn = document.getElementById("jw-inline-mic");

  var chatFeed = document.getElementById("jw-chat-feed");

  var userMsg = document.getElementById("user-msg");

  var userText = document.getElementById("user-text");

  var answerEl = document.getElementById("answer");

  var errorEl = document.getElementById("error");

  var toolsEl = document.getElementById("tools");

  var textInput = document.getElementById("text-input");

  var textSend = document.getElementById("text-send");

  var attachBtn = document.getElementById("jw-attach-btn");

  var attachFile = document.getElementById("jw-attach-file");

  var lastAssistantBubble = null;

  var TOOL_LABELS = {
    get_zone_signal_bot_data: "Сигнальный бот XAUUSD v2",
    get_portfolio: "Портфель и баланс",
    get_trade_stats: "Статистика сделок",
    get_news_analysis: "Анализ новостей",
    get_asset_report: "Отчёт по активу",
    get_sentiment: "Сентимент рынка",
    get_price_chart: "График цены",
    get_similar_situations: "Похожие ситуации",
    propose_new_trade: "Черновик сделки",
  };

  function getToolLabel(name) {
    return TOOL_LABELS[name] || name;
  }

  function scrollFeedToBottom() {
    if (!jwBody) return;
    requestAnimationFrame(function () {
      jwBody.scrollTop = jwBody.scrollHeight;
    });
  }

  function setBusy(state) {
    busy = !!state;
    if (textSend) textSend.disabled = busy;
    document.querySelectorAll("#jarvis-panel .jw-chip, #jarvis-panel .jw-prompt-card").forEach(function (chip) {
      chip.disabled = busy;
    });
  }

  function appendUserBubble(text) {
    setOrbCenter(false);
    markHasContent();
    if (!chatFeed) return null;
    var el = document.createElement("div");
    el.className = "jw-msg jw-msg-user";
    var lbl = document.createElement("div");
    lbl.className = "jw-msg-label";
    lbl.textContent = "Вы";
    var body = document.createElement("div");
    body.className = "jw-msg-body";
    body.textContent = text;
    el.appendChild(lbl);
    el.appendChild(body);
    chatFeed.appendChild(el);
    scrollFeedToBottom();
    return { el: el, body: body };
  }

  function createThinkingStreamBlock(initialStatus) {
    setOrbCenter(false);
    markHasContent();
    var startedAt = Date.now();
    var stepCount = 0;
    var hasReasoning = false;
    var activeRow = null;

    var card = document.createElement("div");
    card.className = "jw-msg jw-msg-thinking";

    var details = document.createElement("details");
    details.className = "jw-think-box";
    details.open = true;

    var summary = document.createElement("summary");
    summary.className = "jw-think-summary";

    var dot = document.createElement("span");
    dot.className = "jw-thinking-dot";

    var title = document.createElement("span");
    title.textContent = "JARVIS думает…";

    var timerEl = document.createElement("span");
    timerEl.className = "jw-think-timer";
    timerEl.textContent = "(0.0 сек)";

    var chevron = document.createElement("span");
    chevron.className = "jw-think-chevron";
    chevron.textContent = "▸";

    summary.appendChild(dot);
    summary.appendChild(title);
    summary.appendChild(timerEl);
    summary.appendChild(chevron);
    details.appendChild(summary);

    var bodyWrap = document.createElement("div");
    bodyWrap.className = "jw-think-body";

    var stepsWrap = document.createElement("div");
    stepsWrap.className = "jw-thinking-steps";
    bodyWrap.appendChild(stepsWrap);

    var reasoningEl = document.createElement("div");
    reasoningEl.className = "jw-think-reasoning";
    bodyWrap.appendChild(reasoningEl);

    details.appendChild(bodyWrap);
    card.appendChild(details);

    if (chatFeed) {
      chatFeed.appendChild(card);
      scrollFeedToBottom();
    }

    function markPreviousDone() {
      if (!activeRow) return;
      activeRow.classList.remove("active");
      activeRow.classList.add("done");
      var baseText = activeRow.getAttribute("data-text") || activeRow.textContent;
      activeRow.textContent = "✓ " + baseText;
      activeRow = null;
    }

    function addStepRow(text) {
      var clean = String(text || "").trim();
      if (!clean) return;
      // Не дублируем подряд одинаковый статус.
      if (activeRow && activeRow.getAttribute("data-text") === clean) return;
      markPreviousDone();
      var row = document.createElement("div");
      row.className = "jw-thinking-step active";
      row.setAttribute("data-text", clean);
      row.textContent = "• " + clean;
      stepsWrap.appendChild(row);
      activeRow = row;
      stepCount += 1;
      scrollFeedToBottom();
    }

    if (initialStatus) {
      addStepRow(initialStatus);
    }

    var stopwatch = setInterval(function () {
      var elapsed = ((Date.now() - startedAt) / 1000).toFixed(1);
      timerEl.textContent = "(" + elapsed + " сек)";
    }, 100);

    function stopClock() {
      if (stopwatch) {
        clearInterval(stopwatch);
        stopwatch = null;
      }
    }

    return {
      el: card,
      stop: stopClock,
      pushStatus: function (text) {
        addStepRow(text);
      },
      pushStep: function (tool, text) {
        addStepRow(text || getToolLabel(tool));
      },
      pushThinking: function (delta) {
        if (!delta) return;
        hasReasoning = true;
        reasoningEl.classList.add("has-text");
        reasoningEl.textContent += (reasoningEl.textContent ? "\n" : "") + delta;
        reasoningEl.scrollTop = reasoningEl.scrollHeight;
        scrollFeedToBottom();
      },
      finishAndCollapse: function () {
        stopClock();
        markPreviousDone();
        var elapsed = ((Date.now() - startedAt) / 1000).toFixed(1);
        if (stepCount === 0 && !hasReasoning) {
          return null;
        }
        details.classList.add("jw-think-collapsed");
        details.open = false;
        title.textContent = "Рассуждение";
        timerEl.textContent = "(" + elapsed + " сек)";
        return details;
      },
      replaceWith: function (node) {
        stopClock();
        if (card.parentNode) card.parentNode.replaceChild(node, card);
        else if (chatFeed) chatFeed.appendChild(node);
        scrollFeedToBottom();
      },
      remove: function () {
        stopClock();
        if (card.parentNode) card.parentNode.removeChild(card);
      },
    };
  }

  function createErrorBubble(msg) {
    var el = document.createElement("div");
    el.className = "jw-msg jw-msg-error";
    var lbl = document.createElement("div");
    lbl.className = "jw-msg-label";
    lbl.textContent = "⚠️ Ошибка";
    var body = document.createElement("div");
    body.className = "jw-msg-body";
    body.textContent = msg || "Произошла ошибка. Попробуйте ещё раз.";
    el.appendChild(lbl);
    el.appendChild(body);
    return el;
  }



  // Орб микрофона: по центру, пока говоришь или ответа ещё нет;
  // сжимается в правый верхний угол тела, как только показан ответ.
  function setOrbCenter(center) {
    if (!orbWrap) return;
    orbWrap.classList.toggle("orb-center", center);
    orbWrap.classList.toggle("orb-corner", !center);
  }

  function markHasContent() {
    if (jwBody) jwBody.classList.add("has-content");
    if (jarvisPanel) jarvisPanel.classList.add("has-content");
  }

  function resetDialogToWelcome() {
    if (currentRequestController) {
      currentRequestController.abort();
      currentRequestController = null;
      setBusy(false);
    }
    _stopPlayback();
    hideError();
    clearPendingScreenshot();
    if (chatFeed) chatFeed.innerHTML = "";
    lastAssistantBubble = null;
    if (jwBody) jwBody.classList.remove("has-content");
    if (jarvisPanel) jarvisPanel.classList.remove("has-content");
    setOrbCenter(true);
    if (statusEl) setStatus("");
    SESSION_ID = (window.crypto && crypto.randomUUID)
      ? crypto.randomUUID()
      : ("s-" + Math.random().toString(36).slice(2) + Date.now().toString(36));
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
      setBusy(false);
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
      pttBtn.classList.add("recording", "listening");
      if (inlineMicBtn) inlineMicBtn.classList.add("recording");
      setOrbCenter(true);
    }).catch(function () {
      showError("Нет доступа к микрофону. Разрешите доступ или используйте текстовый ввод.");
    });
  }



  function resetToIdleState() {
    pttBtn.classList.remove("recording", "listening");
    if (inlineMicBtn) inlineMicBtn.classList.remove("recording");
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

  if (inlineMicBtn) {
    inlineMicBtn.addEventListener("mousedown", startRecording);
    inlineMicBtn.addEventListener("mouseup", stopRecording);
    inlineMicBtn.addEventListener("mouseleave", stopRecording);
    inlineMicBtn.addEventListener("touchstart", function (e) { e.preventDefault(); startRecording(); }, { passive: false });
    inlineMicBtn.addEventListener("touchend", function (e) { e.preventDefault(); stopRecording(); }, { passive: false });
  }

  if (newChatBtn) {
    newChatBtn.addEventListener("click", resetDialogToWelcome);
  }



  // --- Push-to-talk на клавише End (в дополнение к мыши) ---

  // Обработчики на window — не блокируются фокусом на других элементах.

  function isTypingInField(el) {
    if (!el) return false;
    var tag = (el.tagName || "").toUpperCase();
    return tag === "INPUT" || tag === "TEXTAREA" || el.isContentEditable;
  }

  window.addEventListener("keydown", function (e) {
    if (e.code === "End" && !isRecording && !isTypingInField(document.activeElement)) {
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



  function parseSseFrames(rawText, onEvent) {
    var normalized = rawText.replace(/\r\n/g, "\n");
    var parts = normalized.split("\n\n");
    var remainder = parts.pop();
    parts.forEach(function (frame) {
      var dataLines = [];
      frame.split("\n").forEach(function (line) {
        if (line.indexOf("data:") === 0) {
          dataLines.push(line.slice(5).trim());
        }
      });
      if (!dataLines.length) return;
      var payloadStr = dataLines.join("\n");
      if (!payloadStr) return;
      try {
        var ev = JSON.parse(payloadStr);
        if (ev && typeof ev === "object") onEvent(ev);
      } catch (e) {
        // Ignore malformed SSE fragment
      }
    });
    return remainder;
  }

  function sendTextStream(text) {
    if (busy) return;
    setBusy(true);
    _stopPlayback();
    hideError();
    setStatus("Думаю…", "listening");

    appendUserBubble(text);
    var thinking = createThinkingStreamBlock("Анализирую запрос…");

    if (currentRequestController) {
      currentRequestController.abort();
    }
    var controller = new AbortController();
    currentRequestController = controller;

    var fd = new FormData();
    fd.append("text", text);
    fd.append("session_id", SESSION_ID);

    var gotFinal = false;

    function handleStreamEvent(ev) {
      if (controller.signal.aborted) return;
      if (ev.type === "status") {
        thinking.pushStatus(ev.text);
      } else if (ev.type === "step") {
        thinking.pushStep(ev.tool, ev.text);
      } else if (ev.type === "thinking") {
        thinking.pushThinking(ev.delta);
      } else if (ev.type === "final") {
        gotFinal = true;
        var d = ev.payload || {};
        if (d.error) {
          thinking.replaceWith(createErrorBubble(d.error));
        } else {
          var collapsed = thinking.finishAndCollapse();
          render(d, thinking, collapsed);
        }
        setStatus("Готов. Зажмите кнопку и говорите");
      }
    }

    J.authFetch("/api/voice/stream", { method: "POST", body: fd, signal: controller.signal })
      .then(function (r) {
        if (!r.ok) {
          return r.text().then(function (raw) {
            var d = null;
            try { d = raw ? JSON.parse(raw) : null; } catch (e) { d = null; }
            var errMsg = (d && (d.error || d.detail))
              || ("Ошибка сервера" + (r.status ? " (" + r.status + ")" : "") + (r.statusText ? ": " + r.statusText : ""));
            throw new Error(errMsg);
          });
        }
        if (!r.body || typeof r.body.getReader !== "function") {
          return r.text().then(function (fullText) {
            parseSseFrames(fullText + "\n\n", handleStreamEvent);
          });
        }
        var reader = r.body.getReader();
        var decoder = new TextDecoder("utf-8");
        var buffer = "";

        function pump() {
          return reader.read().then(function (chunk) {
            if (chunk.done) {
              buffer += decoder.decode();
              if (buffer.trim()) {
                parseSseFrames(buffer + "\n\n", handleStreamEvent);
              }
              return;
            }
            buffer += decoder.decode(chunk.value, { stream: true });
            buffer = parseSseFrames(buffer, handleStreamEvent);
            return pump();
          });
        }
        return pump();
      })
      .then(function () {
        if (controller.signal.aborted) {
          thinking.remove();
          setBusy(false);
          return;
        }
        setBusy(false);
        currentRequestController = null;
        if (!gotFinal) {
          thinking.replaceWith(createErrorBubble("Поток ответа прервался до завершения. Попробуйте ещё раз."));
          setStatus("Готов. Зажмите кнопку и говорите");
        }
      })
      .catch(function (err) {
        thinking.stop();
        setBusy(false);
        currentRequestController = null;
        if (err && err.name === "AbortError") {
          thinking.remove();
          return;
        }
        var msg = (err && err.message && err.message !== "Failed to fetch")
          ? err.message
          : "Не удалось связаться с сервером. Проверьте подключение и попробуйте ещё раз.";
        thinking.replaceWith(createErrorBubble(msg));
        setStatus("Готов. Зажмите кнопку и говорите");
      });
  }

  function sendVoice(blob, text) {
    if (!blob && text) {
      sendTextStream(text);
      return;
    }
    if (busy) return;
    setBusy(true);
    _stopPlayback();
    hideError();

    setStatus("Слушаю…", "listening");

    var userBubble = appendUserBubble("🎤 Голосовой запрос…");
    var thinking = createThinkingStreamBlock("Распознаю речь и анализирую запрос…");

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

    J.authFetch("/api/voice", { method: "POST", body: fd, signal: controller.signal })
      .then(function (r) {
        return r.text().then(function (raw) {
          var d = null;
          try { d = raw ? JSON.parse(raw) : null; } catch (e) { d = null; }
          return { ok: r.ok, status: r.status, statusText: r.statusText, d: d, raw: raw };
        });
      })
      .then(function (res) {
        // Если запрос был прерван пользователем — тихо убираем карточку ожидания.
        if (controller.signal.aborted) {
          thinking.remove();
          setBusy(false);
          return;
        }
        setBusy(false);
        currentRequestController = null;
        var d = res.d;
        if (!res.ok || !d || d.error) {
          var errMsg = (d && (d.error || d.detail))
            || ("Ошибка сервера" + (res.status ? " (" + res.status + ")" : "") + (res.statusText ? ": " + res.statusText : ""));
          thinking.replaceWith(createErrorBubble(errMsg));
          setStatus("Готов. Зажмите кнопку и говорите");
          return;
        }
        if (userBubble && d.transcript) {
          userBubble.body.textContent = d.transcript;
        }
        var collapsed = thinking.finishAndCollapse();
        render(d, thinking, collapsed);
        if (d.audio_b64) playAudio(d);
        else setStatus("Готов. Зажмите кнопку и говорите");
      })
      .catch(function (err) {
        thinking.stop();
        setBusy(false);
        currentRequestController = null;
        // AbortError — пользователь прервал запрос, убираем карточку.
        if (err && err.name === "AbortError") {
          thinking.remove();
          return;
        }
        thinking.replaceWith(createErrorBubble("Не удалось связаться с сервером. Проверьте подключение и попробуйте ещё раз."));
        setStatus("Готов. Зажмите кнопку и говорите");
      });
  }



  function clearOld() {
    _stopPlayback();
    hideError();
  }



  // ------------------------------------------------------------- markdown



  function renderMarkdown(src) {
    if (window.marked && typeof window.marked.parse === "function") {
      return window.marked.parse(src, { breaks: true, gfm: true });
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

  var sanitizeHtml = window.JARVIS.sanitizeHtml;



  function render(d, thinkingHandle, collapsedReasoningNode) {
    if (d.transcript || d.answer) {
      setOrbCenter(false);
      markHasContent();
    }

    var bubble = document.createElement("div");
    bubble.className = "jw-msg jw-msg-assistant";

    var lbl = document.createElement("div");
    lbl.className = "jw-msg-label";
    var aiDot = document.createElement("span");
    aiDot.className = "jw-ai-dot";
    lbl.appendChild(aiDot);
    lbl.appendChild(document.createTextNode("JARVIS"));
    bubble.appendChild(lbl);

    if (collapsedReasoningNode) {
      bubble.appendChild(collapsedReasoningNode);
    }

    var bodyEl = document.createElement("div");
    bodyEl.className = "jw-msg-body";
    var answerText = d.answer || "Пустой ответ от модели.";
    var md = renderMarkdown(answerText);
    if (md !== null) {
      bodyEl.innerHTML = sanitizeHtml(md);
    } else {
      bodyEl.textContent = answerText;
    }
    bubble.appendChild(bodyEl);

    if (d.pending_confirmation) {
      // JARVIS ждёт подтверждения сделки — даём кнопку для подтверждения без микрофона
      var c = document.createElement("div");
      c.style.cssText = "margin-top:10px;";
      var b = document.createElement("button");
      b.type = "button";
      b.textContent = "Да, подтверждаю";
      b.style.cssText = "background:var(--green); color:#000; border:none; border-radius:8px; padding:8px 14px; font-weight:600; cursor:pointer;";
      b.addEventListener("click", async function () {
        b.disabled = true;
        try {
          var base = "/api/voice/proposals/" + encodeURIComponent(d.pending_proposal_id);
          var consent = await J.authFetch(base + "/authorize", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({consent: true})});
          if (!consent.ok) throw new Error("Предложение устарело");
          var authorization = await consent.json();
          var saved = await J.authFetch(base + "/confirm", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(authorization)});
          if (!saved.ok) throw new Error("Не удалось подтвердить сделку");
          b.textContent = "Сделка записана";
        } catch (e) { b.textContent = e.message; b.disabled = false; }
      });
      c.appendChild(b);
      bubble.appendChild(c);
    }

    var mediaWrap = null;
    if ((d.similar_situations_images && d.similar_situations_images.length) || d.chart_b64) {
      mediaWrap = document.createElement("div");
      mediaWrap.className = "jw-inline-media";
      if (d.similar_situations_images && d.similar_situations_images.length) {
        renderSimilarImages(d.similar_situations_images, d.tool_results).forEach(function (card) {
          mediaWrap.appendChild(card);
        });
      }
      if (d.chart_b64) {
        mediaWrap.appendChild(renderPriceChart(d.chart_b64));
      }
      bubble.appendChild(mediaWrap);
    }

    var usedTools = (d.tools_used && d.tools_used.length) ? d.tools_used : (d.tool_calls || []);
    var toolResults = d.tool_results || [];
    if (usedTools.length || toolResults.length) {
      var details = document.createElement("details");
      details.className = "jw-sources-details";
      details.open = false;
      var summary = document.createElement("summary");
      var uniqueNames = [];
      (usedTools.length ? usedTools : toolResults.map(function (t) { return t.name; })).forEach(function (n) {
        if (n && uniqueNames.indexOf(n) === -1) uniqueNames.push(n);
      });
      var count = toolResults.length || uniqueNames.length;
      var summaryLabel = document.createElement("span");
      summaryLabel.textContent = "📋 Подробные данные и источники (" + count + ")";
      var summaryChev = document.createElement("span");
      summaryChev.className = "jw-sources-chevron";
      summaryChev.textContent = "▸";
      summary.appendChild(summaryLabel);
      summary.appendChild(summaryChev);
      details.appendChild(summary);

      var listWrap = document.createElement("div");
      listWrap.className = "jw-tools-list";
      if (toolResults.length) {
        toolResults.forEach(function (tr) {
          listWrap.appendChild(renderToolCard(tr.name, tr.data));
        });
      } else {
        var meta = document.createElement("div");
        meta.className = "muted";
        meta.textContent = uniqueNames.map(getToolLabel).join(", ");
        listWrap.appendChild(meta);
      }
      details.appendChild(listWrap);
      bubble.appendChild(details);
    }

    lastAssistantBubble = bubble;
    if (thinkingHandle) {
      thinkingHandle.replaceWith(bubble);
    } else if (chatFeed) {
      chatFeed.appendChild(bubble);
      scrollFeedToBottom();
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
      (lastAssistantBubble || answerEl).appendChild(b);
    });
  }



  // ----------------------------------------------------------- tool rendering



  function renderToolCard(name, data) {
    var card = document.createElement("div");
    card.className = "card";
    var h = document.createElement("h3");
    h.textContent = getToolLabel(name);
    card.appendChild(h);
    var body = document.createElement("div");
    body.className = "body";

    try {
      if (name === "get_zone_signal_bot_data") renderZoneSignalBot(body, data);
      else if (name === "get_portfolio") renderPortfolio(body, data);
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

  function renderZoneSignalBot(body, data) {
    var strat = data.active_strategy || {};
    var sum = data.summary || {};
    var ng = data.news_guard || {};
    kv(body, "Стратегия", (strat.version_name || "v1") + (strat.mode ? " (" + strat.mode + ")" : ""));
    kv(body, "Всего сигналов", sum.total || 0);
    kv(body, "Открыто / TP / SL", (sum.open || 0) + " / " + (sum.tp || 0) + " / " + (sum.sl || 0));
    kv(body, "Win Rate (TP/SL)", sum.win_rate_pct === null || sum.win_rate_pct === undefined ? "—" : (sum.win_rate_pct + "%"));
    var totalR = typeof sum.total_r === "number" ? ((sum.total_r >= 0 ? "+" : "") + sum.total_r.toFixed(2) + "R") : "0.00R";
    kv(body, "Суммарный R", totalR, typeof sum.total_r === "number" ? cls(sum.total_r) : "");
    kv(body, "Post-Mortem (Market / Error)", (sum.market_stop || 0) + " / " + (sum.analysis_error || 0));
    kv(body, "News Guard", ng.in_blackout ? ("⏸ Пауза: " + (ng.blackout_reason || "USD High-Impact")) : "✅ Паузы нет");

    var sigs = data.recent_signals || [];
    if (sigs.length) {
      var listTitle = document.createElement("div");
      listTitle.className = "muted";
      listTitle.style.cssText = "margin-top:8px; font-weight:700; font-size:11px; text-transform:uppercase;";
      listTitle.textContent = "Последние сигналы";
      body.appendChild(listTitle);
      sigs.slice(0, 5).forEach(function (s) {
        var row = document.createElement("div");
        row.style.cssText = "padding:4px 0; border-bottom:1px solid var(--border); font-size:12px;";
        var rText = (s.r_multiple !== null && s.r_multiple !== undefined)
          ? (" (" + (s.r_multiple >= 0 ? "+" : "") + Number(s.r_multiple).toFixed(2) + "R)")
          : "";
        row.textContent = "#" + s.id + " " + s.direction + " @ " + Number(s.entry_price || 0).toFixed(2)
          + " · SL " + Number(s.stop_loss || 0).toFixed(2)
          + " · TP " + Number(s.take_profit || 0).toFixed(2)
          + " · " + (s.status || "OPEN") + rText;
        body.appendChild(row);
      });
    }
    var lessons = data.lessons || [];
    if (lessons.length) {
      kv(body, "Уроков в памяти", lessons.length);
    }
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
    if (chatFeed) {
      setOrbCenter(false);
      markHasContent();
      chatFeed.appendChild(createErrorBubble(msg));
      scrollFeedToBottom();
      return;
    }
    errorEl.textContent = msg;
    errorEl.style.display = "block";
  }

  function hideError() {
    if (errorEl) errorEl.style.display = "none";
  }



  function sendText() {
    if (busy) return;
    if (pendingScreenshotFile) {
      submitPendingScreenshot();
      return;
    }
    var t = textInput ? textInput.value.trim() : "";
    if (!t) return;
    textInput.value = "";
    sendVoice(null, t);
  }

  if (textSend) textSend.addEventListener("click", sendText);

  if (textInput) {
    textInput.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendText();
      }
    });
  }

  // Чипы и карточки быстрого старта — клик сразу отправляет вопрос тем же путём, что и ручной ввод.
  document.querySelectorAll(".jw-chip, .jw-prompt-card").forEach(function (chip) {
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

    setBusy(true);
    clearOld();
    appendUserBubble("📷 Скриншот графика: " + file.name);
    var thinking = createThinkingStreamBlock("Анализирую скриншот графика…");
    setStatus("Анализирую скриншот…");

    var fd = new FormData();
    fd.append("image", file);

    J.authFetch("/api/screenshots/analyze", { method: "POST", body: fd })
      .then(function (r) {
        return r.text().then(function (raw) {
          var d = null;
          try { d = raw ? JSON.parse(raw) : null; } catch (e) { d = null; }
          return { ok: r.ok, status: r.status, d: d };
        });
      })
      .then(function (res) {
        setBusy(false);
        var d = res.d;
        if (!res.ok || !d || d.status === "ai_error") {
          var errMsg = (d && (d.message || d.detail)) || "Не удалось распознать скриншот.";
          thinking.replaceWith(createErrorBubble(errMsg));
          setStatus("Готов. Зажмите кнопку и говорите");
          return;
        }
        var bubble = document.createElement("div");
        bubble.className = "jw-msg jw-msg-assistant";
        var lbl = document.createElement("div");
        lbl.className = "jw-msg-label";
        var shotDot = document.createElement("span");
        shotDot.className = "jw-ai-dot";
        lbl.appendChild(shotDot);
        lbl.appendChild(document.createTextNode("JARVIS · Анализ скриншота"));
        bubble.appendChild(lbl);
        bubble.appendChild(renderToolCard("Анализ скриншота", d.analysis || {}));
        lastAssistantBubble = bubble;
        thinking.replaceWith(bubble);
        setStatus("Готов. Зажмите кнопку и говорите");
      })
      .catch(function () {
        setBusy(false);
        thinking.replaceWith(createErrorBubble("Не удалось связаться с сервером при анализе скриншота."));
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