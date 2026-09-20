"""
Голосовой JARVIS с function calling (Этап 1, push-to-talk).

Конвейер: STT (OpenRouter Whisper, переиспользуем voice_helpers) → LLM с
tool definitions (существующий OPENROUTER_TEXT_MODEL) → исполнение
инструментов через app.api.service (те же функции, что у REST-роутов) →
финальный ответ на русском → TTS (edge-tts).

Сессии in-memory (dict на уровне модуля): держат короткую историю реплик и
отложенную сделку (pending_trade) с TTL. При перезапуске сервера (--reload)
память обнуляется — это ожидаемо: старый pending_trade тихо исчезает, а
повторный confirm без заявки возвращает понятную ошибку, а не падает.

TTS провайдер выбирается настройкой VOICE_TTS_PROVIDER ("edge" по умолчанию).
"""
from __future__ import annotations

import asyncio
import functools
import inspect
from contextvars import ContextVar
import base64
import json
from app.ai_limits import limited_completion
import logging
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.ai_analyzer import ModelTask, _get_model_candidates, client
from app.api import service as api_service
from app.async_helpers import run_blocking
from app.assets import ASSETS
from app.config import settings
from app.file_storage import normalize_stored_path
from app.bot.formatters import format_portfolio_for_telegram
from app.voice_helpers import _transcribe_sync

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# System prompt + инструменты
# ---------------------------------------------------------------------------


def _build_asset_hint() -> str:
    """Data-driven подсказка модель: имена активов → канонические тикеры.

    Сопоставление «золото»→XAUUSD делает сама модель; валидацию всё равно
    выполняет app.assets.normalize_ticker в сервисном слое.
    """
    parts = []
    for ticker, cfg in ASSETS.items():
        aliases = ", ".join(cfg["aliases"][:3])
        parts.append(f"{ticker} ({cfg['name']}; {aliases})")
    return "; ".join(parts)


SYSTEM_PROMPT = (
    "Ты — JARVIS, персональный торговый ассистент. Отвечай на русском языке, "
    "без пустых дисклеймеров и повторяющихся оговорок.\n"
    "У тебя есть инструменты для получения РЕАЛЬНЫХ данных. Никогда не выдумывай "
    "цифры — если пользователь спрашивает про данные, вызови нужный инструмент.\n"
    "Если пользователь спросил про несколько вещей сразу — вызови несколько "
    "инструментов за один ход (например, «как золото и что по новостям» = "
    "get_asset_report + get_news_analysis).\n"
    "Если пользователь просит ПОКАЗАТЬ что-либо («покажи», «нарисуй», «отобрази») — "
    "обязательно вызови соответствующий визуальный инструмент (get_price_chart, "
    "get_similar_situations, get_trade_stats): показывай данные на экране, а не "
    "только описывай их текстом.\n"
    "Понятные имена активов приводи к каноническому тикеру: "
    f"{_build_asset_hint()}\n"
    "Вызывай торговые инструменты (get_portfolio, get_trade_stats, "
    "get_news_analysis, get_asset_report, get_sentiment, get_price_chart, "
    "get_similar_situations, propose_new_trade) ТОЛЬКО когда вопрос "
    "пользователя действительно про торговлю, рынок, портфель или сделки. "
    "Если вопрос не связан с торговлей (например, погода, общие вопросы, "
    "или речь пользователя нечёткая/непонятная) — НЕ вызывай никакой "
    "инструмент. Ответь по существу вопроса, если можешь, или честно скажи, "
    "что ты торговый ассистент и не располагаешь этой информацией. Никогда "
    "не подменяй непонятный или нерелевантный запрос ответом про золото "
    "просто потому что это твоя основная тема — по умолчанию, если не "
    "уверен, лучше уточни у пользователя, что он имел в виду, чем угадывай "
    "и отвечай про рынок.\n"
    "И последнее: если для ответа нужны актуальные данные (новости, цена, "
    "статистика, портфель) — ты ОБЯЗАН вызвать соответствующий инструмент и "
    "дождаться результата, прежде чем формировать финальный текстовый ответ. "
    "Никогда не отвечай фразами вроде «загружаю данные», «сейчас посмотрю», "
    "«минуту», «подожди» в качестве финального ответа — это не ответ, а "
    "пустая заглушка. Финальный ответ должен содержать конкретные факты, "
    "цифры, названия из результата инструмента(ов), а не описание того, "
    "что ты собираешься сделать.\n"
    "Важно: используй ТОЛЬКО фактические числа из результата инструмента. "
    "Не меняй, не округляй и не придумывай свои цифры. "
    "Для get_portfolio результат уже отформатирован — просто включи его в ответ "
    "с правильными числами.\n"
    "Ключевой принцип: если ты не вызвала инструмент, но собираешься "
    "написать, что «сейчас покажу ниже», «сгенерирую», «выведу на экран», "
    "«жди изображение» — это ошибка. Либо инструмент вызван и результат "
    "реально получен, либо никаких обещаний будущих действий не должно "
    "быть в тексте.\n"
    "Правила открытия сделок: используй ТОЛЬКО инструмент propose_new_trade. "
    "Инструмент создаёт только черновик с confirmed=false. Перечисли параметры "
    "и попроси подтвердить их отдельной кнопкой интерфейса. Никогда не вызывай "
    "confirmed=true: модель не имеет права записывать сделку, даже после ответа да.\n"
    "\n"
    "Твой финальный ответ — JSON с двумя полями:\n"
    "- speech: краткая голосовая сводка (4-7 предложений) связным разговорным "
    "текстом. Что происходит на рынке, главные факторы, вывод/рекомендация. "
    "Звучит как слов другу за минуту. Без markdown, таблиц, перечислений — "
    "это будет озвучено голосом.\n"
    "- detail: полный развёрнутый ответ с деталями, таблицами, "
    "markdown-форматированием — для отображения на экране.\n"
    "speech — самостоятельный, более сжатый пересказ, не дублируй detail "
    "дословно."
)

