"""
News Guard for XAUUSD Zone-to-Zone Trend Scanner.

Built on top of app/calendar_engine.py with:
  - Asia/Almaty (UTC+5) user schedule + automatic DST via America/New_York
  - Scheduled Telegram briefings:
      * Morning (08:00-09:00 Asia/Almaty)
      * Midday  (13:00-14:00 Asia/Almaty)
      * Pre-NY  (30 min before NY Gold/FX open 08:00 America/New_York, auto-DST)
  - News Blackout ±30 minutes around High-Impact USD macro releases
    (CPI, NFP, FOMC, PPI, PCE, Retail Sales, Jobless Claims, Fed speeches)
  - Optional sudden breaking RSS check (deterministic keyword pre-filter,
    optional LLM verification only when breaking shock headlines appear).
"""

from __future__ import annotations

import html
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.calendar_engine import get_current_week_events, get_today_events
from app.config import settings

logger = logging.getLogger(__name__)

ALMATY_TZ = ZoneInfo("Asia/Almaty")
NEW_YORK_TZ = ZoneInfo("America/New_York")

# NY Gold/FX session opens at 08:00 America/New_York (major US macro releases
# CPI/NFP/PPI/Jobless/Retail Sales hit at 08:30 ET). Pre-NY briefing runs
# 30 minutes prior at 07:30 America/New_York (16:30 Almaty EDT / 17:30 Almaty EST).
PRE_NY_HOUR_ET = 7
PRE_NY_MINUTE_ET = 30

# High-Impact USD macro keywords that trigger the ±30 min News Blackout
HIGH_IMPACT_USD_KEYWORDS: tuple[str, ...] = (
    "cpi",
    "consumer price",
    "nfp",
    "non-farm",
    "nonfarm",
    "payroll",
    "fomc",
    "federal funds rate",
    "fed chair",
    "powell",
    "fed gov",
    "fed vice chair",
    "fomc member",
    "ppi",
    "producer price",
    "pce",
    "retail sales",
    "jobless claims",
    "unemployment claims",
    "unemployment rate",
    "initial claims",
    "fed speaks",
    "speaks",
)

# Sudden breaking RSS headline keywords that warrant an extra shock check
SUDDEN_SHOCK_RSS_KEYWORDS: tuple[str, ...] = (
    "emergency rate",
    "unscheduled fed",
    "powell says",
    "fed chair powell",
    "fomc",
    "missile strike",
    "war declared",
    "nuclear",
    "bank collapse",
    "flash crash",
    "tariff shock",
    "cpi jumps",
    "cpi surges",
    "cpi plunges",
    "nfp shock",
    "payrolls surge",
    "payrolls plunge",
)


@dataclass(frozen=True)
class NewsGuardStatus:
    """Result of evaluating News Blackout and upcoming USD macro risk."""

    blocked: bool
    reason: str
    status_label: str
    blocking_events: list[dict] = field(default_factory=list)
    upcoming_events: list[dict] = field(default_factory=list)
    rss_alert: str | None = None


def is_high_impact_usd_blackout_event(event: dict) -> bool:
    """Return True if a calendar event should trigger the USD High-Impact blackout."""
    currency = str(event.get("currency") or "").strip().upper()
    if currency != "USD":
        return False
    importance = str(event.get("importance") or "").strip().lower()
    title_lower = str(event.get("event") or event.get("title") or "").strip().lower()
    if not title_lower:
        return False

    keyword_hit = any(kw in title_lower for kw in HIGH_IMPACT_USD_KEYWORDS)
    if importance == "high":
        # Every High-impact USD event matching our core macro list (or Fed speech)
        # blocks signals; generic High USD speeches also match "speaks".
        return keyword_hit or ("fed" in title_lower) or ("treasury" in title_lower)

    # Some calendar feeds mark Powell / FOMC / Jobless Claims as Medium — still respect core releases
    core_always_block = (
        "cpi",
        "non-farm",
        "nonfarm",
        "fomc",
        "federal funds rate",
        "powell",
        "ppi",
        "retail sales",
        "unemployment claims",
        "jobless claims",
    )
    return any(kw in title_lower for kw in core_always_block)


