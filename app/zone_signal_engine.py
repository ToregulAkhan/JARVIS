"""
Live Zone-to-Zone Trend Signal Scanner for XAUUSD (Stage 2).

Responsibilities:
  - Quota-disciplined Twelve Data fetching of CLOSED, non-weekend XAUUSD bars
  - News Guard integration (blocks signals during ±30 min USD High-Impact blackout)
  - Deterministic signal evaluation via ZoneToZoneTrendStrategy (reused from Stage 1)
  - DB deduplication via ZoneSignal unique key (asset, mode, trigger_mode, bar_timestamp)
  - Clean matplotlib candlestick chart + Telegram delivery via existing JARVIS bot
  - Inline button «✅ Вошёл в сделку» callback handler -> logs trade in JARVIS journal
"""

from __future__ import annotations

import html
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Mapping

import pandas as pd
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.backtest.config import ExecutionConfig, StrategyConfig
from app.backtest.data_loader import TF_DURATIONS, TF_TO_INTERVAL, normalize_ohlc_dataframe
from app.backtest.strategy import (
    SignalCandidate,
    ZoneToZoneTrendStrategy,
    calculate_lot_size,
    slice_closed_htf_frames,
)
from app.config import settings
from app.journal_engine import log_trade
from app.market_analysis import _closed_candles, _is_closed_market_time
from app.models import Trade, ZoneSignal
from app.telegram_bot import send_telegram_message, send_telegram_photo
from app.twelvedata_data import (
    _DAILY_QUOTA,
    get_daily_usage_snapshot,
    get_twelvedata_ohlc,
    is_twelvedata_available,
)
from app.zone_chart import render_zone_signal_chart
from app.zone_news_guard import (
    ALMATY_TZ,
    NEW_YORK_TZ,
    NewsGuardStatus,
    check_news_blackout,
    compute_pre_ny_almaty_time,
    format_news_guard_briefing,
)

logger = logging.getLogger(__name__)

# Per-timeframe in-memory bar-boundary cache so 15M scans do NOT re-fetch 1H/4H/D1
# on every 15-minute bar — keeps daily Twelve Data usage around ~120 req/day out of 800.
_tf_cache_lock = threading.Lock()
_tf_cache: dict[tuple[str, str], tuple[pd.Timestamp, pd.DataFrame]] = {}

_TF_BAR_COUNTS: dict[str, int] = {
    "15M": 300,
    "1H": 300,
    "4H": 300,
    "Daily": 300,
}

ZONE_ENTER_CALLBACK_PREFIX = "zone_enter:"


@dataclass(frozen=True)
class ScanOutcome:
    """Structured outcome returned by scan_and_dispatch_zone_signal()."""

    status: str  # "sent" | "no_signal" | "duplicate" | "blocked_by_news" | "market_closed" | "quota_reserved" | "no_data" | "send_failed"
    signal_id: int | None = None
    candidate: SignalCandidate | None = None
    news_status: NewsGuardStatus | None = None
    detail: str = ""


def _clear_tf_cache() -> None:
    """Clear in-memory scanner candle cache (used by tests)."""
    with _tf_cache_lock:
        _tf_cache.clear()


def _last_expected_closed_open(now_utc: pd.Timestamp, tf: str) -> pd.Timestamp:
    """Open timestamp of the most recent bar that should have closed by `now_utc`."""
    dur = TF_DURATIONS[tf]
    freq_map = {"15M": "15min", "1H": "1h", "4H": "4h", "Daily": "1D"}
    current_open = now_utc.floor(freq_map[tf])
    return current_open - dur


def has_scanner_quota_budget(reserve: int | None = None) -> tuple[bool, int, int]:
    """Return (allowed, used_today, max_allowed_for_scanner)."""
    keep = settings.ZONE_SIGNAL_DAILY_QUOTA_RESERVE if reserve is None else int(reserve)
    max_for_scanner = max(0, _DAILY_QUOTA - max(0, keep))
    snapshot = get_daily_usage_snapshot()
    used = int(snapshot.get("total", 0))
    return used < max_for_scanner, used, max_for_scanner


