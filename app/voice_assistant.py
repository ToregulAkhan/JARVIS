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

import base64
import json
import logging
import threading
import time
import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.ai_analyzer import ModelTask, _get_model_candidates, client
from app.api import service as api_service
from app.async_helpers import run_blocking
from app.assets import ASSETS
from app.config import settings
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
    "Ты — JARVIS, персональный торговый ассистент. Отвечай кратко, по делу, "
    "на русском языке, без пустых дисклеймеров и повторяющихся оговорок.\n"
    "У тебя есть инструменты для получения РЕАЛЬНЫХ данных. Никогда не выдумывай "
    "цифры — если пользователь спрашивает про данные, вызови нужный инструмент.\n"
    "Если пользователь спросил про несколько вещей сразу — вызови несколько "
    "инструментов за один ход (например, «как золото и что по новостям» = "
    "get_asset_report + get_news_analysis).\n"
    "Понятные имена активов приводи к каноническому тикеру: "
    f"{_build_asset_hint()}\n"
    "Правила открытия сделок: используй ТОЛЬКО инструмент propose_new_trade. "
    "Сначала вызови его с confirmed=false — получишь предпросмотр сделки. Затем "
    "ОБЯЗАТЕЛЬНО задай пользователю явный вопрос на подтверждение, перечислив "
    "параметры (актив, направление, цена входа, стоп, тейк). Создавать сделку "
    "(confirmed=true) можно только если пользователь явно подтвердил её в "
    "этой или предыдущей реплике. Если инструмент вернул ошибку или просьбу "
    "уточнить параметры — спроси пользователя и не создавай сделку."
)

TOOLS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "get_portfolio",
            "description": "Текущая статистика портфеля: закрытые сделки, баланс, дисциплина. Пример: «как дела с портфелем»",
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
                "При confirmed=false возвращает предпросмотр сделки; при confirmed=true создаёт её в журнале. "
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
                    "confirmed": {"type": "boolean", "default": False},
                },
                "required": ["ticker", "direction"],
            },
        },
    },
]


# ---------------------------------------------------------------------------
# Сессии (in-memory)
# ---------------------------------------------------------------------------

_sessions: dict[str, dict[str, Any]] = {}
_sessions_lock = threading.Lock()


def _get_session(session_id: str | None) -> tuple[str, dict[str, Any]]:
    """Вернуть (session_id, session). Без id — создаём новую сессию и отдаём её id."""
    with _sessions_lock:
        if not session_id:
            session_id = uuid.uuid4().hex
        session = _sessions.get(session_id)
        if session is None:
            session = {"history": [], "pending_trade": None, "id": session_id}
            _sessions[session_id] = session
        return session_id, session


def _append_turn(session: dict[str, Any], messages: list[dict]) -> None:
    """Добавить сообщения реплики в историю, ограничив её длину.

    Обрезаем ТОЛЬКО целыми репликами (от начала до следующего user-сообщения),
    иначе tool-сообщение без своего assistant-вызова станет невалидным для API.
    """
    history = session["history"]
    history.extend(messages)
    max_len = settings.VOICE_SESSION_HISTORY_TURNS * 6
    while len(history) > max_len:
        idx = 1
        while idx < len(history) and history[idx].get("role") != "user":
            idx += 1
        if idx >= len(history):
            break  # вся история — одна реплика, не трогаем её
        del history[:idx]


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


def _tts_sync(text: str) -> bytes:
    """Диспетчер TTS по провайдеру. Возвращает mp3-байты или b"" при сбое."""
    provider = (settings.VOICE_TTS_PROVIDER or "edge").strip().lower()
    if provider == "openrouter":
        return _tts_openrouter_sync(text)
    return _tts_edge_sync(text)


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
        session["pending_trade"] = {"payload": payload, "created_at": time.time()}
        return result

    # Подтверждение
    pending = session.get("pending_trade")
    if not pending:
        return {
            "status": "stale",
            "message": "Отложенная сделка не найдена. Попросите пользователя назвать параметры заново.",
        }
    if time.time() - pending["created_at"] > settings.VOICE_PENDING_TRADE_TTL_SECONDS:
        session["pending_trade"] = None
        return {
            "status": "stale",
            "message": "Заявка на сделку устарела. Попросите пользователя повторить параметры.",
        }

    payload = pending["payload"]
    session["pending_trade"] = None
    result = await run_blocking(
        api_service.prepare_or_create_trade, db, {**payload, "confirmed": True}
    )
    return result


async def _execute_tool(
    db: Session, session: dict[str, Any], name: str, args: dict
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


async def _run_tool_loop(
    session: dict[str, Any], history: list[dict], db: Session
) -> tuple[str, list[str], list[dict]]:
    tool_calls: list[str] = []
    tool_results: list[dict] = []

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
        # DeepSeek — thinking-модель: для function-calling thinking
        # отключаем (быстрее и стабильнее), как в остальных вызовах проекта.
        if model.startswith("deepseek/"):
            kwargs["extra_body"] = {"reasoning": {"effort": "none"}}

        try:
            response = await run_blocking(client.chat.completions.create, **kwargs)
        except Exception as exc:
            logger.warning(f"LLM tool-loop call failed: {exc}")
            return (
                "Не удалось связаться с моделью. Попробуйте ещё раз.",
                tool_calls,
                tool_results,
            )

        msg = response.choices[0].message

        if not getattr(msg, "tool_calls", None):
            return (msg.content or "").strip(), tool_calls, tool_results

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
            result = await _execute_tool(db, session, name, args)
            tool_results.append({"name": name, "data": result})
            history.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": _serialize_tool_result(result),
                }
            )

    return "Не смог собрать ответ — слишком много шагов. Попробуйте переформулировать.", tool_calls, tool_results


# ---------------------------------------------------------------------------
# Публичный API
# ---------------------------------------------------------------------------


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

    if not transcript or not str(transcript).strip():
        return {"error": "Не удалось распознать речь. Попробуйте ещё раз."}

    return await _handle_text(db, str(transcript).strip(), session_id)


async def _handle_text(db: Session, text: str, session_id: str | None) -> dict:
    session_id, session = _get_session(session_id)

    history = session["history"]
    history.append({"role": "user", "content": text})

    answer, tool_calls, tool_results = await _run_tool_loop(session, history, db)
    # Ответ модели кладём в историю, чтобы следующая реплика («да») видела,
    # что JARVIS спросил подтверждение.
    history.append({"role": "assistant", "content": answer})
    _append_turn(session, [])  # тримминг после реплики

    audio_b64: str | None = None
    audio_format: str | None = None
    if answer:
        try:
            audio = await run_blocking(_tts_sync, answer)
        except Exception as exc:
            logger.warning(f"TTS failed: {exc}")
            audio = b""
        if audio:
            audio_b64 = base64.b64encode(audio).decode("ascii")
            audio_format = "mp3"

    return {
        "session_id": session_id,
        "transcript": text,
        "answer": answer,
        "audio_b64": audio_b64,
        "audio_format": audio_format,
        "tool_calls": tool_calls,
        "tool_results": tool_results,
        "pending_confirmation": session.get("pending_trade") is not None,
        "error": None,
    }
