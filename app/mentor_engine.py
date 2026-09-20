"""
Mentor engine — discipline checks and AI-generated warnings.

No new AI infrastructure — reuses _call_completion from ai_analyzer.
"""
from datetime import datetime, timezone, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from app.models import Trade
from app.trade_result import result_kind, result_kind_expression
from app.portfolio_engine import get_portfolio_stats
from app.ai_analyzer import _call_completion

_FALLBACKS = {
    "overtrading": (
        "Джарвис: Сегодня вы совершили больше трёх сделок. "
        "Рынок не терпит суеты — возьмите паузу и дождитесь чёткого сигнала."
    ),
    "losing_streak": (
        "Джарвис: Три убыточные сделки подряд — это не случайность. "
        "Остановитесь и пересмотрите свою стратегию, сэр."
    ),
    "revenge_trading_risk": (
        "Джарвис: Новая сделка открыта менее чем через 15 минут после убытка. "
        "Это похоже на попытку отыграться — эмоции сейчас ваш главный враг."
    ),
}


def _trades_today(db: Session, asset: Optional[str] = None) -> int:
    """Count trades opened today (UTC)."""
    today_start = datetime.now(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0, tzinfo=None
    )
    q = db.query(Trade).filter(Trade.opened_at >= today_start)
    if asset is not None:
        q = q.filter(Trade.asset == asset)
    return q.count()


def _last_closed_trades(db: Session, asset: Optional[str] = None, n: int = 3) -> list[Trade]:
    """Return the last N closed trades ordered by closed_at desc."""
    q = db.query(Trade).filter(Trade.status == "CLOSED")
    if asset is not None:
        q = q.filter(Trade.asset == asset)
    return q.order_by(Trade.closed_at.desc()).limit(n).all()


def _losing_streak_active(db: Session, asset: Optional[str] = None) -> bool:
    """Check if the last 3 closed trades are all losses."""
    trades = _last_closed_trades(db, asset, n=3)
    if len(trades) < 3:
        return False
    return all(
        result_kind(t) == "loss" for t in trades
    )


def _revenge_trading_active(db: Session, asset: Optional[str] = None) -> bool:
    """
    Check if a new trade was opened within 15 minutes after a losing trade was closed.
    """
    # Get the most recent closed losing trade
    q = db.query(Trade).filter(
        Trade.status == "CLOSED",
        result_kind_expression(Trade) == "loss",
    )
    if asset is not None:
        q = q.filter(Trade.asset == asset)
    last_loss = q.order_by(Trade.closed_at.desc()).first()
    if last_loss is None or last_loss.closed_at is None:
        return False

    # Check if any trade was opened within 15 min after that loss closed
    window_start = last_loss.closed_at
    window_end = window_start + timedelta(minutes=15)

    q2 = db.query(Trade).filter(
        Trade.opened_at >= window_start,
        Trade.opened_at <= window_end,
    )
    if asset is not None:
        q2 = q2.filter(Trade.asset == asset)
    # Exclude the losing trade itself
    q2 = q2.filter(Trade.id != last_loss.id)
    return q2.count() > 0


def _build_ai_prompt(
    flags: dict[str, bool],
    trades_today: int,
    win_rate: Optional[float],
    recent_outcomes: list[float],
) -> tuple[str, str]:
    """Build system prompt and user content for the AI call."""
    active_flags = [k for k, v in flags.items() if v]
    outcomes_str = ", ".join(
        f"{'+' if p > 0 else ''}{p:.2f}%" if p is not None else "N/A"
        for p in recent_outcomes
    )

    system_prompt = (
        "You are JARVIS — a calm, precise AI assistant. "
        "Respond in Russian. Keep your answer to ONE short sentence. "
        "Warn about the detected trading behavior without being overly critical. "
        "Be supportive but firm, like a professional mentor."
    )

    user_content = (
        f"Detected flags: {', '.join(active_flags)}.\n"
        f"Trades today: {trades_today}.\n"
        f"Today's win rate: {win_rate}%.\n"
        f"Recent trade outcomes: {outcomes_str}.\n\n"
        "Generate one short supportive warning sentence in Russian in the tone of JARVIS."
    )

    return system_prompt, user_content


def get_discipline_check(
    db: Session,
    asset: str = None,
) -> dict:
    """Evaluate trading discipline and return flags + optional AI message.

    Parameters
    ----------
    db : Session
        SQLAlchemy database session.
    asset : str, optional
        Filter by asset symbol (e.g. "XAUUSD").

    Returns
    -------
    dict
        {"flags": {...}, "trades_today": int, "message": str | None}
    """
    # --- 1. Numeric analysis ---
    trades_today = _trades_today(db, asset)
    stats = get_portfolio_stats(db, asset=asset, days=1)
    win_rate = stats.get("win_rate_pct")

    # --- 2. Rule-based discipline checks ---
    flags = {
        "overtrading": trades_today > 3,
        "losing_streak": _losing_streak_active(db, asset),
        "revenge_trading_risk": _revenge_trading_active(db, asset),
    }

    # --- 5. No flags ---
    if not any(flags.values()):
        return {
            "flags": flags,
            "trades_today": trades_today,
            "message": None,
        }

    # --- 3. AI message ---
    recent = _last_closed_trades(db, asset, n=5)
    recent_outcomes = [t.result_pct for t in recent if t.result_pct is not None]

    system_prompt, user_content = _build_ai_prompt(
        flags, trades_today, win_rate, recent_outcomes
    )

    message: Optional[str] = None
    try:
        raw = _call_completion(system_prompt, user_content, label="discipline-check")
        if raw and isinstance(raw, str) and len(raw.strip()) > 5:
            message = raw.strip()
    except Exception:
        pass

    # --- 4. Fallback ---
    if not message:
        active = [k for k, v in flags.items() if v]
        message = " ".join(_FALLBACKS[k] for k in active)

    return {
        "flags": flags,
        "trades_today": trades_today,
        "message": message,
    }