def fetch_closed_xauusd_frames_for_scanner(
    required_tfs: tuple[str, ...],
    now_utc: datetime | None = None,
    asset: str = "XAUUSD",
) -> dict[str, pd.DataFrame]:
    """Fetch closed, weekend-filtered OHLC frames from Twelve Data using bar-boundary caching."""
    if not is_twelvedata_available():
        logger.warning("ZoneScanner: TWELVEDATA_API_KEY is not configured")
        return {}

    now_ts = pd.Timestamp(now_utc or datetime.now(timezone.utc))
    if now_ts.tzinfo is None:
        now_ts = now_ts.tz_localize("UTC")
    else:
        now_ts = now_ts.tz_convert("UTC")

    frames: dict[str, pd.DataFrame] = {}
    for tf in required_tfs:
        expected_bucket = _last_expected_closed_open(now_ts, tf)
        cache_key = (asset, tf)

        with _tf_cache_lock:
            cached = _tf_cache.get(cache_key)
            if cached is not None and cached[0] == expected_bucket:
                frames[tf] = cached[1].copy()
                continue

        allowed, used, limit = has_scanner_quota_budget()
        if not allowed:
            logger.warning(
                "ZoneScanner: Twelve Data daily reserve reached (%s/%s, reserve=%s) — skipping %s",
                used, _DAILY_QUOTA, settings.ZONE_SIGNAL_DAILY_QUOTA_RESERVE, tf,
            )
            return {}

        interval = TF_TO_INTERVAL[tf]
        raw = get_twelvedata_ohlc(symbol=asset, timeframe=interval, count=_TF_BAR_COUNTS.get(tf, 300))
        if raw is None or raw.empty:
            logger.warning("ZoneScanner: empty Twelve Data response for %s/%s", asset, interval)
            return {}

        closed = _closed_candles(raw, interval)
        clean = normalize_ohlc_dataframe(closed, timeframe=tf, drop_weekends=True)
        if clean.empty:
            return {}

        with _tf_cache_lock:
            _tf_cache[cache_key] = (expected_bucket, clean.copy())
        frames[tf] = clean

    return frames


def build_enter_trade_markup(zone_signal_id: int) -> dict:
    """Build Telegram inline keyboard with the «Вошёл в сделку» button."""
    return {
        "inline_keyboard": [
            [
                {
                    "text": "✅ Вошёл в сделку",
                    "callback_data": f"{ZONE_ENTER_CALLBACK_PREFIX}{zone_signal_id}",
                }
            ]
        ]
    }


def format_zone_signal_caption(
    candidate: SignalCandidate,
    zone_signal_id: int,
    news_status: NewsGuardStatus | None = None,
    account_balance: float | None = None,
    risk_pct: float | None = None,
    asset: str = "XAUUSD",
) -> str:
    """Format concise Telegram photo caption (<= 1000 chars) for a Zone-to-Zone signal."""
    balance = settings.SIGNAL_ACCOUNT_BALANCE if account_balance is None else float(account_balance)
    r_pct = settings.SIGNAL_RISK_PCT if risk_pct is None else float(risk_pct)
    lot_calc = calculate_lot_size(
        account_balance=balance,
        risk_pct=r_pct,
        entry_price=candidate.entry_price,
        stop_loss=candidate.stop_loss,
    )

    dir_emoji = "🟢" if candidate.direction == "BUY" else "🔴"
    tf_label = "15M (Intraday)" if candidate.mode == "intraday" else "1H (Swing)"
    trig_ru = {
        "pinbar": "Pin-bar (тень ≥ 60%)",
        "engulfing": "Поглощение (Engulfing)",
        "choch": "Слом микроструктуры (CHoCH)",
    }.get(candidate.trigger_type, candidate.trigger_type)

    confl_str = ", ".join(candidate.entry_zone.confluences) if candidate.entry_zone.confluences else "структура HTF"
    pd_zone_ru = "Дисконт" if candidate.premium_discount_pct < 0.5 else "Премиум"
    news_line = html.escape(news_status.status_label) if news_status else "🟢 Окно чистое"

    bar_ts = pd.Timestamp(candidate.timestamp)
    if bar_ts.tzinfo is None:
        bar_ts = bar_ts.tz_localize("UTC")
    almaty_str = bar_ts.tz_convert(ALMATY_TZ).strftime("%d.%m %H:%M")

    lines = [
        f"🚨 <b>СИГНАЛ {html.escape(asset)} — {dir_emoji} {candidate.direction}</b> (#{zone_signal_id})",
        f"⏱ Режим: <b>{tf_label}</b> · Свеча: {almaty_str} (UTC+5)",
        "━━━━━━━━━━━━━━",
        f"💰 <b>Entry:</b> <code>{candidate.entry_price:.2f}</code>",
        f"🛑 <b>SL:</b> <code>{candidate.stop_loss:.2f}</code> (−${lot_calc.stop_distance:.2f})",
        f"🎯 <b>TP:</b> <code>{candidate.take_profit:.2f}</code>",
        f"📐 <b>RR:</b> <b>1 : {candidate.rr:.2f}</b>",
        f"⚖️ <b>Лот:</b> <b>{lot_calc.lot_size:.2f}</b> "
        f"(риск ${lot_calc.risk_usd_actual:.0f} · {r_pct:.1f}% от ${balance:,.0f})",
        "━━━━━━━━━━━━━━",
        f"📍 <b>Зона входа:</b> {candidate.entry_zone.low:.2f}–{candidate.entry_zone.high:.2f} "
        f"({candidate.entry_zone.strength}, касание #{candidate.zone_touch_number})",
        f"🏁 <b>Целевая зона:</b> {candidate.target_zone.low:.2f}–{candidate.target_zone.high:.2f}",
        f"🔎 <b>Причина:</b> тренд HTF {candidate.htf_bias}, {pd_zone_ru} ({candidate.premium_discount_pct * 100:.0f}%), "
        f"{html.escape(confl_str)}, триггер: {html.escape(trig_ru)}",
        f"🛡 <b>Новости:</b> {news_line}",
    ]
    return "\n".join(lines)


