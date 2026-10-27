"""
Text formatting functions for Telegram bot output.

All functions that format data into Telegram-safe HTML strings live here.
"""
import html
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.assets import get_asset
from app.config import settings

TELEGRAM_MESSAGE_LIMIT = 4000

# ---------------------------------------------------------------------------
# Shared constants
# ---------------------------------------------------------------------------

DIRECTION_LABEL = {
    "UP": "\U0001f7e0 Up",
    "DOWN": "\U0001f534 Down",
    "NEUTRAL": "⚪️ Neutral",
}

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _truncate(text: str, limit: int = TELEGRAM_MESSAGE_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _asset_header(ticker: str) -> str:
    cfg = get_asset(ticker)
    if not cfg:
        return ticker
    return f"{cfg['emoji']} {cfg['name']} ({ticker})"


# ---------------------------------------------------------------------------
# Gold news helpers
# ---------------------------------------------------------------------------

_GOLD_NEWS_SOURCE_COUNTRY: dict[str, str] = {
    "investing": "🇺🇸",
    "reuters": "🇬🇧",
    "forexlive": "🇺🇸",
    "cointelegraph": "🇺🇸",
    "bloomberg": "🇺🇸",
    "cnbc": "🇺🇸",
    "marketwatch": "🇺🇸",
    "financial times": "🇬🇧",
    "ft": "🇬🇧",
    "bbc": "🇬🇧",
    "wsj": "🇺🇸",
    "zero hedge": "🇺🇸",
    "dailyfx": "🇺🇸",
    "fxstreet": "🇪🇸",
}

_GOLD_CRITICAL_KEYWORDS = [
    "fed", "fomc", "federal reserve", "powell",
    "interest rate", "rate decision", "rate cut", "rate hike",
    "cpi", "consumer price", "inflation",
    "nfp", "nonfarm payroll", "non-farm",
    "gold price", "xauusd",
    "nuclear", "war", "military strike", "invasion",
]

_GOLD_HIGH_KEYWORDS = [
    "ppi", "producer price",
    "treasury yield", "treasury", "10-year", "bond yield",
    "usd", "dollar index", "dxy",
    "central bank", "ecb", "boj", "boe", "snb",
    "gdp", "gross domestic",
    "retail sales",
    "unemployment", "jobless claims", "payrolls",
    "geopolitical", "sanctions",
    "safe haven",
    "gold demand", "gold supply", "gold reserve",
    "recession", "economic slowdown",
]

_GOLD_MEDIUM_KEYWORDS = [
    "pmi", "manufacturing", "services",
    "consumer confidence", "consumer sentiment",
    "trade deficit", "trade war",
    "china", "tariff",
    "iran", "israel", "ukraine", "russia",
    "stimulus", "fiscal",
    "dollar weakness", "dollar strength",
    "precious metal", "bullion",
    "stock market", "equities",
]

_PRIORITY_LABEL = {2: "🔴 CRITICAL", 1: "🟠 HIGH IMPACT", 0: "🟡 MEDIUM IMPACT"}


def _detect_country_flag(title: str, source: str) -> str:
    """Attempt to detect a country flag from the source name or title keywords."""
    source_lower = source.lower()
    for key, flag in _GOLD_NEWS_SOURCE_COUNTRY.items():
        if key in source_lower:
            return flag
    title_lower = title.lower()
    country_map: dict[str, str] = {
        "usa": "🇺🇸", "us ": "🇺🇸", "america": "🇺🇸",
        "uk ": "🇬🇧", "britain": "🇬🇧", "england": "🇬🇧",
        "eurozone": "🇪🇺", "european": "🇪🇺", "eu ": "🇪🇺",
        "china": "🇨🇳", "japan": "🇯🇵", "germany": "🇩🇪",
        "france": "🇫🇷", "switzerland": "🇨🇭", "russia": "🇷🇺",
        "canada": "🇨🇦", "australia": "🇦🇺", "india": "🇮🇳",
        "saudi": "🇸🇦", "iran": "🇮🇷", "ukraine": "🇺🇦",
    }
    for key, flag in country_map.items():
        if key in title_lower:
            return flag
    return "🌍"


def _score_news_priority(title: str) -> int:
    """Score a news title by impact on Gold.
    Returns: 2 = CRITICAL, 1 = HIGH, 0 = MEDIUM, -1 = LOW (ignored).
    """
    text = (title or "").lower()
    for kw in _GOLD_CRITICAL_KEYWORDS:
        if kw in text:
            return 2
    for kw in _GOLD_HIGH_KEYWORDS:
        if kw in text:
            return 1
    for kw in _GOLD_MEDIUM_KEYWORDS:
        if kw in text:
            return 0
    return -1


# ---------------------------------------------------------------------------
# Portfolio formatting
# ---------------------------------------------------------------------------


def format_portfolio_for_telegram(data: dict) -> str:
    """Format portfolio stats + balance + mentor message into HTML."""
    portfolio = data["portfolio"]
    balance = data.get("balance", {})
    mentor = data["mentor"]

    def _val(v, suffix=""):
        if v is None:
            return "—"
        if isinstance(v, float):
            return f"{v:.2f}{suffix}"
        return str(v)

    current_balance = balance.get("current_balance", 0.0)
    today_pnl = balance.get("today_pnl", 0.0)
    week_pnl = balance.get("week_pnl", 0.0)

    lines = [
        "📊 <b>Portfolio Statistics</b>",
        f"💰 <b>Balance: {current_balance:.2f}$</b>",
        "━━━━━━━━━━━━━━",
        f"• Total Trades: <b>{portfolio['total_trades']}</b>",
        f"• Win Rate: <b>{_val(portfolio.get('win_rate_pct'), '%')}</b>",
        f"• Today's P&L: <b>{'+' if today_pnl >= 0 else ''}{today_pnl:.2f}$</b>",
        f"• Weekly P&L: <b>{'+' if week_pnl >= 0 else ''}{week_pnl:.2f}$</b>",
        f"• Best Hour (UTC): <b>{_val(portfolio.get('best_hour_utc'))}</b>",
        "",
        "━━━━━━━━━━━━━━",
        "",
        "<b>🤖 JARVIS Mentor</b>",
    ]

    msg = mentor.get("message")
    if msg:
        lines.append(html.escape(msg))
    else:
        lines.append("No discipline issues detected today.")

    return _truncate("\n".join(lines))


# ---------------------------------------------------------------------------
# News / period report formatting
# ---------------------------------------------------------------------------

_MAX_RENDERED_SOURCES = 12
_SEVERITY_ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2}


