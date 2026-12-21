"""Read-only queries, diffs, Point-in-Time time-travel, and UI-agnostic timeline projection."""

from __future__ import annotations

import difflib
import json
import sqlite3
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig

from .clock import ClockProtocol, ensure_clock
from .schema import get_vcs_connection, resolve_vcs_db_path
from .store import DISPLAY_TITLE_MAX_CHARS
from .vocab import (
    DEFAULT_BRANCH,
    LogicVcsError,
    normalize_scope_target,
    validate_branch,
    validate_iso_date,
)

_SCOPE_ORDER = {"macro": 0, "theme": 1, "ticker": 2}
_DIFF_META_FIELDS = (
    "action_type",
    "driver_category",
    "stance",
    "confidence",
    "holding_horizon",
    "next_review_date",
    "archetype",
)
_DIFF_SNAPSHOT_FIELDS = (
    "price",
    "price_date",
    "pe_ttm",
    "pb",
    "ev_sales",
    "ev_ebitda",
    "fcf_yield_ex_sbc",
    "pb_hist_percentile",
    "ev_sales_hist_percentile",
    "ev_ebitda_hist_percentile",
    "fcf_yield_ex_sbc_hist_percentile",
    "latest_fiscal_period",
    "latest_filing_date",
    "tracking_tier",
)


def _fetch_upstream_refs_map(conn: sqlite3.Connection, commit_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    if not commit_ids:
        return {}
    mapping: dict[str, list[dict[str, Any]]] = {cid: [] for cid in commit_ids}
    chunk_size = 400
    for i in range(0, len(commit_ids), chunk_size):
        chunk = commit_ids[i : i + chunk_size]
        ph = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT commit_id, upstream_scope, upstream_target_id, upstream_commit_id "
            f"FROM commit_upstream_refs WHERE commit_id IN ({ph}) "
            f"ORDER BY upstream_scope, upstream_target_id",
            chunk,
        ).fetchall()
        for r in rows:
            mapping[str(r["commit_id"])].append(
                {
                    "upstream_scope": r["upstream_scope"],
                    "upstream_target_id": r["upstream_target_id"],
                    "upstream_commit_id": r["upstream_commit_id"],
                }
            )
    return mapping


def _fetch_current_heads(conn: sqlite3.Connection, branch: str) -> dict[tuple[str, str], str]:
    rows = conn.execute(
        "SELECT scope, target_id, head_commit_id FROM logic_refs WHERE branch = ?",
        (branch,),
    ).fetchall()
    return {(str(r["scope"]), str(r["target_id"])): str(r["head_commit_id"]) for r in rows}


def _compute_drift(
    upstream_refs: list[dict[str, Any]],
    current_heads: dict[tuple[str, str], str],
) -> tuple[bool, list[dict[str, Any]]]:
    drifted: list[dict[str, Any]] = []
    for ref in upstream_refs:
        key = (str(ref["upstream_scope"]), str(ref["upstream_target_id"]))
        curr = current_heads.get(key)
        pinned = ref.get("upstream_commit_id")
        if curr is not None and curr != pinned:
            drifted.append(
                {
                    "upstream_scope": key[0],
                    "upstream_target_id": key[1],
                    "pinned_commit_id": pinned,
                    "current_head_commit_id": curr,
                }
            )
    return bool(drifted), drifted


def _snapshot_dict_from_row(row: sqlite3.Row) -> dict[str, Any]:
    keys = (
        "captured_at",
        "price",
        "price_date",
        "market_cap",
        "enterprise_value",
        "pe_ttm",
        "pb",
        "ev_sales",
        "ev_ebitda",
        "fcf_yield_ex_sbc",
        "pb_hist_percentile",
        "ev_sales_hist_percentile",
        "ev_ebitda_hist_percentile",
        "fcf_yield_ex_sbc_hist_percentile",
        "latest_fiscal_period",
        "latest_filing_date",
        "tracking_tier",
        "strike_zone_val_pctile",
        "curated_kb_updated_at",
        "curated_kb_sha256",
        "evidence_links_sha256",
        "context_extra_json",
    )
    return {k: row[f"snap_{k}"] if f"snap_{k}" in row.keys() else row[k] for k in keys if (f"snap_{k}" in row.keys() or k in row.keys())}


def _display_title_for(display_title: str | None, commit_message: str) -> str:
    if display_title and display_title.strip():
        return display_title.strip()[:DISPLAY_TITLE_MAX_CHARS]
    msg = (commit_message or "").strip()
    if len(msg) <= DISPLAY_TITLE_MAX_CHARS:
        return msg
    return msg[: DISPLAY_TITLE_MAX_CHARS - 3].rstrip() + "..."


