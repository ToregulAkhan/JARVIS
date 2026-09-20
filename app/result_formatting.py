"""Shared presentation of historical outcomes; no transport dependencies."""

def _similarity_outcome_label(ctx: dict) -> str:
    """Human-readable outcome string for a trade/signal context block."""
    from app.trade_result import result_kind
    kind = result_kind(ctx)
    labels = {"win": "✅ прибыль", "loss": "❌ убыток", "breakeven": "➖ безубыток"}
    if kind in labels:
        amount, pct = ctx.get("result_amount"), ctx.get("result_pct")
        suffix = f" {amount:+.2f}" if amount is not None else f" {pct:+.2f}%" if pct is not None else ""
        return labels[kind] + suffix
    was_correct = ctx.get("was_correct")
    if was_correct is True:
        return "✅ сигнал подтвердился"
    if was_correct is False:
        return "❌ сигнал не подтвердился"
    is_profit = ctx.get("is_profit")
    if is_profit is True:
        return "✅ прибыль"
    if is_profit is False:
        return "❌ убыток"
    return "—"




def result_badge(trade):
    """Transport-neutral badge backed by the canonical result classification."""
    from app.trade_result import result_kind
    return {"win": ("🟢", "Profit"), "loss": ("🔴", "Loss"),
            "breakeven": ("➖", "Breakeven"), "open": ("🟡", "Open")}.get(result_kind(trade), ("⚪", "Unknown"))