def compute_pre_ny_almaty_time(ref_utc: datetime) -> datetime:
    """Return the Asia/Almaty aware datetime for the Pre-NY briefing on `ref_utc`'s NY date.

    Automatically handles US Daylight Saving Time:
      - Summer (EDT, UTC-4): 07:30 NY -> 16:30 Asia/Almaty (UTC+5)
      - Winter (EST, UTC-5): 07:30 NY -> 17:30 Asia/Almaty (UTC+5)
    """
    if ref_utc.tzinfo is None:
        ref_utc = ref_utc.replace(tzinfo=timezone.utc)
    ny_local = ref_utc.astimezone(NEW_YORK_TZ)
    pre_ny_ny = ny_local.replace(
        hour=PRE_NY_HOUR_ET,
        minute=PRE_NY_MINUTE_ET,
        second=0,
        microsecond=0,
    )
    return pre_ny_ny.astimezone(ALMATY_TZ)


def _load_usd_calendar_events(now_utc: datetime, db=None) -> list[dict]:
    """Load today's + current week's USD events from app.calendar_engine without raising."""
    events_by_key: dict[tuple, dict] = {}
    try:
        today_rows = get_today_events(
            min_importance="medium",
            allowed_currencies={"USD"},
            offset_hours=settings.USER_TIMEZONE_OFFSET_HOURS,
            db=db,
        )
        for row in today_rows:
            t_utc = row.get("time_utc")
            if t_utc is not None:
                events_by_key[(t_utc.isoformat(), row.get("event", ""))] = row
    except Exception as exc:
        logger.warning("NewsGuard: get_today_events failed: %s", exc)

    try:
        week_rows, _ = get_current_week_events(
            offset_hours=settings.USER_TIMEZONE_OFFSET_HOURS,
            db=db,
            now_utc=now_utc,
            include_unknown_high=True,
        )
        for row in week_rows:
            t_utc = row.get("time_utc")
            if t_utc is not None:
                events_by_key.setdefault((t_utc.isoformat(), row.get("event", "")), row)
    except Exception as exc:
        logger.warning("NewsGuard: get_current_week_events failed: %s", exc)

    rows = list(events_by_key.values())
    rows.sort(key=lambda r: r["time_utc"])
    return rows


def check_sudden_rss_risk(
    db,
    now_utc: datetime | None = None,
    lookback_minutes: int = 45,
    use_llm: bool = False,
) -> str | None:
    """Check recent RSS headlines in DB for sudden breaking gold/USD shocks.

    Deterministic keyword pre-filter runs first (zero LLM cost on quiet news).
    Only if a breaking shock headline is detected and `use_llm=True` with an
    OPENROUTER_API_KEY configured does it ask the LLM to verify whether the
    headline represents an acute volatility shock for XAUUSD.
    """
    if db is None:
        return None
    from app.models import News

    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is not None:
        now_naive = now.astimezone(timezone.utc).replace(tzinfo=None)
    else:
        now_naive = now

    cutoff = now_naive - timedelta(minutes=lookback_minutes)
    recent = (
        db.query(News)
        .filter(News.fetched_at >= cutoff)
        .order_by(News.fetched_at.desc())
        .limit(25)
        .all()
    )

    suspects = [
        item for item in recent
        if any(kw in (item.title or "").lower() for kw in SUDDEN_SHOCK_RSS_KEYWORDS)
    ]
    if not suspects:
        return None

    top_title = (suspects[0].title or "").strip()
    if not use_llm or not settings.OPENROUTER_API_KEY:
        return f"Внезапная RSS-новость: {top_title}"

    try:
        from app.ai_analyzer import _call_completion

        headlines = "\n".join(f"- {s.title}" for s in suspects[:5])
        prompt = (
            "You are a risk guard for XAUUSD (Gold) trading. "
            "Determine if any of these breaking headlines from the last 45 minutes "
            "is an ACUTE unexpected volatility shock (emergency Fed action, sudden war escalation, "
            "major surprise macro release) that should pause new XAUUSD entries right now. "
            'Respond ONLY with JSON: {"shock": true or false, "reason_ru": "short reason in Russian"}.\n\n'
            f"Headlines:\n{headlines}"
        )
        raw = _call_completion(prompt, prompt, label="news_guard_rss_shock")
        if raw:
            cleaned = raw.replace("```json", "").replace("```", "").strip()
            parsed = json.loads(cleaned)
            if parsed.get("shock"):
                reason = str(parsed.get("reason_ru") or top_title).strip()
                return f"Внезапный новостной риск (RSS): {reason}"
            return None
    except Exception as exc:
        logger.warning("NewsGuard: LLM RSS shock check failed, falling back to headline alert: %s", exc)
        return f"Внезапная RSS-новость: {top_title}"

    return None


