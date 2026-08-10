"""
Voice transcription helpers — transcribe Telegram voice messages to text via
OpenRouter's audio transcriptions endpoint.

Voice is just an alternative input channel: the caller transcribes the message
and then feeds the resulting text through the SAME code path as a normal typed
message. This module only handles the download + STT call.
"""
from __future__ import annotations

import base64
import logging

import requests

from app.async_helpers import run_blocking
from app.config import settings

logger = logging.getLogger(__name__)

_TRANSCRIBE_URL = "https://openrouter.ai/api/v1/audio/transcriptions"

# Telegram voice messages are always OGG/Opus.
_VOICE_FORMAT = "ogg"
# У нас интерфейс всегда на русском — явный языковой хинт стабильнее
# автоопределения (whisper путается на коротких сообщениях с терминами).
_VOICE_LANGUAGE = "ru"

# Telegram позволяет голосовые до ~60 секунд; whisper на OpenRouter имеет
# ~60-секундный апстрим-таймаут обработки — такой запас не нужен, но короткий
# таймаут гарантирует, что зависший провайдер не застрянет надолго.
_TRANSCRIBE_TIMEOUT_SECONDS = 60


def _transcribe_sync(audio_bytes: bytes, *, model: str) -> str | None:
    """Blocking OpenRouter transcription call. Returns the text or None.

    Request shape (verified against OpenRouter docs + live /models list):
      POST /api/v1/audio/transcriptions
      { "model": <STT slug>, "input_audio": {"data": <base64>, "format": "ogg"},
        "language": "ru" }

    The JSON/base64 form (not multipart `file`) is used because we already have
    the bytes in memory and it sidesteps multipart encoding entirely.
    """
    if not settings.OPENROUTER_API_KEY:
        logger.warning("OPENROUTER_API_KEY not set — voice transcription unavailable")
        return None

    try:
        response = requests.post(
            _TRANSCRIBE_URL,
            headers={"Authorization": f"Bearer {settings.OPENROUTER_API_KEY}"},
            json={
                "model": model,
                "input_audio": {
                    "data": base64.b64encode(audio_bytes).decode("ascii"),
                    "format": _VOICE_FORMAT,
                },
                "language": _VOICE_LANGUAGE,
            },
            timeout=_TRANSCRIBE_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        data = response.json()
        text = data.get("text")
        if not text or not str(text).strip():
            logger.warning("OpenRouter transcription returned empty text")
            return None
        return str(text).strip()
    except Exception as e:
        logger.warning(f"Voice transcription failed: {e}")
        return None


async def transcribe_voice_message(update, context) -> str | None:
    """Download the voice message and transcribe it to text.

    Returns the transcribed text, or None on any failure (missing voice,
    network error, empty transcript). Never raises — callers decide how to
    surface the failure to the user.

    The blocking HTTP download + STT call runs in the executor thread via
    run_blocking, matching how every other blocking call in this project is
    wrapped (see app/async_helpers.py).
    """
    try:
        voice = update.message.voice
        if voice is None:
            return None

        file = await context.bot.get_file(voice.file_id)
        audio_bytes = bytes(await file.download_as_bytearray())
        model = settings.OPENROUTER_TRANSCRIBE_MODEL
        return await run_blocking(_transcribe_sync, audio_bytes, model=model)
    except Exception as e:
        logger.warning(f"transcribe_voice_message failed: {e}")
        return None
