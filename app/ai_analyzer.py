"""
AI-анализ новостей через OpenRouter.
"""

import json
from openai import OpenAI
from app.config import settings

client = OpenAI(
    api_key=settings.OPENROUTER_API_KEY,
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


def analyze_news(title: str) -> list[dict]:

    if not settings.OPENROUTER_API_KEY:
        print("[AI] OPENROUTER_API_KEY отсутствует")
        return []

    try:
        response = client.chat.completions.create(
            model=settings.OPENROUTER_MODEL,
            temperature=0.2,
            messages=[
                {
                    "role": "system",
                    "content": SYSTEM_PROMPT,
                },
                {
                    "role": "user",
                    "content": title,
                },
            ],
        )

        text = response.choices[0].message.content.strip()

        print("\n==========================")
        print("[NEWS]", title)
        print("[RAW]")
        print(text)
        print("==========================\n")

        # Убираем ```json
        text = text.replace("```json", "")
        text = text.replace("```", "").strip()

        data = json.loads(text)

        assets = data.get("assets", [])

        print("[PARSED]", assets)

        if isinstance(assets, list):
            return assets

        return []

    except Exception as e:
        print("[AI ERROR]", e)
        return []