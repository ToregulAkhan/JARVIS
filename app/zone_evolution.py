"""
Safe Champion v1 vs Challenger v2 Evolution Loop & Version Registry (Stage 3).

Guarantees:
  - Version registry (`zone_strategy_versions`) with ACTIVE / CANDIDATE / ARCHIVED / REJECTED
    states so previous versions (e.g. v1) remain archived for instant rollback.
  - Failed hypothesis blacklist (`zone_rejected_hypotheses`) keyed by deterministic SHA-256
    parameter fingerprint so unsuccessful ideas are never re-tested.
  - Triggered on weekends when >= 20 closed ZoneSignals accumulate OR >= 3 repeated
    ANALYSIS_ERROR lessons of the same error_code appear (or explicitly via CLI).
  - Strict Out-of-Sample promotion gate across the 6-filter validation pipeline:
      1) OOS Profit Factor improved (`chall_pf > champ_pf` and `chall_pf > 1.0`)
      2) OOS Max Drawdown improved or not worse (`chall_dd <= champ_dd`)
      3) Sufficient OOS trade count preserved (no critical collapse in sample size)
  - Proposes winning Challenger in Telegram with inline «Активировать» / «Отклонить» buttons.
"""

from __future__ import annotations

import hashlib
import html
import json
import logging
from collections import Counter
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from typing import Mapping

import numpy as np
import pandas as pd
from sqlalchemy.orm import Session

from app.backtest.config import ExecutionConfig, StrategyConfig, ValidationConfig
from app.backtest.validation import FullValidationReport, run_full_validation
from app.config import settings
from app.models import ZoneLesson, ZoneRejectedHypothesis, ZoneSignal, ZoneStrategyVersion
from app.telegram_bot import send_telegram_message

logger = logging.getLogger(__name__)

VERSION_ACTIVATE_PREFIX = "zone_ver_activate:"
VERSION_REJECT_PREFIX = "zone_ver_reject:"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# StrategyConfig serialization & deterministic hypothesis fingerprinting
# ---------------------------------------------------------------------------


def strategy_config_to_dict(cfg: StrategyConfig) -> dict:
    return asdict(cfg)


def strategy_config_from_dict(data: Mapping) -> StrategyConfig:
    valid_names = {f.name for f in fields(StrategyConfig)}
    filtered = {k: v for k, v in data.items() if k in valid_names}
    return StrategyConfig(**filtered)


