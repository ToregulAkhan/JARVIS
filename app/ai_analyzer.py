"""
AI-анализ новостей через OpenRouter.

Возвращает:
- list[dict] — успешный ответ (может быть пустым, если новость не про золото)
- None — сбой API / сети / исчерпаны ретраи (новость НЕльзя помечать обработанной)
"""

import json
import logging
import time

from openai import OpenAI
from app.config import settings

logger = logging.getLogger(__name__)

client = OpenAI(
    api_key=settings.OPENROUTER_API_KEY or "missing",
    base_url="https://openrouter.ai/api/v1",
)

SYSTEM_PROMPT = """
Ты профессиональный финансовый аналитик.

Проанализируй заголовок новости.

Найди влияние ТОЛЬКО на золото (XAUUSD).

Если новость не влияет на золото — верни:

{
  "assets": []
}

Если влияет, верни:

{
  "assets":[
    {
      "ticker":"XAUUSD",
      "direction":"UP",
      "confidence":80,
      "reasoning":"Краткое объяснение."
    }
  ]
}

Верни ТОЛЬКО JSON.
Без ```json и без какого-либо текста.
"""

_RETRYABLE_MARKERS = ("429", "500", "502", "503", "504", "timeout", "timed out")


def _is_retryable(error: Exception) -> bool:
    text = str(error).lower()
    return any(marker in text for marker in _RETRYABLE_MARKERS)


def analyze_news(title: str) -> list[dict] | None:
    """
    Успех → список активов (возможно пустой).
    Сбой → None (вызывающий код не должен ставить is_processed=True).
    """
    if not settings.OPENROUTER_API_KEY:
        logger.error("OPENROUTER_API_KEY отсутствует")
        return None

    last_error: Exception | None = None

    for attempt in range(1, settings.OPENROUTER_MAX_RETRIES + 1):
        try:
            response = client.chat.completions.create(
                model=settings.OPENROUTER_MODEL,
                temperature=0.2,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": title},
                ],
            )

            content = response.choices[0].message.content
            if not content:
                raise ValueError("Пустой ответ модели")

            text = content.strip()
            logger.debug(f"[NEWS] {title}")
            logger.debug(f"[RAW] {text}")

            text = text.replace("```json", "").replace("```", "").strip()
            data = json.loads(text)

            assets = data.get("assets", [])
            if not isinstance(assets, list):
                logger.warning(
                    f"AI вернул assets не списком для новости '{title}': {assets!r}"
                )
                return []

            logger.info(f"[PARSED] {title!r} -> {len(assets)} актив(ов)")
            return assets

        except json.JSONDecodeError as e:
            # Невалидный JSON от модели — повтор обычно бесполезен.
            # Считаем «успешным пустым» анализом, чтобы не крутить одну новость вечно.
            logger.error(f"AI вернул невалидный JSON для новости '{title}': {e}")
            return []

        except Exception as e:
            last_error = e
            if attempt < settings.OPENROUTER_MAX_RETRIES and _is_retryable(e):
                wait = 2 ** (attempt - 1)
                logger.warning(
                    f"Временная ошибка AI (попытка {attempt}/{settings.OPENROUTER_MAX_RETRIES}) "
                    f"для '{title}': {e}. Повтор через {wait}с."
                )
                time.sleep(wait)
                continue

            logger.error(f"Ошибка AI для новости '{title}': {e}")
            return None

    logger.error(
        f"Не удалось получить ответ AI после всех попыток для '{title}': {last_error}"
    )
    return None