def _db_exists(config: AppConfig, db_path: Path | None) -> bool:
    return resolve_vcs_db_path(config, db_path).is_file()


def get_head_commit(
    config: AppConfig,
    *,
    scope: str,
    target_id: str | None = None,
    branch: str = DEFAULT_BRANCH,
    include_content: bool = False,
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    if not _db_exists(config, db_path):
        return None
    norm_scope, norm_target = normalize_scope_target(scope, target_id)
    norm_branch = validate_branch(branch)
    conn = get_vcs_connection(config, db_path=db_path, read_only=True)
    try:
        row = conn.execute(
            "SELECT c.*, b.content FROM logic_refs r "
            "JOIN logic_commits c ON c.commit_id = r.head_commit_id "
            "JOIN logic_blobs b ON b.blob_hash = c.blob_hash "
            "WHERE r.scope = ? AND r.target_id = ? AND r.branch = ?",
            (norm_scope, norm_target, norm_branch),
        ).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["is_backfilled"] = bool(out["is_backfilled"])
        if not include_content:
            out.pop("content", None)
        return out
    finally:
        conn.close()


def get_commit_detail(
    config: AppConfig,
    commit_id: str,
    *,
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    """Return full commit metadata, blob content, diff, frozen snapshot, and upstream drift."""
    if not _db_exists(config, db_path):
        return None
    conn = get_vcs_connection(config, db_path=db_path, read_only=True)
    try:
        row = conn.execute(
            "SELECT c.*, b.content, b.byte_size FROM logic_commits c "
            "JOIN logic_blobs b ON b.blob_hash = c.blob_hash WHERE c.commit_id = ?",
            (commit_id.strip(),),
        ).fetchone()
        if row is None:
            return None
        snap_row = conn.execute(
            "SELECT * FROM commit_context_snapshots WHERE commit_id = ?",
            (commit_id.strip(),),
        ).fetchone()
        refs_map = _fetch_upstream_refs_map(conn, [str(row["commit_id"])])
        refs = refs_map.get(str(row["commit_id"]), [])
        heads = _fetch_current_heads(conn, str(row["branch"]))
        is_drifted, drifted = _compute_drift(refs, heads)
        return {
            "commit_id": row["commit_id"],
            "parent_commit_id": row["parent_commit_id"],
            "merge_parent_id": row["merge_parent_id"],
            "branch": row["branch"],
            "scope": row["scope"],
            "target_id": row["target_id"],
            "blob_hash": row["blob_hash"],
            "byte_size": row["byte_size"],
            "committed_at": row["committed_at"],
            "recorded_at": row["recorded_at"],
            "effective_date": row["effective_date"],
            "source_channel": row["source_channel"],
            "proposal_id": row["proposal_id"],
            "reverted_commit_id": row["reverted_commit_id"],
            "author": row["author"],
            "action_type": row["action_type"],
            "commit_message": row["commit_message"],
            "display_title": _display_title_for(row["display_title"], row["commit_message"]),
            "driver_category": row["driver_category"],
            "stance": row["stance"],
            "confidence": row["confidence"],
            "holding_horizon": row["holding_horizon"],
            "next_review_date": row["next_review_date"],
            "archetype": row["archetype"],
            "risk_traits": json.loads(row["risk_traits_json"]) if row["risk_traits_json"] else [],
            "linked_themes": json.loads(row["linked_themes_json"]) if row["linked_themes_json"] else [],
            "is_backfilled": bool(row["is_backfilled"]),
            "ext": json.loads(row["ext_json"]) if row["ext_json"] else None,
            "diff_from_parent": row["diff_from_parent"],
            "content": row["content"],
            "context_snapshot": _snapshot_dict_from_row(snap_row) if snap_row else None,
            "upstream_refs": refs,
            "is_drifted": is_drifted,
            "drifted_upstreams": drifted,
        }
    finally:
        conn.close()


def get_commit_log(
    config: AppConfig,
    *,
    scope: str | None = None,
    target_id: str | None = None,
    branch: str = DEFAULT_BRANCH,
    limit: int = 20,
    include_backfilled: bool = True,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    if not _db_exists(config, db_path):
        return []
    norm_branch = validate_branch(branch)
    clamped_limit = max(1, min(int(limit or 20), 200))
    clauses = ["c.branch = ?"]
    params: list[Any] = [norm_branch]
    if scope:
        if target_id:
            ns, nt = normalize_scope_target(scope, target_id)
            clauses.extend(["c.scope = ?", "c.target_id = ?"])
            params.extend([ns, nt])
        else:
            ns = scope.strip().lower()
            if ns not in _SCOPE_ORDER:
                raise LogicVcsError(f"Invalid scope filter: {scope!r}")
            clauses.append("c.scope = ?")
            params.append(ns)
    if not include_backfilled:
        clauses.append("c.is_backfilled = 0")

    where_sql = " AND ".join(clauses)
    conn = get_vcs_connection(config, db_path=db_path, read_only=True)
    try:
        rows = conn.execute(
            f"""
            SELECT c.*, s.price AS snap_price, s.price_date AS snap_price_date,
                   s.pe_ttm AS snap_pe_ttm, s.pb AS snap_pb,
                   s.ev_ebitda AS snap_ev_ebitda,
                   s.pb_hist_percentile AS snap_pb_hist_percentile,
                   s.ev_ebitda_hist_percentile AS snap_ev_ebitda_hist_percentile,
                   s.latest_fiscal_period AS snap_latest_fiscal_period,
                   s.latest_filing_date AS snap_latest_filing_date,
                   s.tracking_tier AS snap_tracking_tier
            FROM logic_commits c
            LEFT JOIN commit_context_snapshots s ON s.commit_id = c.commit_id
            WHERE {where_sql}
            ORDER BY c.committed_at DESC, c.rowid DESC
            LIMIT ?
            """,
            [*params, clamped_limit],
        ).fetchall()
        cids = [str(r["commit_id"]) for r in rows]
        refs_map = _fetch_upstream_refs_map(conn, cids)
        heads = _fetch_current_heads(conn, norm_branch)
        items: list[dict[str, Any]] = []
        for r in rows:
            refs = refs_map.get(str(r["commit_id"]), [])
            is_drifted, _ = _compute_drift(refs, heads)
            items.append(
                {
                    "commit_id": r["commit_id"],
                    "parent_commit_id": r["parent_commit_id"],
                    "branch": r["branch"],
                    "scope": r["scope"],
                    "target_id": r["target_id"],
                    "blob_hash": r["blob_hash"],
                    "committed_at": r["committed_at"],
                    "effective_date": r["effective_date"],
                    "source_channel": r["source_channel"],
                    "action_type": r["action_type"],
                    "commit_message": r["commit_message"],
                    "display_title": _display_title_for(r["display_title"], r["commit_message"]),
                    "driver_category": r["driver_category"],
                    "stance": r["stance"],
                    "confidence": r["confidence"],
                    "holding_horizon": r["holding_horizon"],
                    "next_review_date": r["next_review_date"],
                    "archetype": r["archetype"],
                    "reverted_commit_id": r["reverted_commit_id"],
                    "is_backfilled": bool(r["is_backfilled"]),
                    "context_summary": {
                        "price": r["snap_price"],
                        "price_date": r["snap_price_date"],
                        "pe_ttm": r["snap_pe_ttm"],
                        "pb": r["snap_pb"],
                        "ev_ebitda": r["snap_ev_ebitda"],
                        "pb_hist_percentile": r["snap_pb_hist_percentile"],
                        "ev_ebitda_hist_percentile": r["snap_ev_ebitda_hist_percentile"],
                        "latest_fiscal_period": r["snap_latest_fiscal_period"],
                        "latest_filing_date": r["snap_latest_filing_date"],
                        "tracking_tier": r["snap_tracking_tier"],
                    },
                    "upstream_refs": refs,
                    "is_drifted": is_drifted,
                }
            )
        return items
    finally:
        conn.close()


def diff_commits(
    config: AppConfig,
    commit_a: str,
    commit_b: str,
    *,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Compare two commits: unified text diff + metadata diff + objective context anchor diff."""
    detail_a = get_commit_detail(config, commit_a, db_path=db_path)
    if detail_a is None:
        raise LogicVcsError(f"Commit not found: {commit_a}")
    detail_b = get_commit_detail(config, commit_b, db_path=db_path)
    if detail_b is None:
        raise LogicVcsError(f"Commit not found: {commit_b}")

    text_diff = "\n".join(
        difflib.unified_diff(
            (detail_a["content"] or "").splitlines(),
            (detail_b["content"] or "").splitlines(),
            fromfile=f"a/{detail_a['commit_id'][:10]}",
            tofile=f"b/{detail_b['commit_id'][:10]}",
            lineterm="",
            n=3,
        )
    )
    metadata_diff: dict[str, dict[str, Any]] = {}
    for field in _DIFF_META_FIELDS:
        if detail_a.get(field) != detail_b.get(field):
            metadata_diff[field] = {"from": detail_a.get(field), "to": detail_b.get(field)}
    for list_field in ("risk_traits", "linked_themes"):
        if sorted(detail_a.get(list_field) or []) != sorted(detail_b.get(list_field) or []):
            metadata_diff[list_field] = {
                "from": detail_a.get(list_field) or [],
                "to": detail_b.get(list_field) or [],
            }

    snap_a = detail_a.get("context_snapshot") or {}
    snap_b = detail_b.get("context_snapshot") or {}
    context_diff: dict[str, dict[str, Any]] = {}
    for field in _DIFF_SNAPSHOT_FIELDS:
        if snap_a.get(field) != snap_b.get(field):
            context_diff[field] = {"from": snap_a.get(field), "to": snap_b.get(field)}

    return {
        "from_commit": {"commit_id": detail_a["commit_id"], "scope": detail_a["scope"], "target_id": detail_a["target_id"], "effective_date": detail_a["effective_date"]},
        "to_commit": {"commit_id": detail_b["commit_id"], "scope": detail_b["scope"], "target_id": detail_b["target_id"], "effective_date": detail_b["effective_date"]},
        "text_diff": text_diff,
        "metadata_diff": metadata_diff,
        "context_diff": context_diff,
    }


def time_travel(
    config: AppConfig,
    *,
    as_of: str,
    scope: str | None = None,
    target_id: str | None = None,
    branch: str = DEFAULT_BRANCH,
    include_content: bool = False,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Reconstruct global Point-in-Time logic state as of effective_date <= as_of."""
    norm_as_of = validate_iso_date(as_of, "as_of")
    if norm_as_of is None:
        raise LogicVcsError("as_of date is required (YYYY-MM-DD)")
    norm_branch = validate_branch(branch)
    if not _db_exists(config, db_path):
        return {"as_of": norm_as_of, "branch": norm_branch, "macro": None, "themes": [], "tickers": []}

    clauses = ["c.branch = ?", "c.effective_date <= ?"]
    params: list[Any] = [norm_branch, norm_as_of]
    if scope:
        if target_id:
            ns, nt = normalize_scope_target(scope, target_id)
            clauses.extend(["c.scope = ?", "c.target_id = ?"])
            params.extend([ns, nt])
        else:
            ns = scope.strip().lower()
            if ns not in _SCOPE_ORDER:
                raise LogicVcsError(f"Invalid scope filter: {scope!r}")
            clauses.append("c.scope = ?")
            params.append(ns)

    where_sql = " AND ".join(clauses)
    conn = get_vcs_connection(config, db_path=db_path, read_only=True)
    try:
        rows = conn.execute(
            f"""
            SELECT c.*, b.content,
                   s.price AS snap_price, s.price_date AS snap_price_date,
                   s.pe_ttm AS snap_pe_ttm, s.pb AS snap_pb,
                   s.ev_ebitda AS snap_ev_ebitda,
                   s.pb_hist_percentile AS snap_pb_hist_percentile,
                   s.ev_ebitda_hist_percentile AS snap_ev_ebitda_hist_percentile,
                   s.latest_fiscal_period AS snap_latest_fiscal_period,
                   s.latest_filing_date AS snap_latest_filing_date,
                   s.tracking_tier AS snap_tracking_tier
            FROM logic_commits c
            JOIN logic_blobs b ON b.blob_hash = c.blob_hash
            LEFT JOIN commit_context_snapshots s ON s.commit_id = c.commit_id
            WHERE {where_sql}
            ORDER BY c.effective_date DESC, c.committed_at DESC, c.rowid DESC
            """,
            params,
        ).fetchall()
        chosen: dict[tuple[str, str], sqlite3.Row] = {}
        for r in rows:
            key = (str(r["scope"]), str(r["target_id"]))
            if key not in chosen:
                chosen[key] = r
        refs_map = _fetch_upstream_refs_map(conn, [str(r["commit_id"]) for r in chosen.values()])

        macro_entry: dict[str, Any] | None = None
        themes: list[dict[str, Any]] = []
        tickers: list[dict[str, Any]] = []
        for (sc, tid), r in sorted(chosen.items(), key=lambda kv: (_SCOPE_ORDER.get(kv[0][0], 9), kv[0][1])):
            entry: dict[str, Any] = {
                "scope": sc,
                "target_id": tid,
                "commit_id": r["commit_id"],
                "effective_date": r["effective_date"],
                "committed_at": r["committed_at"],
                "action_type": r["action_type"],
                "source_channel": r["source_channel"],
                "stance": r["stance"],
                "confidence": r["confidence"],
                "holding_horizon": r["holding_horizon"],
                "archetype": r["archetype"],
                "commit_message": r["commit_message"],
                "display_title": _display_title_for(r["display_title"], r["commit_message"]),
                "is_backfilled": bool(r["is_backfilled"]),
                "price": r["snap_price"],
                "price_date": r["snap_price_date"],
                "latest_fiscal_period": r["snap_latest_fiscal_period"],
                "latest_filing_date": r["snap_latest_filing_date"],
                "tracking_tier": r["snap_tracking_tier"],
                "upstream_refs": refs_map.get(str(r["commit_id"]), []),
            }
            if include_content:
                entry["content"] = r["content"]
            if sc == "macro":
                macro_entry = entry
            elif sc == "theme":
                themes.append(entry)
            else:
                tickers.append(entry)
        return {"as_of": norm_as_of, "branch": norm_branch, "macro": macro_entry, "themes": themes, "tickers": tickers}
    finally:
        conn.close()


def list_tags(config: AppConfig, *, db_path: Path | None = None) -> list[dict[str, Any]]:
    if not _db_exists(config, db_path):
        return []
    conn = get_vcs_connection(config, db_path=db_path, read_only=True)
    try:
        rows = conn.execute("SELECT * FROM logic_tags ORDER BY created_at DESC, tag_name ASC").fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            out.append(
                {
                    "tag_name": r["tag_name"],
                    "tag_type": "global_snapshot" if r["scope"] is None else "target",
                    "scope": r["scope"],
                    "target_id": r["target_id"],
                    "commit_id": r["commit_id"],
                    "snapshot_heads": json.loads(r["snapshot_heads_json"]) if r["snapshot_heads_json"] else None,
                    "note": r["note"],
                    "created_at": r["created_at"],
                }
            )
        return out
    finally:
        conn.close()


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
    """UI-agnostic pure JSON timeline projection for RFC-003 (zero HTML/SVG)."""
    clk = ensure_clock(clock)
    norm_branch = validate_branch(branch)
    norm_as_of = validate_iso_date(as_of, "as_of") or clk.as_of_date()
    norm_start = validate_iso_date(start_date, "start_date")
    norm_end = validate_iso_date(end_date, "end_date")
    if not _db_exists(config, db_path):
        return {"as_of": norm_as_of, "branch": norm_branch, "lanes": [], "commits": [], "dependency_edges": []}

    clauses = ["c.branch = ?", "c.effective_date <= ?"]
    params: list[Any] = [norm_branch, norm_as_of]
    if scope_filter:
        norm_scopes = [s.strip().lower() for s in scope_filter if s and s.strip()]
        bad = [s for s in norm_scopes if s not in _SCOPE_ORDER]
        if bad:
            raise LogicVcsError(f"Invalid scope_filter value(s): {bad}")
        if norm_scopes:
            ph = ", ".join("?" for _ in norm_scopes)
            clauses.append(f"c.scope IN ({ph})")
            params.extend(norm_scopes)
    if norm_start:
        clauses.append("c.effective_date >= ?")
        params.append(norm_start)
    if norm_end:
        clauses.append("c.effective_date <= ?")
        params.append(norm_end)

    conn = get_vcs_connection(config, db_path=db_path, read_only=True)
    try:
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
        refs_map = _fetch_upstream_refs_map(conn, cids)
        heads = _fetch_current_heads(conn, norm_branch)

        lanes_map: dict[tuple[str, str], dict[str, Any]] = {}
        commits_out: list[dict[str, Any]] = []
        edges_out: list[dict[str, Any]] = []
        for r in rows:
            sc, tid = str(r["scope"]), str(r["target_id"])
            refs = refs_map.get(str(r["commit_id"]), [])
            is_drifted, drifted = _compute_drift(refs, heads)
            key = (sc, tid)
            lane = lanes_map.setdefault(
                key,
                {
                    "lane_id": f"{sc}:{tid}",
                    "scope": sc,
                    "target_id": tid,
                    "head_commit_id": heads.get(key),
                    "commit_count": 0,
                    "is_drifted": False,
                    "drifted_upstreams": [],
                },
            )
            lane["commit_count"] += 1
            if r["commit_id"] == heads.get(key):
                lane["is_drifted"] = is_drifted
                lane["drifted_upstreams"] = drifted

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
                    "display_title": _display_title_for(r["display_title"], r["commit_message"]),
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
                curr_up = heads.get(up_key)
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

        lanes_sorted = sorted(lanes_map.values(), key=lambda ln: (_SCOPE_ORDER.get(ln["scope"], 9), ln["target_id"]))
        return {
            "as_of": norm_as_of,
            "branch": norm_branch,
            "lanes": lanes_sorted,
            "commits": commits_out,
            "dependency_edges": edges_out,
        }
    finally:
        conn.close()