def _render_sources(selected: list[dict], hours: int) -> list[str]:
    """Render news sources with clickable links for 24h, or just names for longer periods."""
    if not selected:
        return ["• —"]

    if hours <= 24:
        lines: list[str] = []
        for item in selected[:_MAX_RENDERED_SOURCES]:
            source_name = html.escape(str(item.get("source") or "Источник"))
            link = item.get("link")
            lines.append(f"• {source_name}")
            if link:
                lines.append(f"  {html.escape(str(link))}")
        remaining = len(selected) - _MAX_RENDERED_SOURCES
        if remaining > 0:
            lines.append(f"• …и ещё {remaining} источник(ов)")
        return lines

    unique_sources = list(dict.fromkeys(
        str(item.get("source") or "Источник") for item in selected
    ))
    return [f"• {html.escape(name)}" for name in unique_sources]


def _build_news_period_report_text(
    report: dict, period_label: str, news_count: int,
    selected: list[dict] | None = None, hours: int = 24,
) -> str:
    """Собирает ПОЛНЫЙ текст period-отчёта без обрезки под Telegram.

    Разбивка на сообщения живёт в format_news_period_report_parts():
    теперь отчёт развёрнутый, и жёсткое обрезание на 3900 символах
    съедало бы бо́льшую часть анализа.
    """
    def _render_bullets(items: list[str]) -> list[str]:
        if not items:
            return ["• —"]
        # Развёрнутые факторы (4-6 предложений) без пустой строки между
        # пунктами слипаются в стену текста — разделяем их.
        verbose = any(len(str(item)) > 200 for item in items)
        rendered: list[str] = []
        for item in items:
            rendered.append(f"• {html.escape(str(item))}")
            if verbose:
                rendered.append("")
        if verbose and rendered and rendered[-1] == "":
            rendered.pop()
        return rendered

    sentiment = str(report.get("sentiment") or "NEUTRAL").upper()
    sentiment_emoji = {"BULLISH": "🟢", "NEUTRAL": "🟡", "BEARISH": "🔴"}.get(sentiment, "🟡")
    sentiment_label = {
        "BULLISH": "Бычье",
        "NEUTRAL": "Нейтральное",
        "BEARISH": "Медвежье",
    }.get(sentiment, "Нейтральное")

    divergence = str(report.get("sentiment_vs_technical") or "UNKNOWN").upper()
    divergence_line = {
        "ALIGNED": "✅ Новостной нарратив совпадает с ценовым действием",
        "DIVERGING": "⚠️ Новостной нарратив расходится с ценовым действием",
        "UNKNOWN": "❔ Сравнить с ценой не удалось — нет технических данных",
    }.get(divergence, "❔ Сравнить с ценой не удалось — нет технических данных")
    if divergence == "UNKNOWN" and (report.get("technical_period") or {}).get("status") == "ok":
        divergence_line = "❔ Сопоставление новостного нарратива с ценой не определено"

    quality = report.get("data_quality") or {}
    quality_parts = []
    if quality.get("full_article"):
        quality_parts.append(f"{quality['full_article']} полных статей")
    if quality.get("rss_summary"):
        quality_parts.append(f"{quality['rss_summary']} кратких описаний")
    if quality.get("headline_only"):
        quality_parts.append(f"{quality['headline_only']} только заголовков")
    quality_line = ", ".join(quality_parts) if quality_parts else None

    from app.news_market_context import cross_asset_text, reaction_text, format_local_time, plural_news

    report_tz = ZoneInfo(settings.PORTFOLIO_TIMEZONE)
    analyzed_at = datetime.now(timezone.utc).astimezone(report_tz)
    analyzed_offset = int(analyzed_at.utcoffset().total_seconds() // 3600)

    sorted_selected = list(selected or [])
    sorted_selected.sort(
        key=lambda item: _SEVERITY_ORDER.get(item.get("severity", "MEDIUM"), 99)
    )

    measured = []
    if "cross_asset" in report or "technical_period" in report:
        measured = ["🌍 <b>Другие рынки</b>", html.escape(cross_asset_text(report.get("cross_asset"))), ""]
        tech = report.get("technical_period") or {}
        measured += ["📐 <b>Золото за выбранный период (GC=F)</b>"]
        if tech.get("status") == "ok":
            measured += [f"Изменение: {tech['change_pct']:+.2f}% · диапазон ${tech['low']:.2f}–${tech['high']:.2f}",
                         f"Положение в диапазоне: {tech['range_position_pct']:.1f}%",
                         f"Фактические границы: {format_local_time(tech['start_at'])} — {format_local_time(tech['end_at'])}"]
            if tech.get("possible_contract_roll"):
                measured.append("⚠️ Возможное искажение изменения из-за смены контракта GC=F за период")
        else:
            measured += ["нет данных"]
        measured += ["", "Часовые свечи фьючерса GC=F; реакция приблизительная и не доказывает причинность.", ""]
        for item in sorted_selected:
            if item.get("severity") in {"CRITICAL", "HIGH"}:
                measured += [html.escape(str(item.get("translated_title") or item.get("title") or "Новость")),
                             html.escape(reaction_text(item.get("market_reaction"))), ""]
    factors = report.get("factors") or []
    if factors:
        breadth_line = "Широта — движение других рынков за весь период."
        if any(not f.get("horizon_from_ai") for f in factors):
            breadth_line += " Горизонт без AI принят как разовый."
        measured += ["⚡ <b>Факторы по влиянию</b>", breadth_line]
        for factor in factors:
            measured += [html.escape(factor["text"]), f"⚡ Влияние: {factor['score']:g}", ""]

    lines = [
        "📰 <b>AI News Analysis</b>",
        "",
        "📅 <b>Период анализа:</b>",
        html.escape(period_label),
        "",
        "📊 <b>Проанализировано:</b>",
        f"• {plural_news(news_count)}",
        *([f"• Качество данных: {html.escape(quality_line)}"] if quality_line else []),
        "",
        "🕒 <b>Время анализа:</b>",
        f"{analyzed_at.strftime('%d.%m.%Y %H:%M')} GMT{'+' if analyzed_offset >= 0 else ''}{analyzed_offset}",
        "",
        "🤖 Отчёт по отобранным новостям, влияющим на рынок золота (XAUUSD).",
        "",
        "━━━━━━━━━━━━━━━━━━━━━━",
        "",
        "🔗 <b>Источники</b>",
        *_render_sources(sorted_selected, hours),
        "",
        "━━━━━━━━━━━━━━━━━━━━━━",
        "",
        "📌 <b>Основные причины</b>",
        *_render_bullets(report.get("main_reasons") or []),
        "",
        "🟢 <b>Позитивные факторы</b>",
        *_render_bullets(report.get("positive_factors") or []),
        "",
        "🔴 <b>Негативные факторы</b>",
        *_render_bullets(report.get("negative_factors") or []),
        "",
        "━━━━━━━━━━━━━━━━━━━━━━",
        "",
        *measured,
        "🧠 <b>Общий анализ новостей</b>",
        html.escape(str(report.get("general_analysis") or "Недостаточно данных для развёрнутого анализа.")),
        "",
        "━━━━━━━━━━━━━━━━━━━━━━",
        "",
        "📈 <b>Настроение рынка</b>",
        f"{sentiment_emoji} {sentiment_label}",
        "",
        "🧭 <b>Новости vs факт цены</b>",
        divergence_line,
    ]

    return "\n".join(lines)


def split_for_telegram(text: str, limit: int = 3600) -> list[str]:
    """Режет длинное сообщение по границам строк под лимит Telegram.

    Режем именно по \n: каждая строка отчёта самодостаточна по HTML
    (теги не растянуты между строками), так что разметка не портится.
    Строка длиннее лимита (огромный абзац анализа) дорезается по пробелу.
    """
    if not text:
        return [""]

    chunks: list[str] = []
    current = ""

    def flush() -> None:
        nonlocal current
        if current.strip():
            chunks.append(current.rstrip())
        current = ""

    for line in text.split("\n"):
        while len(line) > limit:
            head = line[:limit]
            cut = head.rfind(" ")
            if cut < limit // 2:
                cut = limit
            flush()
            chunks.append(head[:cut].rstrip())
            line = line[cut:].lstrip()
        if len(current) + len(line) + 1 > limit:
            flush()
        current = f"{current}\n{line}" if current else line
    flush()

    return chunks or [""]


def format_news_period_report_parts(
    report: dict, period_label: str, news_count: int,
    selected: list[dict] | None = None, hours: int = 24,
) -> list[str]:
    """Period-отчёт как список сообщений для Telegram (обычно 1-3 штуки).

    Раньше отчёт всегда влезал в одно сообщение, потому что был коротким.
    Теперь разбор развёрнутый, и его нужно отдавать частями, а не резать.
    """
    full_text = _build_news_period_report_text(
        report, period_label, news_count, selected=selected, hours=hours
    )
    parts = split_for_telegram(full_text)
    if len(parts) == 1:
        return [_truncate(parts[0])]

    total = len(parts)
    numbered = [_truncate(parts[0])]
    for index, part in enumerate(parts[1:], start=2):
        header = f"📄 <b>Продолжение ({index}/{total})</b>\n\n"
        numbered.append(_truncate(header + part))
    return numbered


def format_news_period_report(
    report: dict, period_label: str, news_count: int,
    selected: list[dict] | None = None, hours: int = 24,
) -> str:
    """Обратно совместимый вариант: первое (головное) сообщение отчёта.

    Новый код должен звать format_news_period_report_parts() и отправлять все
    части, иначе хвост разбора потеряется.
    """
    return format_news_period_report_parts(
        report, period_label, news_count, selected=selected, hours=hours
    )[0]


# ---------------------------------------------------------------------------
# Asset report formatting
# ---------------------------------------------------------------------------


def format_asset_report(report: dict) -> str:
    """Render the single consolidated AI Analysis report as HTML."""
    ticker = report["ticker"]
    cfg = get_asset(ticker)
    asset_label = f"{cfg['emoji']} {cfg['name']} ({ticker})" if cfg else ticker

    direction_emoji = {"UP": "🟢", "DOWN": "🔴", "NEUTRAL": "⚪️"}.get(report["direction"], "⚪️")
    direction_text = {"UP": "Bullish", "DOWN": "Bearish", "NEUTRAL": "Neutral"}.get(
        report["direction"], report["direction"]
    )
    rec_emoji = {"BUY": "🟢", "SELL": "🔴", "HOLD": "🟡"}.get(report["recommendation"], "🟡")
    risk_emoji = {"LOW": "🟢", "MEDIUM": "🟡", "HIGH": "🔴"}.get(report["risk_level"], "🟡")

    lines = [
        f"📑 <b>MARKET REPORT — {html.escape(asset_label)}</b>",
        "━━━━━━━━━━━━━━",
        "",
        f"{direction_emoji} <b>Overall Direction:</b> {direction_text}",
        f"🎯 <b>Overall Confidence:</b> {report['confidence']}/100",
        "",
    ]

    ta = report.get("technical")
    if ta:
        lines += [
            "📊 <b>Technical Snapshot</b>",
            f"Price: <b>{ta['last_price']:.4f}</b> "
            f"({'+' if ta['change_pct'] >= 0 else ''}{ta['change_pct']}%)",
            f"RSI (daily): <b>{ta['rsi_daily']}</b> — {html.escape(str(ta['rsi_status']))}",
            f"SMA20: {ta['sma20']}  •  SMA50: {ta['sma50']}",
            f"Trend: {html.escape(str(ta['trend']))}",
            "",
        ]

    if report["news_summary"]:
        lines.append("📰 <b>Key News</b>")
        for bullet in report["news_summary"]:
            lines.append(f"• {html.escape(bullet)}")
        lines.append("")

    if report["reasoning"]:
        lines += ["💡 <b>Analyst Reasoning</b>", html.escape(report["reasoning"]), ""]

    lines += [
        f"{rec_emoji} <b>Recommendation:</b> {report['recommendation']}",
        f"{risk_emoji} <b>Risk Level:</b> {report['risk_level']}",
        "",
        f"📚 Based on {report['news_count']} analyzed article(s)",
        f"🕒 {report['generated_at'].strftime('%d.%m.%Y %H:%M')} UTC",
        "━━━━━━━━━━━━━━",
    ]

    return _truncate("\n".join(lines))


# ---------------------------------------------------------------------------
# Screenshot analysis formatting
# ---------------------------------------------------------------------------


def _format_screenshot_analysis(data: dict) -> str:
    def _f(key: str) -> str:
        return html.escape(str(data.get(key) or "не определено"))

    return _truncate(
        "\n".join(
            [
                "📷 <b>Chart Screenshot Analysis</b>",
                "━━━━━━━━━━━━━━",
                f"📈 <b>Trend:</b> {_f('trend')}",
                f"🏗 <b>Market Structure:</b> {_f('market_structure')}",
                f"💧 <b>Liquidity:</b> {_f('liquidity')}",
                f"🧱 <b>Order Blocks:</b> {_f('order_blocks')}",
                f"⚡ <b>Fair Value Gaps:</b> {_f('fair_value_gaps')}",
                "",
                f"🎯 <b>Entry Idea:</b> {_f('entry_idea')}",
                f"🛑 <b>Stop Loss:</b> {_f('stop_loss')}",
                f"✅ <b>Take Profit:</b> {_f('take_profit')}",
                f"⚠️ <b>Risk:</b> {_f('risk')}",
                "━━━━━━━━━━━━━━",
            ]
        )
    )


# ---------------------------------------------------------------------------
# Market history formatting
# ---------------------------------------------------------------------------


def _format_market_history_result(results: list[dict], stats: dict | None) -> str:
    lines = ["🧠 <b>Market History</b>", "━━━━━━━━━━━━━━"]
    if not results:
        lines.append("ℹ️ Похожих ситуаций в истории пока не найдено.")
        return _truncate("\n".join(lines))

    for item in results:
        lines.append(f"• <b>Id:</b> {item['id']}")
        lines.append(f"  <b>Почему похоже:</b> {html.escape(item['similarity_reason'])}")
        summary = item.get("summary") or "—"
        lines.append(f"  <b>Summary:</b> {html.escape(summary)}")
        trade_context = item.get("trade_context")
        if trade_context:
            result_pct = trade_context.get("result_pct")
            profit_label = _similarity_outcome_label(trade_context)
            pct_display = f"{result_pct:+.2f}%" if isinstance(result_pct, float) else "—"
            reason = trade_context.get("reason") or trade_context.get("notes") or "—"
            lines.append(f"  <b>Trade:</b> {profit_label}, {pct_display}")
            lines.append(f"  <b>Reason:</b> {html.escape(_truncate(reason, limit=120))}")
        lines.append("")

    if stats and stats.get("total"):
        lines.append("━━━━━━━━━━━━━━")
        lines.append(
            f"📊 Статистика по похожим ситуациям: {stats['total']} сделок, win rate {stats['win_rate_pct']}%"
        )

    return _truncate("\n".join(lines))


from app.result_formatting import _similarity_outcome_label


def _format_similar_situations_result(results: list[dict]) -> str:
    """Format ranked similar situations: date, what happened, how it ended, note."""
    lines = ["🧠 <b>Похожие ситуации</b>", "━━━━━━━━━━━━━━"]
    if not results:
        lines.append("ℹ️ Похожих ситуаций в истории не найдено.")
        return _truncate("\n".join(lines))

    for item in results:
        ctx = item.get("trade_context") or {}
        date = ctx.get("date") or "—"
        direction = ctx.get("direction") or ""
        summary = item.get("summary") or "—"
        reason = item.get("similarity_reason") or ""

        lines.append(f"📅 {date}  {html.escape(direction)}")
        lines.append(f"📝 {html.escape(_truncate(summary, limit=120))}")
        lines.append(f"📊 Итог: {_similarity_outcome_label(ctx)}")
        pct = item.get("similarity_pct", 0)
        if pct > 0:
            lines.append(f"🎯 Схожесть: {pct}%")
        if reason:
            lines.append(f"💡 Похоже: {html.escape(_truncate(reason, limit=120))}")
        matched_tags = item.get("matched_tags") or []
        if matched_tags:
            readable = ", ".join(t.split(":", 1)[-1] for t in matched_tags[:5])
            lines.append(f"🔖 Совпало: {html.escape(readable)}")
        notes = ctx.get("notes")
        if notes:
            lines.append(f"📌 Заметка: {html.escape(_truncate(notes, limit=120))}")
        lines.append("━━━━━━━━━━━━━━")

    return _truncate("\n".join(lines))


# ---------------------------------------------------------------------------
# Trade statistics formatting ("Общее" + breakdowns by strategy / open time)
# ---------------------------------------------------------------------------

_WEEKDAY_SHORT = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]


