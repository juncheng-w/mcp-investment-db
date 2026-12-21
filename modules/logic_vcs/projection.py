"""UI-agnostic Point-in-Time timeline projection for RFC-003 (zero HTML/SVG, zero lookahead)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig

from .clock import ClockProtocol, ensure_clock
from .queries import (
    compute_drift,
    display_title_for,
    fetch_upstream_refs_map,
    scope_order_map,
)
from .schema import get_vcs_connection, resolve_vcs_db_path
from .vocab import DEFAULT_BRANCH, LogicVcsError, load_vocab, validate_branch, validate_iso_date


def _fetch_as_of_heads(
    conn: sqlite3.Connection, branch: str, as_of: str
) -> dict[tuple[str, str], str]:
    """Return latest commit_id per (scope, target_id) strictly with effective_date <= as_of."""
    rows = conn.execute(
        """
        SELECT scope, target_id, commit_id
        FROM logic_commits
        WHERE branch = ? AND effective_date <= ?
        ORDER BY effective_date DESC, committed_at DESC, rowid DESC
        """,
        (branch, as_of),
    ).fetchall()
    heads: dict[tuple[str, str], str] = {}
    for r in rows:
        key = (str(r["scope"]), str(r["target_id"]))
        if key not in heads:
            heads[key] = str(r["commit_id"])
    return heads


def build_timeline_projection(
    config: AppConfig,
    *,
    scope_filter: list[str] | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    as_of: str | None = None,
    branch: str = DEFAULT_BRANCH,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Pure JSON timeline projection strictly bounded by effective_date <= as_of (zero lookahead)."""
    clk = ensure_clock(clock)
    vocab = load_vocab(config)
    s_order = scope_order_map(vocab)
    norm_branch = validate_branch(branch)
    norm_as_of = validate_iso_date(as_of, "as_of") or clk.as_of_date()
    norm_start = validate_iso_date(start_date, "start_date")
    norm_end = validate_iso_date(end_date, "end_date")
    if not resolve_vcs_db_path(config, db_path).is_file():
        return {"as_of": norm_as_of, "branch": norm_branch, "lanes": [], "commits": [], "dependency_edges": []}

    cutoff_upper = min(norm_as_of, norm_end) if norm_end else norm_as_of
    clauses = ["c.branch = ?", "c.effective_date <= ?"]
    params: list[Any] = [norm_branch, cutoff_upper]
    if scope_filter:
        norm_scopes = [s.strip().lower() for s in scope_filter if s and s.strip()]
        bad = [s for s in norm_scopes if s not in s_order]
        if bad:
            raise LogicVcsError(f"Invalid scope_filter value(s): {bad}")
        if norm_scopes:
            clauses.append(f"c.scope IN ({', '.join('?' for _ in norm_scopes)})")
            params.extend(norm_scopes)
    if norm_start:
        clauses.append("c.effective_date >= ?")
        params.append(norm_start)

    conn = get_vcs_connection(config, db_path=db_path, read_only=True)
    try:
        # Strict PoT: compute heads strictly as of norm_as_of (NEVER leak future HEADs!)
        as_of_heads = _fetch_as_of_heads(conn, norm_branch, norm_as_of)

        rows = conn.execute(
            f"""
            SELECT c.*, s.price AS snap_price, s.price_date AS snap_price_date,
                   s.pb_hist_percentile AS snap_pb_hist_percentile,
                   s.ev_ebitda_hist_percentile AS snap_ev_ebitda_hist_percentile,
                   s.tracking_tier AS snap_tracking_tier
            FROM logic_commits c
            LEFT JOIN commit_context_snapshots s ON s.commit_id = c.commit_id
            WHERE {' AND '.join(clauses)}
            ORDER BY c.effective_date ASC, c.committed_at ASC, c.rowid ASC
            """,
            params,
        ).fetchall()
        cids = [str(r["commit_id"]) for r in rows]
        all_head_ids = list(set(cids) | set(as_of_heads.values()))
        refs_map = fetch_upstream_refs_map(conn, all_head_ids)

        lanes_map: dict[tuple[str, str], dict[str, Any]] = {}
        commits_out: list[dict[str, Any]] = []
        edges_out: list[dict[str, Any]] = []
        for r in rows:
            sc, tid = str(r["scope"]), str(r["target_id"])
            refs = refs_map.get(str(r["commit_id"]), [])
            is_drifted, _ = compute_drift(refs, as_of_heads)
            key = (sc, tid)
            lane = lanes_map.get(key)
            if lane is None:
                head_cid = as_of_heads.get(key)
                head_drifted, head_drifted_list = (
                    compute_drift(refs_map.get(head_cid, []), as_of_heads)
                    if head_cid is not None
                    else (False, [])
                )
                lane = {
                    "lane_id": f"{sc}:{tid}",
                    "scope": sc,
                    "target_id": tid,
                    "head_commit_id": head_cid,
                    "commit_count": 0,
                    "is_drifted": head_drifted,
                    "drifted_upstreams": head_drifted_list,
                }
                lanes_map[key] = lane
            lane["commit_count"] += 1

            commits_out.append(
                {
                    "commit_id": r["commit_id"],
                    "parent_commit_id": r["parent_commit_id"],
                    "lane_id": f"{sc}:{tid}",
                    "scope": sc,
                    "target_id": tid,
                    "effective_date": r["effective_date"],
                    "committed_at": r["committed_at"],
                    "action_type": r["action_type"],
                    "source_channel": r["source_channel"],
                    "display_title": display_title_for(r["display_title"], r["commit_message"]),
                    "commit_message": r["commit_message"],
                    "stance": r["stance"],
                    "confidence": r["confidence"],
                    "is_backfilled": bool(r["is_backfilled"]),
                    "price": r["snap_price"],
                    "price_date": r["snap_price_date"],
                    "pb_hist_percentile": r["snap_pb_hist_percentile"],
                    "ev_ebitda_hist_percentile": r["snap_ev_ebitda_hist_percentile"],
                    "tracking_tier": r["snap_tracking_tier"],
                    "upstream_refs": refs,
                    "is_drifted": is_drifted,
                }
            )
            for ref in refs:
                up_key = (str(ref["upstream_scope"]), str(ref["upstream_target_id"]))
                curr_up = as_of_heads.get(up_key)
                edges_out.append(
                    {
                        "from_commit_id": ref["upstream_commit_id"],
                        "to_commit_id": r["commit_id"],
                        "upstream_scope": up_key[0],
                        "upstream_target_id": up_key[1],
                        "current_upstream_head": curr_up,
                        "is_drifted": bool(curr_up is not None and curr_up != ref["upstream_commit_id"]),
                    }
                )

        lanes_sorted = sorted(lanes_map.values(), key=lambda ln: (s_order.get(ln["scope"], 9), ln["target_id"]))
        return {
            "as_of": norm_as_of,
            "branch": norm_branch,
            "lanes": lanes_sorted,
            "commits": commits_out,
            "dependency_edges": edges_out,
        }
    finally:
        conn.close()