# JSON-схема для structured output: модель ОБЯЗАНА вернуть speech + detail.
_RESPONSE_FORMAT_SCHEMA: dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {
        "name": "jarvis_response",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "speech": {
                    "type": "string",
                    "description": (
                        "Голосовая сводка на 4-7 предложений связным "
                        "разговорным текстом — что происходит, ключевые "
                        "факторы, вывод/рекомендация. Без markdown, без таблиц."
                    ),
                },
                "detail": {
                    "type": "string",
                    "description": (
                        "Полный развёрнутый ответ с деталями, "
                        "таблицами, markdown-форматированием для отображения "
                        "на экране."
                    ),
                },
            },
            "required": ["speech", "detail"],
            "additionalProperties": False,
        },
    },
}

# Слова-маркеры пустой заглушки: если модель вернула текст без единого
# вызова инструмента — и текст содержит одно из них — логируем warning
# для отладки. Не влияет на поведение, только диагностика.
_PLACEHOLDER_MARKERS: tuple[str, ...] = (
    "загружаю", "сейчас посмотрю", "минуту",
    "подожди", "получаю данные",
    "запросил у системы", "сейчас посмотрим", "сейчас покажу",
)

# Глаголы в вопросе пользователя, указывающие на запрос визуала
# (график, изображение, похожие ситуации). Если пользователь сказал
# "покажи", модель ОБЯЗАНА вызвать визуальный tool, а не отвечать
# текстом-обещанием.
_VISUAL_TRIGGER_WORDS: tuple[str, ...] = (
    "покажи", "показать", "нарисуй", "отобрази",
    "визуализируй", "визуализировать",
    "найди похожую", "найди похожие", "похожие ситуации",
    "похожая ситуация", "было похожее", "похоже на",
)

# Простые реплики small-talk, на которые модель отвечает текстом БЕЗ вызова
# инструментов (приветствия, благодарности, простые подтверждения, вопросы
# о самом ассистенте). Если запрос пользователя НЕ входит в этот список —
# считаем его содержательным: для ответа, скорее всего, нужны данные из
# системы, и отсутствие tool_calls — подозрительный признак.
_SMALL_TALK_PHRASES: frozenset[str] = frozenset({
    "привет", "здравствуй", "здравствуйте", "салют", "хай", "хелло",
    "privet", "hello", "hi", "hey", "greetings",
    "пока", "до свидания", "до встречи", "счастливо", "удачи",
    "bye", "goodbye",
    "спасибо", "благодарю", "пасиб", "спс", "спасибки",
    "thanks", "thank you", "thx",
    "да", "нет", "ага", "угу", "ок", "окей", "ok", "okay",
    "ладно", "договорились", "понял", "поняла", "ясно",
    "отлично", "прекрасно", "нормально", "супер", "замечательно",
    "всё", "стоп", "хватит",
    "как дела", "как ты", "как настроение", "как сам", "как жизнь",
    "извини", "прости", "ничего", "бывает", "не страшно",
    "кто ты", "что ты умеешь", "расскажи о себе", "представься",
    "who are you", "what can you do",
    "помоги", "что ты можешь", "команды", "список команд",
    "help", "commands",
})

# Инструменты, возвращающие визуальный контент (chart_b64,
# similar_situations_images) — их отсутствие при визуальном запросе
# сигнализирует о placeholder-ответе модели.
_VISUAL_TOOLS: tuple[str, ...] = (
    "get_price_chart", "get_similar_situations",
)

