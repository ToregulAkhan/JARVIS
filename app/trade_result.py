"""Canonical result: net cash > price return > legacy manual flag.

Zero is breakeven, never a win/loss. Price return is not account return.
The API sends result_kind so clients never infer a competing classification.
"""
from sqlalchemy import case


def result_kind(trade) -> str:
    def get(name):
        return trade.get(name) if isinstance(trade, dict) else getattr(trade, name, None)
    if get("status") == "OPEN":
        return "open"
    for field in ("result_amount", "result_pct"):
        value = get(field)
        if value is not None:
            return "win" if value > 0 else "loss" if value < 0 else "breakeven"
    flag = get("is_profit")
    return "win" if flag is True else "loss" if flag is False else "unknown"


def result_kind_expression(model):
    """SQL equivalent kept beside the domain rule for aggregated queries."""
    numeric = lambda col: case((col > 0, "win"), (col < 0, "loss"), else_="breakeven")
    return case((model.status == "OPEN", "open"),
                (model.result_amount.is_not(None), numeric(model.result_amount)),
                (model.result_pct.is_not(None), numeric(model.result_pct)),
                (model.is_profit.is_(True), "win"), (model.is_profit.is_(False), "loss"), else_="unknown")
