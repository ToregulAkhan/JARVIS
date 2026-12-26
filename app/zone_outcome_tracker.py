"""
Shadow Outcome Tracker & Post-Mortem Classifier for XAUUSD Zone-to-Zone Signals (Stage 3).

Responsibilities:
  - Track every OPEN ZoneSignal on closed working-TF candles until TP / SL / BE / EXPIRED
  - Conservative intrabar ordering: SL is ALWAYS checked before TP on the same candle
  - Compute exit_price, closed_at, r_multiple, mfe_r, mae_r and persist a structured
    context snapshot (trend, zone touch, reaction trigger, MFE/MAE, news proximity)
  - Post-Mortem classifier (deterministic rules + optional LLM commentary via app.ai_analyzer):
      * MARKET_STOP    — normal statistical stop; rules untouched
      * ANALYSIS_ERROR — systemic error; recorded in long-term memory table `zone_lessons`
  - Deliver closed-signal outcome report to the existing JARVIS Telegram bot.
"""

from __future__ import annotations

import html
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Mapping

import pandas as pd
from sqlalchemy.orm import Session

from app.backtest.data_loader import TF_DURATIONS
from app.config import settings
from app.market_analysis import _is_closed_market_time
from app.models import ZoneLesson, ZoneSignal
from app.telegram_bot import send_telegram_message
from app.zone_signal_engine import fetch_closed_xauusd_frames_for_scanner

logger = logging.getLogger(__name__)

DEFAULT_SIGNAL_EXPIRY_DAYS = 7


@dataclass(frozen=True)
class OutcomeEvaluation:
    """Result of evaluating an OPEN ZoneSignal against subsequent closed candles."""

    closed: bool
    status: str                   # "OPEN" | "TP" | "SL" | "BE" | "EXPIRED"
    exit_price: float | None
    closed_at: datetime | None
    r_multiple: float | None
    mfe_r: float
    mae_r: float
    duration_bars: int


def _to_utc_ts(dt: datetime) -> pd.Timestamp:
    ts = pd.Timestamp(dt)
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")


def _to_naive_utc(ts: pd.Timestamp) -> datetime:
    t = pd.Timestamp(ts)
    if t.tzinfo is not None:
        t = t.tz_convert("UTC").tz_localize(None)
    return t.to_pydatetime()


