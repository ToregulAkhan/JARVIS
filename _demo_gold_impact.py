"""Quick demo of explain_gold_impact() on realistic calendar events."""
from app.calendar_engine import explain_gold_impact

events = [
    ("Federal Funds Rate", "USD"),
    ("Core CPI m/m", "USD"),
    ("Non-Farm Payrolls", "USD"),
    ("Unemployment Claims", "USD"),
    ("FOMC Statement", "USD"),
    ("FOMC Press Conference", "USD"),
    ("FOMC Minutes", "USD"),
    ("Advance GDP", "USD"),
    ("Core PCE Price Index m/m", "USD"),
    ("Core Retail Sales m/m", "USD"),
    ("ISM Manufacturing PMI", "USD"),
    ("ISM Services PMI", "USD"),
    ("Consumer Confidence", "USD"),
    ("Core PPI m/m", "USD"),
    ("Trimmed Mean CPI q/q", "AUD"),
    # Irrelevant / non-gold events
    ("ECB Economic Bulletin", "EUR"),
    ("French Flash CPI m/m", "EUR"),
    ("All Industries Activity", "JPY"),
    ("Trade Balance", "CNY"),
    ("RBNZ Interest Rate Decision", "NZD"),
    ("BOE Gov Bailey Speaks", "GBP"),
]

print("=" * 80)
print("DEMO: explain_gold_impact() on realistic ForexFactory events")
print("=" * 80)
for title, currency in events:
    impact = explain_gold_impact(title, currency)
    if impact:
        print(f"\n{currency} | {title}")
        print(f"  💡 Влияет на золото: {impact}")
    else:
        print(f"\n{currency} | {title}")
        print(f"  (нет строки — событие не связано с золотом)")
print("=" * 80)