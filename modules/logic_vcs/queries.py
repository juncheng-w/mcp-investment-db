"""Read-only queries, diffs, tags, and Point-in-Time time-travel for Logic VCS."""

from __future__ import annotations

import difflib
import json
import sqlite3
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig

from .clock import ClockProtocol
from .schema import get_vcs_connection, resolve_vcs_db_path
from .store import DISPLAY_TITLE_MAX_CHARS
from .vocab import (
    DEFAULT_BRANCH,
    LogicVcsError,
    load_vocab,
    normalize_scope_target,
    validate_branch,
    validate_iso_date,
)

_DIFF_META_FIELDS = (
    "action_type", "driver_category", "stance", "confidence",
    "holding_horizon", "next_review_date", "archetype",
)
_DIFF_SNAPSHOT_FIELDS = (
    "price", "price_date", "pe_ttm", "pb", "ev_sales", "ev_ebitda",
    "fcf_yield_ex_sbc", "pb_hist_percentile", "ev_sales_hist_percentile",
    "ev_ebitda_hist_percentile", "fcf_yield_ex_sbc_hist_percentile",
    "latest_fiscal_period", "latest_filing_date", "tracking_tier",
)


def scope_order_map(vocab: dict[str, tuple[str, ...]]) -> dict[str, int]:
    """Derive deterministic scope ranking from SSOT contracts/logic_vcs_vocab.json."""
    return {scope: idx for idx, scope in enumerate(vocab["scopes"])}


def fetch_upstream_refs_map(
    conn: sqlite3.Connection, commit_ids: list[str]
) -> dict[str, list[dict[str, Any]]]:
    if not commit_ids:
        return {}
    mapping: dict[str, list[dict[str, Any]]] = {cid: [] for cid in commit_ids}
    for i in range(0, len(commit_ids), 400):
        chunk = commit_ids[i : i + 400]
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
        "SELECT scope, target_id, head_commit_id FROM logic_refs WHERE branch = ?", (branch,)
    ).fetchall()
    return {(str(r["scope"]), str(r["target_id"])): str(r["head_commit_id"]) for r in rows}


def compute_drift(
    upstream_refs: list[dict[str, Any]],
    heads: dict[tuple[str, str], str],
) -> tuple[bool, list[dict[str, Any]]]:
    drifted: list[dict[str, Any]] = []
    for ref in upstream_refs:
        key = (str(ref["upstream_scope"]), str(ref["upstream_target_id"]))
        curr = heads.get(key)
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
        "captured_at", "price", "price_date", "market_cap", "enterprise_value",
        "pe_ttm", "pb", "ev_sales", "ev_ebitda", "fcf_yield_ex_sbc",
        "pb_hist_percentile", "ev_sales_hist_percentile", "ev_ebitda_hist_percentile",
        "fcf_yield_ex_sbc_hist_percentile", "latest_fiscal_period", "latest_filing_date",
        "tracking_tier", "strike_zone_val_pctile", "curated_kb_updated_at",
        "curated_kb_sha256", "evidence_links_sha256", "context_extra_json",
    )
    row_keys = set(row.keys())
    return {k: row[k] for k in keys if k in row_keys}