def evaluate_zone_signal_on_bars(
    sig: ZoneSignal,
    closed_df: pd.DataFrame,
    *,
    spread: float = 0.30,
    move_to_be_at_1r: bool = False,
    expiry_days: int = DEFAULT_SIGNAL_EXPIRY_DAYS,
    now_utc: datetime | None = None,
) -> OutcomeEvaluation:
    """Evaluate a ZoneSignal strictly on closed bars AFTER `sig.bar_timestamp`.

    Conservative intrabar ordering: if both SL and TP lie inside the same bar's
    range, SL is always triggered first.
    """
    entry = float(sig.entry_price)
    init_sl = float(sig.stop_loss)
    tp = float(sig.take_profit)
    is_buy = (sig.direction or "").upper() == "BUY"
    risk = (entry - init_sl) if is_buy else (init_sl - entry)
    if risk <= 0.0:
        return OutcomeEvaluation(False, sig.status or "OPEN", None, None, None, 0.0, 0.0, 0)

    half_spread = float(spread) / 2.0
    sig_ts = _to_utc_ts(sig.bar_timestamp)
    now_ts = _to_utc_ts(now_utc or datetime.now(timezone.utc))

    if closed_df is None or closed_df.empty:
        if now_ts - sig_ts > pd.Timedelta(days=expiry_days):
            return OutcomeEvaluation(
                True, "EXPIRED", entry, _to_naive_utc(now_ts), 0.0, 0.0, 0.0, 0
            )
        return OutcomeEvaluation(False, "OPEN", None, None, None, 0.0, 0.0, 0)

    idx = closed_df.index
    idx_utc = idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")
    after_mask = idx_utc > sig_ts
    bars = closed_df.loc[after_mask]
    bars_idx = idx_utc[after_mask]

    if bars.empty:
        if now_ts - sig_ts > pd.Timedelta(days=expiry_days):
            return OutcomeEvaluation(
                True, "EXPIRED", entry, _to_naive_utc(now_ts), 0.0, 0.0, 0.0, 0
            )
        return OutcomeEvaluation(False, "OPEN", None, None, None, 0.0, 0.0, 0)

    opens = bars["Open"].to_numpy(dtype=float)
    highs = bars["High"].to_numpy(dtype=float)
    lows = bars["Low"].to_numpy(dtype=float)
    closes = bars["Close"].to_numpy(dtype=float)

    current_sl = init_sl
    moved_to_be = False
    max_fav = 0.0
    max_adv = 0.0
    expiry_cutoff = sig_ts + pd.Timedelta(days=expiry_days)

    for j in range(len(bars)):
        bar_ts = pd.Timestamp(bars_idx[j])
        o, h, l, c = opens[j], highs[j], lows[j], closes[j]

        if is_buy:
            b_open = o - half_spread
            b_high = h - half_spread
            b_low = l - half_spread
            b_close = c - half_spread

            # Gap checks (SL before TP)
            if b_open <= current_sl:
                exit_p = b_open
                status = "BE" if moved_to_be else "SL"
                max_adv = max(max_adv, max(0.0, entry - exit_p))
                return OutcomeEvaluation(
                    True, status, round(exit_p, 2), _to_naive_utc(bar_ts),
                    round((exit_p - entry) / risk, 3),
                    round(max_fav / risk, 3), round(max_adv / risk, 3), j + 1,
                )
            if b_open >= tp:
                exit_p = b_open
                max_fav = max(max_fav, max(0.0, exit_p - entry))
                return OutcomeEvaluation(
                    True, "TP", round(exit_p, 2), _to_naive_utc(bar_ts),
                    round((exit_p - entry) / risk, 3),
                    round(max_fav / risk, 3), round(max_adv / risk, 3), j + 1,
                )

            # Conservative intrabar order: SL ALWAYS checked before TP
            if b_low <= current_sl:
                exit_p = current_sl
                status = "BE" if moved_to_be else "SL"
                max_adv = max(max_adv, max(0.0, entry - exit_p))
                return OutcomeEvaluation(
                    True, status, round(exit_p, 2), _to_naive_utc(bar_ts),
                    round((exit_p - entry) / risk, 3),
                    round(max_fav / risk, 3), round(max_adv / risk, 3), j + 1,
                )
            if b_high >= tp:
                exit_p = tp
                max_fav = max(max_fav, max(0.0, exit_p - entry))
                return OutcomeEvaluation(
                    True, "TP", round(exit_p, 2), _to_naive_utc(bar_ts),
                    round((exit_p - entry) / risk, 3),
                    round(max_fav / risk, 3), round(max_adv / risk, 3), j + 1,
                )

            max_fav = max(max_fav, max(0.0, b_high - entry))
            max_adv = max(max_adv, max(0.0, entry - b_low))

            if move_to_be_at_1r and not moved_to_be and b_high >= entry + risk:
                current_sl = entry
                moved_to_be = True

            if bar_ts >= expiry_cutoff:
                exit_p = b_close
                return OutcomeEvaluation(
                    True, "EXPIRED", round(exit_p, 2), _to_naive_utc(bar_ts),
                    round((exit_p - entry) / risk, 3),
                    round(max_fav / risk, 3), round(max_adv / risk, 3), j + 1,
                )
        else:
            a_open = o + half_spread
            a_high = h + half_spread
            a_low = l + half_spread
            a_close = c + half_spread

            if a_open >= current_sl:
                exit_p = a_open
                status = "BE" if moved_to_be else "SL"
                max_adv = max(max_adv, max(0.0, exit_p - entry))
                return OutcomeEvaluation(
                    True, status, round(exit_p, 2), _to_naive_utc(bar_ts),
                    round((entry - exit_p) / risk, 3),
                    round(max_fav / risk, 3), round(max_adv / risk, 3), j + 1,
                )
            if a_open <= tp:
                exit_p = a_open
                max_fav = max(max_fav, max(0.0, entry - exit_p))
                return OutcomeEvaluation(
                    True, "TP", round(exit_p, 2), _to_naive_utc(bar_ts),
                    round((entry - exit_p) / risk, 3),
                    round(max_fav / risk, 3), round(max_adv / risk, 3), j + 1,
                )

            # Conservative intrabar order: SL ALWAYS checked before TP
            if a_high >= current_sl:
                exit_p = current_sl
                status = "BE" if moved_to_be else "SL"
                max_adv = max(max_adv, max(0.0, exit_p - entry))
                return OutcomeEvaluation(
                    True, status, round(exit_p, 2), _to_naive_utc(bar_ts),
                    round((entry - exit_p) / risk, 3),
                    round(max_fav / risk, 3), round(max_adv / risk, 3), j + 1,
                )
            if a_low <= tp:
                exit_p = tp
                max_fav = max(max_fav, max(0.0, entry - exit_p))
                return OutcomeEvaluation(
                    True, "TP", round(exit_p, 2), _to_naive_utc(bar_ts),
                    round((entry - exit_p) / risk, 3),
                    round(max_fav / risk, 3), round(max_adv / risk, 3), j + 1,
                )

            max_fav = max(max_fav, max(0.0, entry - a_low))
            max_adv = max(max_adv, max(0.0, a_high - entry))

            if move_to_be_at_1r and not moved_to_be and a_low <= entry - risk:
                current_sl = entry
                moved_to_be = True

            if bar_ts >= expiry_cutoff:
                exit_p = a_close
                return OutcomeEvaluation(
                    True, "EXPIRED", round(exit_p, 2), _to_naive_utc(bar_ts),
                    round((entry - exit_p) / risk, 3),
                    round(max_fav / risk, 3), round(max_adv / risk, 3), j + 1,
                )

    return OutcomeEvaluation(
        False, "OPEN", None, None, None,
        round(max_fav / risk, 3), round(max_adv / risk, 3), len(bars),
    )


