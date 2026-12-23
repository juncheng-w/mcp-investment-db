"""RFC-002 deterministic logic health tick & bitemporal horizon JSON view (0 LLM, no HTML/SVG)."""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig

from .claims import TERMINAL_CLAIM_STATUSES, _claims_tables_exist
from .clock import ClockProtocol, ensure_clock
from .entity_view import classify_lifecycle_mode
from .queries import compute_drift, display_title_for, fetch_upstream_refs_map, scope_order_map
from .rule_evaluator import _evaluate_rules_batch, _load_impacts_by_claim, worst_verdict
from .rules import rules_table_exists
from .schema import get_vcs_connection, resolve_vcs_db_path
from .vocab import DEFAULT_BRANCH, load_vocab, validate_branch


def _days_between(start_iso: str, end_iso: str) -> int:
    return (date.fromisoformat(end_iso[:10]) - date.fromisoformat(start_iso[:10])).days


def _classify_claim_health(
    *,
    as_of: str,
    claim_as_of_date: str,
    horizon_end_date: str | None,
    review_date: str | None,
    is_upstream_drifted: bool,
    stale_days: int,
    due_soon_days: int,
    claim_type: str | None = None,
    horizon_precision: str | None = None,
) -> tuple[str, list[str], bool]:
    reasons: list[str] = []
    overdue = False
    if horizon_end_date and horizon_end_date < as_of:
        if classify_lifecycle_mode(claim_type, horizon_precision) == "guardrail":
            reasons.append(
                f"guardrail window {horizon_end_date} ended safely; review to renew or retire"
            )
            return "due_for_review", reasons, True
        reasons.append(f"horizon_end_date {horizon_end_date} < as_of {as_of}")
        return "horizon_expired", reasons, True
    if is_upstream_drifted:
        reasons.append("upstream_ref_drifted")
        return "upstream_drifted", reasons, False
    if review_date:
        delta = _days_between(as_of, review_date)
        if delta < 0:
            reasons.append(f"review_date {review_date} overdue by {-delta}d")
            return "due_for_review", reasons, True
        if delta <= due_soon_days:
            reasons.append(f"review_date {review_date} due in {delta}d")
            return "due_for_review", reasons, False
    age = _days_between(claim_as_of_date, as_of)
    if age >= stale_days:
        reasons.append(f"age {age}d >= stale_days {stale_days}")
        return "stale", reasons, False
    return "fresh", reasons, overdue


def _load_as_of_heads(
    conn: sqlite3.Connection, branch: str, as_of: str
) -> dict[tuple[str, str], sqlite3.Row]:
    rows = conn.execute(
        """
        SELECT c.*, s.price AS snap_price, s.price_date AS snap_price_date,
               s.pb_hist_percentile AS snap_pb_pct,
               s.ev_ebitda_hist_percentile AS snap_ev_ebitda_pct
        FROM logic_commits c
        LEFT JOIN commit_context_snapshots s ON s.commit_id = c.commit_id
        WHERE c.branch = ? AND c.effective_date <= ?
        ORDER BY c.effective_date DESC, c.committed_at DESC, c.rowid DESC
        """,
        (branch, as_of),
    ).fetchall()
    chosen: dict[tuple[str, str], sqlite3.Row] = {}
    for r in rows:
        chosen.setdefault((str(r["scope"]), str(r["target_id"])), r)
    return chosen