TOOLS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "get_portfolio",
            "description": "Баланс и статистика портфеля: текущий баланс счёта, сколько денег на счету, закрытые сделки, P&L, win-rate, дисциплина. ВЫЗЫВАЙ при любом вопросе про баланс, деньги, счёт, состояние или статистику портфеля. Примеры: «как дела с портфелем», «сколько денег на счету», «мой баланс», «состояние портфеля», «проверь счёт»",
            "parameters": {
                "type": "object",
                "properties": {
                    "asset": {"type": "string", "default": "XAUUSD"},
                    "days": {"type": "integer", "default": 30},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_trade_stats",
            "description": "Статистика по журналу сделок: win-rate по стратегиям, средний RR, максимальная просадка. Пример: «покажи статистику по стратегиям»",
            "parameters": {
                "type": "object",
                "properties": {"asset": {"type": "string"}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_news_analysis",
            "description": "AI-анализ новостей по активу за период (часы). Пример: «что по новостям за последние сутки»",
            "parameters": {
                "type": "object",
                "properties": {
                    "asset": {"type": "string", "default": "XAUUSD"},
                    "hours": {"type": "integer", "default": 24},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_asset_report",
            "description": "Консолидированный AI-отчёт по активу: новости + технический анализ, рекомендация BUY/SELL/HOLD. Пример: «как дела с золотом сегодня»",
            "parameters": {
                "type": "object",
                "properties": {"asset": {"type": "string", "default": "XAUUSD"}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_sentiment",
            "description": "Толпа-сентимент (Bullish/Bearish/Neutral) по сигналам за последние часы. Пример: «какое настроение по золоту»",
            "parameters": {
                "type": "object",
                "properties": {
                    "asset": {"type": "string", "default": "XAUUSD"},
                    "hours": {"type": "integer", "default": 24},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_new_trade",
            "description": (
                "ПРЕДЛОЖИТЬ новую сделку (НЕ создавать без подтверждения). "
                "Создаёт только черновик. Запись выполняется сервером после отдельного подтверждения кнопкой. "
                "Сначала спроси пользователя про параметры, которые не названы вслух."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "ticker": {"type": "string", "description": "Канонический тикер, напр. XAUUSD"},
                    "direction": {"type": "string", "enum": ["BUY", "SELL"]},
                    "entry_price": {"type": "number"},
                    "stop_loss": {"type": "number"},
                    "take_profit": {"type": "number"},
                    "lot_size": {"type": "number"},
                    "strategy_tag": {"type": "string"},
                    "reason": {"type": "string"},
                    "confirmed": {"type": "boolean", "const": False, "default": False},
                },
                "required": ["ticker", "direction"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_price_chart",
            "description": (
                "Сгенерировать свечной график цены актива (PNG) и показать его "
                "пользователю на странице. Используй, когда пользователь просит "
                "«покажи график», «нарисуй свечки», «как выглядит цена»."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "asset": {"type": "string", "default": "XAUUSD"},
                    "timeframe": {"type": "string", "default": "1h"},
                    "candles": {"type": "integer", "default": 100},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_similar_situations",
            "description": (
                "Найти в истории торговли ситуации, похожие на текущую по золоту, "
                "и показать их (включая реальные скриншоты графиков, если есть). "
                "Используй, когда пользователь спрашивает «было ли у меня похоже», "
                "«покажи похожие ситуации/сделки», «я такое уже видел?»."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "asset": {"type": "string", "default": "XAUUSD"},
                    "description": {
                        "type": "string",
                        "description": (
                            "Краткое текстовое описание текущей ситуации на рынке, "
                            "если пользователь его дал голосом (например «пробой уровня "
                            "с ретестом»). Если пользователь не описал ситуацию явно, "
                            "оставь пустым — тогда используем последний доступный анализ актива."
                        ),
                    },
                },
                "required": [],
            },
        },
    },
]


# ---------------------------------------------------------------------------
# Сессии (in-memory)
# ---------------------------------------------------------------------------

_sessions: dict[str, dict[str, Any]] = {}
_sessions_lock = threading.Lock()


_SESSION_TTL = 1800
_MAX_SESSIONS = 1024
_active_voice_session = ContextVar("active_voice_session", default=None)


def _get_session(session_id: str | None) -> tuple[str, dict[str, Any]]:
    now = time.monotonic()
    with _sessions_lock:
        session_id = session_id or uuid.uuid4().hex
        # Never evict a session with a request running or waiting for its lock.
        for key, value in list(_sessions.items()):
            if not value.get("active", 0) and now - value.get("last_used", now) > _SESSION_TTL:
                del _sessions[key]
        session = _sessions.get(session_id)
        if session is None:
            if len(_sessions) >= _MAX_SESSIONS:
                idle = [key for key, value in _sessions.items() if not value.get("active", 0)]
                if not idle:
                    from fastapi import HTTPException
                    raise HTTPException(429, "Too many active voice sessions")
                del _sessions[min(idle, key=lambda key: _sessions[key]["last_used"])]
            session = {"history": [], "pending_trade": None, "id": session_id,
                       "request_lock": threading.Lock(), "active": 0,
                       "principal": session_id.split(":", 1)[0] if ":" in session_id else session_id}
            _sessions[session_id] = session
        session["last_used"] = now
        return session_id, session


def _serialize_voice(func):
    @functools.wraps(func)
    async def wrapped(*args, **kwargs):
        bound = inspect.signature(func).bind(*args, **kwargs)
        sid, session = _get_session(bound.arguments.get("session_id"))
        bound.arguments["session_id"] = sid
        if _active_voice_session.get() == sid:
            return await func(*bound.args, **bound.kwargs)
        with _sessions_lock:
            session["active"] += 1
        acquired = False
        token = None
        try:
            # Nonblocking acquisition works across loops; cancellation cannot leak a lock.
            while not session["request_lock"].acquire(blocking=False):
                await asyncio.sleep(0.01)
            acquired = True
            token = _active_voice_session.set(sid)
            return await func(*bound.args, **bound.kwargs)
        finally:
            if token is not None:
                _active_voice_session.reset(token)
            if acquired:
                session["request_lock"].release()
            with _sessions_lock:
                session["active"] -= 1
                session["last_used"] = time.monotonic()
    return wrapped


def _append_turn(session: dict[str, Any], messages: list[dict]) -> None:
    """Добавить сообщения реплики в историю, ограничив её длину.

    Обрезаем ТОЛЬКО целыми репликами (от начала до следующего user-сообщения),
    иначе tool-сообщение без своего assistant-вызова станет невалидным для API.
    """
    history = session["history"]
    history.extend(messages)
    max_len = settings.VOICE_SESSION_HISTORY_TURNS * 6
    while len(history) > max_len or len(json.dumps(history, ensure_ascii=False)) > 64000:
        idx = 1
        while idx < len(history) and history[idx].get("role") != "user":
            idx += 1
        if idx >= len(history):
            history.clear()  # A single oversized tool round must also obey the cap.
            break
        del history[:idx]


# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# TTS
# ---------------------------------------------------------------------------


def _tts_edge_sync(text: str) -> bytes:
    """Синтез через edge-tts (Microsoft neural voice, бесплатно)."""
    import asyncio

    import edge_tts

    async def _gen() -> bytes:
        communicate = edge_tts.Communicate(text, voice=settings.VOICE_TTS_EDGE_VOICE)
        audio = bytearray()
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                audio.extend(chunk["data"])
        return bytes(audio)

    return asyncio.run(_gen())


def _tts_openrouter_sync(text: str) -> bytes:
    """OpenRouter /api/v1/audio/speech — резерв, пока там нет живых TTS-моделей."""
    import requests

    resp = requests.post(
        "https://openrouter.ai/api/v1/audio/speech",
        headers={"Authorization": f"Bearer {settings.OPENROUTER_API_KEY}"},
        json={
            "model": settings.OPENROUTER_TTS_MODEL if hasattr(settings, "OPENROUTER_TTS_MODEL") else "openai/gpt-4o-mini-tts-2025-12-15",
            "input": text,
            "voice": settings.VOICE_TTS_EDGE_VOICE,
            "response_format": "mp3",
        },
        timeout=60,
    )
    resp.raise_for_status()
    return resp.content


def _strip_markdown_for_speech(text: str) -> str:
    # Сначала строковые (line-level) конструкции — ВАЖНО: до эмфазы, иначе
    # правило \*(.+?)\* съест часть разделителя (*** -> лишняя звёздочка).
    # Убрать таблицы целиком (строки с | и строки-разделители из - и |)
    text = re.sub(r'^\|.*\|$', '', text, flags=re.MULTILINE)
    text = re.sub(r'^[\-\|: ]+$', '', text, flags=re.MULTILINE)
    # Горизонтальные разделители (---, ***, ___ на отдельной строке)
    text = re.sub(r'^[\-\*_]{3,}$', '', text, flags=re.MULTILINE)
    # Заголовки — убрать решётки, оставить текст
    text = re.sub(r'^#{1,6}\s*', '', text, flags=re.MULTILINE)
    # Жирный/курсив/зачёркнутый — оставить только текст внутри
    text = re.sub(r'\*\*\*(.+?)\*\*\*', r'\1', text)
    text = re.sub(r'\*\*(.+?)\*\*', r'\1', text)
    text = re.sub(r'\*(.+?)\*', r'\1', text)
    text = re.sub(r'__(.+?)__', r'\1', text)
    text = re.sub(r'~~(.+?)~~', r'\1', text)
    # Ссылки [текст](url) -> текст
    text = re.sub(r'\[([^\]]+)\]\([^\)]+\)', r'\1', text)
    # Инлайн-код `код` -> код
    text = re.sub(r'`([^`]+)`', r'\1', text)
    # Схлопнуть множественные пустые строки/пробелы
    text = re.sub(r'\n{2,}', '. ', text)
    text = re.sub(r'\s{2,}', ' ', text)
    return text.strip()


def _tts_sync(text: str) -> bytes:
    """Диспетчер TTS по провайдеру. Возвращает mp3-байты или b"" при сбое."""
    provider = (settings.VOICE_TTS_PROVIDER or "edge").strip().lower()
    if provider == "openrouter":
        return _tts_openrouter_sync(text)
    return _tts_edge_sync(text)


# ---------------------------------------------------------------------------
# Скриншоты похожих ситуаций: на фронтенд, не в LLM
# ---------------------------------------------------------------------------

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _read_screenshot_b64(path: str) -> str | None:
    """Прочитать файл скриншота по пути из ScreenshotAnalysis.image_path.

    Пути сохраняются проектно-относительными (data/screenshots/...), как это
    делает file_storage.save_screenshot_file. Вернёт None, если файла нет
    или он не читается.
    """
    p = normalize_stored_path(path)
    if not p.is_absolute():
        p = _PROJECT_ROOT / p
    if not p.exists():
        logger.warning(
            "Screenshot file missing: stored=%r resolved=%s (project_root=%s)",
            path, p, _PROJECT_ROOT,
        )
        return None
    try:
        data = p.read_bytes()
    except OSError:
        logger.warning(f"Screenshot file unreadable: {p}")
        return None
    logger.info(
        "[screenshot_diag] read_ok stored=%r resolved=%s bytes=%d",
        path, p, len(data),
    )
    return base64.b64encode(data).decode("ascii")


def _extract_similar_images(result: dict) -> list[dict]:
    """Собрать base64-скриншоты найденных ситуаций для фронтенда.

    Байты картинок НЕ попадают в tool result модели: здесь мы вычитываем их
    отдельным списком и убираем _screenshot_path из ситуаций, чтобы путь не
    утёк ни в LLM, ни на страницу. index — позиция ситуации в списке, чтобы
    фронтенд мог сматчить картинку с текстовой карточкой.
    """
    situations = result.get("situations") or []
    logger.info(
        "[screenshot_diag] _extract_similar_images: %d situations, status=%r",
        len(situations), result.get("status"),
    )
    images: list[dict] = []
    for index, situation in enumerate(situations):
        has_ss = situation.get("has_screenshot", False)
        path = situation.pop("_screenshot_path", None)
        logger.info(
            "[screenshot_diag] situation[%d]: has_screenshot=%s path=%r kind=%s date=%s",
            index, has_ss, path, situation.get("kind"), situation.get("date"),
        )
        if not path:
            logger.info("[screenshot_diag]   -> no path, skip")
            continue
        b64 = _read_screenshot_b64(path)
        if b64:
            logger.info("[screenshot_diag]   -> read OK, %d bytes", len(b64))
            images.append(
                {
                    "date": situation.get("date"),
                    "index": index,
                    "image_b64": b64,
                }
            )
        else:
            logger.info("[screenshot_diag]   -> read FAILED (None returned)")
    logger.info(
        "[screenshot_diag] _extract_similar_images done: %d images collected",
        len(images),
    )
    return images


# ---------------------------------------------------------------------------
# Исполнение инструментов
# ---------------------------------------------------------------------------


def _missing_trade_params(args: dict) -> list[str]:
    required = ["entry_price", "stop_loss", "take_profit"]
    return [k for k in required if not args.get(k)]


def _trade_args_to_payload(args: dict) -> dict:
    return {
        "asset": str(args.get("ticker") or "").upper(),
        "direction": str(args.get("direction") or "BUY").upper(),
        "entry_price": float(args.get("entry_price") or 0),
        "stop_loss": args.get("stop_loss"),
        "take_profit": args.get("take_profit"),
        "lot_size": args.get("lot_size"),
        "strategy_tag": args.get("strategy_tag"),
        "reason": args.get("reason"),
    }


async def _handle_propose_trade(
    db: Session, session: dict[str, Any], args: dict
) -> dict:
    confirmed = bool(args.get("confirmed", False))

    if not confirmed:
        missing = _missing_trade_params(args)
        if missing:
            names = {
                "entry_price": "цена входа",
                "stop_loss": "стоп-лосс",
                "take_profit": "тейк-профит",
            }
            return {
                "status": "need_more_info",
                "missing": missing,
                "message": "Не хватает параметров: "
                + ", ".join(names[k] for k in missing)
                + ". Спросите у пользователя.",
            }
        payload = _trade_args_to_payload(args)
        result = await run_blocking(api_service.prepare_or_create_trade, db, {**payload, "confirmed": False})
        from app.trade_proposals import create_proposal
        proposal_id = await run_blocking(create_proposal, db, payload, session.get("principal", "internal"))
        session["pending_trade"] = {"payload": payload, "created_at": time.time(), "id": proposal_id}
        return result

    # The model can propose, but only the separate user-consent endpoint can commit.
    return {"status": "confirmation_required", "message": "Подтвердите предложение кнопкой в интерфейсе."}


async def _execute_tool(
    db: Session,
    session: dict[str, Any],
    name: str,
    args: dict,
    similar_images: list[dict] | None = None,
    chart_holder: dict[str, str] | None = None,
) -> dict:
    try:
        if name == "get_portfolio":
            return await api_service.get_portfolio_service(
                db, args.get("asset", "XAUUSD"), int(args.get("days", 30))
            )
        if name == "get_trade_stats":
            return await run_blocking(api_service.get_trade_stats_service, db, args.get("asset"))
        if name == "get_news_analysis":
            return await api_service.get_news_period_service(
                db, args.get("asset", "XAUUSD"), int(args.get("hours", 24))
            )
        if name == "get_asset_report":
            return await api_service.get_asset_report_service(db, args.get("asset", "XAUUSD"))
        if name == "get_sentiment":
            return await run_blocking(
                api_service.get_sentiment_service,
                db,
                args.get("asset", "XAUUSD"),
                int(args.get("hours", 24)),
            )
        if name == "propose_new_trade":
            return await _handle_propose_trade(db, session, args)
        if name == "get_price_chart":
            image_bytes = await run_blocking(
                api_service.get_price_chart_service,
                str(args.get("asset") or "XAUUSD"),
                str(args.get("timeframe") or "1h"),
                int(args.get("candles") or 100),
            )
            if chart_holder is not None:
                chart_holder["b64"] = base64.b64encode(image_bytes).decode("ascii")
            # В LLM картинка не передаётся — только подтверждение, что график
            # готов; сам PNG уходит на фронтенд через chart_b64 в ответе.
            return {
                "status": "chart_generated",
                "asset": str(args.get("asset") or "XAUUSD"),
                "timeframe": str(args.get("timeframe") or "1h"),
                "message": "График сгенерирован — он показан пользователю на странице.",
            }
        if name == "get_similar_situations":
            result = await api_service.get_similar_situations_service(
                db, args.get("asset", "XAUUSD"), str(args.get("description") or "")
            )
            if similar_images is not None and result.get("status") == "ok":
                similar_images.extend(
                    await run_blocking(_extract_similar_images, result)
                )
            return result
        return {"status": "unknown_tool", "message": f"Неизвестный инструмент: {name}"}
    except api_service.AssetNotFoundError as exc:
        return {"status": "unknown_asset", "message": f"Неизвестный тикер: {exc}. Уточните актив."}
    except Exception as exc:  # noqa: BLE001 — результат идёт в LLM, не в 500
        logger.warning(f"Tool {name} failed: {exc}")
        return {"status": "tool_error", "message": f"Ошибка при выполнении {name}: {exc}"}


# ---------------------------------------------------------------------------
# LLM function-calling цикл
# ---------------------------------------------------------------------------


def _serialize_tool_result(result: dict) -> str:
    return json.dumps(result, ensure_ascii=False, default=str)


def _maybe_log_placeholder(content: str, tool_calls: list[str]) -> None:
    """Логирует warning, если модель вернула текст-заглушку без вызова
    инструмента. Это диагностика — не влияет на поведение.

    Сценарий: модель вместо реального вызова get_news_analysis и фактов
    выдала фразу вроде «загружаю данные…» как финальный ответ. Слова
    сами по себе не критичны (могут встречаться в осмысленном тексте),
    поэтому смотрим только сочетание «без единого tool_calls + маркер».
    """
    if tool_calls:
        return  # был реальный вызов инструмента — это не заглушка
    lower = content.lower()
    hits = [m for m in _PLACEHOLDER_MARKERS if m in lower]
    if hits:
        logger.warning(
            "model_returned_placeholder_without_tool_call: markers=%r "
            "content_preview=%r",
            hits,
            content[:120],
        )


def _user_wants_visual(text: str) -> bool:
    """Содержит ли запрос пользователя глагол, требующий визуального
    инструмента (покажи, нарисуй, отобрази)?

    Возвращает True, если хотя бы одно слово из _VISUAL_TRIGGER_WORDS
    найдено в тексте (без учёта регистра)."""
    lower = text.lower()
    return any(w in lower for w in _VISUAL_TRIGGER_WORDS)


def _is_small_talk(text: str) -> bool:
    """Реплика — простой small-talk, не требующий вызова инструментов.

    Точное совпадение (без пунктуации) со списком _SMALL_TALK_PHRASES.
    Если запрос длиннее или не совпал — считаем содержательным: модель
    должна была вызвать инструмент для ответа.
    """
    cleaned = text.strip().lower().rstrip(".!?")
    return cleaned in _SMALL_TALK_PHRASES


def _maybe_retry_visual(
    user_text: str,
    tool_calls: list[str],
    history: list[dict],
    tool_retry_done: bool,
) -> str | None:
    """Обрабатывает содержательный запрос без вызова инструментов.

    Пользователь задал вопрос, для которого нужны данные из системы,
    но модель не вызвала ни одного инструмента — вернула текст-заглушку
    вместо реального вызова. Даём одну попытку: напоминаем о всех
    доступных инструментах (модель сама выбирает подходящий).

    После повторной попытки:
      - если запрос был визуальным — возвращаем честную ошибку
        (не лживое обещание "жду изображение ниже");
      - иначе — принимаем ответ модели как есть (возможно, инструмент
        действительно не нужен).

    Возвращает:
      - None — retry не нужен (small-talk, инструмент уже вызван,
        или повторная попытка не дала результата);
      - "retry" — нужно сделать один повторный LLM-раунд с напоминанием
        списка инструментов;
      - str (JSON с ошибкой) — повторный раунд не дал вызова, а запрос
        был визуальным.
    """
    if _is_small_talk(user_text):
        return None  # small-talk — не трогаем
    if tool_calls:
        return None  # инструмент уже вызван — всё в порядке

    if not tool_retry_done:
        # Первая попытка: напоминаем о ВСЕХ инструментах, модель сама
        # выбирает подходящий.
        tool_names = ", ".join(
            t["function"]["name"] for t in TOOLS
        )
        history.append(
            {
                "role": "system",
                "content": (
                    "Ты не вызвала ни одного инструмента, хотя пользователь "
                    "задал содержательный вопрос. Вот список доступных "
                    f"инструментов: {tool_names}. "
                    "Если для ответа нужны данные из системы — выбери "
                    "подходящий инструмент, вызови его и дождись результата. "
                    "Если данные не нужны — просто ответь текстом, "
                    "без вызова инструмента."
                ),
            }
        )
        logger.warning(
            "no_tool_call_for_substantive_request: user_text=%r — retrying",
            user_text[:60],
        )
        return "retry"

    # Повторная попытка уже была — модель снова не вызвала инструмент.
    # Для визуального запроса отдаём честную ошибку; для остальных
    # принимаем ответ модели как есть.
    if _user_wants_visual(user_text):
        logger.warning(
            "visual_request_failed_after_retry: user_text=%r", user_text[:60]
        )
        return json.dumps(
            {
                "speech": (
                    "Не получилось показать запрошенные данные — "
                    "попробуй переформулировать запрос."
                ),
                "detail": (
                    "Не получилось показать запрошенные данные — "
                    "попробуй переформулировать запрос."
                ),
            },
            ensure_ascii=False,
        )
    # Не визуальный — просто принимаем ответ модели
    logger.info(
        "no_tool_after_retry_accepted: user_text=%r", user_text[:60]
    )
    return None


async def _run_tool_loop(
    session: dict[str, Any],
    history: list[dict],
    db: Session,
    user_text: str = "",
) -> tuple[str, list[str], list[dict], list[dict], str | None]:
    tool_calls: list[str] = []
    tool_results: list[dict] = []
    similar_images: list[dict] = []
    chart_holder: dict[str, str] = {}
    # Флаг: делали ли принудительный повтор из-за содержательного запроса
    # без вызова инструмента. Один раз на запрос, чтобы не зациклиться.
    tool_retry_done = False

    # OPENROUTER_TEXT_MODEL — список кандидатов через запятую; берём первый,
    # как делает ai_analyzer._call_completion. Function-calling поддерживают
    # не все модели из списка, поэтому перебор кандидатов тут не нужен.
    models = _get_model_candidates(ModelTask.TEXT)
    model = models[0] if models else settings.OPENROUTER_TEXT_MODEL

    for _round in range(settings.VOICE_MAX_TOOL_ROUNDS + 1):
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *history],
            "tools": TOOLS,
            "tool_choice": "auto",
            "max_tokens": 1500,
        }
        # response_format (strict json_schema) включаем ТОЛЬКО после того,
        # как модель уже вызвала инструмент(ы). На первом раунде strict
        # schema заставляет модель возвращать JSON {speech, detail} вместо
        # вызова тула — это причина placeholder-ответов вроде «Сейчас
        # посмотрю состояние портфеля» без реальных данных.
        if tool_calls:
            kwargs["response_format"] = _RESPONSE_FORMAT_SCHEMA
        # DeepSeek — thinking-модель: для function-calling thinking
        # отключаем (быстрее и стабильнее), как в остальных вызовах проекта.
        if model.startswith("deepseek/"):
            kwargs["extra_body"] = {"reasoning": {"effort": "none"}}

        t_llm = time.monotonic()
        try:
            response = await run_blocking(limited_completion, client.chat.completions.create, **kwargs)
        except Exception as exc:
            # response_format с json_schema может не поддерживаться моделью —
            # повторяем без него (fallback на текстовый парсинг).
            logger.warning(
                f"LLM call with response_format failed ({exc}); "
                f"retrying without structured output"
            )
            kwargs.pop("response_format", None)
            try:
                t_llm = time.monotonic()
                response = await run_blocking(
                    limited_completion, client.chat.completions.create, **kwargs
                )
            except Exception as exc2:
                logger.warning(f"LLM tool-loop call failed: {exc2}")
                return (
                    "Не удалось связаться с моделью. Попробуйте ещё раз.",
                    tool_calls,
                    tool_results,
                    similar_images,
                    chart_holder.get("b64"),
                )
        logger.info(f"[timing]   LLM round {_round}: {(time.monotonic() - t_llm):.1f}s")

        msg = response.choices[0].message

        if not getattr(msg, "tool_calls", None):
            content = (msg.content or "").strip()
            # Проверяем, вернул ли модель валидный JSON с speech/detail.
            # Если нет (DeepSeek игнорорует response_format) — один повторный
            # запрос с явной просьбой переформатировать ответ.
            try:
                parsed = json.loads(content)
                if not (parsed.get("speech") and parsed.get("detail")):
                    raise ValueError("missing speech/detail")
            except (json.JSONDecodeError, ValueError):
                logger.info("[reformat] Model returned non-JSON, requesting reformat")
                reformat_history = [
                    {"role": "system", "content": (
                        "Ты должен ПЕРЕФОРМАТИРОВАТЬ свой предыдущий ответ как JSON "
                        "с полями speech (краткая голосовая сводка, 4-7 предложений, "
                        "без markdown) и detail (полный ответ с markdown). "
                        "Ответь ТОЛЬКО валидным JSON без markdown-обёрток."
                    )},
                    {"role": "user", "content": content},
                ]
                try:
                    reformat_resp = await run_blocking(
                        limited_completion, client.chat.completions.create,
                        model=model,
                        messages=reformat_history,
                        max_tokens=1500,
                        **({"extra_body": {"reasoning": {"effort": "none"}}} if model.startswith("deepseek/") else {}),
                    )
                    reformat_content = (reformat_resp.choices[0].message.content or "").strip()
                    # Проверяем, получился ли валидный JSON.
                    parsed2 = json.loads(reformat_content)
                    if parsed2.get("speech") and parsed2.get("detail"):
                        logger.info("[reformat] Reformat OK, speech=%d, detail=%d",
                                    len(parsed2["speech"]), len(parsed2["detail"]))
                        content = reformat_content
                except Exception as exc:
                    logger.warning(f"[reformat] Failed: {exc}")

            # Содержательный запрос без вызова инструментов: если
            # пользователь задал вопрос, требующий данных, а модель не вызвала
            # tool — даём одну попытку на исправление (напоминаем список
            # доступных инструментов). После повторной попытки: для визуального
            # запроса — честная ошибка, для остальных — принимаем ответ.
            retry = _maybe_retry_visual(
                user_text, tool_calls, history, tool_retry_done
            )
            if retry == "retry":
                tool_retry_done = True
                continue
            if retry is not None:
                return retry, tool_calls, tool_results, similar_images, chart_holder.get("b64")

            _maybe_log_placeholder(content, tool_calls)
            return content, tool_calls, tool_results, similar_images, chart_holder.get("b64")

        history.append(
            {
                "role": "assistant",
                "content": msg.content,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        },
                    }
                    for tc in msg.tool_calls
                ],
            }
        )

        for tc in msg.tool_calls:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            name = tc.function.name
            tool_calls.append(name)
            t_tool = time.monotonic()
            result = await _execute_tool(
                db, session, name, args, similar_images, chart_holder
            )
            logger.info(f"[timing]   tool {name}: {(time.monotonic() - t_tool):.1f}s")
            tool_results.append({"name": name, "data": result})
            # Для get_portfolio возвращаем pre-formatted текст (не сырой JSON),
            # чтобы LLM не галлюцинировала цифры — числа уже в читаемом виде.
            if name == "get_portfolio":
                content = format_portfolio_for_telegram(result)
            else:
                content = _serialize_tool_result(result)
            history.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": content,
                }
            )

    return (
        "Не смог собрать ответ — слишком много шагов. Попробуйте переформулировать.",
        tool_calls,
        tool_results,
        similar_images,
        chart_holder.get("b64"),
    )


# ---------------------------------------------------------------------------
# Публичный API
# ---------------------------------------------------------------------------


def _is_meaningless_transcript(text: str) -> bool:
    """Пуст/бессмысленен ли распознанный текст (тишина, шум, артефакт Whisper).

    Защита от трат токенов: если Whisper на тишине выдал короткий мусор —
    не гоняем LLM-пайплайн. True = LLM вызывать не нужно.
    """
    cleaned = (text or "").strip().lower()
    # Убираем финальную пунктуацию перед проверкой на повтор (".", ",", "!",
    # "?", "…") — "ммм..." или "ааа!" должны попадать в этот случай.
    cleaned_no_punct = cleaned.rstrip(".,!?…")
    if len(cleaned_no_punct) < 2:
        return True
    # Только пунктуация, без букв — тоже артефакт.
    letters_only = [c for c in cleaned_no_punct if c.isalpha()]
    if not letters_only:
        return True
    # Повтор одной и той же буквы в любом регистре — "ммм", "мммм", "ааа",
    # "Мммм..." (lower() нормализует регистр, rstrip убирает точки).
    unique = set(letters_only)
    if len(unique) == 1:
        return True
    return False


@_serialize_voice
async def handle_voice_audio(
    db: Session,
    audio_bytes: bytes | None,
    transcript: str | None,
    session_id: str | None,
) -> dict:
    """Полный конвейер реплики. Либо audio_bytes, либо transcript уже задан."""
    if transcript is None:
        if not audio_bytes:
            return {"error": "Пустой аудио-вход."}
        transcript = await run_blocking(
            _transcribe_sync, audio_bytes, model=settings.OPENROUTER_TRANSCRIBE_MODEL
        )

    transcript = str(transcript or "").strip()
    if len(transcript) > 10000:
        return {"error": "Реплика слишком длинная (максимум 10000 символов)."}
    logger.info("[stt] transcript: %r", transcript[:80])
    if not transcript:
        return {"error": "Не удалось распознать речь. Попробуйте ещё раз."}

    # Серверная защита от трат токенов: пустой/бессмысленный транскрипт
    # (тишина или шум при формально прошедшей 3-секундной границе клиента) —
    # не запускаем tool loop, сразу отвечаем просьбой повторить.
    # Смотрите в логах "empty_transcript_skipped", чтобы оценить частоту.
    if _is_meaningless_transcript(transcript):
        logger.info(
            "empty_transcript_skipped: transcript=%r", transcript[:40]
        )
        return {
            "session_id": session_id,
            "transcript": transcript,
            "answer": "Не расслышал, скажи ещё раз.",
            "speech": "Не расслышал, скажи ещё раз.",
            "detail": "Не расслышал, скажи ещё раз.",
            "audio_b64": None,
            "audio_format": None,
            "tool_calls": [],
            "tool_results": [],
            "similar_situations_images": [],
            "chart_b64": None,
            "pending_confirmation": False,
            "error": None,
        }

    return await _handle_text(db, transcript, session_id)


def _parse_structured_response(content: str) -> tuple[str, str]:
    """Parse LLM response as JSON with speech/detail fields.

    Primary path: model returned valid JSON via response_format schema.
    Fallback: content is plain text → speech = detail = content.
    """
    try:
        data = json.loads(content)
        speech = (data.get("speech") or "").strip()
        detail = (data.get("detail") or "").strip()
        if speech and detail:
            logger.debug("[parse] JSON parsed OK, speech=%d chars, detail=%d chars", len(speech), len(detail))
            return speech, detail
    except (json.JSONDecodeError, AttributeError, TypeError) as exc:
        logger.debug("[parse] JSON parse failed: %s", exc)
    # Fallback: response_format wasn't applied or model ignored it.
    logger.debug("[parse] Fallback: using raw content as both speech and detail (%d chars)", len(content))
    return content, content


@_serialize_voice
async def _handle_text(db: Session, text: str, session_id: str | None) -> dict:
    t0 = time.monotonic()

    session_id, session = _get_session(session_id)

    pending = session.get("pending_trade")
    if pending and pending.get("id"):
        from app.trade_proposals import is_pending
        # A button confirmation in another request must clear the old proposal.
        if not await run_blocking(is_pending, db, pending["id"], session["principal"]):
            session["pending_trade"] = None

    history = session["history"]
    history.append({"role": "user", "content": text})

    (
        raw_answer,
        tool_calls,
        tool_results,
        similar_images,
        chart_b64,
    ) = await _run_tool_loop(session, history, db, user_text=text)
    logger.info(f"[timing] tool_loop: {(time.monotonic() - t0):.1f}s")

    # Парсим JSON-ответ модели (response_format с json_schema).
    # Если модель вернула валидный JSON — speech для озвучки, detail для экрана.
    # Fallback: невалидный JSON → speech = detail = raw_answer.
    speech_text, detail_text = _parse_structured_response(raw_answer)

    # В историю кладём detail (полный ответ), чтобы модель видела контекст.
    history.append({"role": "assistant", "content": detail_text})
    _append_turn(session, [])  # тримминг после реплики

    audio_b64: str | None = None
    audio_format: str | None = None
    if speech_text:
        try:
            # Озвучиваем КРАТКО-часть (1-3 предложения сутью);
            # всё равно прогоняем через _strip_markdown_for_speech на случай,
            # если модель добавила туда markdown.
            speak = _strip_markdown_for_speech(speech_text)
            audio = await run_blocking(_tts_sync, speak)
            logger.info(f"[timing] tts ({len(speak)} chars): {(time.monotonic() - t0):.1f}s")
        except Exception as exc:
            logger.warning(f"TTS failed: {exc}")
            audio = b""
        if audio:
            audio_b64 = base64.b64encode(audio).decode("ascii")
            audio_format = "mp3"

    total = time.monotonic() - t0
    logger.info(f"[timing] total _handle_text: {total:.1f}s")

    return {
        "session_id": session_id,
        "transcript": text,
        "answer": detail_text,
        "speech": speech_text,
        "detail": detail_text,
        "audio_b64": audio_b64,
        "audio_format": audio_format,
        "tool_calls": tool_calls,
        "tool_results": tool_results,
        "similar_situations_images": similar_images,
        "chart_b64": chart_b64,
        "pending_confirmation": session.get("pending_trade") is not None,
        "pending_proposal_id": (session.get("pending_trade") or {}).get("id"),
        "error": None,
    }
