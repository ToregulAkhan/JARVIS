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
from collections.abc import AsyncGenerator, Awaitable, Callable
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
    "get_similar_situations, propose_new_trade, get_zone_signal_bot_data) ТОЛЬКО когда вопрос "
    "пользователя действительно про торговлю, рынок, портфель, сигнальный бот или сделки. "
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
    "Сигнальный бот золота XAUUSD (стратегия «От зоны до зоны по тренду» v2): "
    "при ЛЮБЫХ вопросах про сигнальный бот золота, версию v2, зоны, последний сигнал, "
    "причины входа, почему сделка закрылась по TP или SL, статистику бота, ошибки "
    "Post-Mortem (MARKET_STOP / ANALYSIS_ERROR), уроки zone_lessons или новости "
    "News Guard ты ОБЯЗАН вызвать инструмент get_zone_signal_bot_data и опираться "
    "строго на реальные цифры и поля из него (не выдумывая уровни). "
    "Инструмент get_zone_signal_bot_data УЖЕ содержит и активную стратегию (v2), "
    "и статистику/сигналы/уроки, и ближайшие новости USD / статус News Guard — "
    "не вызывай дополнительные инструменты календаря или новостей по кругу, "
    "если достаточно одного вызова get_zone_signal_bot_data.\n"
    "Формат аналитического ответа в поле detail: сначала короткий блок "
    "**Ход анализа** (2–3 буллита по реальным фактам из БД: активная стратегия, "
    "тренд/зона/уровни, статистика или статус новостей USD), затем блок **Вывод** "
    "(1–2 конкретных предложения). На простые односложные вопросы отвечай кратко "
    "без лишней воды.\n"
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
    {
        "type": "function",
        "function": {
            "name": "get_zone_signal_bot_data",
            "description": (
                "Получить данные сигнального бота XAUUSD (стратегия «От зоны до зоны по тренду» v2) "
                "строго из локальной БД без сетевых запросов: активную версию стратегии и параметры, "
                "сводную статистику (OPEN/TP/SL/BE/EXPIRED, Win Rate, суммарный R, MARKET_STOP и "
                "ANALYSIS_ERROR), последние 10 сигналов (Entry/SL/TP/RR, статус, exit_price, "
                "r_multiple, MFE/MAE, post_mortem_tag, post_mortem_note, контекст зоны/тренда), "
                "уроки ошибок zone_lessons и статус News Guard по ближайшим важным новостям USD. "
                "Обязательно вызывай при любых вопросах про сигнальный бот золота, v2, зоны, "
                "последний сигнал, причины TP/SL, ошибки или News Guard."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "asset": {
                        "type": "string",
                        "default": "XAUUSD",
                        "description": "Инструмент сигнального бота (по умолчанию XAUUSD).",
                    },
                    "signals_limit": {
                        "type": "integer",
                        "default": 10,
                        "description": "Количество последних сигналов (по умолчанию 10).",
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


def _get_zone_signal_bot_data_sync(
    db: Session,
    asset: str = "XAUUSD",
    signals_limit: int = 10,
) -> dict:
    """Strictly DB-only snapshot of the XAUUSD Zone Signal Bot (no network calls)."""
    from datetime import datetime, timezone

    from sqlalchemy.exc import SQLAlchemyError

    from app.models import ZoneLesson, ZoneSignal, ZoneStrategyVersion
    from app.zone_news_guard import ALMATY_TZ, check_news_blackout
    from app.zone_signal_engine import (
        _load_db_usd_events_for_news_guard,
        build_zone_bot_ai_context,
    )

    norm_asset = str(asset or "XAUUSD").upper().replace("/", "").strip() or "XAUUSD"
    limit = max(1, min(int(signals_limit or 10), 20))
    now_utc = datetime.now(timezone.utc)

    context_text = build_zone_bot_ai_context(
        db,
        asset=norm_asset,
        now_utc=now_utc,
        signals_limit=limit,
        lessons_limit=10,
        max_chars=4000,
    )

    active_strategy: dict[str, Any] = {
        "version_name": "v1",
        "mode": "intraday",
        "params": {},
    }
    try:
        active_ver = (
            db.query(ZoneStrategyVersion)
            .filter(ZoneStrategyVersion.status == "ACTIVE")
            .order_by(ZoneStrategyVersion.id.desc())
            .first()
        )
        if active_ver is not None:
            try:
                params = json.loads(active_ver.params_json or "{}")
                if not isinstance(params, dict):
                    params = {}
            except (ValueError, TypeError):
                params = {}
            active_strategy = {
                "version_name": active_ver.version_name,
                "mode": params.get("mode", "intraday"),
                "params": params,
            }
    except SQLAlchemyError:
        pass

    recent_signals: list[dict[str, Any]] = []
    summary: dict[str, Any] = {
        "total": 0,
        "open": 0,
        "tp": 0,
        "sl": 0,
        "be": 0,
        "expired": 0,
        "win_rate_pct": None,
        "total_r": 0.0,
        "market_stop": 0,
        "analysis_error": 0,
    }
    try:
        all_signals = (
            db.query(ZoneSignal)
            .filter(ZoneSignal.asset == norm_asset)
            .order_by(ZoneSignal.bar_timestamp.desc(), ZoneSignal.id.desc())
            .all()
        )
        if all_signals:
            open_cnt = sum(1 for s in all_signals if (s.status or "").upper() == "OPEN")
            tp_cnt = sum(1 for s in all_signals if (s.status or "").upper() == "TP")
            sl_cnt = sum(1 for s in all_signals if (s.status or "").upper() == "SL")
            be_cnt = sum(1 for s in all_signals if (s.status or "").upper() == "BE")
            exp_cnt = sum(1 for s in all_signals if (s.status or "").upper() == "EXPIRED")
            closed = [s for s in all_signals if (s.status or "").upper() != "OPEN"]
            decided = tp_cnt + sl_cnt
            wr = round(tp_cnt / decided * 100.0, 1) if decided > 0 else None
            total_r = round(
                sum(float(s.r_multiple) for s in closed if s.r_multiple is not None), 2
            )
            summary = {
                "total": len(all_signals),
                "open": open_cnt,
                "tp": tp_cnt,
                "sl": sl_cnt,
                "be": be_cnt,
                "expired": exp_cnt,
                "win_rate_pct": wr,
                "total_r": total_r,
                "market_stop": sum(1 for s in all_signals if s.post_mortem_tag == "MARKET_STOP"),
                "analysis_error": sum(1 for s in all_signals if s.post_mortem_tag == "ANALYSIS_ERROR"),
            }
            for s in all_signals[:limit]:
                snap = None
                if s.context_snapshot_json:
                    try:
                        snap = json.loads(s.context_snapshot_json)
                    except (ValueError, TypeError):
                        snap = None
                recent_signals.append(
                    {
                        "id": s.id,
                        "strategy_version": s.strategy_version or "v1",
                        "direction": s.direction,
                        "bar_timestamp": s.bar_timestamp.strftime("%Y-%m-%d %H:%M UTC")
                        if s.bar_timestamp
                        else None,
                        "entry_price": s.entry_price,
                        "stop_loss": s.stop_loss,
                        "take_profit": s.take_profit,
                        "rr": s.rr,
                        "status": s.status,
                        "exit_price": s.exit_price,
                        "r_multiple": s.r_multiple,
                        "mfe_r": s.mfe_r,
                        "mae_r": s.mae_r,
                        "post_mortem_tag": s.post_mortem_tag,
                        "post_mortem_note": s.post_mortem_note,
                        "reason": s.reason,
                        "context_snapshot": snap,
                    }
                )
    except SQLAlchemyError:
        pass

    lessons: list[dict[str, Any]] = []
    try:
        lesson_rows = (
            db.query(ZoneLesson)
            .order_by(ZoneLesson.created_at.desc(), ZoneLesson.id.desc())
            .limit(10)
            .all()
        )
        for row in lesson_rows:
            lessons.append(
                {
                    "id": row.id,
                    "zone_signal_id": row.zone_signal_id,
                    "strategy_version": row.strategy_version,
                    "error_code": row.error_code,
                    "lesson_text": row.lesson_text,
                }
            )
    except SQLAlchemyError:
        pass

    news_guard: dict[str, Any] = {
        "in_blackout": False,
        "status_label": "Нет данных календаря",
        "blackout_reason": None,
        "upcoming_usd_events": [],
    }
    try:
        db_events = _load_db_usd_events_for_news_guard(db, now_utc)
        guard = check_news_blackout(
            now_utc=now_utc,
            db=db,
            blackout_minutes=settings.NEWS_GUARD_BLACKOUT_MINUTES,
            events=db_events,
            check_rss=True,
            use_llm_for_rss=False,
        )
        news_guard = {
            "in_blackout": bool(guard.blocked),
            "status_label": guard.status_label,
            "blackout_reason": guard.reason if guard.blocked else None,
            "upcoming_usd_events": [
                {
                    "event": ev.get("event") or "",
                    "time_almaty": ev["time_utc"].astimezone(ALMATY_TZ).strftime("%Y-%m-%d %H:%M UTC+5")
                    if ev.get("time_utc")
                    else None,
                    "importance": ev.get("importance") or "",
                }
                for ev in (guard.upcoming_events or [])[:5]
            ],
        }
    except Exception:
        pass

    return {
        "status": "ok",
        "asset": norm_asset,
        "active_strategy": active_strategy,
        "summary": summary,
        "recent_signals": recent_signals,
        "lessons": lessons,
        "news_guard": news_guard,
        "context": context_text,
    }


async def _execute_tool(
    db: Session,
    session: dict[str, Any],
    name: str,
    args: dict,
    similar_images: list[dict] | None = None,
    chart_holder: dict[str, str] | None = None,
) -> dict:
    try:
        if name == "get_zone_signal_bot_data":
            return await run_blocking(
                _get_zone_signal_bot_data_sync,
                db,
                str(args.get("asset") or "XAUUSD"),
                int(args.get("signals_limit") or 10),
            )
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


_TOOL_STEP_TEXTS: dict[str, str] = {
    "get_zone_signal_bot_data": "Читаю данные сигнального бота…",
    "get_portfolio": "Проверяю портфель и баланс…",
    "get_trade_stats": "Анализирую статистику сделок…",
    "get_recent_trades": "Смотрю историю сделок…",
    "get_news_analysis": "Читаю свежие новости…",
    "get_news": "Читаю свежие новости…",
    "get_calendar": "Проверяю экономический календарь…",
    "get_asset_report": "Собираю отчёт по активу…",
    "get_sentiment": "Оцениваю рыночный сентимент…",
    "get_price_chart": "Строю свечной график цены…",
    "get_similar_situations": "Ищу похожие ситуации в истории…",
    "propose_new_trade": "Готовлю черновик сделки…",
}


def _tool_step_text(name: str) -> str:
    return _TOOL_STEP_TEXTS.get(name, f"Выполняю инструмент {name}…")


# Паттерны очистки дегенеративных повторов и битых HTML-обрывков в ответах LLM.
# Совпадает с >=3 подряд идущими повторами короткого текстового фрагмента (с буквами),
# например "end listend listend list..." или "итого итого итого...".
_RE_GLUED_REPEAT = re.compile(
    r"([A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё0-9 _/\-<>]{2,39}?)(?:\1){2,}",
    re.IGNORECASE,
)
_RE_SPACED_REPEAT = re.compile(
    r"\b([A-Za-zА-Яа-яЁё][^\n]{2,39}?)(?:[\s,;]+\1){2,}",
    re.IGNORECASE,
)
# Битые/лишние HTML-теги и обрывки без открывающей '<' вроде "sup>", "</list>", "<list>", "br>".
_RE_STRAY_HTML_TAG = re.compile(
    r"</?(?:list|endlist|sup|sub|span|div|font|p|ul|ol|li|br)\b[^>]*>",
    re.IGNORECASE,
)
_RE_BROKEN_HTML_TAIL = re.compile(
    r"(?<![A-Za-z0-9_])/?(?:list|endlist|sup|sub|span|div|font|br|li|ul|ol|p)>",
    re.IGNORECASE,
)


def _trim_repeat_run(text: str, pattern: re.Pattern[str]) -> str:
    """Remove >=3 consecutive repeats of a short fragment (and truncated tail echo)."""
    while True:
        match = pattern.search(text)
        if not match:
            break
        unit = match.group(1)
        start, end = match.start(), match.end()
        # Если в самом конце строки после повтора остался обрезанный кусок того же фрагмента
        # (например "end listend listend listend"), тоже подчищаем его.
        tail = text[end:]
        tail_stripped = tail.strip()
        if tail_stripped and len(tail_stripped) < len(unit) and unit.lower().startswith(tail_stripped.lower()):
            end = len(text)
        before = text[:start].rstrip(" \t")
        after = text[end:].lstrip(" \t")
        if before and after and not before.endswith("\n") and not after.startswith("\n"):
            text = before + " " + after
        else:
            text = before + after
    return text


def _sanitize_llm_text(text: str) -> str:
    """Clean degenerative token loops and broken HTML fragments while preserving Markdown."""
    if not text:
        return ""
    cleaned = str(text)
    cleaned = _trim_repeat_run(cleaned, _RE_GLUED_REPEAT)
    cleaned = _trim_repeat_run(cleaned, _RE_SPACED_REPEAT)
    cleaned = _RE_STRAY_HTML_TAG.sub("", cleaned)
    cleaned = _RE_BROKEN_HTML_TAIL.sub("", cleaned)
    # Схлопываем 3+ пустых строк и хвостовые пробелы на строках, сохраняя Markdown-структуру.
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _extract_reasoning_text(msg: Any) -> str:
    """Safely extract reasoning / reasoning_content from an LLM message if present."""
    if msg is None:
        return ""
    for attr in ("reasoning_content", "reasoning"):
        val = getattr(msg, attr, None)
        if isinstance(val, str) and val.strip():
            return val.strip()
    extra = getattr(msg, "model_extra", None)
    if isinstance(extra, dict):
        for key in ("reasoning_content", "reasoning"):
            val = extra.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


async def _run_tool_loop(
    session: dict[str, Any],
    history: list[dict],
    db: Session,
    user_text: str = "",
    on_event: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> tuple[str, list[str], list[dict], list[dict], str | None]:
    async def _emit(event: dict[str, Any]) -> None:
        if on_event is not None:
            try:
                await on_event(event)
            except Exception as exc:
                logger.debug("on_event callback failed: %s", exc)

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

    max_rounds = max(1, int(settings.VOICE_MAX_TOOL_ROUNDS))
    for _round in range(max_rounds):
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *history],
            "tools": TOOLS,
            "tool_choice": "auto",
            "max_tokens": 1500,
            "frequency_penalty": 0.2,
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
            # response_format или frequency_penalty могут не поддерживаться провайдером —
            # повторяем без них (безопасный фолбэк).
            logger.warning(
                f"LLM call with structured output / frequency_penalty failed ({exc}); "
                f"retrying without optional params"
            )
            kwargs.pop("response_format", None)
            kwargs.pop("frequency_penalty", None)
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
        reasoning_delta = _extract_reasoning_text(msg)
        if reasoning_delta:
            await _emit({"type": "thinking", "delta": reasoning_delta})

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
            await _emit({"type": "step", "tool": name, "text": _tool_step_text(name)})
            t_tool = time.monotonic()
            result = await _execute_tool(
                db, session, name, args, similar_images, chart_holder
            )
            logger.info(f"[timing]   tool {name}: {(time.monotonic() - t_tool):.1f}s")
            tool_results.append({"name": name, "data": result})
            # Для get_portfolio и get_zone_signal_bot_data возвращаем
            # pre-formatted текст из БД, чтобы LLM не галлюцинировала цифры.
            if name == "get_portfolio":
                content = format_portfolio_for_telegram(result)
            elif name == "get_zone_signal_bot_data" and isinstance(result, dict) and result.get("context"):
                content = str(result["context"])
            else:
                content = _serialize_tool_result(result)
            history.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": content,
                }
            )

    # Если лимит раундов tool-calling исчерпан, но инструменты уже вызывались
    # и данные лежат в history — делаем один финальный вызов LLM БЕЗ tools,
    # чтобы гарантированно синтезировать ответ вместо заглушки.
    if tool_calls:
        await _emit({"type": "status", "text": "Формирую итоговый ответ…"})
        synth_messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            *history,
            {
                "role": "system",
                "content": (
                    "Данные уже получены, сразу сформулируй итоговый ответ "
                    "пользователю на основе собранных результатов инструментов."
                ),
            },
        ]
        synth_kwargs: dict[str, Any] = {
            "model": model,
            "messages": synth_messages,
            "max_tokens": 1500,
            "frequency_penalty": 0.2,
            "response_format": _RESPONSE_FORMAT_SCHEMA,
        }
        if model.startswith("deepseek/"):
            synth_kwargs["extra_body"] = {"reasoning": {"effort": "none"}}

        logger.info(
            "[tool_loop] Reached max tool rounds (%d) with %d tool calls; "
            "running final synthesis without tools",
            max_rounds,
            len(tool_calls),
        )
        t_synth = time.monotonic()
        synth_resp = None
        try:
            synth_resp = await run_blocking(
                limited_completion, client.chat.completions.create, **synth_kwargs
            )
        except Exception as exc:
            logger.warning(
                f"Final synthesis with response_format / frequency_penalty failed ({exc}); "
                "retrying without optional params"
            )
            synth_kwargs.pop("response_format", None)
            synth_kwargs.pop("frequency_penalty", None)
            try:
                synth_resp = await run_blocking(
                    limited_completion, client.chat.completions.create, **synth_kwargs
                )
            except Exception as exc2:
                logger.warning(f"Final synthesis LLM call failed: {exc2}")

        if synth_resp is not None:
            logger.info(
                f"[timing]   LLM final synthesis: {(time.monotonic() - t_synth):.1f}s"
            )
            final_msg = synth_resp.choices[0].message
            synth_reasoning = _extract_reasoning_text(final_msg)
            if synth_reasoning:
                await _emit({"type": "thinking", "delta": synth_reasoning})
            final_content = (getattr(final_msg, "content", None) or "").strip()
            if final_content:
                return (
                    final_content,
                    tool_calls,
                    tool_results,
                    similar_images,
                    chart_holder.get("b64"),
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
    *,
    include_tts: bool = True,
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
            "tools_used": [],
            "tool_results": [],
            "similar_situations_images": [],
            "chart_b64": None,
            "pending_confirmation": False,
            "error": None,
        }

    token = _voice_include_tts.set(bool(include_tts))
    try:
        return await _handle_text(db, transcript, session_id)
    finally:
        _voice_include_tts.reset(token)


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


_LLM_ERROR_FALLBACK = "Не удалось связаться с моделью. Попробуйте ещё раз."
_TTS_TIMEOUT_SEC = 15.0
_voice_include_tts: ContextVar[bool] = ContextVar("voice_include_tts", default=True)
_voice_event_sink: ContextVar[
    Callable[[dict[str, Any]], Awaitable[None]] | None
] = ContextVar("voice_event_sink", default=None)


@_serialize_voice
async def _handle_text(db: Session, text: str, session_id: str | None) -> dict:
    include_tts = _voice_include_tts.get()
    on_event = _voice_event_sink.get()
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
    ) = await _run_tool_loop(session, history, db, user_text=text, on_event=on_event)
    logger.info(f"[timing] tool_loop: {(time.monotonic() - t0):.1f}s")

    if not (raw_answer or "").strip():
        raw_answer = _LLM_ERROR_FALLBACK

    llm_failed = raw_answer.strip() == _LLM_ERROR_FALLBACK

    # Парсим JSON-ответ модели (response_format с json_schema).
    # Если модель вернула валидный JSON — speech для озвучки, detail для экрана.
    # Fallback: невалидный JSON → speech = detail = raw_answer.
    speech_text, detail_text = _parse_structured_response(raw_answer)
    speech_text = _sanitize_llm_text(speech_text) or speech_text
    detail_text = _sanitize_llm_text(detail_text) or detail_text

    # В историю кладём detail (полный ответ), чтобы модель видела контекст.
    if not llm_failed:
        history.append({"role": "assistant", "content": detail_text})
    _append_turn(session, [])  # тримминг после реплики

    audio_b64: str | None = None
    audio_format: str | None = None
    if include_tts and speech_text and not llm_failed:
        try:
            # Озвучиваем КРАТКО-часть (1-3 предложения сутью);
            # всё равно прогоняем через _strip_markdown_for_speech на случай,
            # если модель добавила туда markdown.
            speak = _strip_markdown_for_speech(speech_text)
            audio = await asyncio.wait_for(
                run_blocking(_tts_sync, speak),
                timeout=_TTS_TIMEOUT_SEC,
            )
            logger.info(f"[timing] tts ({len(speak)} chars): {(time.monotonic() - t0):.1f}s")
        except asyncio.TimeoutError:
            logger.warning(f"TTS timed out after {_TTS_TIMEOUT_SEC}s; returning text only")
            audio = b""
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
        "tools_used": list(tool_calls),
        "tool_results": tool_results,
        "similar_situations_images": similar_images,
        "chart_b64": chart_b64,
        "pending_confirmation": session.get("pending_trade") is not None,
        "pending_proposal_id": (session.get("pending_trade") or {}).get("id"),
        "error": _LLM_ERROR_FALLBACK if llm_failed else None,
    }