def build_context_snapshot(sig: ZoneSignal, ev: OutcomeEvaluation) -> dict:
    """Structured snapshot of a closed signal's full analytical context."""
    return {
        "signal_id": sig.id,
        "asset": sig.asset,
        "strategy_version": sig.strategy_version or "v1",
        "mode": sig.mode,
        "trigger_mode": sig.trigger_mode,
        "trigger_type": sig.trigger_type,
        "direction": sig.direction,
        "bar_timestamp": sig.bar_timestamp.isoformat() if sig.bar_timestamp else None,
        "htf_bias": sig.htf_bias,
        "premium_discount_pct": sig.premium_discount_pct,
        "entry_zone": [sig.entry_zone_low, sig.entry_zone_high],
        "target_zone": [sig.target_zone_low, sig.target_zone_high],
        "zone_touch_number": sig.zone_touch_number,
        "rr_planned": sig.rr,
        "news_status": sig.news_status,
        "outcome_status": ev.status,
        "r_multiple": ev.r_multiple,
        "mfe_r": ev.mfe_r,
        "mae_r": ev.mae_r,
        "duration_bars": ev.duration_bars,
    }


def classify_post_mortem(
    sig: ZoneSignal,
    ev: OutcomeEvaluation,
    snapshot: dict,
    *,
    use_llm: bool = False,
) -> tuple[str | None, str | None, str]:
    """Classify a closed ZoneSignal outcome into (tag, error_code, note).

    - Winning/breakeven outcomes (TP / BE / positive EXPIRED): tag=None (no error).
    - Losing outcomes (SL or negative EXPIRED):
        * ANALYSIS_ERROR -> systemic flaw, recorded in `zone_lessons`.
        * MARKET_STOP    -> normal statistical stop, strategy rules untouched.
    - Deterministic rules always make the tag decision; optional LLM via
      app.ai_analyzer._call_completion only adds a concise Russian commentary.
    """
    if ev.status in ("TP", "BE") or (ev.r_multiple is not None and ev.r_multiple >= 0.0):
        return None, None, f"Отработка по плану ({ev.status}, {ev.r_multiple:+.2f}R, MFE={ev.mfe_r:.2f}R)."

    # Deterministic systemic error checks
    error_code: str | None = None
    reason_ru: str = ""

    news_str = (sig.news_status or "").lower()
    touch_num = sig.zone_touch_number or 1
    pd_pct = sig.premium_discount_pct

    if touch_num >= 4:
        error_code = "EXHAUSTED_ZONE"
        reason_ru = f"Вход в выжженную зону (касание #{touch_num} >= 4)."
    elif "⛔" in news_str or "blackout" in news_str or "через 0ч" in news_str or "через 15м" in news_str or "через 30м" in news_str:
        error_code = "NEWS_PROXIMITY_SPIKE"
        reason_ru = f"Стоп на фоне близости важной новости USD ({sig.news_status})."
    elif ev.mfe_r < 0.15 and ev.duration_bars <= 2:
        error_code = "FALSE_REACTION_IMMEDIATE_STOP"
        reason_ru = (
            f"Мгновенный стоп за {ev.duration_bars} свечи при MFE={ev.mfe_r:.2f}R — "
            f"ложная свеча реакции ({sig.trigger_type}) без импульса от зоны."
        )
    elif pd_pct is not None and (
        (sig.direction == "BUY" and pd_pct > 0.80) or (sig.direction == "SELL" and pd_pct < 0.20)
    ):
        error_code = "EXTREME_PD_MISALIGNMENT"
        reason_ru = f"Вход в невыгодной области импульса (P/D={pd_pct * 100:.0f}% для {sig.direction})."
    elif (sig.rr or 0.0) < 2.0:
        error_code = "LOW_RR_SETUP"
        reason_ru = f"Плановый RR ({sig.rr:.2f}) ниже минимального порога 2.0."

    if error_code is not None:
        tag = "ANALYSIS_ERROR"
        note = f"[ANALYSIS_ERROR:{error_code}] {reason_ru}"
    else:
        tag = "MARKET_STOP"
        note = (
            f"[MARKET_STOP] Нормальный рыночный стоп в рамках вероятности стратегии "
            f"(MFE={ev.mfe_r:.2f}R, длительность={ev.duration_bars} баров). Правила не меняем."
        )

    # Optional concise LLM commentary (never changes deterministic tag)
    if use_llm and settings.OPENROUTER_API_KEY:
        try:
            from app.ai_analyzer import _call_completion

            prompt = (
                "You are a quantitative trading reviewer for XAUUSD Zone-to-Zone strategy. "
                f"A signal closed as {ev.status} ({ev.r_multiple:+.2f}R) and was deterministically "
                f"classified as {tag} (error_code={error_code}). "
                f"Context JSON: {json.dumps(snapshot, ensure_ascii=False)}\n"
                "Write ONE concise Russian sentence (<=180 chars) summarizing the takeaway. "
                "Do not propose changing risk limits or RR<2.0. Return plain text only."
            )
            ai_comment = _call_completion(prompt, prompt, label="zone_post_mortem")
            if ai_comment:
                clean_comment = ai_comment.strip().splitlines()[0][:200]
                note = f"{note} AI: {clean_comment}"
        except Exception as exc:
            logger.warning("ZonePostMortem: LLM commentary skipped: %s", exc)

    return tag, error_code, note