def format_trade_statistics_overview(stats: dict) -> str:
    """The general trade-statistics block. ``stats`` is the dict from
    journal_engine.compute_trade_stats() optionally extended with a
    "max_drawdown" dict from get_max_drawdown_by_balance()."""
    def _pct(v):
        return "—" if v is None else (f"{v:+.2f}%" if v != 0 else "0.00%")

    def _val(v):
        return "—" if v is None else str(v)

    lines = [
        "📊 <b>Trade Statistics</b>",
        "━━━━━━━━━━━━━━",
        f"• Total Trades: <b>{stats['total_trades']}</b>",
        f"• Win Rate: <b>{_val(stats['win_rate_pct'])}{'%' if stats['win_rate_pct'] is not None else ''}</b>",
        f"• Wins: <b>{stats['wins']}</b>",
        f"• Losses: <b>{stats['losses']}</b>",
        f"• Total Profit: <b>{_pct(stats['total_profit_pct'])}</b>",
        f"• Total Loss: <b>{_pct(stats['total_loss_pct'])}</b>",
        f"• Net Profit: <b>{_pct(stats['net_profit_pct'])}</b>",
        f"• Average RR: <b>{_val(stats['avg_rr'])}</b>",
        f"• Average Trade: <b>{_pct(stats['avg_trade_pct'])}</b>",
        f"• Best Trade: <b>{_pct(stats['best_trade_pct'])}</b>",
        f"• Worst Trade: <b>{_pct(stats['worst_trade_pct'])}</b>",
        f"• Current Streak: <b>{stats['current_streak']}</b>",
    ]
    dd = stats.get("max_drawdown")
    if dd:
        if dd.get("max_drawdown_pct") is not None:
            dd_str = f"{dd['max_drawdown_amount']:.2f}$ ({dd['max_drawdown_pct']:.2f}%)"
        else:
            dd_str = f"{dd['max_drawdown_amount']:.2f}$"
        lines.append(f"📉 Max Drawdown: <b>{dd_str}</b>")
    lines.append("━━━━━━━━━━━━━━")
    return _truncate("\n".join(lines))


