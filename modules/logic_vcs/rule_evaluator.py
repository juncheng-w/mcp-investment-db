"""Deterministic PoT three-channel rule evaluation engine (L2, zero LLM, read-only).

Evaluates claim_rules against:
  - metric_rule: strict Point-in-Time queries on metrics.sqlite
  - filing_fact: manually/AI-observed filing footnotes & guidance with staleness check
  - event_watch: PoT-filtered claim_event_impacts linked to the claim

Never mutates logic_claims status; produces transparent traffic-light diagnostics only.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote

from modules.core_store import AppConfig
from modules.macro_ingestor import query_latest_series_observation

from .claims_validation import TERMINAL_CLAIM_STATUSES, claims_tables_exist
from .clock import ClockProtocol, ensure_clock
from .rules import rules_table_exists
from .schema import get_vcs_connection, resolve_vcs_db_path
from .vocab import DEFAULT_BRANCH, LogicVcsError, normalize_scope_target, validate_branch

_VERDICT_PRIORITY: dict[str, int] = {
    "breached": 5,
    "approaching": 4,
    "unverified": 3,
    "insufficient_data": 2,
    "safe": 1,
}


def worst_verdict(verdicts: list[str]) -> str | None:
    if not verdicts:
        return None
    return max(verdicts, key=lambda v: _VERDICT_PRIORITY.get(v, 0))


def _compare(val: float, op: str, threshold: float) -> bool:
    if op == "<":
        return val < threshold
    if op == "<=":
        return val <= threshold
    if op == ">":
        return val > threshold
    if op == ">=":
        return val >= threshold
    if op == "==":
        return abs(val - threshold) <= 1e-12
    if op == "!=":
        return abs(val - threshold) > 1e-12
    raise LogicVcsError(f"Unsupported operator: {op!r}")


def _compute_margin(val: float, op: str, threshold: float) -> float:
    """Positive = safe cushion away from breach; negative = breached past threshold."""
    if op in ("<", "<="):
        return round(val - threshold, 6)
    if op in (">", ">="):
        return round(threshold - val, 6)
    return round(abs(val - threshold), 6)


def _fmt_num(val: float | None, unit: str | None = None) -> str:
    if val is None:
        return "NULL"
    u = (unit or "").strip()
    if u == "%":
        return f"{val * 100:.2f}%"
    if abs(val) >= 1e9:
        return f"{val / 1e9:.2f}B"
    if abs(val) >= 1e6:
        return f"{val / 1e6:.2f}M"
    if abs(val) < 1 and u == "ratio":
        return f"{val:.4f}"
    return f"{val:.2f}{u}" if u else f"{val:.4g}"


def _open_metrics_ro(metrics_db_path: Path) -> sqlite3.Connection | None:
    if not metrics_db_path.is_file():
        return None
    uri = f"file:{quote(str(metrics_db_path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn


def _base_result(rule: dict[str, Any], *, as_of: str) -> dict[str, Any]:
    return {
        "rule_id": rule["rule_id"],
        "claim_id": rule["claim_id"],
        "rule_kind": rule["rule_kind"],
        "severity": rule["severity"],
        "label": rule["label"],
        "as_of": as_of,
    }


def _eval_metric_rule(
    config: AppConfig,
    rule: dict[str, Any],
    *,
    claim_scope: str,
    claim_target_id: str,
    as_of: str,
) -> dict[str, Any]:
    spec = rule["rule_spec"]
    out = _base_result(rule, as_of=as_of)
    table = spec["table"]
    metric = spec["metric"]
    op = spec["op"]
    threshold = float(spec["threshold"])
    warn_threshold = float(spec["warn_threshold"]) if spec.get("warn_threshold") is not None else None
    unit = spec.get("unit")
    ticker = spec.get("ticker") or (claim_target_id if claim_scope == "ticker" else None)

    out.update({"table": table, "metric": metric, "op": op, "threshold": threshold, "unit": unit})
    if not ticker:
        out.update({"verdict": "insufficient_data", "current_value": None, "detail": "no ticker bound to metric_rule"})
        return out
    out["ticker"] = ticker

    conn = _open_metrics_ro(config.metrics_db_path)
    if conn is None:
        out.update({"verdict": "insufficient_data", "current_value": None, "detail": "metrics.sqlite not found"})
        return out
    try:
        if table == "valuation_snapshots":
            row = conn.execute(
                f"SELECT snapshot_date, {metric} AS val FROM valuation_snapshots "
                f"WHERE ticker = ? AND snapshot_date <= ? ORDER BY snapshot_date DESC LIMIT 1",
                (ticker, as_of),
            ).fetchone()
            if row is None or row["val"] is None:
                out.update(
                    {
                        "verdict": "insufficient_data",
                        "current_value": None,
                        "period_label": str(row["snapshot_date"]) if row else None,
                        "detail": f"{ticker}.{metric} missing as of {as_of}",
                    }
                )
                return out
            val = float(row["val"])
            margin = _compute_margin(val, op, threshold)
            if _compare(val, op, threshold):
                verdict = "breached"
            elif warn_threshold is not None and _compare(val, op, warn_threshold):
                verdict = "approaching"
            else:
                verdict = "safe"
            out.update(
                {
                    "verdict": verdict,
                    "current_value": round(val, 6),
                    "margin": margin,
                    "period_label": str(row["snapshot_date"]),
                    "streak_count": 1 if _compare(val, op, threshold) else 0,
                    "required_streak": 1,
                    "detail": (
                        f"{ticker} {metric}={_fmt_num(val, unit)} vs {op} {_fmt_num(threshold, unit)} "
                        f"({row['snapshot_date']}, margin={_fmt_num(margin, unit)})"
                    ),
                }
            )
            return out

        # table == "financial_periods"
        # CRITICAL: filter strictly on filing_date <= as_of, then order by period_end_date DESC
        # (comparative prior-year quarters share the latest 10-Q filing_date!).
        period_type = spec.get("period_type") or "quarterly"
        aggregation = spec.get("aggregation") or "single"
        consecutive = int(spec.get("consecutive_periods") or 1)
        warn_at_periods = int(spec["warn_at_periods"]) if spec.get("warn_at_periods") is not None else None
        min_period_end = str(spec.get("min_period_end_date") or "").strip() or None
        if min_period_end:
            out["min_period_end_date"] = min_period_end
        fetch_limit = max(4 if aggregation == "ttm" else consecutive, 1) + 4
        if min_period_end and aggregation != "ttm":
            rows = conn.execute(
                f"SELECT fiscal_year, fiscal_period, period_end_date, filing_date, {metric} AS val "
                f"FROM financial_periods "
                f"WHERE ticker = ? AND period_type = ? AND filing_date IS NOT NULL AND filing_date <= ? "
                f"AND period_end_date >= ? "
                f"ORDER BY period_end_date DESC LIMIT ?",
                (ticker, period_type, as_of, min_period_end, fetch_limit),
            ).fetchall()
        else:
            rows = conn.execute(
                f"SELECT fiscal_year, fiscal_period, period_end_date, filing_date, {metric} AS val "
                f"FROM financial_periods "
                f"WHERE ticker = ? AND period_type = ? AND filing_date IS NOT NULL AND filing_date <= ? "
                f"ORDER BY period_end_date DESC LIMIT ?",
                (ticker, period_type, as_of, fetch_limit),
            ).fetchall()

        if not rows:
            if min_period_end:
                out.update(
                    {
                        "verdict": "unverified",
                        "current_value": None,
                        "required_streak": consecutive,
                        "detail": (
                            f"{ticker} 尚无 period_end_date >= {min_period_end} 的已披露 {period_type} 财报"
                            f"（截至 {as_of}）"
                        ),
                    }
                )
            else:
                out.update(
                    {
                        "verdict": "insufficient_data",
                        "current_value": None,
                        "required_streak": consecutive,
                        "detail": f"{ticker} has no disclosed {period_type} periods as of {as_of}",
                    }
                )
            return out

        if aggregation == "ttm":
            if min_period_end and str(rows[0]["period_end_date"]) < min_period_end:
                out.update(
                    {
                        "verdict": "unverified",
                        "current_value": None,
                        "required_streak": 1,
                        "detail": (
                            f"{ticker} 尚无 period_end_date >= {min_period_end} 的已披露 {period_type} 财报"
                            f"（截至 {as_of}）"
                        ),
                    }
                )
                return out
            if len(rows) < 4 or any(r["val"] is None for r in rows[:4]):
                out.update(
                    {
                        "verdict": "insufficient_data",
                        "current_value": None,
                        "required_streak": 1,
                        "detail": f"{ticker}.{metric} TTM requires 4 consecutive non-null quarters as of {as_of}",
                    }
                )
                return out
            ttm_val = sum(float(r["val"]) for r in rows[:4])
            latest_label = f"TTM@{rows[0]['fiscal_year']}{rows[0]['fiscal_period']}"
            margin = _compute_margin(ttm_val, op, threshold)
            if _compare(ttm_val, op, threshold):
                verdict = "breached"
            elif warn_threshold is not None and _compare(ttm_val, op, warn_threshold):
                verdict = "approaching"
            else:
                verdict = "safe"
            out.update(
                {
                    "verdict": verdict,
                    "current_value": round(ttm_val, 6),
                    "margin": margin,
                    "period_label": latest_label,
                    "streak_count": 1 if _compare(ttm_val, op, threshold) else 0,
                    "required_streak": 1,
                    "detail": (
                        f"{ticker} {latest_label} {metric}={_fmt_num(ttm_val, unit)} "
                        f"vs {op} {_fmt_num(threshold, unit)} (margin={_fmt_num(margin, unit)})"
                    ),
                }
            )
            return out

        latest = rows[0]
        latest_label = f"FY{latest['fiscal_year']}{latest['fiscal_period']}"
        if latest["val"] is None:
            out.update(
                {
                    "verdict": "insufficient_data",
                    "current_value": None,
                    "period_label": latest_label,
                    "required_streak": consecutive,
                    "detail": f"{ticker} {latest_label} {metric} is NULL",
                }
            )
            return out

        latest_val = float(latest["val"])
        streak = 0
        for r in rows:
            if r["val"] is None:
                break
            if _compare(float(r["val"]), op, threshold):
                streak += 1
            else:
                break

        margin = _compute_margin(latest_val, op, threshold)
        if streak >= consecutive:
            verdict = "breached"
        elif warn_at_periods is not None and streak >= warn_at_periods:
            verdict = "approaching"
        elif warn_threshold is not None and _compare(latest_val, op, warn_threshold):
            verdict = "approaching"
        else:
            verdict = "safe"

        streak_txt = f" | 连触 {streak}/{consecutive} 期" if consecutive > 1 else ""
        out.update(
            {
                "verdict": verdict,
                "current_value": round(latest_val, 6),
                "margin": margin,
                "period_label": latest_label,
                "streak_count": streak,
                "required_streak": consecutive,
                "detail": (
                    f"{ticker} {latest_label} {metric}={_fmt_num(latest_val, unit)} "
                    f"vs {op} {_fmt_num(threshold, unit)}{streak_txt}"
                ),
            }
        )
        return out
    finally:
        conn.close()


def _eval_filing_fact(
    rule: dict[str, Any],
    *,
    as_of: str,
    config: AppConfig | None = None,
) -> dict[str, Any]:
    spec = rule["rule_spec"]
    out = _base_result(rule, as_of=as_of)
    op = spec["op"]
    threshold = float(spec["threshold"])
    warn_threshold = float(spec["warn_threshold"]) if spec.get("warn_threshold") is not None else None
    unit = spec.get("unit")
    cadence_days = int(spec.get("cadence_days") or 105)
    kws = spec.get("search_keywords") or []
    series_key = str(spec.get("series_key") or "").strip() or None

    obs_val = rule.get("last_observed_value")
    obs_period = rule.get("last_observed_period")
    obs_at = rule.get("last_observed_at")
    obs_source = rule.get("last_observed_source")
    data_channel = "manual_observation"
    vintage_date: str | None = None
    staleness_anchor: str | None = obs_at
    staleness_limit = cadence_days

    if series_key:
        out["series_key"] = series_key
        macro_obs = (
            query_latest_series_observation(config, series_key, as_of_date=as_of[:10])
            if config is not None
            else None
        )
        if macro_obs is not None:
            obs_val = macro_obs["value"]
            obs_period = macro_obs["obs_date"]
            obs_source = f"{macro_obs['source_provider']}:{series_key}"
            obs_at = macro_obs["vintage_date"]
            vintage_date = macro_obs["vintage_date"]
            staleness_anchor = macro_obs["vintage_date"]
            staleness_limit = int(macro_obs.get("freshness_days") or cadence_days)
            data_channel = "macro_series"
        elif obs_val is not None and obs_at and str(obs_at)[:10] <= as_of[:10]:
            data_channel = "manual_fallback"
        else:
            obs_val = None
            data_channel = "macro_series"

    stale = False
    if staleness_anchor:
        try:
            age = (date.fromisoformat(as_of[:10]) - date.fromisoformat(str(staleness_anchor)[:10])).days
            stale = age > staleness_limit
        except ValueError:
            stale = False

    out.update(
        {
            "op": op,
            "threshold": threshold,
            "unit": unit,
            "current_value": obs_val,
            "period_label": obs_period,
            "last_observed_source": obs_source,
            "last_observed_at": obs_at,
            "vintage_date": vintage_date,
            "data_channel": data_channel,
            "observation_stale": stale,
            "search_keywords": kws,
        }
    )
    if obs_val is None:
        if series_key:
            out.update(
                {
                    "verdict": "unverified",
                    "detail": f"尚未同步宏观/市场序列 {series_key}（截至 {as_of}）",
                }
            )
            return out
        kw_hint = f" (关键词: {', '.join(kws)})" if kws else ""
        out.update(
            {
                "verdict": "unverified",
                "detail": f"尚未录入附注/指引观测值{kw_hint}",
            }
        )
        return out

    val = float(obs_val)
    margin = _compute_margin(val, op, threshold)
    if _compare(val, op, threshold):
        verdict = "breached"
    elif warn_threshold is not None and _compare(val, op, warn_threshold):
        verdict = "approaching"
    else:
        verdict = "safe"

    stale_txt = (
        (" [序列待刷新]" if data_channel == "macro_series" else " [观测待随报刷新]")
        if stale
        else ""
    )
    src_txt = f" ({obs_period or obs_source})" if (obs_period or obs_source) else ""
    out.update(
        {
            "verdict": verdict,
            "margin": margin,
            "detail": (
                f"观测={_fmt_num(val, unit)} vs {op} {_fmt_num(threshold, unit)}"
                f"{src_txt}{stale_txt}"
            ),
        }
    )
    return out


def _eval_event_watch(
    rule: dict[str, Any], impacts: list[dict[str, Any]], *, as_of: str
) -> dict[str, Any]:
    spec = rule["rule_spec"]
    out = _base_result(rule, as_of=as_of)
    challenges = [i for i in impacts if i["impact_direction"] == "challenges"]
    invalidates = [i for i in impacts if i["impact_direction"] == "invalidates"]
    reinforces = [i for i in impacts if i["impact_direction"] == "reinforces"]
    if invalidates:
        verdict = "breached"
    elif challenges:
        verdict = "approaching"
    elif reinforces:
        verdict = "safe"
    else:
        verdict = "unverified"
    latest_neg = (invalidates or challenges or [])[-1]["summary"] if (invalidates or challenges) else None
    detail = (
        "事件监控: 暂无关联事件流入（待巡检/录入）"
        if not impacts
        else (
            f"事件监控: {len(invalidates)} 条证伪 / {len(challenges)} 条挑战 / {len(reinforces)} 条印证 / 共 {len(impacts)} 条关联事件"
            + (f"（最新: {latest_neg[:40]}）" if latest_neg else "")
        )
    )
    out.update(
        {
            "verdict": verdict,
            "entities": spec.get("entities") or [],
            "trigger_pattern": spec.get("trigger_pattern"),
            "impacts_count": len(impacts),
            "challenge_count": len(challenges),
            "invalidate_count": len(invalidates),
            "latest_impact_summary": latest_neg,
            "detail": detail,
        }
    )
    return out


def _evaluate_rules_batch(
    config: AppConfig,
    *,
    claim_rows: list[sqlite3.Row],
    rule_rows: list[sqlite3.Row],
    impacts_by_claim: dict[str, list[dict[str, Any]]],
    as_of: str,
) -> dict[str, Any]:
    claims_meta = {str(r["claim_id"]): (str(r["scope"]), str(r["target_id"])) for r in claim_rows}
    by_claim: dict[str, list[dict[str, Any]]] = {cid: [] for cid in claims_meta}
    all_evals: list[dict[str, Any]] = []
    counts = {"breached": 0, "approaching": 0, "safe": 0, "unverified": 0, "insufficient_data": 0}

    for rr in rule_rows:
        cid = str(rr["claim_id"])
        if cid not in claims_meta:
            continue
        rule = dict(rr)
        rule["rule_spec"] = json.loads(rule.pop("rule_spec_json", "{}"))
        rule["is_active"] = bool(rule.get("is_active", 0))
        scope, target_id = claims_meta[cid]
        kind = rule["rule_kind"]
        if kind == "metric_rule":
            ev = _eval_metric_rule(
                config, rule, claim_scope=scope, claim_target_id=target_id, as_of=as_of
            )
        elif kind == "filing_fact":
            ev = _eval_filing_fact(rule, as_of=as_of, config=config)
        else:
            ev = _eval_event_watch(rule, impacts_by_claim.get(cid, []), as_of=as_of)
        by_claim[cid].append(ev)
        all_evals.append(ev)
        counts[ev["verdict"]] = counts.get(ev["verdict"], 0) + 1

    return {
        "as_of": as_of,
        "summary_counts": counts,
        "rules_by_claim": by_claim,
        "evaluations": all_evals,
    }


def _load_impacts_by_claim(
    conn: sqlite3.Connection, claim_ids: list[str], as_of: str
) -> dict[str, list[dict[str, Any]]]:
    impacts_by_claim: dict[str, list[dict[str, Any]]] = {cid: [] for cid in claim_ids}
    if not claim_ids or not claims_tables_exist(conn):
        return impacts_by_claim
    ph = ", ".join("?" for _ in claim_ids)
    rows = conn.execute(
        f"SELECT claim_id, impact_id, event_source, event_ref, event_published_at, "
        f"observed_at, impact_direction, impact_weight, summary "
        f"FROM claim_event_impacts WHERE claim_id IN ({ph}) "
        f"AND substr(event_published_at, 1, 10) <= ? "
        f"AND substr(observed_at, 1, 10) <= ? "
        f"ORDER BY event_published_at ASC, recorded_at ASC",
        [*claim_ids, as_of, as_of],
    ).fetchall()
    for ir in rows:
        impacts_by_claim[str(ir["claim_id"])].append(dict(ir))
    return impacts_by_claim


def evaluate_claim_rules(
    config: AppConfig,
    claim_id: str,
    *,
    clock: ClockProtocol | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Deterministically evaluate all active rules attached to a single claim."""
    clk = ensure_clock(clock)
    as_of = clk.as_of_date()
    resolved = resolve_vcs_db_path(config, db_path)
    empty = {"as_of": as_of, "claim_id": claim_id, "worst_verdict": None, "summary_counts": {"breached": 0, "approaching": 0, "safe": 0, "unverified": 0, "insufficient_data": 0}, "evaluations": []}
    if not resolved.is_file():
        return empty
    conn = get_vcs_connection(config, db_path=resolved, read_only=True)
    try:
        if not claims_tables_exist(conn) or not rules_table_exists(conn):
            return empty
        c_rows = conn.execute("SELECT * FROM logic_claims WHERE claim_id = ?", (claim_id,)).fetchall()
        if not c_rows:
            return empty
        r_rows = conn.execute(
            "SELECT * FROM claim_rules WHERE claim_id = ? AND is_active = 1 ORDER BY created_at ASC",
            (claim_id,),
        ).fetchall()
        impacts = _load_impacts_by_claim(conn, [claim_id], as_of)
        res = _evaluate_rules_batch(config, claim_rows=c_rows, rule_rows=r_rows, impacts_by_claim=impacts, as_of=as_of)
        return {
            "as_of": as_of,
            "claim_id": claim_id,
            "worst_verdict": worst_verdict([e["verdict"] for e in res["evaluations"]]),
            "summary_counts": res["summary_counts"],
            "evaluations": res["evaluations"],
        }
    finally:
        conn.close()