def _to_naive_utc(ts: pd.Timestamp) -> datetime:
    t = pd.Timestamp(ts)
    if t.tzinfo is not None:
        t = t.tz_convert("UTC").tz_localize(None)
    return t.to_pydatetime()


def scan_and_dispatch_zone_signal(
    db: Session,
    *,
    asset: str = "XAUUSD",
    strategy_cfg: StrategyConfig | None = None,
    exec_cfg: ExecutionConfig | None = None,
    frames: Mapping[str, pd.DataFrame] | None = None,
    now_utc: datetime | None = None,
    send_telegram: bool = True,
    check_rss: bool = True,
    use_llm_for_rss: bool = True,
) -> ScanOutcome:
    """Run one complete closed-candle scan cycle with News Guard, dedup, chart & Telegram push."""
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)

    # 1. Weekend / closed market guard (0 Twelve Data calls)
    if frames is None and _is_closed_market_time(pd.Timestamp(now)):
        return ScanOutcome(status="market_closed", detail="Рынок XAUUSD закрыт (выходные)")

    # 2. News Guard blackout check BEFORE spending Twelve Data quota
    news_status: NewsGuardStatus | None = None
    if settings.NEWS_GUARD_ENABLED:
        news_status = check_news_blackout(
            now_utc=now,
            db=db,
            blackout_minutes=settings.NEWS_GUARD_BLACKOUT_MINUTES,
            check_rss=check_rss,
            use_llm_for_rss=use_llm_for_rss,
        )
        if news_status.blocked:
            logger.info("ZoneScanner: signal scan blocked by News Guard: %s", news_status.reason)
            return ScanOutcome(
                status="blocked_by_news",
                news_status=news_status,
                detail=news_status.reason,
            )

    active_version_name = "v1"
    if strategy_cfg is not None:
        s_cfg = strategy_cfg
    else:
        try:
            from app.zone_evolution import get_active_strategy_config

            active_version_name, s_cfg = get_active_strategy_config(db)
        except Exception:
            s_cfg = StrategyConfig(
                mode="swing" if settings.ZONE_SIGNAL_MODE == "swing" else "intraday",
                trigger_mode="choch" if settings.ZONE_SIGNAL_TRIGGER == "choch" else "candlestick",
                min_rr=settings.ZONE_SIGNAL_MIN_RR,
            )
    e_cfg = exec_cfg or ExecutionConfig(
        initial_balance=settings.SIGNAL_ACCOUNT_BALANCE,
        risk_pct=settings.SIGNAL_RISK_PCT,
        spread=settings.ZONE_SIGNAL_SPREAD,
    )

    work_tf = s_cfg.working_tf
    required_htfs = tuple(dict.fromkeys((*s_cfg.trend_tfs, *s_cfg.zone_tfs, s_cfg.impulse_tf)))
    all_needed_tfs = tuple(dict.fromkeys((work_tf, *required_htfs)))

    # 3. Fetch closed bars (or use injected frames in tests)
    if frames is None:
        allowed, used, limit = has_scanner_quota_budget()
        if not allowed:
            return ScanOutcome(
                status="quota_reserved",
                news_status=news_status,
                detail=f"Twelve Data quota reserve reached ({used}/{limit})",
            )
        market_frames = fetch_closed_xauusd_frames_for_scanner(all_needed_tfs, now_utc=now, asset=asset)
    else:
        market_frames = dict(frames)

    work_df = market_frames.get(work_tf)
    if work_df is None or len(work_df) < s_cfg.atr_period + 5:
        return ScanOutcome(status="no_data", news_status=news_status, detail=f"Insufficient {work_tf} bars")

    # 4. Evaluate ONLY the latest closed working candle with strictly closed HTF bars
    last_open = pd.Timestamp(work_df.index[-1])
    if last_open.tzinfo is None:
        last_open = last_open.tz_localize("UTC")
    htf_slices = slice_closed_htf_frames(market_frames, work_tf, last_open, required_htfs)

    strategy = ZoneToZoneTrendStrategy(config=s_cfg, exec_config=e_cfg)
    candidate = strategy.evaluate_bar(
        work_df=work_df.tail(240),
        htf_frames=htf_slices,
        account_balance=e_cfg.initial_balance,
        spread=e_cfg.spread,
    )
    if candidate is None:
        return ScanOutcome(status="no_signal", news_status=news_status, detail="No valid setup on closed candle")

    bar_ts_naive = _to_naive_utc(candidate.timestamp)

    # 5. Deduplication check against zone_signals table
    existing = (
        db.query(ZoneSignal)
        .filter(
            ZoneSignal.asset == asset,
            ZoneSignal.mode == s_cfg.mode,
            ZoneSignal.trigger_mode == s_cfg.trigger_mode,
            ZoneSignal.bar_timestamp == bar_ts_naive,
        )
        .first()
    )
    if existing is not None:
        return ScanOutcome(
            status="duplicate",
            signal_id=existing.id,
            candidate=candidate,
            news_status=news_status,
            detail=f"Signal already emitted (#{existing.id})",
        )

    # 6. Persist signal record atomically (unique constraint also guards races)
    row = ZoneSignal(
        asset=asset,
        mode=s_cfg.mode,
        trigger_mode=s_cfg.trigger_mode,
        trigger_type=candidate.trigger_type,
        bar_timestamp=bar_ts_naive,
        direction=candidate.direction,
        entry_price=candidate.entry_price,
        stop_loss=candidate.stop_loss,
        take_profit=candidate.take_profit,
        rr=candidate.rr,
        atr=candidate.atr,
        lot_size=candidate.lot_size,
        risk_usd=candidate.risk_usd,
        entry_zone_low=candidate.entry_zone.low,
        entry_zone_high=candidate.entry_zone.high,
        target_zone_low=candidate.target_zone.low,
        target_zone_high=candidate.target_zone.high,
        zone_touch_number=candidate.zone_touch_number,
        htf_bias=candidate.htf_bias,
        premium_discount_pct=candidate.premium_discount_pct,
        reason=candidate.reason_summary,
        news_status=news_status.status_label if news_status else "🟢 Окно чистое",
        status="OPEN",
        sent_to_telegram=False,
        strategy_version=active_version_name,
    )
    db.add(row)
    try:
        db.commit()
        db.refresh(row)
    except IntegrityError:
        db.rollback()
        return ScanOutcome(status="duplicate", candidate=candidate, news_status=news_status)

    # 7. Render chart + deliver to existing JARVIS Telegram bot with inline button
    if send_telegram:
        caption = format_zone_signal_caption(
            candidate=candidate,
            zone_signal_id=row.id,
            news_status=news_status,
            account_balance=e_cfg.initial_balance,
            risk_pct=e_cfg.risk_pct,
            asset=asset,
        )
        markup = build_enter_trade_markup(row.id)
        try:
            chart_png = render_zone_signal_chart(work_df, candidate, asset=asset)
            sent = send_telegram_photo(chart_png, caption=caption, reply_markup=markup)
        except Exception as exc:
            logger.exception("ZoneScanner: chart render failed, falling back to text: %s", exc)
            sent = send_telegram_message(caption, reply_markup=markup)

        if sent:
            row.sent_to_telegram = True
            db.add(row)
            db.commit()
            return ScanOutcome(
                status="sent",
                signal_id=row.id,
                candidate=candidate,
                news_status=news_status,
                detail=f"Sent ZoneSignal #{row.id}",
            )
        return ScanOutcome(
            status="send_failed",
            signal_id=row.id,
            candidate=candidate,
            news_status=news_status,
            detail="Telegram delivery failed",
        )

    return ScanOutcome(
        status="sent",
        signal_id=row.id,
        candidate=candidate,
        news_status=news_status,
        detail=f"Recorded ZoneSignal #{row.id} (telegram disabled)",
    )