def display_title_for(display_title: str | None, commit_message: str) -> str:
    if display_title and display_title.strip():
        return display_title.strip()
    msg = (commit_message or "").strip()
    return msg if len(msg) <= DISPLAY_TITLE_MAX_CHARS else msg[: DISPLAY_TITLE_MAX_CHARS - 3].rstrip() + "..."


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
    config: AppConfig, commit_id: str, *, db_path: Path | None = None
) -> dict[str, Any] | None:
    """Return full commit metadata, blob content, diff, frozen snapshot, and upstream drift."""
    if not _db_exists(config, db_path):
        return None
    clean_cid = commit_id.strip()
    conn = get_vcs_connection(config, db_path=db_path, read_only=True)
    try:
        row = conn.execute(
            "SELECT c.*, b.content, b.byte_size FROM logic_commits c "
            "JOIN logic_blobs b ON b.blob_hash = c.blob_hash WHERE c.commit_id = ?",
            (clean_cid,),
        ).fetchone()
        if row is None:
            return None
        snap_row = conn.execute(
            "SELECT * FROM commit_context_snapshots WHERE commit_id = ?", (clean_cid,)
        ).fetchone()
        refs = fetch_upstream_refs_map(conn, [clean_cid]).get(clean_cid, [])
        is_drifted, drifted = compute_drift(refs, _fetch_current_heads(conn, str(row["branch"])))
        return {
            "commit_id": row["commit_id"], "parent_commit_id": row["parent_commit_id"],
            "merge_parent_id": row["merge_parent_id"], "branch": row["branch"],
            "scope": row["scope"], "target_id": row["target_id"],
            "blob_hash": row["blob_hash"], "byte_size": row["byte_size"],
            "committed_at": row["committed_at"], "recorded_at": row["recorded_at"],
            "effective_date": row["effective_date"], "source_channel": row["source_channel"],
            "proposal_id": row["proposal_id"], "reverted_commit_id": row["reverted_commit_id"],
            "author": row["author"], "action_type": row["action_type"],
            "commit_message": row["commit_message"],
            "display_title": display_title_for(row["display_title"], row["commit_message"]),
            "driver_category": row["driver_category"], "stance": row["stance"],
            "confidence": row["confidence"], "holding_horizon": row["holding_horizon"],
            "next_review_date": row["next_review_date"], "archetype": row["archetype"],
            "risk_traits": json.loads(row["risk_traits_json"]) if row["risk_traits_json"] else [],
            "linked_themes": json.loads(row["linked_themes_json"]) if row["linked_themes_json"] else [],
            "is_backfilled": bool(row["is_backfilled"]),
            "ext": json.loads(row["ext_json"]) if row["ext_json"] else None,
            "diff_from_parent": row["diff_from_parent"], "content": row["content"],
            "context_snapshot": _snapshot_dict_from_row(snap_row) if snap_row else None,
            "upstream_refs": refs, "is_drifted": is_drifted, "drifted_upstreams": drifted,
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
    s_order = scope_order_map(load_vocab(config))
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
            if ns not in s_order:
                raise LogicVcsError(f"Invalid scope filter: {scope!r}")
            clauses.append("c.scope = ?")
            params.append(ns)
    if not include_backfilled:
        clauses.append("c.is_backfilled = 0")

    conn = get_vcs_connection(config, db_path=db_path, read_only=True)
    try:
        rows = conn.execute(
            f"""
            SELECT c.*, s.price AS snap_price, s.price_date AS snap_price_date,
                   s.pe_ttm AS snap_pe_ttm, s.pb AS snap_pb, s.ev_ebitda AS snap_ev_ebitda,
                   s.pb_hist_percentile AS snap_pb_hist_percentile,
                   s.ev_ebitda_hist_percentile AS snap_ev_ebitda_hist_percentile,
                   s.latest_fiscal_period AS snap_latest_fiscal_period,
                   s.latest_filing_date AS snap_latest_filing_date,
                   s.tracking_tier AS snap_tracking_tier
            FROM logic_commits c
            LEFT JOIN commit_context_snapshots s ON s.commit_id = c.commit_id
            WHERE {' AND '.join(clauses)}
            ORDER BY c.committed_at DESC, c.rowid DESC
            LIMIT ?
            """,
            [*params, clamped_limit],
        ).fetchall()
        refs_map = fetch_upstream_refs_map(conn, [str(r["commit_id"]) for r in rows])
        heads = _fetch_current_heads(conn, norm_branch)
        out: list[dict[str, Any]] = []
        for r in rows:
            refs = refs_map.get(str(r["commit_id"]), [])
            is_drifted, _ = compute_drift(refs, heads)
            out.append(
                {
                    "commit_id": r["commit_id"], "parent_commit_id": r["parent_commit_id"],
                    "branch": r["branch"], "scope": r["scope"], "target_id": r["target_id"],
                    "blob_hash": r["blob_hash"], "committed_at": r["committed_at"],
                    "effective_date": r["effective_date"], "source_channel": r["source_channel"],
                    "action_type": r["action_type"], "commit_message": r["commit_message"],
                    "display_title": display_title_for(r["display_title"], r["commit_message"]),
                    "driver_category": r["driver_category"], "stance": r["stance"],
                    "confidence": r["confidence"], "holding_horizon": r["holding_horizon"],
                    "next_review_date": r["next_review_date"], "archetype": r["archetype"],
                    "reverted_commit_id": r["reverted_commit_id"],
                    "is_backfilled": bool(r["is_backfilled"]),
                    "context_summary": {
                        "price": r["snap_price"], "price_date": r["snap_price_date"],
                        "pe_ttm": r["snap_pe_ttm"], "pb": r["snap_pb"],
                        "ev_ebitda": r["snap_ev_ebitda"],
                        "pb_hist_percentile": r["snap_pb_hist_percentile"],
                        "ev_ebitda_hist_percentile": r["snap_ev_ebitda_hist_percentile"],
                        "latest_fiscal_period": r["snap_latest_fiscal_period"],
                        "latest_filing_date": r["snap_latest_filing_date"],
                        "tracking_tier": r["snap_tracking_tier"],
                    },
                    "upstream_refs": refs, "is_drifted": is_drifted,
                }
            )
        return out
    finally:
        conn.close()


def diff_commits(
    config: AppConfig, commit_a: str, commit_b: str, *, db_path: Path | None = None
) -> dict[str, Any]:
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
    meta_diff = {
        f: {"from": detail_a.get(f), "to": detail_b.get(f)}
        for f in _DIFF_META_FIELDS
        if detail_a.get(f) != detail_b.get(f)
    }
    for lf in ("risk_traits", "linked_themes"):
        if sorted(detail_a.get(lf) or []) != sorted(detail_b.get(lf) or []):
            meta_diff[lf] = {"from": detail_a.get(lf) or [], "to": detail_b.get(lf) or []}
    sa, sb = detail_a.get("context_snapshot") or {}, detail_b.get("context_snapshot") or {}
    ctx_diff = {f: {"from": sa.get(f), "to": sb.get(f)} for f in _DIFF_SNAPSHOT_FIELDS if sa.get(f) != sb.get(f)}
    return {
        "from_commit": {"commit_id": detail_a["commit_id"], "scope": detail_a["scope"], "target_id": detail_a["target_id"], "effective_date": detail_a["effective_date"]},
        "to_commit": {"commit_id": detail_b["commit_id"], "scope": detail_b["scope"], "target_id": detail_b["target_id"], "effective_date": detail_b["effective_date"]},
        "text_diff": text_diff,
        "metadata_diff": meta_diff,
        "context_diff": ctx_diff,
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
    norm_as_of = validate_iso_date(as_of, "as_of")
    if norm_as_of is None:
        raise LogicVcsError("as_of date is required (YYYY-MM-DD)")
    s_order = scope_order_map(load_vocab(config))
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
            if ns not in s_order:
                raise LogicVcsError(f"Invalid scope filter: {scope!r}")
            clauses.append("c.scope = ?")
            params.append(ns)

    conn = get_vcs_connection(config, db_path=db_path, read_only=True)
    try:
        rows = conn.execute(
            f"""
            SELECT c.*, b.content, s.price AS snap_price, s.price_date AS snap_price_date,
                   s.latest_fiscal_period AS snap_latest_fiscal_period,
                   s.latest_filing_date AS snap_latest_filing_date,
                   s.tracking_tier AS snap_tracking_tier
            FROM logic_commits c
            JOIN logic_blobs b ON b.blob_hash = c.blob_hash
            LEFT JOIN commit_context_snapshots s ON s.commit_id = c.commit_id
            WHERE {' AND '.join(clauses)}
            ORDER BY c.effective_date DESC, c.committed_at DESC, c.rowid DESC
            """,
            params,
        ).fetchall()
        chosen: dict[tuple[str, str], sqlite3.Row] = {}
        for r in rows:
            chosen.setdefault((str(r["scope"]), str(r["target_id"])), r)
        refs_map = fetch_upstream_refs_map(conn, [str(r["commit_id"]) for r in chosen.values()])

        macro_entry: dict[str, Any] | None = None
        themes: list[dict[str, Any]] = []
        tickers: list[dict[str, Any]] = []
        for (sc, tid), r in sorted(chosen.items(), key=lambda kv: (s_order.get(kv[0][0], 9), kv[0][1])):
            entry: dict[str, Any] = {
                "scope": sc, "target_id": tid, "commit_id": r["commit_id"],
                "effective_date": r["effective_date"], "committed_at": r["committed_at"],
                "action_type": r["action_type"], "source_channel": r["source_channel"],
                "stance": r["stance"], "confidence": r["confidence"],
                "holding_horizon": r["holding_horizon"], "archetype": r["archetype"],
                "commit_message": r["commit_message"],
                "display_title": display_title_for(r["display_title"], r["commit_message"]),
                "is_backfilled": bool(r["is_backfilled"]),
                "price": r["snap_price"], "price_date": r["snap_price_date"],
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
        return [
            {
                "tag_name": r["tag_name"],
                "tag_type": "global_snapshot" if r["scope"] is None else "target",
                "scope": r["scope"], "target_id": r["target_id"], "commit_id": r["commit_id"],
                "snapshot_heads": json.loads(r["snapshot_heads_json"]) if r["snapshot_heads_json"] else None,
                "note": r["note"], "created_at": r["created_at"],
            }
            for r in rows
        ]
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
    """Re-export build_timeline_projection from modules.logic_vcs.projection."""
    from .projection import build_timeline_projection as _build_proj

    return _build_proj(
        config, scope_filter=scope_filter, start_date=start_date, end_date=end_date,
        as_of=as_of, branch=branch, db_path=db_path, clock=clock,
    )