def hypothesis_key_from_config(cfg: StrategyConfig) -> str:
    canonical = json.dumps(strategy_config_to_dict(cfg), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


# ---------------------------------------------------------------------------
# Version Registry & Blacklist CRUD
# ---------------------------------------------------------------------------


def default_v1_config() -> StrategyConfig:
    return StrategyConfig(
        mode="swing" if settings.ZONE_SIGNAL_MODE == "swing" else "intraday",
        trigger_mode="choch" if settings.ZONE_SIGNAL_TRIGGER == "choch" else "candlestick",
        min_rr=settings.ZONE_SIGNAL_MIN_RR,
    )


def ensure_active_strategy_version(
    db: Session,
    default_cfg: StrategyConfig | None = None,
) -> ZoneStrategyVersion:
    """Return the current ACTIVE version, seeding v1 if none exists yet."""
    active = (
        db.query(ZoneStrategyVersion)
        .filter(ZoneStrategyVersion.status == "ACTIVE")
        .order_by(ZoneStrategyVersion.id.desc())
        .first()
    )
    if active is not None:
        return active

    existing_v1 = (
        db.query(ZoneStrategyVersion)
        .filter(ZoneStrategyVersion.version_name == "v1")
        .first()
    )
    if existing_v1 is not None:
        existing_v1.status = "ACTIVE"
        existing_v1.activated_at = existing_v1.activated_at or _utc_now()
        db.add(existing_v1)
        db.commit()
        db.refresh(existing_v1)
        return existing_v1

    cfg = default_cfg or default_v1_config()
    v1 = ZoneStrategyVersion(
        version_name="v1",
        status="ACTIVE",
        params_json=json.dumps(strategy_config_to_dict(cfg), sort_keys=True),
        notes="Baseline Champion v1 (strict HTF trend, P/D 50%, strong opposite zone, RR>=2.0)",
        activated_at=_utc_now(),
    )
    db.add(v1)
    db.commit()
    db.refresh(v1)
    return v1


def get_active_strategy_config(db: Session) -> tuple[str, StrategyConfig]:
    """Return (version_name, StrategyConfig) for the currently ACTIVE strategy version."""
    active = ensure_active_strategy_version(db)
    try:
        cfg = strategy_config_from_dict(json.loads(active.params_json))
    except Exception:
        cfg = default_v1_config()
    return active.version_name, cfg


def is_hypothesis_blacklisted(db: Session, cfg: StrategyConfig) -> bool:
    key = hypothesis_key_from_config(cfg)
    return (
        db.query(ZoneRejectedHypothesis)
        .filter(ZoneRejectedHypothesis.hypothesis_key == key)
        .first()
        is not None
    )


def blacklist_hypothesis(
    db: Session,
    cfg: StrategyConfig,
    *,
    version_name: str | None,
    rejection_reason: str,
    metrics: dict | None = None,
) -> ZoneRejectedHypothesis:
    key = hypothesis_key_from_config(cfg)
    existing = (
        db.query(ZoneRejectedHypothesis)
        .filter(ZoneRejectedHypothesis.hypothesis_key == key)
        .first()
    )
    if existing is not None:
        return existing
    row = ZoneRejectedHypothesis(
        hypothesis_key=key,
        version_name=version_name,
        params_json=json.dumps(strategy_config_to_dict(cfg), sort_keys=True),
        rejection_reason=rejection_reason,
        metrics_json=json.dumps(metrics or {}, ensure_ascii=False),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def next_version_name(db: Session) -> str:
    rows = db.query(ZoneStrategyVersion.version_name).all()
    max_num = 1
    for (name,) in rows:
        if isinstance(name, str) and name.startswith("v") and name[1:].isdigit():
            max_num = max(max_num, int(name[1:]))
    return f"v{max_num + 1}"


def activate_strategy_version(db: Session, version_name: str) -> tuple[ZoneStrategyVersion | None, str]:
    """Activate `version_name`, archiving the previously ACTIVE version for rollback."""
    target = (
        db.query(ZoneStrategyVersion)
        .filter(ZoneStrategyVersion.version_name == version_name)
        .first()
    )
    if target is None:
        return None, f"❌ Версия стратегии {version_name} не найдена."
    if target.status == "ACTIVE":
        return target, f"ℹ️ Версия {version_name} уже активна."
    if target.status == "REJECTED":
        return None, f"⛔ Версия {version_name} была отклонена и находится в чёрном списке."

    # Archive previous ACTIVE version(s)
    prev_actives = (
        db.query(ZoneStrategyVersion)
        .filter(ZoneStrategyVersion.status == "ACTIVE")
        .all()
    )
    archived_names: list[str] = []
    for prev in prev_actives:
        prev.status = "ARCHIVED"
        archived_names.append(prev.version_name)
        db.add(prev)

    target.status = "ACTIVE"
    target.activated_at = _utc_now()
    db.add(target)
    db.commit()
    db.refresh(target)

    arch_note = f" (предыдущая {', '.join(archived_names)} сохранена в архиве для отката)" if archived_names else ""
    return target, f"✅ Версия стратегии <b>{target.version_name}</b> активирована{arch_note}."


def reject_strategy_version(
    db: Session,
    version_name: str,
    reason: str = "USER_REJECTED",
) -> tuple[ZoneStrategyVersion | None, str]:
    """Reject a CANDIDATE version and record its parameters in the failed-hypothesis blacklist."""
    target = (
        db.query(ZoneStrategyVersion)
        .filter(ZoneStrategyVersion.version_name == version_name)
        .first()
    )
    if target is None:
        return None, f"❌ Версия стратегии {version_name} не найдена."
    if target.status == "ACTIVE":
        return None, f"⚠️ Нельзя отклонить активную версию {version_name}. Используйте откат."

    target.status = "REJECTED"
    db.add(target)
    db.commit()

    try:
        cfg = strategy_config_from_dict(json.loads(target.params_json))
        blacklist_hypothesis(
            db,
            cfg,
            version_name=target.version_name,
            rejection_reason=reason,
            metrics={
                "oos_pf": target.oos_profit_factor,
                "oos_dd": target.oos_max_drawdown_pct,
                "oos_trades": target.oos_trades,
            },
        )
    except Exception:
        logger.warning("Could not blacklist rejected version %s", version_name)

    return target, f"🚫 Кандидат <b>{target.version_name}</b> отклонён и добавлен в чёрный список гипотез."


def rollback_strategy_version(db: Session, target_version: str = "v1") -> tuple[ZoneStrategyVersion | None, str]:
    """Roll back to a previously ARCHIVED strategy version (e.g. v1)."""
    target = (
        db.query(ZoneStrategyVersion)
        .filter(ZoneStrategyVersion.version_name == target_version)
        .first()
    )
    if target is None:
        return None, f"❌ Архивная версия {target_version} не найдена."
    return activate_strategy_version(db, target_version)


def v2_intraday_preset_config() -> StrategyConfig:
    """Calibrated v2 intraday preset `no_pd_tp_med2.5R_pin45` (RR >= 2.0)."""
    return StrategyConfig(
        mode="intraday",
        trigger_mode="candlestick",
        use_premium_discount=False,
        tp_fallback_mode="medium_or_r",
        structural_tp_r=2.5,
        pinbar_wick_ratio=0.45,
        min_rr=2.0,
    )


def seed_v2_intraday_preset(
    db: Session,
    version_name: str = "v2",
) -> tuple[ZoneStrategyVersion, list[str]]:
    """Persist calibrated `no_pd_tp_med2.5R_pin45` preset as ACTIVE in `zone_strategy_versions`.

    Archives any previously ACTIVE versions (including `v1` if present).
    Idempotent if re-run for the same `version_name`.
    Returns (active_v2_row, archived_version_names).
    """
    cfg = v2_intraday_preset_config()
    params_json = json.dumps(strategy_config_to_dict(cfg), sort_keys=True)
    notes = (
        "Calibrated preset no_pd_tp_med2.5R_pin45: intraday (4H/1H->15M), "
        "use_premium_discount=False, tp_fallback_mode=medium_or_r, "
        "structural_tp_r=2.5, pinbar_wick_ratio=0.45, min_rr=2.0"
    )

    archived_names: list[str] = []
    other_actives = (
        db.query(ZoneStrategyVersion)
        .filter(
            ZoneStrategyVersion.status == "ACTIVE",
            ZoneStrategyVersion.version_name != version_name,
        )
        .all()
    )
    for row in other_actives:
        row.status = "ARCHIVED"
        archived_names.append(row.version_name)
        db.add(row)

    # Also archive v1 explicitly if it exists in non-ARCHIVED state (e.g. CANDIDATE)
    existing_v1 = (
        db.query(ZoneStrategyVersion)
        .filter(ZoneStrategyVersion.version_name == "v1")
        .first()
    )
    if existing_v1 is not None and version_name != "v1" and existing_v1.status != "ARCHIVED":
        existing_v1.status = "ARCHIVED"
        if "v1" not in archived_names:
            archived_names.append("v1")
        db.add(existing_v1)

    now = _utc_now()
    existing_target = (
        db.query(ZoneStrategyVersion)
        .filter(ZoneStrategyVersion.version_name == version_name)
        .first()
    )
    if existing_target is not None:
        existing_target.status = "ACTIVE"
        existing_target.params_json = params_json
        existing_target.notes = notes
        existing_target.activated_at = now
        target = existing_target
    else:
        target = ZoneStrategyVersion(
            version_name=version_name,
            status="ACTIVE",
            params_json=params_json,
            notes=notes,
            activated_at=now,
        )
    db.add(target)
    db.commit()
    db.refresh(target)
    return target, archived_names


# ---------------------------------------------------------------------------
# Trigger check & Candidate generation
# ---------------------------------------------------------------------------


def should_run_evolution(
    db: Session,
    *,
    min_closed_signals: int = 20,
    min_repeated_errors: int = 3,
) -> tuple[bool, str]:
    """Check whether enough closed signals or repeated ANALYSIS_ERROR lessons exist."""
    closed_count = (
        db.query(ZoneSignal)
        .filter(ZoneSignal.status.in_(("TP", "SL", "BE", "EXPIRED")))
        .count()
    )
    if closed_count >= min_closed_signals:
        return True, f"Накоплено {closed_count} закрытых сигналов (>= {min_closed_signals})"

    lessons = db.query(ZoneLesson.error_code).all()
    counts = Counter(code for (code,) in lessons if code)
    repeated = [(code, cnt) for code, cnt in counts.items() if cnt >= min_repeated_errors]
    if repeated:
        top_code, top_cnt = max(repeated, key=lambda item: item[1])
        return True, f"Повторяющаяся ошибка ANALYSIS_ERROR:{top_code} ({top_cnt} раз)"

    return False, f"Недостаточно данных: {closed_count}/{min_closed_signals} закрытых сигналов, повторяющихся ошибок нет"


def build_v2_calibration_candidates(base_cfg: StrategyConfig) -> list[tuple[str, StrategyConfig]]:
    """Standard calibrated v2 candidate grid preserving hard HTF trend and RR >= 2.0."""
    return [
        (
            "pd65_35_tp_med2.5R_pin50",
            base_cfg.with_overrides(
                use_premium_discount=True,
                discount_threshold=0.65,
                premium_threshold=0.35,
                tp_fallback_mode="medium_or_r",
                structural_tp_r=2.5,
                pinbar_wick_ratio=0.50,
                trigger_mode="candlestick",
            ),
        ),
        (
            "pd65_35_tp_med2.5R_pin45",
            base_cfg.with_overrides(
                use_premium_discount=True,
                discount_threshold=0.65,
                premium_threshold=0.35,
                tp_fallback_mode="medium_or_r",
                structural_tp_r=2.5,
                pinbar_wick_ratio=0.45,
                trigger_mode="candlestick",
            ),
        ),
        (
            "no_pd_tp_med2.5R_pin50",
            base_cfg.with_overrides(
                use_premium_discount=False,
                tp_fallback_mode="medium_or_r",
                structural_tp_r=2.5,
                pinbar_wick_ratio=0.50,
                trigger_mode="candlestick",
            ),
        ),
        (
            "no_pd_tp_med2.5R_pin45",
            base_cfg.with_overrides(
                use_premium_discount=False,
                tp_fallback_mode="medium_or_r",
                structural_tp_r=2.5,
                pinbar_wick_ratio=0.45,
                trigger_mode="candlestick",
            ),
        ),
        (
            "pd65_35_tp_med2.5R_choch",
            base_cfg.with_overrides(
                use_premium_discount=True,
                discount_threshold=0.65,
                premium_threshold=0.35,
                tp_fallback_mode="medium_or_r",
                structural_tp_r=2.5,
                trigger_mode="choch",
            ),
        ),
        (
            "no_pd_tp_med2.5R_choch",
            base_cfg.with_overrides(
                use_premium_discount=False,
                tp_fallback_mode="medium_or_r",
                structural_tp_r=2.5,
                trigger_mode="choch",
            ),
        ),
        (
            "no_pd_tp_med2.5R_any_pin45",
            base_cfg.with_overrides(
                use_premium_discount=False,
                tp_fallback_mode="medium_or_r",
                structural_tp_r=2.5,
                pinbar_wick_ratio=0.45,
                trigger_mode="any",
            ),
        ),
    ]


# ---------------------------------------------------------------------------
# Strict Out-of-Sample Promotion Gate (Champion vs Challenger)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GateDecision:
    passed: bool
    reason: str
    champ_oos_pf: float
    chall_oos_pf: float
    champ_oos_dd: float
    chall_oos_dd: float
    champ_oos_trades: int
    chall_oos_trades: int


def _effective_oos_metrics(report: FullValidationReport):
    """Use Walk-Forward combined OOS when available with trades, else OOS test split."""
    wf_m = report.walk_forward.combined_oos_metrics
    oos_m = report.oos.test_metrics
    return wf_m if wf_m.total_trades >= oos_m.total_trades else oos_m


def _finite_pf(pf: float) -> float:
    return 99.0 if np.isinf(pf) else float(pf)


def challenger_beats_champion(
    champion_report: FullValidationReport,
    challenger_report: FullValidationReport,
    *,
    min_oos_trades: int = 4,
    max_trade_loss_ratio: float = 0.30,
    max_dd_when_champion_empty: float = 15.0,
) -> GateDecision:
    """Strict OOS gate: promote Challenger ONLY if PF rises, MaxDD improves/holds,
    and sample size does not collapse."""
    cm = _effective_oos_metrics(champion_report)
    nm = _effective_oos_metrics(challenger_report)

    c_pf = _finite_pf(cm.profit_factor)
    n_pf = _finite_pf(nm.profit_factor)
    c_dd = float(cm.max_drawdown_pct)
    n_dd = float(nm.max_drawdown_pct)
    c_tr = int(cm.total_trades)
    n_tr = int(nm.total_trades)

    # 1. Trade count preservation / minimum statistical support
    if c_tr >= min_oos_trades:
        min_allowed = max(min_oos_trades, int(np.ceil(c_tr * (1.0 - max_trade_loss_ratio))))
    else:
        min_allowed = min_oos_trades

    if n_tr < min_allowed:
        return GateDecision(
            False,
            f"INSUFFICIENT_TRADES (OOS trades={n_tr} < min={min_allowed})",
            c_pf, n_pf, c_dd, n_dd, c_tr, n_tr,
        )

    # 2. OOS Profit Factor must strictly improve AND be profitable (> 1.0)
    if n_pf <= 1.0 or n_pf <= c_pf:
        return GateDecision(
            False,
            f"OOS_PF_NOT_IMPROVED (chall={n_pf:.2f} <= champ={c_pf:.2f} or <= 1.0)",
            c_pf, n_pf, c_dd, n_dd, c_tr, n_tr,
        )

    # 3. OOS Max Drawdown must improve or not worsen
    if c_tr > 0:
        if n_dd > c_dd:
            return GateDecision(
                False,
                f"DRAWDOWN_WORSE (chall MaxDD={n_dd:.2f}% > champ MaxDD={c_dd:.2f}%)",
                c_pf, n_pf, c_dd, n_dd, c_tr, n_tr,
            )
    else:
        if n_dd > max_dd_when_champion_empty:
            return GateDecision(
                False,
                f"DRAWDOWN_WORSE (chall MaxDD={n_dd:.2f}% > cap={max_dd_when_champion_empty:.1f}%)",
                c_pf, n_pf, c_dd, n_dd, c_tr, n_tr,
            )

    return GateDecision(
        True,
        f"PASSED: OOS PF {c_pf:.2f} -> {n_pf:.2f}, MaxDD {c_dd:.2f}% -> {n_dd:.2f}%, Trades {c_tr} -> {n_tr}",
        c_pf, n_pf, c_dd, n_dd, c_tr, n_tr,
    )


def build_version_approval_markup(version_name: str) -> dict:
    """Inline keyboard proposing Challenger activation or rejection in Telegram."""
    return {
        "inline_keyboard": [
            [
                {
                    "text": f"✅ Активировать {version_name}",
                    "callback_data": f"{VERSION_ACTIVATE_PREFIX}{version_name}",
                },
                {
                    "text": "❌ Отклонить",
                    "callback_data": f"{VERSION_REJECT_PREFIX}{version_name}",
                },
            ]
        ]
    }


def format_evolution_proposal_message(
    champion_version: str,
    challenger_version: str,
    challenger_label: str,
    decision: GateDecision,
    chall_report: FullValidationReport,
) -> str:
    b = chall_report.baseline.metrics
    mc = chall_report.monte_carlo
    stress_15 = next(
        (p.metrics for p in chall_report.spread_stress.points if abs(p.spread_multiplier - 1.5) < 1e-6),
        None,
    )
    s15_pf = _finite_pf(stress_15.profit_factor) if stress_15 else 0.0

    lines = [
        f"🧬 <b>КАНДИДАТ СТРАТЕГИИ {html.escape(challenger_version)} ({html.escape(challenger_label)})</b>",
        "━━━━━━━━━━━━━━",
        f"🏆 Текущий чемпион: <b>{html.escape(champion_version)}</b>",
        f"📈 OOS Profit Factor: <b>{decision.champ_oos_pf:.2f} → {decision.chall_oos_pf:.2f}</b>",
        f"📉 OOS Max Drawdown: <b>{decision.champ_oos_dd:.2f}% → {decision.chall_oos_dd:.2f}%</b>",
        f"🔢 OOS Сделок: <b>{decision.champ_oos_trades} → {decision.chall_oos_trades}</b>",
        "━━━━━━━━━━━━━━",
        f"📊 Baseline: {b.total_trades} сделок · WR {b.win_rate_pct:.1f}% · PF {_finite_pf(b.profit_factor):.2f} · Exp {b.expectancy_r:+.2f}R",
        f"🎲 Monte Carlo DD95: <b>{mc.p95_max_dd_pct:.2f}%</b> | Stress 1.5x PF: <b>{s15_pf:.2f}</b>",
        f"🛡 Предыдущая версия <b>{html.escape(champion_version)}</b> останется в архиве для мгновенного отката.",
        "━━━━━━━━━━━━━━",
        "Активировать новую версию стратегии?",
    ]
    return "\n".join(lines)


@dataclass(frozen=True)
class EvolutionRunResult:
    status: str  # "skipped_insufficient_data" | "proposed" | "no_winner"
    champion_version: str
    challenger_version: str | None = None
    decision: GateDecision | None = None
    tested_candidates: int = 0
    skipped_blacklisted: int = 0
    detail: str = ""


def run_evolution_cycle(
    db: Session,
    frames: Mapping[str, pd.DataFrame],
    *,
    candidates: list[tuple[str, StrategyConfig]] | None = None,
    exec_cfg: ExecutionConfig | None = None,
    val_cfg: ValidationConfig | None = None,
    force: bool = False,
    min_closed_signals: int = 20,
    min_repeated_errors: int = 3,
    min_oos_trades: int = 4,
    send_telegram: bool = True,
) -> EvolutionRunResult:
    """Run Champion vs Challenger validation on history and propose the best passing v2."""
    champ_name, champ_cfg = get_active_strategy_config(db)

    if not force:
        ok, why = should_run_evolution(
            db,
            min_closed_signals=min_closed_signals,
            min_repeated_errors=min_repeated_errors,
        )
        if not ok:
            return EvolutionRunResult(
                status="skipped_insufficient_data",
                champion_version=champ_name,
                detail=why,
            )

    e_cfg = exec_cfg or ExecutionConfig(
        initial_balance=settings.SIGNAL_ACCOUNT_BALANCE,
        risk_pct=settings.SIGNAL_RISK_PCT,
        spread=settings.ZONE_SIGNAL_SPREAD,
    )
    v_cfg = val_cfg or ValidationConfig()

    htf_caches_by_width: dict[float, dict[tuple[int, ...], dict]] = {}
    champ_report = run_full_validation(
        frames, champ_cfg, e_cfg, v_cfg, htf_caches_by_width=htf_caches_by_width
    )

    cand_list = candidates if candidates is not None else build_v2_calibration_candidates(champ_cfg)
    tested = 0
    skipped_bl = 0

    best_tuple: tuple[float, str, StrategyConfig, FullValidationReport, GateDecision] | None = None

    for label, cfg in cand_list:
        if hypothesis_key_from_config(cfg) == hypothesis_key_from_config(champ_cfg):
            continue
        if is_hypothesis_blacklisted(db, cfg):
            skipped_bl += 1
            continue

        tested += 1
        same_htf = (
            cfg.mode == champ_cfg.mode
            and cfg.swing_left == champ_cfg.swing_left
            and cfg.swing_right == champ_cfg.swing_right
        )
        chall_report = run_full_validation(
            frames,
            cfg,
            e_cfg,
            v_cfg,
            htf_caches_by_width=htf_caches_by_width if same_htf else None,
        )
        decision = challenger_beats_champion(
            champ_report, chall_report, min_oos_trades=min_oos_trades
        )

        if not decision.passed:
            blacklist_hypothesis(
                db,
                cfg,
                version_name=None,
                rejection_reason=decision.reason.split(" ", 1)[0],
                metrics={
                    "label": label,
                    "oos_pf": decision.chall_oos_pf,
                    "oos_dd": decision.chall_oos_dd,
                    "oos_trades": decision.chall_oos_trades,
                },
            )
            continue

        # Rank passing challengers by OOS Profit Factor (tie-break lower DD)
        score = decision.chall_oos_pf - 0.02 * decision.chall_oos_dd
        if best_tuple is None or score > best_tuple[0]:
            best_tuple = (score, label, cfg, chall_report, decision)

    if best_tuple is None:
        return EvolutionRunResult(
            status="no_winner",
            champion_version=champ_name,
            tested_candidates=tested,
            skipped_blacklisted=skipped_bl,
            detail="Ни один кандидат не прошёл строгий Out-of-Sample фильтр",
        )

    _, win_label, win_cfg, win_report, win_decision = best_tuple
    new_ver_name = next_version_name(db)
    oos_m = _effective_oos_metrics(win_report)

    ver_row = ZoneStrategyVersion(
        version_name=new_ver_name,
        status="CANDIDATE",
        params_json=json.dumps(strategy_config_to_dict(win_cfg), sort_keys=True),
        oos_profit_factor=_finite_pf(oos_m.profit_factor),
        oos_max_drawdown_pct=oos_m.max_drawdown_pct,
        oos_expectancy_r=oos_m.expectancy_r,
        oos_trades=oos_m.total_trades,
        notes=f"Challenger ({win_label}): {win_decision.reason}",
    )
    db.add(ver_row)
    db.commit()
    db.refresh(ver_row)

    if send_telegram:
        msg = format_evolution_proposal_message(
            champion_version=champ_name,
            challenger_version=new_ver_name,
            challenger_label=win_label,
            decision=win_decision,
            chall_report=win_report,
        )
        send_telegram_message(msg, reply_markup=build_version_approval_markup(new_ver_name))

    return EvolutionRunResult(
        status="proposed",
        champion_version=champ_name,
        challenger_version=new_ver_name,
        decision=win_decision,
        tested_candidates=tested,
        skipped_blacklisted=skipped_bl,
        detail=win_decision.reason,
    )