def check_news_blackout(
    now_utc: datetime | None = None,
    db=None,
    blackout_minutes: int | None = None,
    events: list[dict] | None = None,
    check_rss: bool = False,
    use_llm_for_rss: bool = False,
) -> NewsGuardStatus:
    """Evaluate whether new XAUUSD signals are currently blocked by News Guard.

    Blocks within ±`blackout_minutes` (default 30 min) of any High-Impact USD event.
    """
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)

    window_min = (
        int(blackout_minutes)
        if blackout_minutes is not None
        else int(settings.NEWS_GUARD_BLACKOUT_MINUTES)
    )
    window = timedelta(minutes=window_min)

    all_events = events if events is not None else _load_usd_calendar_events(now, db=db)
    high_usd = [e for e in all_events if is_high_impact_usd_blackout_event(e) and e.get("time_utc") is not None]

    blocking: list[dict] = []
    upcoming: list[dict] = []

    for ev in high_usd:
        ev_utc = ev["time_utc"]
        if ev_utc.tzinfo is None:
            ev_utc = ev_utc.replace(tzinfo=timezone.utc)
        else:
            ev_utc = ev_utc.astimezone(timezone.utc)

        delta = ev_utc - now
        if abs(delta) <= window:
            blocking.append(ev)
        elif timedelta(0) < delta <= timedelta(hours=12):
            upcoming.append(ev)

    rss_alert = (
        check_sudden_rss_risk(db, now_utc=now, use_llm=use_llm_for_rss)
        if check_rss and db is not None
        else None
    )

    if blocking:
        names = ", ".join(
            f"{e['event']} ({e['time_utc'].astimezone(ALMATY_TZ).strftime('%H:%M')} Almaty)"
            for e in blocking[:3]
        )
        reason = f"News Blackout ±{window_min}м: {names}"
        return NewsGuardStatus(
            blocked=True,
            reason=reason,
            status_label=f"⛔ {reason}",
            blocking_events=blocking,
            upcoming_events=upcoming,
            rss_alert=rss_alert,
        )

    if rss_alert:
        return NewsGuardStatus(
            blocked=True,
            reason=rss_alert,
            status_label=f"⛔ {rss_alert}",
            blocking_events=[],
            upcoming_events=upcoming,
            rss_alert=rss_alert,
        )

    if upcoming:
        nxt = upcoming[0]
        nxt_almaty = nxt["time_utc"].astimezone(ALMATY_TZ).strftime("%H:%M")
        mins_left = int((nxt["time_utc"].astimezone(timezone.utc) - now).total_seconds() // 60)
        hrs, rem = divmod(mins_left, 60)
        countdown = f"{hrs}ч {rem}м" if hrs > 0 else f"{rem}м"
        label = f"🟢 Окно чистое (ближ. USD: {nxt['event']} в {nxt_almaty} UTC+5, через {countdown})"
    else:
        label = "🟢 Окно чистое (High-Impact USD новостей в ближайшие 12ч нет)"

    return NewsGuardStatus(
        blocked=False,
        reason="clear",
        status_label=label,
        blocking_events=[],
        upcoming_events=upcoming,
        rss_alert=None,
    )


_SLOT_TITLES: dict[str, str] = {
    "morning": "🌅 Утренняя сводка News Guard (08:00–09:00 Almaty)",
    "midday": "☀️ Дневная сводка News Guard (13:00–14:00 Almaty)",
    "pre_ny": "🗽 Сводка перед открытием Нью-Йорка (auto-DST NY)",
}


def format_news_guard_briefing(
    slot: str,
    now_utc: datetime | None = None,
    events: list[dict] | None = None,
    status: NewsGuardStatus | None = None,
    blackout_minutes: int | None = None,
    db=None,
) -> str:
    """Format scheduled Telegram News Guard briefing in Asia/Almaty + America/New_York time."""
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)

    win_min = (
        int(blackout_minutes)
        if blackout_minutes is not None
        else int(settings.NEWS_GUARD_BLACKOUT_MINUTES)
    )
    almaty_now = now.astimezone(ALMATY_TZ)
    ny_now = now.astimezone(NEW_YORK_TZ)
    pre_ny_almaty = compute_pre_ny_almaty_time(now)

    all_events = events if events is not None else _load_usd_calendar_events(now, db=db)
    today_date = almaty_now.date()
    today_high = [
        e for e in all_events
        if is_high_impact_usd_blackout_event(e)
        and e.get("time_utc") is not None
        and e["time_utc"].astimezone(ALMATY_TZ).date() == today_date
    ]
    today_high.sort(key=lambda e: e["time_utc"])

    guard = status or check_news_blackout(
        now_utc=now,
        db=db,
        blackout_minutes=win_min,
        events=all_events,
    )

    title = _SLOT_TITLES.get(slot, "🛡 News Guard — Сводка XAUUSD")
    lines = [
        f"<b>{html.escape(title)}</b>",
        "━━━━━━━━━━━━━━",
        f"🕒 Almaty (UTC+5): <b>{almaty_now.strftime('%d.%m %H:%M')}</b> | "
        f"NY ({ny_now.tzname()}): <b>{ny_now.strftime('%H:%M')}</b>",
        f"🗽 Пре-Нью-Йорк сегодня: <b>{pre_ny_almaty.strftime('%H:%M')}</b> (Almaty)",
        f"📌 Статус: {html.escape(guard.status_label)}",
        "",
    ]

    if not today_high:
        lines.append("✅ На сегодня важных High-Impact USD событий не запланировано.")
    else:
        lines.append(f"🔴 <b>High-Impact USD сегодня (Blackout ±{win_min} мин):</b>")
        for ev in today_high:
            ev_almaty = ev["time_utc"].astimezone(ALMATY_TZ)
            bo_start = (ev_almaty - timedelta(minutes=win_min)).strftime("%H:%M")
            bo_end = (ev_almaty + timedelta(minutes=win_min)).strftime("%H:%M")
            ev_name = html.escape(str(ev.get("event") or ""))
            meta_parts = []
            if ev.get("forecast"):
                meta_parts.append(f"прогн. {html.escape(str(ev['forecast']))}")
            if ev.get("previous"):
                meta_parts.append(f"пред. {html.escape(str(ev['previous']))}")
            meta = f" ({', '.join(meta_parts)})" if meta_parts else ""
            lines.append(
                f"• <b>{ev_almaty.strftime('%H:%M')}</b> {ev_name}{meta}\n"
                f"  ⛔ Blackout: {bo_start}–{bo_end} Almaty"
            )

    lines.append("━━━━━━━━━━━━━━")
    return "\n".join(lines)
