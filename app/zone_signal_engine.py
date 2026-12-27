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
from datetime import datetime, timedelta, timezone
import json
from typing import Mapping

import pandas as pd
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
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
from app.models import EconomicEvent, Trade, ZoneLesson, ZoneSignal, ZoneStrategyVersion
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
    asset: str = "XAUUSD",
) -> str:
    """Format concise Telegram photo caption (<= 1000 chars) for a Zone-to-Zone signal."""
    del news_status  # News Guard still blocks dangerous windows; keep alert text focused on setup geometry.
    stop_distance = abs(float(candidate.entry_price) - float(candidate.stop_loss))
    dir_emoji = "🟢" if candidate.direction == "BUY" else "🔴"
    tf_label = "15M (Intraday)" if candidate.mode == "intraday" else "1H (Swing)"
    trig_ru = {
        "pinbar": "Pin-bar",
        "engulfing": "Поглощение (Engulfing)",
        "choch": "Слом микроструктуры (CHoCH)",
    }.get(candidate.trigger_type, candidate.trigger_type)

    confl_str = ", ".join(candidate.entry_zone.confluences) if candidate.entry_zone.confluences else "структура HTF"
    pd_zone_ru = "Дисконт" if candidate.premium_discount_pct < 0.5 else "Премиум"

    bar_ts = pd.Timestamp(candidate.timestamp)
    if bar_ts.tzinfo is None:
        bar_ts = bar_ts.tz_localize("UTC")
    almaty_str = bar_ts.tz_convert(ALMATY_TZ).strftime("%d.%m %H:%M")

    lines = [
        f"🚨 <b>СИГНАЛ {html.escape(asset)} — {dir_emoji} {candidate.direction}</b> (#{zone_signal_id})",
        f"⏱ Режим: <b>{tf_label}</b> · Свеча: {almaty_str} (UTC+5)",
        "━━━━━━━━━━━━━━",
        f"💰 <b>Entry:</b> <code>{candidate.entry_price:.2f}</code>",
        f"🛑 <b>SL:</b> <code>{candidate.stop_loss:.2f}</code> (−${stop_distance:.2f})",
        f"🎯 <b>TP:</b> <code>{candidate.take_profit:.2f}</code>",
        f"📐 <b>RR:</b> <b>1 : {candidate.rr:.2f}</b>",
        "━━━━━━━━━━━━━━",
        f"📍 <b>Зона входа:</b> {candidate.entry_zone.low:.2f}–{candidate.entry_zone.high:.2f} "
        f"({candidate.entry_zone.strength}, касание #{candidate.zone_touch_number})",
        f"🏁 <b>Целевая зона:</b> {candidate.target_zone.low:.2f}–{candidate.target_zone.high:.2f}",
        f"🔎 <b>Причина:</b> тренд HTF {candidate.htf_bias}, {pd_zone_ru} ({candidate.premium_discount_pct * 100:.0f}%), "
        f"{html.escape(confl_str)}, триггер: {html.escape(trig_ru)}",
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

    # 7. Render chart + deliver to existing JARVIS Telegram bot (no inline buttons)
    if send_telegram:
        caption = format_zone_signal_caption(
            candidate=candidate,
            zone_signal_id=row.id,
            news_status=news_status,
            asset=asset,
        )
        try:
            chart_png = render_zone_signal_chart(work_df, candidate, asset=asset)
            sent = send_telegram_photo(chart_png, caption=caption)
        except Exception as exc:
            logger.exception("ZoneScanner: chart render failed, falling back to text: %s", exc)
            sent = send_telegram_message(caption)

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


def _truncate_str(value: str | None, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def _load_db_usd_events_for_news_guard(db: Session, now_utc: datetime) -> list[dict]:
    """Load recent/upcoming USD events strictly from the local EconomicEvent table (no network)."""
    offset_hours = int(getattr(settings, "USER_TIMEZONE_OFFSET_HOURS", 5))
    target_tz = timezone(timedelta(hours=offset_hours))
    now_local_naive = now_utc.astimezone(target_tz).replace(tzinfo=None)
    window_start = now_local_naive - timedelta(hours=2)
    window_end = now_local_naive + timedelta(hours=24)

    rows = (
        db.query(EconomicEvent)
        .filter(
            EconomicEvent.currency == "USD",
            EconomicEvent.event_date >= window_start,
            EconomicEvent.event_date <= window_end,
        )
        .order_by(EconomicEvent.event_date.asc())
        .limit(30)
        .all()
    )
    events: list[dict] = []
    for row in rows:
        if row.event_date is None:
            continue
        ev_utc = row.event_date.replace(tzinfo=target_tz).astimezone(timezone.utc)
        events.append(
            {
                "currency": row.currency,
                "importance": row.importance or "",
                "event": row.title or "",
                "time_utc": ev_utc,
                "forecast": row.forecast or "",
                "previous": row.previous or "",
                "actual": row.actual or "",
            }
        )
    return events


def build_zone_bot_ai_context(
    db: Session,
    *,
    asset: str = "XAUUSD",
    now_utc: datetime | None = None,
    signals_limit: int = 10,
    lessons_limit: int = 7,
    max_chars: int = 3200,
) -> str:
    """Build a compact, DB-only context block of the XAUUSD Zone Signal Bot for AI chat.

    Strictly offline (zero network calls) and resilient to empty or legacy schemas.
    """
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)

    lines: list[str] = ["=== ZONE SIGNAL BOT DATA ==="]

    # 1. Active strategy version
    try:
        active_ver = (
            db.query(ZoneStrategyVersion)
            .filter(ZoneStrategyVersion.status == "ACTIVE")
            .order_by(ZoneStrategyVersion.id.desc())
            .first()
        )
    except SQLAlchemyError:
        active_ver = None

    if active_ver is not None:
        try:
            params = json.loads(active_ver.params_json or "{}")
        except (ValueError, TypeError):
            params = {}
        mode = params.get("mode", "intraday")
        trig = params.get("trigger_mode", "candlestick")
        min_rr = params.get("min_rr", 2.0)
        use_pd = params.get("use_premium_discount", True)
        tp_mode = params.get("tp_fallback_mode", "strong_only")
        pin_ratio = params.get("pinbar_wick_ratio", 0.60)
        max_touches = params.get("max_zone_touches", 3)
        pd_desc = (
            f"P/D<{int(params.get('discount_threshold', 0.5) * 100)}%"
            if use_pd
            else "P/D=off"
        )
        lines.append(
            f"Active strategy: {active_ver.version_name} (mode={mode}, trigger={trig}, "
            f"min_rr={min_rr}, {pd_desc}, tp_mode={tp_mode}, pin_wick>={pin_ratio}, max_touches={max_touches})"
        )
    else:
        lines.append("Active strategy: v1 (default; no active row in zone_strategy_versions)")

    # 2. Summary statistics + last 10 signals
    try:
        all_signals = (
            db.query(ZoneSignal)
            .filter(ZoneSignal.asset == asset)
            .order_by(ZoneSignal.bar_timestamp.desc(), ZoneSignal.id.desc())
            .all()
        )
    except SQLAlchemyError:
        all_signals = []

    total_cnt = len(all_signals)
    if total_cnt == 0:
        lines.append(f"Signals summary ({asset}): 0 signals yet.")
    else:
        open_cnt = sum(1 for s in all_signals if (s.status or "").upper() == "OPEN")
        tp_cnt = sum(1 for s in all_signals if (s.status or "").upper() == "TP")
        sl_cnt = sum(1 for s in all_signals if (s.status or "").upper() == "SL")
        be_cnt = sum(1 for s in all_signals if (s.status or "").upper() == "BE")
        exp_cnt = sum(1 for s in all_signals if (s.status or "").upper() == "EXPIRED")
        closed_signals = [s for s in all_signals if (s.status or "").upper() != "OPEN"]
        decided = tp_cnt + sl_cnt
        wr_str = f"{(tp_cnt / decided * 100.0):.1f}%" if decided > 0 else "N/A"
        total_r = sum(float(s.r_multiple) for s in closed_signals if s.r_multiple is not None)
        ms_cnt = sum(1 for s in all_signals if s.post_mortem_tag == "MARKET_STOP")
        ae_cnt = sum(1 for s in all_signals if s.post_mortem_tag == "ANALYSIS_ERROR")

        lines.append(
            f"Signals summary ({asset}): total={total_cnt}, OPEN={open_cnt}, "
            f"TP={tp_cnt}, SL={sl_cnt}, BE={be_cnt}, EXPIRED={exp_cnt}, "
            f"WinRate(TP/SL)={wr_str}, total_R={total_r:+.2f}R, "
            f"MARKET_STOP={ms_cnt}, ANALYSIS_ERROR={ae_cnt}"
        )

        # 3. Last N signals (newest first)
        lines.append(f"Recent zone signals (newest first, up to {signals_limit}):")
        for idx, s in enumerate(all_signals[:signals_limit]):
            ts_str = s.bar_timestamp.strftime("%Y-%m-%d %H:%M UTC") if s.bar_timestamp else "—"
            exit_str = f"{s.exit_price:.2f}" if s.exit_price is not None else "—"
            r_str = f"{s.r_multiple:+.2f}R" if s.r_multiple is not None else "—"
            mfe_str = f"+{s.mfe_r:.2f}R" if s.mfe_r is not None else "—"
            mae_str = f"-{s.mae_r:.2f}R" if s.mae_r is not None else "—"
            pm_tag = s.post_mortem_tag or "—"
            pm_note = _truncate_str(s.post_mortem_note, 110) if s.post_mortem_note else "—"

            sig_line = (
                f"  #{s.id} [{s.strategy_version or 'v1'}] {s.direction} @ {ts_str} | "
                f"entry={s.entry_price:.2f} sl={s.stop_loss:.2f} tp={s.take_profit:.2f} RR=1:{s.rr:.2f} | "
                f"status={s.status} exit={exit_str} R={r_str} MFE={mfe_str} MAE={mae_str} | "
                f"pm={pm_tag} ({pm_note})"
            )
            lines.append(sig_line)

            # Freshest 1-3 signals: compact context snapshot summary
            if idx < 3:
                snap: dict = {}
                if s.context_snapshot_json:
                    try:
                        parsed = json.loads(s.context_snapshot_json)
                        if isinstance(parsed, dict):
                            snap = parsed
                    except (ValueError, TypeError):
                        snap = {}
                htf = snap.get("htf_bias") or s.htf_bias or "—"
                ez = snap.get("entry_zone")
                if isinstance(ez, list) and len(ez) == 2 and ez[0] is not None and ez[1] is not None:
                    ez_str = f"{float(ez[0]):.2f}-{float(ez[1]):.2f}"
                elif s.entry_zone_low is not None and s.entry_zone_high is not None:
                    ez_str = f"{s.entry_zone_low:.2f}-{s.entry_zone_high:.2f}"
                else:
                    ez_str = "—"
                touch_n = snap.get("zone_touch_number") or s.zone_touch_number or "—"
                trig_t = snap.get("trigger_type") or s.trigger_type or "—"
                pd_val = snap.get("premium_discount_pct")
                if pd_val is None:
                    pd_val = s.premium_discount_pct
                pd_str = f"{float(pd_val) * 100:.0f}%" if pd_val is not None else "—"
                reason_short = _truncate_str(s.reason, 110) if s.reason else ""
                ctx_extra = f" | reason={reason_short}" if reason_short else ""
                lines.append(
                    f"    context: HTF={htf}, zone={ez_str} (touch #{touch_n}), "
                    f"trigger={trig_t}, P/D={pd_str}{ctx_extra}"
                )

    # 4. Recent lessons (Hermes long-term error memory)
    try:
        lessons = (
            db.query(ZoneLesson)
            .order_by(ZoneLesson.created_at.desc(), ZoneLesson.id.desc())
            .limit(lessons_limit)
            .all()
        )
    except SQLAlchemyError:
        lessons = []

    if lessons:
        lines.append(f"Recent error lessons (zone_lessons, last {len(lessons)}):")
        for les in lessons:
            sig_ref = f"sig#{les.zone_signal_id}" if les.zone_signal_id else "general"
            lines.append(
                f"  - [{les.error_code}] ({les.strategy_version}, {sig_ref}): "
                f"{_truncate_str(les.lesson_text, 120)}"
            )
    else:
        lines.append("Recent error lessons (zone_lessons): none yet.")

    # 5. News Guard status strictly from local DB (zero network requests)
    try:
        db_events = _load_db_usd_events_for_news_guard(db, now)
        guard = check_news_blackout(
            now_utc=now,
            db=db,
            blackout_minutes=settings.NEWS_GUARD_BLACKOUT_MINUTES,
            events=db_events,
            check_rss=True,
            use_llm_for_rss=False,
        )
        lines.append(f"News Guard (USD, DB-only): {guard.status_label}")
        if guard.upcoming_events:
            up_parts = []
            for ev in guard.upcoming_events[:3]:
                t_almaty = ev["time_utc"].astimezone(ALMATY_TZ).strftime("%H:%M")
                up_parts.append(f"{t_almaty} UTC+5 {ev['event']}")
            lines.append("Upcoming High-Impact USD: " + "; ".join(up_parts))
    except Exception as exc:
        logger.debug("build_zone_bot_ai_context: DB news guard skipped: %s", exc)
        lines.append("News Guard (USD, DB-only): unavailable (no calendar data in DB)")

    block = "\n".join(lines)
    if len(block) > max_chars:
        block = block[: max_chars - 1].rstrip() + "…"
    return block


__all__ = [
    "ALMATY_TZ",
    "NEW_YORK_TZ",
    "ZONE_ENTER_CALLBACK_PREFIX",
    "NewsGuardStatus",
    "ScanOutcome",
    "build_enter_trade_markup",
    "build_zone_bot_ai_context",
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