def format_statistics_by_strategy(rows: list[dict]) -> str:
    """Per-strategy breakdown: win-rate + average realized R:R per tag.

    Each row comes from journal_engine.get_win_rate_by_strategy() merged with
    get_avg_rr_by_strategy() (optional keys: avg_profit, avg_loss, avg_rr,
    rr_trades).
    """
    if not rows:
        return (
            "🏷 <b>По стратегиям</b>\n"
            "━━━━━━━━━━━━━━\n"
            "ℹ️ Нет закрытых сделок с тегом стратегии."
        )

    lines = ["🏷 <b>По стратегиям</b>", "━━━━━━━━━━━━━━"]
    for row in rows:
        tag = html.escape(str(row["strategy_tag"]))
        wr = row.get("win_rate_pct")
        wr_str = f"{wr}%" if wr is not None else "—"
        lines.append(f"🏷 <b>{tag}</b>")
        lines.append(f"  • Сделок: {row['trades']}  • Win Rate: {wr_str}")

        avg_rr = row.get("avg_rr")
        if avg_rr is not None:
            rr_line = f"  • Средний R:R: <b>{avg_rr}</b>"
            avg_profit = row.get("avg_profit")
            avg_loss = row.get("avg_loss")
            if avg_profit is not None and avg_loss is not None:
                rr_line += f"  (прибыль {avg_profit:.2f}$ / убыток {avg_loss:.2f}$)"
            rr_trades = row.get("rr_trades")
            if rr_trades is not None and rr_trades < row["trades"]:
                rr_line += f"  · по {rr_trades}/{row['trades']} сделкам с суммой"
            lines.append(rr_line)
        elif row.get("avg_profit") is not None or row.get("avg_loss") is not None:
            lines.append("  • Средний R:R: — (нет убыточных сделок с суммой)")
        lines.append("")

    lines = lines[:-1]  # drop the trailing blank line
    lines.append("━━━━━━━━━━━━━━")
    return _truncate("\n".join(lines))


def format_statistics_by_time(by_weekday: list[dict], by_hour: list[dict]) -> str:
    """Win-rate broken down by day-of-week and by the UTC hour of opened_at."""
    lines = ["🕒 <b>По времени открытия</b>", "━━━━━━━━━━━━━━"]

    lines.append("<b>День недели</b>")
    if by_weekday:
        for row in by_weekday:
            wd = row["weekday"]
            label = _WEEKDAY_SHORT[wd] if 0 <= wd < len(_WEEKDAY_SHORT) else str(wd)
            lines.append(
                f"• {label}: {row['trades']} сд. — win rate {row['win_rate_pct']}% "
                f"({row['wins']}✅ / {row['losses']}❌)"
            )
    else:
        lines.append("• —")
    lines.append("")

    lines.append("<b>Час (UTC)</b>")
    if by_hour:
        for row in by_hour:
            lines.append(
                f"• {row['hour']}:00 — {row['trades']} сд. — win rate {row['win_rate_pct']}% "
                f"({row['wins']}✅ / {row['losses']}❌)"
            )
    else:
        lines.append("• —")
    lines.append("━━━━━━━━━━━━━━")
    return _truncate("\n".join(lines))