async def stream_voice_text(
    db: Session,
    transcript: str | None,
    session_id: str | None,
    *,
    public_session_id: str | None = None,
) -> AsyncGenerator[dict[str, Any], None]:
    """Stream real tool-calling progress and reasoning events for web chat SSE."""
    resolved_public_sid = public_session_id or (
        session_id.split(":", 1)[1] if session_id and ":" in session_id else (session_id or uuid.uuid4().hex)
    )
    cleaned = str(transcript or "").strip()
    if not cleaned:
        err = "Пустой текстовый запрос."
        yield {
            "type": "final",
            "payload": {
                "session_id": resolved_public_sid,
                "transcript": "",
                "answer": err,
                "detail": err,
                "tools_used": [],
                "tool_calls": [],
                "tool_results": [],
                "similar_situations_images": [],
                "chart_b64": None,
                "pending_confirmation": False,
                "pending_proposal_id": None,
                "error": err,
            },
        }
        return

    if len(cleaned) > 10000:
        err = "Реплика слишком длинная (максимум 10000 символов)."
        yield {
            "type": "final",
            "payload": {
                "session_id": resolved_public_sid,
                "transcript": cleaned[:100],
                "answer": err,
                "detail": err,
                "tools_used": [],
                "tool_calls": [],
                "tool_results": [],
                "similar_situations_images": [],
                "chart_b64": None,
                "pending_confirmation": False,
                "pending_proposal_id": None,
                "error": err,
            },
        }
        return

    yield {"type": "status", "text": "Анализирую запрос…"}

    queue: asyncio.Queue[Any] = asyncio.Queue()
    sentinel = object()

    async def _push(ev: dict[str, Any]) -> None:
        await queue.put(ev)

    async def _worker() -> dict[str, Any]:
        sink_token = _voice_event_sink.set(_push)
        try:
            return await handle_voice_audio(
                db,
                None,
                cleaned,
                session_id,
                include_tts=False,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("stream_voice_text worker failed: %s", exc)
            return {
                "session_id": resolved_public_sid,
                "transcript": cleaned,
                "answer": _LLM_ERROR_FALLBACK,
                "detail": _LLM_ERROR_FALLBACK,
                "tools_used": [],
                "tool_calls": [],
                "tool_results": [],
                "similar_situations_images": [],
                "chart_b64": None,
                "pending_confirmation": False,
                "pending_proposal_id": None,
                "error": _LLM_ERROR_FALLBACK,
            }
        finally:
            _voice_event_sink.reset(sink_token)
            await queue.put(sentinel)

    task = asyncio.create_task(_worker())
    try:
        while True:
            item = await queue.get()
            if item is sentinel:
                break
            yield item

        result = await task
        result["session_id"] = resolved_public_sid
        result.setdefault("transcript", cleaned)
        result.setdefault("answer", result.get("error") or "")
        result.setdefault("detail", result.get("answer") or "")
        result.setdefault("tool_calls", [])
        result.setdefault("tools_used", list(result.get("tool_calls") or []))
        result.setdefault("tool_results", [])
        result.setdefault("similar_situations_images", [])
        result.setdefault("chart_b64", None)
        result.setdefault("pending_confirmation", False)
        result.setdefault("pending_proposal_id", None)
        yield {"type": "final", "payload": result}
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