def format_zone_outcome_message(sig: ZoneSignal) -> str:
    """Format closed ZoneSignal outcome & Post-Mortem report for Telegram."""
    emoji = {
        "TP": "✅",
        "SL": "❌",
        "BE": "➖",
        "EXPIRED": "⌛",
    }.get(sig.status or "", "📌")
    dir_emoji = "🟢" if sig.direction == "BUY" else "🔴"
    r_val = sig.r_multiple if sig.r_multiple is not None else 0.0
    mfe = sig.mfe_r if sig.mfe_r is not None else 0.0
    mae = sig.mae_r if sig.mae_r is not None else 0.0

    lines = [
        f"{emoji} <b>ИТОГ СИГНАЛА {html.escape(sig.asset)} #{sig.id} — {sig.status}</b>",
        "━━━━━━━━━━━━━━",
        f"📈 Направление: {dir_emoji} <b>{sig.direction}</b> ({sig.mode}/{sig.trigger_type}, {sig.strategy_version})",
        f"💰 Entry: <code>{sig.entry_price:.2f}</code> → Exit: <code>{(sig.exit_price or sig.entry_price):.2f}</code>",
        f"📊 Результат: <b>{r_val:+.2f}R</b> | MFE: <b>+{mfe:.2f}R</b> | MAE: <b>-{mae:.2f}R</b>",
    ]
    if sig.post_mortem_tag:
        pm_badge = "🧠 ANALYSIS_ERROR (записано в уроки)" if sig.post_mortem_tag == "ANALYSIS_ERROR" else "🎲 MARKET_STOP (правила не трогаем)"
        lines.append(f"🔍 Post-Mortem: <b>{pm_badge}</b>")
    if sig.post_mortem_note:
        lines.append(f"📝 {html.escape(sig.post_mortem_note)}")
    lines.append("━━━━━━━━━━━━━━")
    return "\n".join(lines)