def run_logic_health_tick(
    config: AppConfig,
    *,
    clock: ClockProtocol | None = None,
    branch: str = DEFAULT_BRANCH,
    stale_days: int = 90,
    due_soon_days: int = 14,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Deterministically scan open claims and HEAD commits as of `clock` (0 LLM, read-only)."""
    clk = ensure_clock(clock)
    as_of = clk.as_of_date()
    norm_branch = validate_branch(branch)
    resolved_db = resolve_vcs_db_path(config, db_path)
    empty_counts = {
        "fresh": 0, "due_for_review": 0, "stale": 0,
        "horizon_expired": 0, "upstream_drifted": 0,
    }
    if not resolved_db.is_file():
        return {
            "as_of": as_of, "clock_mode": clk.mode, "branch": norm_branch,
            "summary_counts": empty_counts, "claims_health": [], "targets_health": [],
            "overdue_reviews": [], "expired_horizons": [], "drifted_targets": [],
        }

    s_order = scope_order_map(load_vocab(config))
    conn = get_vcs_connection(config, db_path=resolved_db, read_only=True)
    try:
        heads_rows = _load_as_of_heads(conn, norm_branch, as_of)
        heads_map = {k: str(v["commit_id"]) for k, v in heads_rows.items()}
        refs_map = fetch_upstream_refs_map(conn, list(heads_map.values()))

        targets_health: list[dict[str, Any]] = []
        drifted_keys: set[tuple[str, str]] = set()
        drifted_targets: list[dict[str, Any]] = []
        overdue_reviews: list[dict[str, Any]] = []
        for key, r in sorted(heads_rows.items(), key=lambda kv: (s_order.get(kv[0][0], 9), kv[0][1])):
            cid = str(r["commit_id"])
            up_refs = refs_map.get(cid, [])
            is_drifted, drifted_ups = compute_drift(up_refs, heads_map)
            if is_drifted:
                drifted_keys.add(key)
            health, reasons, overdue = _classify_claim_health(
                as_of=as_of,
                claim_as_of_date=str(r["effective_date"]),
                horizon_end_date=None,
                review_date=str(r["next_review_date"]) if r["next_review_date"] else None,
                is_upstream_drifted=is_drifted,
                stale_days=stale_days,
                due_soon_days=due_soon_days,
            )
            entry = {
                "scope": key[0], "target_id": key[1], "head_commit_id": cid,
                "effective_date": r["effective_date"], "next_review_date": r["next_review_date"],
                "display_title": display_title_for(r["display_title"], r["commit_message"]),
                "health_status": health, "overdue": overdue, "reasons": reasons,
                "is_drifted": is_drifted, "drifted_upstreams": drifted_ups,
            }
            targets_health.append(entry)
            if is_drifted:
                drifted_targets.append(entry)
            if health == "due_for_review" and overdue:
                overdue_reviews.append({"kind": "target", **entry})

        claims_health: list[dict[str, Any]] = []
        expired_horizons: list[dict[str, Any]] = []
        summary_counts = dict(empty_counts)

        if _claims_tables_exist(conn):
            claim_rows = conn.execute(
                "SELECT * FROM logic_claims WHERE branch = ? AND as_of_date <= ? "
                "ORDER BY as_of_date ASC, recorded_at ASC",
                (norm_branch, as_of),
            ).fetchall()
            # Ensure drift is also checked against each claim's created_commit_id
            extra_cids = [str(cr["created_commit_id"]) for cr in claim_rows if str(cr["created_commit_id"]) not in refs_map]
            if extra_cids:
                refs_map.update(fetch_upstream_refs_map(conn, extra_cids))

            # Check unaddressed challenge/invalidate impacts observed on or before as_of
            pending_challenges: dict[str, int] = {}
            for ir in conn.execute(
                "SELECT claim_id, COUNT(*) AS cnt FROM claim_event_impacts "
                "WHERE impact_direction IN ('challenges', 'invalidates') "
                "AND substr(event_published_at, 1, 10) <= ? "
                "AND substr(observed_at, 1, 10) <= ? "
                "GROUP BY claim_id",
                (as_of, as_of),
            ).fetchall():
                pending_challenges[str(ir["claim_id"])] = int(ir["cnt"])

            for cr in claim_rows:
                raw_status = str(cr["status"])
                resolved_at = str(cr["resolved_at"]) if cr["resolved_at"] else None
                # Point-in-time projection: if resolved AFTER as_of, it was still open at as_of
                effective_status = (
                    "open" if (resolved_at and resolved_at[:10] > as_of and raw_status in TERMINAL_CLAIM_STATUSES)
                    else raw_status
                )
                if effective_status in TERMINAL_CLAIM_STATUSES:
                    continue
                key = (str(cr["scope"]), str(cr["target_id"]))
                created_cid = str(cr["created_commit_id"])
                is_drifted, drifted_ups = compute_drift(refs_map.get(created_cid, []), heads_map)
                health, reasons, overdue = _classify_claim_health(
                    as_of=as_of,
                    claim_as_of_date=str(cr["as_of_date"]),
                    horizon_end_date=str(cr["horizon_end_date"]) if cr["horizon_end_date"] else None,
                    review_date=str(cr["review_date"]) if cr["review_date"] else None,
                    is_upstream_drifted=is_drifted or (key in drifted_keys),
                    stale_days=stale_days,
                    due_soon_days=due_soon_days,
                    claim_type=str(cr["claim_type"]),
                    horizon_precision=str(cr["horizon_precision"]),
                )
                summary_counts[health] += 1
                lifecycle_mode = classify_lifecycle_mode(
                    str(cr["claim_type"]), str(cr["horizon_precision"])
                )
                c_entry = {
                    "claim_id": cr["claim_id"], "claim_group_id": cr["claim_group_id"],
                    "scope": key[0], "target_id": key[1], "short_label": cr["short_label"],
                    "claim_type": cr["claim_type"], "lifecycle_mode": lifecycle_mode,
                    "status": effective_status,
                    "as_of_date": cr["as_of_date"], "horizon_end_date": cr["horizon_end_date"],
                    "horizon_precision": cr["horizon_precision"], "review_date": cr["review_date"],
                    "prob_estimate": cr["prob_estimate"], "uncertainty_band": cr["uncertainty_band"],
                    "health_status": health, "overdue": overdue, "reasons": reasons,
                    "challenge_impacts_count": pending_challenges.get(str(cr["claim_id"]), 0),
                    "is_drifted": is_drifted or (key in drifted_keys),
                    "drifted_upstreams": drifted_ups,
                }
                claims_health.append(c_entry)
                if health == "horizon_expired":
                    expired_horizons.append(c_entry)
                if health == "due_for_review" and overdue:
                    overdue_reviews.append({"kind": "claim", **c_entry})

        return {
            "as_of": as_of,
            "clock_mode": clk.mode,
            "branch": norm_branch,
            "stale_days": stale_days,
            "due_soon_days": due_soon_days,
            "summary_counts": summary_counts,
            "claims_health": claims_health,
            "targets_health": targets_health,
            "overdue_reviews": overdue_reviews,
            "expired_horizons": expired_horizons,
            "drifted_targets": drifted_targets,
        }
    finally:
        conn.close()


def build_bitemporal_horizon_view(
    config: AppConfig,
    *,
    clock: ClockProtocol | None = None,
    tickers: list[str] | None = None,
    include_resolved: bool = True,
    branch: str = DEFAULT_BRANCH,
    stale_days: int = 90,
    due_soon_days: int = 14,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Build framework-agnostic JSON read model for RFC-003 bitemporal swimlane timeline."""
    clk = ensure_clock(clock)
    as_of = clk.as_of_date()
    norm_branch = validate_branch(branch)
    ticker_filter = {t.strip().upper() for t in tickers if t.strip()} if tickers else None
    resolved_db = resolve_vcs_db_path(config, db_path)
    if not resolved_db.is_file():
        return {
            "schema_version": "1.0.0", "as_of": as_of, "clock_mode": clk.mode,
            "branch": norm_branch, "lanes": [], "past_commits": [],
            "event_impacts": [], "future_bars": [], "dependency_edges": [],
        }

    s_order = scope_order_map(load_vocab(config))
    tick_res = run_logic_health_tick(
        config, clock=clk, branch=norm_branch, stale_days=stale_days,
        due_soon_days=due_soon_days, db_path=resolved_db,
    )
    claim_health_map = {c["claim_id"]: c["health_status"] for c in tick_res["claims_health"]}

    conn = get_vcs_connection(config, db_path=resolved_db, read_only=True)
    try:
        heads_rows = _load_as_of_heads(conn, norm_branch, as_of)
        heads_map = {k: str(v["commit_id"]) for k, v in heads_rows.items()}

        commit_rows = conn.execute(
            """
            SELECT c.*, s.price AS snap_price, s.price_date AS snap_price_date,
                   s.pe_ttm AS snap_pe_ttm, s.pb AS snap_pb,
                   s.ev_ebitda AS snap_ev_ebitda,
                   s.pb_hist_percentile AS snap_pb_pct,
                   s.ev_ebitda_hist_percentile AS snap_ev_ebitda_pct
            FROM logic_commits c
            LEFT JOIN commit_context_snapshots s ON s.commit_id = c.commit_id
            WHERE c.branch = ? AND c.effective_date <= ?
            ORDER BY c.effective_date ASC, c.committed_at ASC, c.rowid ASC
            """,
            (norm_branch, as_of),
        ).fetchall()

        lane_keys: set[tuple[str, str]] = set()
        past_commits: list[dict[str, Any]] = []
        commit_ids: list[str] = []
        for r in commit_rows:
            sc, tid = str(r["scope"]), str(r["target_id"])
            if sc == "ticker" and ticker_filter is not None and tid not in ticker_filter:
                continue
            lane_keys.add((sc, tid))
            cid = str(r["commit_id"])
            commit_ids.append(cid)
            past_commits.append(
                {
                    "commit_id": cid, "parent_commit_id": r["parent_commit_id"],
                    "scope": sc, "target_id": tid, "lane_id": f"{sc}:{tid}",
                    "effective_date": r["effective_date"], "committed_at": r["committed_at"],
                    "action_type": r["action_type"], "stance": r["stance"],
                    "confidence": r["confidence"],
                    "display_title": display_title_for(r["display_title"], r["commit_message"]),
                    "is_backfilled": bool(r["is_backfilled"]),
                    "context_anchor": {
                        "price": r["snap_price"], "price_date": r["snap_price_date"],
                        "pe_ttm": r["snap_pe_ttm"], "pb": r["snap_pb"],
                        "ev_ebitda": r["snap_ev_ebitda"],
                        "pb_hist_percentile": r["snap_pb_pct"],
                        "ev_ebitda_hist_percentile": r["snap_ev_ebitda_pct"],
                    },
                }
            )

        refs_map = fetch_upstream_refs_map(conn, commit_ids)
        dependency_edges: list[dict[str, Any]] = []
        for key, hr in heads_rows.items():
            if key[0] == "ticker" and ticker_filter is not None and key[1] not in ticker_filter:
                continue
            cid = str(hr["commit_id"])
            for ref in refs_map.get(cid, []):
                up_key = (str(ref["upstream_scope"]), str(ref["upstream_target_id"]))
                curr_up = heads_map.get(up_key)
                pinned = ref.get("upstream_commit_id")
                dependency_edges.append(
                    {
                        "from_lane": f"{up_key[0]}:{up_key[1]}",
                        "to_lane": f"{key[0]}:{key[1]}",
                        "pinned_commit_id": pinned,
                        "current_head_commit_id": curr_up,
                        "is_drifted": curr_up is not None and curr_up != pinned,
                    }
                )

        future_bars: list[dict[str, Any]] = []
        event_impacts: list[dict[str, Any]] = []
        if _claims_tables_exist(conn):
            c_rows = conn.execute(
                "SELECT * FROM logic_claims WHERE branch = ? AND as_of_date <= ? "
                "ORDER BY as_of_date ASC, recorded_at ASC",
                (norm_branch, as_of),
            ).fetchall()
            visible_claim_ids: set[str] = set()
            for cr in c_rows:
                sc, tid = str(cr["scope"]), str(cr["target_id"])
                if sc == "ticker" and ticker_filter is not None and tid not in ticker_filter:
                    continue
                raw_status = str(cr["status"])
                resolved_at = str(cr["resolved_at"]) if cr["resolved_at"] else None
                eff_status = (
                    "open" if (resolved_at and resolved_at[:10] > as_of and raw_status in TERMINAL_CLAIM_STATUSES)
                    else raw_status
                )
                if not include_resolved and eff_status in TERMINAL_CLAIM_STATUSES:
                    continue
                cid_str = str(cr["claim_id"])
                visible_claim_ids.add(cid_str)
                lane_keys.add((sc, tid))
                eff_resolved_at = None if eff_status == "open" else resolved_at
                future_bars.append(
                    {
                        "claim_id": cid_str, "claim_group_id": cr["claim_group_id"],
                        "supersedes_claim_id": cr["supersedes_claim_id"],
                        "created_commit_id": cr["created_commit_id"],
                        "scope": sc, "target_id": tid, "lane_id": f"{sc}:{tid}",
                        "short_label": cr["short_label"], "claim_type": cr["claim_type"],
                        "lifecycle_mode": classify_lifecycle_mode(
                            str(cr["claim_type"]), str(cr["horizon_precision"])
                        ),
                        "as_of_date": cr["as_of_date"],
                        "horizon_start_date": cr["horizon_start_date"] or cr["as_of_date"],
                        "horizon_end_date": cr["horizon_end_date"],
                        "horizon_precision": cr["horizon_precision"],
                        "review_date": cr["review_date"],
                        "milestones": json.loads(cr["milestones_json"]) if cr["milestones_json"] else [],
                        "prob_estimate": cr["prob_estimate"],
                        "uncertainty_band": cr["uncertainty_band"],
                        "status": eff_status,
                        "health_status": claim_health_map.get(cid_str, "resolved"),
                        "resolved_at": eff_resolved_at,
                        "resolved_by_commit_id": None if eff_status == "open" else cr["resolved_by_commit_id"],
                    }
                )

            if visible_claim_ids:
                visible_commit_set = set(commit_ids)
                ph = ", ".join("?" for _ in visible_claim_ids)
                i_rows = conn.execute(
                    f"SELECT * FROM claim_event_impacts WHERE claim_id IN ({ph}) "
                    f"AND substr(event_published_at, 1, 10) <= ? "
                    f"AND substr(observed_at, 1, 10) <= ? "
                    f"ORDER BY event_published_at ASC, recorded_at ASC",
                    [*sorted(visible_claim_ids), as_of, as_of],
                ).fetchall()
                for ir in i_rows:
                    res_cid = ir["resulting_commit_id"]
                    safe_res_cid = res_cid if (res_cid is not None and str(res_cid) in visible_commit_set) else None
                    event_impacts.append(
                        {
                            "impact_id": ir["impact_id"], "claim_id": ir["claim_id"],
                            "event_source": ir["event_source"], "event_ref": ir["event_ref"],
                            "event_published_at": ir["event_published_at"],
                            "observed_at": ir["observed_at"],
                            "impact_direction": ir["impact_direction"],
                            "impact_weight": ir["impact_weight"],
                            "summary": ir["summary"],
                            "resulting_commit_id": safe_res_cid,
                        }
                    )

                if rules_table_exists(conn):
                    vis_claim_rows = [cr for cr in c_rows if str(cr["claim_id"]) in visible_claim_ids]
                    r_rows = conn.execute(
                        f"SELECT * FROM claim_rules WHERE claim_id IN ({ph}) AND is_active = 1 "
                        f"ORDER BY claim_id ASC, created_at ASC",
                        sorted(visible_claim_ids),
                    ).fetchall()
                    if r_rows:
                        impacts_map = _load_impacts_by_claim(conn, sorted(visible_claim_ids), as_of)
                        r_res = _evaluate_rules_batch(
                            config,
                            claim_rows=vis_claim_rows,
                            rule_rows=r_rows,
                            impacts_by_claim=impacts_map,
                            as_of=as_of,
                        )
                        rules_by_claim = r_res.get("rules_by_claim", {})
                        for bar in future_bars:
                            evs = rules_by_claim.get(bar["claim_id"], [])
                            bar["rule_verdict"] = worst_verdict([e["verdict"] for e in evs])
                            bar["rules_count"] = len(evs)
                            bar["rules_breached"] = sum(1 for e in evs if e["verdict"] == "breached")
                            bar["rules_approaching"] = sum(1 for e in evs if e["verdict"] == "approaching")

        lanes = [
            {"lane_id": f"{sc}:{tid}", "scope": sc, "target_id": tid}
            for sc, tid in sorted(lane_keys, key=lambda kv: (s_order.get(kv[0], 9), kv[1]))
        ]
        return {
            "schema_version": "1.0.0",
            "as_of": as_of,
            "clock_mode": clk.mode,
            "branch": norm_branch,
            "lanes": lanes,
            "past_commits": past_commits,
            "event_impacts": event_impacts,
            "future_bars": future_bars,
            "dependency_edges": dependency_edges,
        }
    finally:
        conn.close()
