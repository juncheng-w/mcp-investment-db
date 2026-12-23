"""Independent claim_rules extension table, validation, and CRUD (L2, zero LLM).

Allows attaching structured machine-verifiable conditions (metric_rule, filing_fact,
event_watch) to immutable logic_claims rows without weakening logic_claims triggers.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import uuid
from datetime import date
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, validate_ticker
from modules.core_store.manifest import file_lock

from .clock import ClockProtocol, ensure_clock, format_utc_iso
from .schema import get_vcs_connection, init_vcs_db, resolve_vcs_db_path, vcs_lock_path
from .vocab import DEFAULT_BRANCH, LogicVcsError, normalize_scope_target, validate_branch

ALLOWED_RULE_KINDS: tuple[str, ...] = ("metric_rule", "filing_fact", "event_watch")
ALLOWED_SEVERITIES: tuple[str, ...] = ("warning", "kill")
ALLOWED_OPS: tuple[str, ...] = ("<", "<=", ">", ">=", "==", "!=")

FINANCIAL_PERIOD_METRICS: frozenset[str] = frozenset(
    {
        "revenue",
        "gross_profit",
        "operating_income",
        "ebitda",
        "net_income",
        "eps_diluted",
        "interest_expense",
        "ocf",
        "capex",
        "sbc",
        "depreciation_amortization",
        "fcf_standard",
        "fcf_ex_sbc",
        "cash_and_st_inv",
        "total_debt",
        "net_debt",
        "shareholders_equity",
        "tangible_book_value",
        "inventory",
        "accounts_receivable",
        "accounts_payable",
        "diluted_shares",
        "rpo_backlog",
        "gross_margin",
        "operating_margin",
        "roic",
        "capex_to_dep",
        "ocf_to_capex",
        "dio",
        "dso",
        "net_debt_to_ebitda",
        "interest_coverage",
        "sbc_to_revenue",
    }
)

VALUATION_SNAPSHOT_METRICS: frozenset[str] = frozenset(
    {
        "price",
        "market_cap",
        "enterprise_value",
        "pe_ttm",
        "pb",
        "ev_sales",
        "ev_ebitda",
        "ev_ebit",
        "fcf_yield_standard",
        "fcf_yield_ex_sbc",
        "net_buyback_yield",
        "dividend_yield",
        "pb_hist_percentile",
        "ev_sales_hist_percentile",
        "ev_ebitda_hist_percentile",
        "fcf_yield_ex_sbc_hist_percentile",
    }
)

FLOW_METRICS: frozenset[str] = frozenset(
    {
        "revenue",
        "gross_profit",
        "operating_income",
        "ebitda",
        "net_income",
        "interest_expense",
        "ocf",
        "capex",
        "sbc",
        "depreciation_amortization",
        "fcf_standard",
        "fcf_ex_sbc",
    }
)

CLAIM_RULES_DDL = """
CREATE TABLE IF NOT EXISTS claim_rules (
    rule_id TEXT PRIMARY KEY,
    claim_id TEXT NOT NULL REFERENCES logic_claims(claim_id),
    rule_kind TEXT NOT NULL CHECK (rule_kind IN ('metric_rule', 'filing_fact', 'event_watch')),
    severity TEXT NOT NULL DEFAULT 'kill' CHECK (severity IN ('warning', 'kill')),
    label TEXT NOT NULL CHECK (length(trim(label)) > 0 AND length(label) <= 80),
    rule_spec_json TEXT NOT NULL,
    last_observed_value REAL,
    last_observed_text TEXT,
    last_observed_period TEXT,
    last_observed_at TEXT,
    last_observed_source TEXT,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_claim_rules_claim ON claim_rules (claim_id, is_active);
CREATE INDEX IF NOT EXISTS idx_claim_rules_kind ON claim_rules (rule_kind, is_active);
"""

LABEL_MAX_CHARS = 80


def rules_table_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='claim_rules'"
    ).fetchone()
    return row is not None


def _as_finite_float(raw: Any, field: str) -> float:
    if isinstance(raw, bool) or raw is None:
        raise LogicVcsError(f"{field} must be a finite number, got {raw!r}")
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise LogicVcsError(f"{field} must be a finite number, got {raw!r}") from exc
    if not math.isfinite(val):
        raise LogicVcsError(f"{field} must be finite, got {raw!r}")
    return val


def _as_opt_str_list(raw: Any, field: str) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise LogicVcsError(f"{field} must be a list of strings")
    return [str(x).strip() for x in raw if str(x).strip()]


_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _as_opt_iso_date(raw: Any, field: str) -> str | None:
    if raw is None:
        return None
    val = str(raw).strip()
    if not val:
        return None
    if not _ISO_DATE_RE.match(val):
        raise LogicVcsError(f"{field} must be YYYY-MM-DD, got {raw!r}")
    try:
        date.fromisoformat(val)
    except ValueError as exc:
        raise LogicVcsError(f"{field} is not a valid calendar date: {raw!r}") from exc
    return val


def _as_pos_int(raw: Any, field: str, default: int) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise LogicVcsError(f"{field} must be an integer >= 1, got {raw!r}")
    if raw < 1:
        raise LogicVcsError(f"{field} must be >= 1, got {raw}")
    return raw


def _validate_metric_rule_spec(spec: dict[str, Any]) -> dict[str, Any]:
    table = str(spec.get("table") or "").strip().lower()
    if table not in ("financial_periods", "valuation_snapshots"):
        raise LogicVcsError(
            f"metric_rule.table must be 'financial_periods' or 'valuation_snapshots', got {table!r}"
        )
    metric = str(spec.get("metric") or "").strip().lower()
    whitelist = (
        FINANCIAL_PERIOD_METRICS if table == "financial_periods" else VALUATION_SNAPSHOT_METRICS
    )
    if metric not in whitelist:
        raise LogicVcsError(f"metric_rule.metric {metric!r} is not allowed for table {table!r}")
    op = str(spec.get("op") or "").strip()
    if op not in ALLOWED_OPS:
        raise LogicVcsError(f"metric_rule.op must be one of {ALLOWED_OPS}, got {op!r}")
    threshold = _as_finite_float(spec.get("threshold"), "metric_rule.threshold")

    cleaned: dict[str, Any] = {
        "table": table,
        "metric": metric,
        "op": op,
        "threshold": threshold,
    }
    if spec.get("ticker") is not None and str(spec.get("ticker")).strip():
        try:
            cleaned["ticker"] = validate_ticker(str(spec["ticker"]))
        except ValueError as exc:
            raise LogicVcsError(f"Invalid metric_rule.ticker: {exc}") from exc

    if table == "financial_periods":
        period_type = str(spec.get("period_type") or "quarterly").strip().lower()
        if period_type not in ("quarterly", "annual"):
            raise LogicVcsError(
                f"metric_rule.period_type must be 'quarterly' or 'annual', got {period_type!r}"
            )
        aggregation = str(spec.get("aggregation") or "single").strip().lower()
        if aggregation not in ("single", "ttm"):
            raise LogicVcsError(
                f"metric_rule.aggregation must be 'single' or 'ttm', got {aggregation!r}"
            )
        if aggregation == "ttm":
            if period_type != "quarterly":
                raise LogicVcsError("metric_rule.aggregation='ttm' requires period_type='quarterly'")
            if metric not in FLOW_METRICS:
                raise LogicVcsError(
                    f"metric_rule.aggregation='ttm' only supports flow metrics, got {metric!r}"
                )
        consecutive = _as_pos_int(spec.get("consecutive_periods"), "metric_rule.consecutive_periods", 1)
        cleaned["period_type"] = period_type
        cleaned["aggregation"] = aggregation
        cleaned["consecutive_periods"] = consecutive
        if spec.get("warn_at_periods") is not None:
            warn_p = _as_pos_int(spec.get("warn_at_periods"), "metric_rule.warn_at_periods", 1)
            if warn_p >= consecutive:
                raise LogicVcsError(
                    f"metric_rule.warn_at_periods ({warn_p}) must be < consecutive_periods ({consecutive})"
                )
            cleaned["warn_at_periods"] = warn_p
        min_period_end = _as_opt_iso_date(
            spec.get("min_period_end_date"), "metric_rule.min_period_end_date"
        )
        if min_period_end is not None:
            cleaned["min_period_end_date"] = min_period_end
    else:
        if spec.get("min_period_end_date") is not None and str(spec.get("min_period_end_date")).strip():
            raise LogicVcsError(
                "metric_rule.min_period_end_date is only supported for table='financial_periods'"
            )
        cleaned["consecutive_periods"] = 1

    if spec.get("warn_threshold") is not None:
        cleaned["warn_threshold"] = _as_finite_float(
            spec.get("warn_threshold"), "metric_rule.warn_threshold"
        )
    if spec.get("unit") is not None and str(spec.get("unit")).strip():
        cleaned["unit"] = str(spec["unit"]).strip()
    return cleaned


_SERIES_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z0-9_]+$")


def _validate_filing_fact_spec(spec: dict[str, Any]) -> dict[str, Any]:
    op = str(spec.get("op") or "").strip()
    if op not in ALLOWED_OPS:
        raise LogicVcsError(f"filing_fact.op must be one of {ALLOWED_OPS}, got {op!r}")
    threshold = _as_finite_float(spec.get("threshold"), "filing_fact.threshold")
    cleaned: dict[str, Any] = {
        "op": op,
        "threshold": threshold,
        "cadence_days": _as_pos_int(spec.get("cadence_days"), "filing_fact.cadence_days", 105),
    }
    if spec.get("warn_threshold") is not None:
        cleaned["warn_threshold"] = _as_finite_float(
            spec.get("warn_threshold"), "filing_fact.warn_threshold"
        )
    if spec.get("unit") is not None and str(spec.get("unit")).strip():
        cleaned["unit"] = str(spec["unit"]).strip()
    if spec.get("fact_name") is not None and str(spec.get("fact_name")).strip():
        cleaned["fact_name"] = str(spec["fact_name"]).strip()
    if spec.get("series_key") is not None and str(spec.get("series_key")).strip():
        sk = str(spec["series_key"]).strip().lower()
        if not _SERIES_KEY_RE.match(sk):
            raise LogicVcsError(
                f"filing_fact.series_key must match '<category>.<name>', got {spec.get('series_key')!r}"
            )
        cleaned["series_key"] = sk
    kws = _as_opt_str_list(spec.get("search_keywords"), "filing_fact.search_keywords")
    if kws:
        cleaned["search_keywords"] = kws
    return cleaned


def _validate_event_watch_spec(spec: dict[str, Any]) -> dict[str, Any]:
    trigger_pattern = str(spec.get("trigger_pattern") or "").strip()
    if not trigger_pattern:
        raise LogicVcsError("event_watch.trigger_pattern is required and must be non-empty")
    cleaned: dict[str, Any] = {"trigger_pattern": trigger_pattern}
    entities = _as_opt_str_list(spec.get("entities"), "event_watch.entities")
    if entities:
        cleaned["entities"] = entities
    keywords = _as_opt_str_list(spec.get("keywords"), "event_watch.keywords")
    if keywords:
        cleaned["keywords"] = keywords
    if spec.get("source_hint") is not None and str(spec.get("source_hint")).strip():
        cleaned["source_hint"] = str(spec["source_hint"]).strip()
    return cleaned


def validate_rule_spec(rule_kind: str, rule_spec: Any) -> dict[str, Any]:
    kind = str(rule_kind or "").strip().lower()
    if kind not in ALLOWED_RULE_KINDS:
        raise LogicVcsError(
            f"rule_kind must be one of {ALLOWED_RULE_KINDS}, got {rule_kind!r}"
        )
    if not isinstance(rule_spec, dict):
        raise LogicVcsError("rule_spec must be a JSON object")
    if kind == "metric_rule":
        return _validate_metric_rule_spec(rule_spec)
    if kind == "filing_fact":
        return _validate_filing_fact_spec(rule_spec)
    return _validate_event_watch_spec(rule_spec)


def _row_to_rule(row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    raw_spec = out.pop("rule_spec_json", "{}")
    out["rule_spec"] = json.loads(raw_spec) if raw_spec else {}
    out["is_active"] = bool(out.get("is_active", 0))
    return out


def _validate_label_and_severity(label: str, severity: str) -> tuple[str, str]:
    clean_label = str(label or "").strip()
    if not clean_label or len(clean_label) > LABEL_MAX_CHARS:
        raise LogicVcsError(
            f"rule label must be 1..{LABEL_MAX_CHARS} chars (got {len(clean_label)})"
        )
    clean_sev = str(severity or "kill").strip().lower()
    if clean_sev not in ALLOWED_SEVERITIES:
        raise LogicVcsError(
            f"severity must be one of {ALLOWED_SEVERITIES}, got {severity!r}"
        )
    return clean_label, clean_sev


def create_claim_rule(
    config: AppConfig,
    *,
    claim_id: str,
    rule_kind: str,
    label: str,
    rule_spec: dict[str, Any],
    severity: str = "kill",
    last_observed_value: float | None = None,
    last_observed_text: str | None = None,
    last_observed_period: str | None = None,
    last_observed_at: str | None = None,
    last_observed_source: str | None = None,
    clock: ClockProtocol | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Create a structured rule attached to an existing logic_claims row."""
    clk = ensure_clock(clock)
    cid = str(claim_id or "").strip()
    if not cid:
        raise LogicVcsError("claim_id is required")
    clean_kind = str(rule_kind or "").strip().lower()
    clean_label, clean_sev = _validate_label_and_severity(label, severity)
    validated_spec = validate_rule_spec(clean_kind, rule_spec)
    obs_val = (
        _as_finite_float(last_observed_value, "last_observed_value")
        if last_observed_value is not None
        else None
    )

    resolved = resolve_vcs_db_path(config, db_path)
    clk.assert_write_target_allowed(resolved, config.data_dir)
    init_vcs_db(config, db_path=resolved, clock=clk)

    now_iso = format_utc_iso(clk.wall_now_utc())
    rid = f"rul_{uuid.uuid4().hex[:14]}"
    obs_at = (
        str(last_observed_at).strip()
        if last_observed_at and str(last_observed_at).strip()
        else (now_iso if obs_val is not None or last_observed_text else None)
    )
    with file_lock(vcs_lock_path(config, resolved)):
        conn = get_vcs_connection(config, db_path=resolved, read_only=False)
        try:
            exists = conn.execute(
                "SELECT 1 FROM logic_claims WHERE claim_id = ?", (cid,)
            ).fetchone()
            if exists is None:
                raise LogicVcsError(f"Claim not found: {cid}")
            conn.execute(
                """
                INSERT INTO claim_rules (
                    rule_id, claim_id, rule_kind, severity, label, rule_spec_json,
                    last_observed_value, last_observed_text, last_observed_period,
                    last_observed_at, last_observed_source, is_active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    rid,
                    cid,
                    clean_kind,
                    clean_sev,
                    clean_label,
                    json.dumps(validated_spec, ensure_ascii=False, sort_keys=True),
                    obs_val,
                    str(last_observed_text).strip() if last_observed_text else None,
                    str(last_observed_period).strip() if last_observed_period else None,
                    obs_at,
                    str(last_observed_source).strip() if last_observed_source else None,
                    now_iso,
                    now_iso,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM claim_rules WHERE rule_id = ?", (rid,)).fetchone()
            assert row is not None
            return _row_to_rule(row)
        finally:
            conn.close()


def record_rule_observation(
    config: AppConfig,
    *,
    rule_id: str,
    observed_value: float | None = None,
    observed_text: str | None = None,
    observed_period: str | None = None,
    observed_source: str | None = None,
    observed_at: str | None = None,
    clock: ClockProtocol | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Update mutable latest observation fields on a claim_rules row (e.g. filing_fact)."""
    clk = ensure_clock(clock)
    rid = str(rule_id or "").strip()
    if not rid:
        raise LogicVcsError("rule_id is required")
    if observed_value is None and not (observed_text and str(observed_text).strip()):
        raise LogicVcsError("At least one of observed_value or observed_text is required")
    obs_val = (
        _as_finite_float(observed_value, "observed_value") if observed_value is not None else None
    )

    resolved = resolve_vcs_db_path(config, db_path)
    clk.assert_write_target_allowed(resolved, config.data_dir)
    if not resolved.is_file():
        raise LogicVcsError(f"Rule not found (DB missing): {rid}")

    now_iso = format_utc_iso(clk.wall_now_utc())
    obs_at = str(observed_at).strip() if observed_at and str(observed_at).strip() else now_iso
    with file_lock(vcs_lock_path(config, resolved)):
        conn = get_vcs_connection(config, db_path=resolved, read_only=False)
        try:
            if not rules_table_exists(conn):
                raise LogicVcsError(f"Rule not found (claim_rules table missing): {rid}")
            existing = conn.execute(
                "SELECT rule_id FROM claim_rules WHERE rule_id = ?", (rid,)
            ).fetchone()
            if existing is None:
                raise LogicVcsError(f"Rule not found: {rid}")
            conn.execute(
                """
                UPDATE claim_rules
                SET last_observed_value = ?,
                    last_observed_text = ?,
                    last_observed_period = ?,
                    last_observed_source = ?,
                    last_observed_at = ?,
                    updated_at = ?
                WHERE rule_id = ?
                """,
                (
                    obs_val,
                    str(observed_text).strip() if observed_text else None,
                    str(observed_period).strip() if observed_period else None,
                    str(observed_source).strip() if observed_source else None,
                    obs_at,
                    now_iso,
                    rid,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM claim_rules WHERE rule_id = ?", (rid,)).fetchone()
            assert row is not None
            return _row_to_rule(row)
        finally:
            conn.close()


def update_claim_rule_spec(
    config: AppConfig,
    *,
    rule_id: str,
    rule_spec: dict[str, Any],
    clock: ClockProtocol | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Validate and update rule_spec_json on an existing claim_rules row (e.g. bind series_key)."""
    clk = ensure_clock(clock)
    rid = str(rule_id or "").strip()
    if not rid:
        raise LogicVcsError("rule_id is required")
    resolved = resolve_vcs_db_path(config, db_path)
    clk.assert_write_target_allowed(resolved, config.data_dir)
    if not resolved.is_file():
        raise LogicVcsError(f"Rule not found (DB missing): {rid}")
    now_iso = format_utc_iso(clk.wall_now_utc())
    with file_lock(vcs_lock_path(config, resolved)):
        conn = get_vcs_connection(config, db_path=resolved, read_only=False)
        try:
            if not rules_table_exists(conn):
                raise LogicVcsError(f"Rule not found (claim_rules table missing): {rid}")
            existing = conn.execute(
                "SELECT rule_id, rule_kind FROM claim_rules WHERE rule_id = ?", (rid,)
            ).fetchone()
            if existing is None:
                raise LogicVcsError(f"Rule not found: {rid}")
            validated = validate_rule_spec(str(existing["rule_kind"]), rule_spec)
            conn.execute(
                "UPDATE claim_rules SET rule_spec_json = ?, updated_at = ? WHERE rule_id = ?",
                (json.dumps(validated, ensure_ascii=False, sort_keys=True), now_iso, rid),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM claim_rules WHERE rule_id = ?", (rid,)).fetchone()
            assert row is not None
            return _row_to_rule(row)
        finally:
            conn.close()


def deactivate_claim_rule(
    config: AppConfig,
    *,
    rule_id: str,
    clock: ClockProtocol | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Soft-deactivate a claim rule by setting is_active = 0."""
    clk = ensure_clock(clock)
    rid = str(rule_id or "").strip()
    if not rid:
        raise LogicVcsError("rule_id is required")
    resolved = resolve_vcs_db_path(config, db_path)
    clk.assert_write_target_allowed(resolved, config.data_dir)
    if not resolved.is_file():
        raise LogicVcsError(f"Rule not found (DB missing): {rid}")
    now_iso = format_utc_iso(clk.wall_now_utc())
    with file_lock(vcs_lock_path(config, resolved)):
        conn = get_vcs_connection(config, db_path=resolved, read_only=False)
        try:
            if not rules_table_exists(conn):
                raise LogicVcsError(f"Rule not found (claim_rules table missing): {rid}")
            cur = conn.execute(
                "UPDATE claim_rules SET is_active = 0, updated_at = ? WHERE rule_id = ?",
                (now_iso, rid),
            )
            if cur.rowcount == 0:
                raise LogicVcsError(f"Rule not found: {rid}")
            conn.commit()
            row = conn.execute("SELECT * FROM claim_rules WHERE rule_id = ?", (rid,)).fetchone()
            assert row is not None
            return _row_to_rule(row)
        finally:
            conn.close()


def list_claim_rules(
    config: AppConfig,
    *,
    claim_id: str | None = None,
    scope: str | None = None,
    target_id: str | None = None,
    rule_kind: str | None = None,
    branch: str = DEFAULT_BRANCH,
    active_only: bool = True,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Read-only query of claim_rules with optional filters."""
    resolved = resolve_vcs_db_path(config, db_path)
    if not resolved.is_file():
        return []
    conn = get_vcs_connection(config, db_path=resolved, read_only=True)
    try:
        if not rules_table_exists(conn):
            return []
        clauses: list[str] = ["c.branch = ?"]
        params: list[Any] = [validate_branch(branch)]
        if claim_id and str(claim_id).strip():
            clauses.append("r.claim_id = ?")
            params.append(str(claim_id).strip())
        if scope is not None:
            norm_scope, norm_target = normalize_scope_target(scope, target_id)
            clauses.append("c.scope = ?")
            params.append(norm_scope)
            if target_id is not None or norm_scope == "macro":
                clauses.append("c.target_id = ?")
                params.append(norm_target)
        if rule_kind and str(rule_kind).strip():
            rk = str(rule_kind).strip().lower()
            if rk not in ALLOWED_RULE_KINDS:
                raise LogicVcsError(f"Invalid rule_kind: {rule_kind!r}")
            clauses.append("r.rule_kind = ?")
            params.append(rk)
        if active_only:
            clauses.append("r.is_active = 1")
        rows = conn.execute(
            f"SELECT r.* FROM claim_rules r "
            f"JOIN logic_claims c ON c.claim_id = r.claim_id "
            f"WHERE {' AND '.join(clauses)} "
            f"ORDER BY r.claim_id ASC, r.created_at ASC",
            params,
        ).fetchall()
        return [_row_to_rule(r) for r in rows]
    finally:
        conn.close()