def track_open_zone_signals(
    db: Session,
    *,
    frames: Mapping[str, pd.DataFrame] | None = None,
    now_utc: datetime | None = None,
    send_telegram: bool = True,
    use_llm_post_mortem: bool = True,
    spread: float | None = None,
) -> dict:
    """Evaluate all OPEN ZoneSignals against closed candles, record Post-Mortem, and notify Telegram.

    Makes ZERO Twelve Data requests if there are no OPEN signals or the market is closed.
    """
    open_signals = db.query(ZoneSignal).filter(ZoneSignal.status == "OPEN").all()
    if not open_signals:
        return {"checked": 0, "closed": 0, "lessons_added": 0}

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)

    if frames is None and _is_closed_market_time(pd.Timestamp(now)):
        return {"checked": 0, "closed": 0, "lessons_added": 0}

    needed_tfs = tuple(
        sorted({"15M" if s.mode == "intraday" else "1H" for s in open_signals})
    )
    market_frames = (
        dict(frames)
        if frames is not None
        else fetch_closed_xauusd_frames_for_scanner(needed_tfs, now_utc=now, asset="XAUUSD")
    )
    if not market_frames:
        return {"checked": 0, "closed": 0, "lessons_added": 0}

    used_spread = settings.ZONE_SIGNAL_SPREAD if spread is None else float(spread)
    closed_count = 0
    lessons_added = 0

    for sig in open_signals:
        work_tf = "15M" if sig.mode == "intraday" else "1H"
        work_df = market_frames.get(work_tf)
        ev = evaluate_zone_signal_on_bars(
            sig,
            work_df,
            spread=used_spread,
            now_utc=now,
        )
        sig.mfe_r = ev.mfe_r
        sig.mae_r = ev.mae_r

        if not ev.closed:
            db.add(sig)
            continue

        sig.status = ev.status
        sig.exit_price = ev.exit_price
        sig.closed_at = ev.closed_at
        sig.r_multiple = ev.r_multiple

        snapshot = build_context_snapshot(sig, ev)
        sig.context_snapshot_json = json.dumps(snapshot, ensure_ascii=False)

        tag, error_code, note = classify_post_mortem(
            sig, ev, snapshot, use_llm=use_llm_post_mortem
        )
        sig.post_mortem_tag = tag
        sig.post_mortem_note = note
        db.add(sig)

        if tag == "ANALYSIS_ERROR" and error_code:
            existing_lesson = (
                db.query(ZoneLesson)
                .filter(ZoneLesson.zone_signal_id == sig.id)
                .first()
            )
            if existing_lesson is None:
                db.add(
                    ZoneLesson(
                        zone_signal_id=sig.id,
                        strategy_version=sig.strategy_version or "v1",
                        error_code=error_code,
                        lesson_text=note,
                        context_json=sig.context_snapshot_json,
                    )
                )
                lessons_added += 1

        closed_count += 1
        db.commit()
        db.refresh(sig)

        if send_telegram:
            send_telegram_message(format_zone_outcome_message(sig))

    db.commit()
    return {
        "checked": len(open_signals),
        "closed": closed_count,
        "lessons_added": lessons_added,
    }
