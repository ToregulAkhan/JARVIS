"""
AI-анализ новостей через Anthropic Claude API.

Важно: промпт зафиксирован и содержит примеры (few-shot), чтобы модель
давала consistent-ответы на похожие новости, а не каждый раз по-новому.

Формат ответа — строго JSON, чтобы можно было надёжно парсить.
"""
import json
import anthropic
from app.config import settings

client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)

SYSTEM_PROMPT = """Ты — финансовый аналитик, который оценивает влияние новостей на рыночные активы.

Твоя задача: по тексту новости определить, какие активы это может затронуть,
в какую сторону (UP / DOWN / NEUTRAL) и насколько ты уверен в этой оценке (0-100).

Правила:
1. Оценивай ТОЛЬКО прямое вероятное влияние, без спекуляций на пустом месте.
2. Если новость не имеет чёткого финансового смысла — верни пустой список assets.
3. Используй стандартные тикеры: XAUUSD (золото), BTCUSD, ETHUSD, NASDAQ, SP500,
   EURUSD, USDJPY, OIL (нефть) и т.д.
4. Confidence — это НЕ вероятность роста/падения, а твоя уверенность в самой оценке.
5. Всегда объясняй причину в 1-2 предложениях.
6. Отвечай ТОЛЬКО в формате JSON, без markdown, без преамбулы.

Формат ответа:
{
  "assets": [
    {
      "ticker": "XAUUSD",
      "direction": "UP",
      "confidence": 75,
      "reasoning": "Геополитическая напряжённость увеличивает спрос на защитные активы."
    }
  ]
}

Примеры:

Новость: "Trump announces new 25% tariffs on Chinese imports starting next month"
Ответ:
{
  "assets": [
    {"ticker": "NASDAQ", "direction": "DOWN", "confidence": 70, "reasoning": "Тарифы повышают издержки для технологических компаний, зависящих от импорта из Китая."},
    {"ticker": "XAUUSD", "direction": "UP", "confidence": 65, "reasoning": "Рост неопределённости увеличивает спрос на золото как защитный актив."},
    {"ticker": "USDCNY", "direction": "UP", "confidence": 60, "reasoning": "Торговая напряжённость обычно ослабляет юань относительно доллара."}
  ]
}

Новость: "Local bakery in Paris wins award for best croissant"
Ответ:
{
  "assets": []
}

Новость: "Fed Chair Powell signals possible rate cut in September amid cooling inflation"
Ответ:
{
  "assets": [
    {"ticker": "SP500", "direction": "UP", "confidence": 72, "reasoning": "Снижение ставок обычно поддерживает рост фондового рынка за счёт удешевления кредита."},
    {"ticker": "XAUUSD", "direction": "UP", "confidence": 68, "reasoning": "Ожидание снижения ставок ослабляет доллар, что поддерживает золото."},
    {"ticker": "DXY", "direction": "DOWN", "confidence": 70, "reasoning": "Снижение ставок снижает привлекательность доллара для инвесторов."}
  ]
}
"""


def analyze_news(title: str) -> list[dict]:
    """
    Отправляет заголовок новости в Claude и возвращает список оценённых активов.
    В случае ошибки парсинга или API — возвращает пустой список (новость пропускается).
    """
    if not settings.ANTHROPIC_API_KEY:
        print("[ai_analyzer] ANTHROPIC_API_KEY не задан — пропускаю анализ")
        return []

    try:
        response = client.messages.create(
            model=settings.CLAUDE_MODEL,
            max_tokens=500,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": f"Новость: \"{title}\"\nОтвет:"}],
        )
        raw_text = response.content[0].text.strip()

        # На случай если модель всё же обернёт JSON в ```
        raw_text = raw_text.replace("```json", "").replace("```", "").strip()

        parsed = json.loads(raw_text)
        return parsed.get("assets", [])

    except json.JSONDecodeError as e:
        print(f"[ai_analyzer] Не удалось распарсить JSON: {e}")
        return []
    except Exception as e:
        print(f"[ai_analyzer] Ошибка вызова Claude API: {e}")
        return []
