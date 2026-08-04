"""
Диагностика: вызывает ли модель get_portfolio при запросе "состояние портфеля".
"""
import json
import logging
import sys

logging.basicConfig(level=logging.WARNING, format="%(message)s", stream=sys.stdout)
logging.getLogger("httpx").setLevel(logging.WARNING)

from app.ai_analyzer import client, _get_model_candidates, ModelTask
from app.voice_assistant import SYSTEM_PROMPT, TOOLS

QUERIES = [
    "состояние портфеля",
    "проверь мой портфель",
    "сколько денег на счету",
    "покажи статистику портфеля",
]

models = _get_model_candidates(ModelTask.TEXT)
model = models[0] if models else "deepseek/deepseek-v4-pro"

for q in QUERIES:
    print(f"\n{'='*70}")
    print(f"ЗАПРОС: {q!r}")
    print("=" * 70)
    kwargs = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": q},
        ],
        "tools": TOOLS,
        "tool_choice": "auto",
        "max_tokens": 1500,
        "extra_body": {"reasoning": {"effort": "none"}},
    }
    try:
        resp = client.chat.completions.create(**kwargs)
    except Exception as e:
        print(f"  ОШИБКА: {e}")
        continue
    msg = resp.choices[0].message
    content = (msg.content or "")[:200]
    tool_calls = getattr(msg, "tool_calls", None)
    print(f"  content: {content!r}")
    if tool_calls:
        for tc in tool_calls:
            print(f"  TOOL CALL: {tc.function.name}({tc.function.arguments})")
    else:
        print("  >>> НЕТ tool_calls (модель ответила текстом без вызова)")