def evaluate_entity_rules(
    config: AppConfig,
    *,
    scope: str,
    target_id: str | None = None,
    branch: str = DEFAULT_BRANCH,
    include_resolved: bool = False,
    clock: ClockProtocol | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Deterministically evaluate all active rules across a scoped entity's claims."""
    clk = ensure_clock(clock)
    as_of = clk.as_of_date()
    norm_scope, norm_target = normalize_scope_target(scope, target_id)
    norm_branch = validate_branch(branch)
    resolved = resolve_vcs_db_path(config, db_path)
    empty = {
        "as_of": as_of,
        "scope": norm_scope,
        "target_id": norm_target,
        "branch": norm_branch,
        "summary_counts": {"breached": 0, "approaching": 0, "safe": 0, "unverified": 0, "insufficient_data": 0},
        "rules_by_claim": {},
        "evaluations": [],
    }
    if not resolved.is_file():
        return empty
    conn = get_vcs_connection(config, db_path=resolved, read_only=True)
    try:
        if not claims_tables_exist(conn) or not rules_table_exists(conn):
            return empty
        c_rows_all = conn.execute(
            "SELECT * FROM logic_claims WHERE scope = ? AND target_id = ? AND branch = ? AND as_of_date <= ? "
            "ORDER BY as_of_date ASC, recorded_at ASC",
            (norm_scope, norm_target, norm_branch, as_of),
        ).fetchall()
        c_rows: list[sqlite3.Row] = []
        for cr in c_rows_all:
            raw_status = str(cr["status"])
            resolved_at = str(cr["resolved_at"]) if cr["resolved_at"] else None
            is_open = not (
                raw_status in TERMINAL_CLAIM_STATUSES and (resolved_at is None or resolved_at[:10] <= as_of)
            )
            if is_open or include_resolved:
                c_rows.append(cr)
        claim_ids = [str(r["claim_id"]) for r in c_rows]
        if not claim_ids:
            return empty
        ph = ", ".join("?" for _ in claim_ids)
        r_rows = conn.execute(
            f"SELECT * FROM claim_rules WHERE claim_id IN ({ph}) AND is_active = 1 "
            f"ORDER BY claim_id ASC, created_at ASC",
            claim_ids,
        ).fetchall()
        impacts = _load_impacts_by_claim(conn, claim_ids, as_of)
        res = _evaluate_rules_batch(config, claim_rows=c_rows, rule_rows=r_rows, impacts_by_claim=impacts, as_of=as_of)
        return {
            "as_of": as_of,
            "scope": norm_scope,
            "target_id": norm_target,
            "branch": norm_branch,
            **res,
        }
    finally:
        conn.close()
