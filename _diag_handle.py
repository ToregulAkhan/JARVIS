"""
Диагностика полного флоу _handle_text: что возвращает модель после get_portfolio.
"""
import asyncio
import json
import logging
import sys

logging.basicConfig(level=logging.WARNING, format="%(message)s", stream=sys.stdout)
logging.getLogger("httpx").setLevel(logging.WARNING)

from app.models import db_session
from app.voice_assistant import _handle_text

async def main():
    QUERIES = [
        "состояние портфеля",
        "сколько денег на счету",
    ]
    for q in QUERIES:
        print(f"\n{'='*70}")
        print(f"ЗАПРОС: {q!r}")
        print("=" * 70)
        with db_session() as db:
            result = await _handle_text(db, q, session_id=None)
        print(f"  tool_calls: {result.get('tool_calls')}")
        print(f"  answer (первые 300): {json.dumps(result.get('answer', '')[:300], ensure_ascii=False)}")
        print(f"  speech (первые 300): {json.dumps(result.get('speech', '')[:300], ensure_ascii=False)}")
        if result.get("tool_results"):
            for tr in result["tool_results"]:
                print(f"  tool_result: {tr['name']} -> {json.dumps(tr.get('data', {}), ensure_ascii=False)[:100]}")

asyncio.run(main())