def send_scheduled_news_guard_briefing(
    slot: str,
    db: Session | None = None,
    now_utc: datetime | None = None,
) -> bool:
    """Send scheduled News Guard briefing (morning / midday / pre_ny) to Telegram."""
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if _is_closed_market_time(pd.Timestamp(now)):
        logger.debug("NewsGuard: skipping %s briefing while market is closed", slot)
        return False

    message = format_news_guard_briefing(slot=slot, now_utc=now, db=db)
    return send_telegram_message(message)


def record_zone_signal_trade(
    db: Session,
    zone_signal_id: int,
) -> tuple[Trade | None, bool, str]:
    """Idempotently log a ZoneSignal into the JARVIS Trade Journal when user taps «Вошёл в сделку».

    Returns (trade, created_new, user_message).
    """
    sig = db.query(ZoneSignal).filter(ZoneSignal.id == zone_signal_id).first()
    if sig is None:
        return None, False, f"❌ Сигнал #{zone_signal_id} не найден."

    if sig.trade_id is not None:
        existing_trade = db.query(Trade).filter(Trade.id == sig.trade_id).first()
        if existing_trade is not None:
            return (
                existing_trade,
                False,
                f"ℹ️ Сделка по сигналу #{sig.id} уже записана в журнал (Trade #{existing_trade.id}).",
            )

    strategy_tag = f"zone_{sig.mode}_{sig.trigger_type}"
    trade = log_trade(
        db,
        asset=sig.asset,
        direction=sig.direction,
        entry_price=sig.entry_price,
        stop_loss=sig.stop_loss,
        take_profit=sig.take_profit,
        lot_size=sig.lot_size,
        strategy_tag=strategy_tag,
        reason=sig.reason,
        notes=f"ZoneSignal #{sig.id} | RR 1:{sig.rr:.2f} | {sig.news_status or ''}".strip(),
        status="OPEN",
        commit=False,
    )
    sig.trade_id = trade.id
    db.add(sig)
    db.commit()
    db.refresh(trade)

    msg = (
        f"✅ <b>Сделка #{trade.id} записана в журнал JARVIS</b>\n"
        f"📊 {trade.asset} {'🟢 BUY' if trade.direction == 'BUY' else '🔴 SELL'} @ <b>{trade.entry_price:.2f}</b>\n"
        f"🛑 SL: {trade.stop_loss:.2f} | 🎯 TP: {trade.take_profit:.2f} | ⚖️ Лот: {trade.lot_size or 0:.2f}"
    )
    return trade, True, msg


__all__ = [
    "ALMATY_TZ",
    "NEW_YORK_TZ",
    "ZONE_ENTER_CALLBACK_PREFIX",
    "NewsGuardStatus",
    "ScanOutcome",
    "build_enter_trade_markup",
    "check_news_blackout",
    "compute_pre_ny_almaty_time",
    "fetch_closed_xauusd_frames_for_scanner",
    "format_news_guard_briefing",
    "format_zone_signal_caption",
    "has_scanner_quota_budget",
    "record_zone_signal_trade",
    "render_zone_signal_chart",
    "scan_and_dispatch_zone_signal",
    "send_scheduled_news_guard_briefing",
]
