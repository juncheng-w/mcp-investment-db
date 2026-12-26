"""Pluggable read-only PoT snapshot sources for modules/forward_ledger (L2).

Extension seam: register new SnapshotSource implementations in SNAPSHOT_SOURCES
(e.g. a future `cycle_reasoner_v2` source) without changing ledger snapshot/report code.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

from modules.core_store import AppConfig
from modules.logic_vcs.schema import resolve_vcs_db_path
from modules.logic_vcs.vocab import DEFAULT_BRANCH, LogicVcsError, normalize_scope_target
from modules.virtual_clock.clock import ClockProtocol

from .models import ForwardLedgerError


class SnapshotSource(Protocol):
    """Read-only provider capturing a Point-in-Time baseline payload for one target."""

    source_kind: str

    def capture(
        self,
        config: AppConfig,
        scope: str,
        target_id: str,
        clock: ClockProtocol,
    ) -> dict[str, Any]: ...


def _open_ro(path: Path) -> sqlite3.Connection | None:
    if not path.is_file() or path.is_symlink():
        return None
    conn = sqlite3.connect(f"file:{quote(str(path.resolve()))}?mode=ro", uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def _discover_universe(config: AppConfig) -> dict[str, Any]:
    """Dynamically discover live production tickers, themes, and macro targets."""
    metrics_tickers: set[str] = set()
    m_conn = _open_ro(config.metrics_db_path)
    if m_conn is not None:
        try:
            if _table_exists(m_conn, "companies"):
                metrics_tickers = {
                    str(r["ticker"]).strip().upper()
                    for r in m_conn.execute("SELECT ticker FROM companies").fetchall()
                }
        finally:
            m_conn.close()

    vcs_tickers: set[str] = set()
    vcs_themes: set[str] = set()
    vcs_macro: set[str] = set()
    v_conn = _open_ro(resolve_vcs_db_path(config))
    if v_conn is not None:
        try:
            if _table_exists(v_conn, "logic_refs"):
                for r in v_conn.execute(
                    "SELECT scope, target_id FROM logic_refs WHERE branch = ?",
                    (DEFAULT_BRANCH,),
                ).fetchall():
                    sc, tid = str(r["scope"]), str(r["target_id"])
                    if sc == "ticker":
                        vcs_tickers.add(tid.upper())
                    elif sc == "theme":
                        vcs_themes.add(tid)
                    elif sc == "macro":
                        vcs_macro.add(tid)
        finally:
            v_conn.close()

    return {
        "metrics_tickers": sorted(metrics_tickers),
        "vcs_tickers": sorted(vcs_tickers),
        "all_tickers": sorted(metrics_tickers | vcs_tickers),
        "themes": sorted(vcs_themes),
        "macro": sorted(vcs_macro),
    }


def _capture_ticker_metrics_pot(config: AppConfig, ticker: str, as_of: str) -> dict[str, Any]:
    conn = _open_ro(config.metrics_db_path)
    if conn is None:
        return {"status": "missing_metrics_db", "company": None, "latest_period": None, "latest_valuation": None}
    try:
        comp = (
            dict(r)
            if (r := conn.execute(
                "SELECT ticker, company_name, archetype FROM companies WHERE ticker = ?",
                (ticker,),
            ).fetchone()) is not None
            else None
        )
        per = (
            dict(r)
            if (r := conn.execute(
                "SELECT period_type, fiscal_year, fiscal_period, period_end_date, filing_date, "
                "revenue, gross_margin, operating_margin, roic, fcf_standard, fcf_ex_sbc, capex_to_dep, dio "
                "FROM financial_periods WHERE ticker = ? AND period_type = 'quarterly' "
                "AND filing_date IS NOT NULL AND filing_date <= ? AND period_end_date <= ? "
                "ORDER BY period_end_date DESC LIMIT 1",
                (ticker, as_of, as_of),
            ).fetchone()) is not None
            else None
        )
        val = (
            dict(r)
            if (r := conn.execute(
                "SELECT snapshot_date, price, market_cap, pe_ttm, pb, pb_hist_percentile, "
                "ev_ebitda, ev_ebitda_hist_percentile, fcf_yield_ex_sbc, net_buyback_yield "
                "FROM valuation_snapshots WHERE ticker = ? AND snapshot_date <= ? "
                "ORDER BY snapshot_date DESC LIMIT 1",
                (ticker, as_of),
            ).fetchone()) is not None
            else None
        )
        return {
            "status": "ok" if (comp or per or val) else "no_metrics_row",
            "company": comp,
            "latest_period": per,
            "latest_valuation": val,
        }
    finally:
        conn.close()


def _capture_vcs_state_pot(config: AppConfig, scope: str, target_id: str, as_of: str) -> dict[str, Any]:
    conn = _open_ro(resolve_vcs_db_path(config))
    if conn is None:
        return {"head_commit_id": None, "open_claims_count": 0, "active_rules_count": 0, "linked_tickers_count": 0}
    try:
        head_commit = None
        if _table_exists(conn, "logic_commits"):
            row = conn.execute(
                "SELECT commit_id, effective_date, stance, confidence, holding_horizon "
                "FROM logic_commits WHERE scope = ? AND target_id = ? AND branch = ? "
                "AND substr(effective_date, 1, 10) <= ? "
                "ORDER BY effective_date DESC, recorded_at DESC LIMIT 1",
                (scope, target_id, DEFAULT_BRANCH, as_of),
            ).fetchone()
            if row is not None:
                head_commit = dict(row)
        open_claims = 0
        if _table_exists(conn, "logic_claims"):
            open_claims = int(
                conn.execute(
                    "SELECT COUNT(*) FROM logic_claims WHERE scope = ? AND target_id = ? "
                    "AND branch = ? AND as_of_date <= ? AND status IN ('open', 'under_review')",
                    (scope, target_id, DEFAULT_BRANCH, as_of),
                ).fetchone()[0]
            )
        active_rules = 0
        if _table_exists(conn, "claim_rules") and _table_exists(conn, "logic_claims"):
            active_rules = int(
                conn.execute(
                    "SELECT COUNT(*) FROM claim_rules r JOIN logic_claims c ON r.claim_id = c.claim_id "
                    "WHERE c.scope = ? AND c.target_id = ? AND c.branch = ? "
                    "AND c.as_of_date <= ? AND r.is_active = 1",
                    (scope, target_id, DEFAULT_BRANCH, as_of),
                ).fetchone()[0]
            )
        linked_tickers = 0
        if scope == "theme" and _table_exists(conn, "logic_refs") and _table_exists(conn, "logic_commits"):
            rows = conn.execute(
                "SELECT c.linked_themes_json FROM logic_refs r "
                "JOIN logic_commits c ON r.head_commit_id = c.commit_id "
                "WHERE r.scope = 'ticker' AND r.branch = ?",
                (DEFAULT_BRANCH,),
            ).fetchall()
            for r in rows:
                try:
                    themes = json.loads(str(r["linked_themes_json"] or "[]"))
                except json.JSONDecodeError:
                    themes = []
                if isinstance(themes, list) and target_id in themes:
                    linked_tickers += 1
        return {
            "head_commit": head_commit,
            "open_claims_count": open_claims,
            "active_rules_count": active_rules,
            "linked_tickers_count": linked_tickers if scope == "theme" else None,
        }
    finally:
        conn.close()


def _capture_macro_pot(config: AppConfig, as_of: str) -> dict[str, Any]:
    macro_db = config.metrics_db_dir / "macro_series.sqlite"
    conn = _open_ro(macro_db)
    if conn is None:
        return {"status": "missing_macro_db", "series": {}}
    try:
        if not _table_exists(conn, "series_observations"):
            return {"status": "empty_macro_db", "series": {}}
        rows = conn.execute(
            "SELECT o.canonical_id, o.obs_date, o.vintage_date, o.value "
            "FROM series_observations o "
            "WHERE o.vintage_date <= ? AND o.obs_date <= ? "
            "ORDER BY o.canonical_id ASC, o.obs_date DESC, o.vintage_date DESC",
            (as_of, as_of),
        ).fetchall()
        latest: dict[str, dict[str, Any]] = {}
        for r in rows:
            cid = str(r["canonical_id"])
            if cid not in latest:
                latest[cid] = {
                    "obs_date": str(r["obs_date"]),
                    "vintage_date": str(r["vintage_date"]),
                    "value": float(r["value"]),
                }
        return {"status": "ok", "series_count": len(latest), "series": latest}
    finally:
        conn.close()


def _capture_prod_intel_pot(config: AppConfig, as_of: str, lookback_days: int = 90) -> dict[str, Any]:
    intel_db = config.curated_kb_dir / "intel_hub.sqlite"
    conn = _open_ro(intel_db)
    if conn is None:
        return {"status": "missing_intel_db", "fact_count": 0, "fact_ids": [], "intel_window_days_covered": 0}
    try:
        if not _table_exists(conn, "atomic_facts"):
            return {"status": "empty_intel_db", "fact_count": 0, "fact_ids": [], "intel_window_days_covered": 0}
        start_day = (date.fromisoformat(as_of) - timedelta(days=max(1, lookback_days - 1))).isoformat()
        rows = conn.execute(
            "SELECT fact_id, substr(published_at, 1, 10) AS pub_day "
            "FROM atomic_facts "
            "WHERE substr(published_at, 1, 10) >= ? AND substr(published_at, 1, 10) <= ? "
            "ORDER BY published_at DESC, fact_id ASC",
            (start_day, as_of),
        ).fetchall()
        pub_days = sorted({str(r["pub_day"]) for r in rows if r["pub_day"]})
        covered_days = (
            (date.fromisoformat(pub_days[-1]) - date.fromisoformat(pub_days[0])).days + 1
            if pub_days else 0
        )
        fids = [str(r["fact_id"]) for r in rows]
        return {
            "status": "ok",
            "window_start": start_day,
            "window_end": as_of,
            "lookback_days_target": lookback_days,
            "intel_window_days_covered": covered_days,
            "distinct_pub_days": len(pub_days),
            "fact_count": len(fids),
            "fact_ids": fids[:50],
            "note": (
                "Partial intel coverage (<90d); fact_ids reflect newest available PoT intel facts (world-domain filtering pending schema column)."
                if covered_days < lookback_days
                else "Full window covered; fact_ids reflect newest 50 PoT intel facts."
            ),
        }
    finally:
        conn.close()


class ProdStateSnapshotSource:
    """Default production-universe PoT snapshot source (dynamic, zero hardcoded tickers)."""

    source_kind = "prod_state_v1"

    def capture(
        self,
        config: AppConfig,
        scope: str,
        target_id: str,
        clock: ClockProtocol,
    ) -> dict[str, Any]:
        try:
            norm_scope, norm_target = normalize_scope_target(scope, target_id)
        except LogicVcsError as exc:
            raise ForwardLedgerError(str(exc)) from exc

        universe = _discover_universe(config)
        if norm_scope == "ticker" and norm_target not in universe["all_tickers"]:
            raise ForwardLedgerError(
                f"Target ticker {norm_target!r} is not present in the production universe "
                f"(found {len(universe['all_tickers'])} tickers)"
            )
        if norm_scope == "theme" and norm_target not in universe["themes"]:
            raise ForwardLedgerError(
                f"Target theme {norm_target!r} is not present in the production universe "
                f"(found {len(universe['themes'])} themes)"
            )
        if norm_scope == "macro" and universe["macro"] and norm_target not in universe["macro"]:
            raise ForwardLedgerError(
                f"Target macro {norm_target!r} is not present in the production universe"
            )

        as_of = clock.as_of_date()
        state: dict[str, Any] = {
            "universe_manifest": {
                "prod_tickers_count": len(universe["metrics_tickers"]),
                "prod_vcs_tickers_count": len(universe["vcs_tickers"]),
                "prod_themes_count": len(universe["themes"]),
                "snapshot_scope_only": True,
            },
            "vcs_state": _capture_vcs_state_pot(config, norm_scope, norm_target, as_of),
            "intel_world": _capture_prod_intel_pot(config, as_of),
        }
        if norm_scope == "ticker":
            state["metrics"] = _capture_ticker_metrics_pot(config, norm_target, as_of)
            state["macro"] = _capture_macro_pot(config, as_of)
        else:
            state["macro"] = _capture_macro_pot(config, as_of)
        return {
            "scope": norm_scope,
            "target_id": norm_target,
            "as_of_date": as_of,
            "state_payload": state,
        }


SNAPSHOT_SOURCES: dict[str, SnapshotSource] = {
    ProdStateSnapshotSource.source_kind: ProdStateSnapshotSource(),
}
