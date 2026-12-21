#!/usr/bin/env python3
"""Read-only, token-efficient repository & DB inspector for coding AI Agents.

Replaces repetitive ad-hoc `python3 -c` SQLite/file probes with compact,
strictly read-only summaries across all 4 data layers + logic_vcs.sqlite.

Usage:
  python3 scripts/dev_inspect.py overview [--json]
  python3 scripts/dev_inspect.py vcs-audit [--json]
  python3 scripts/dev_inspect.py ticker MU [--limit 5] [--json]
  python3 scripts/dev_inspect.py claims-due [--as-of YYYY-MM-DD] [--json]
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = REPO_ROOT / "data"


def _connect_ro(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file():
        return None
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def _classify_commit(action_type: str | None, commit_message: str | None) -> str:
    msg = commit_message or ""
    if action_type == "genesis_import":
        if "(live baseline)" in msg:
            return "genesis_live_baseline"
        if "(history snapshot)" in msg:
            return "genesis_history_snapshot"
        return "genesis_other"
    return action_type or "unknown"


def _read_json_safe(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _count_pending_proposals(owner_notes_dir: Path) -> int:
    prop_dir = owner_notes_dir / "_proposals"
    if not prop_dir.is_dir():
        return 0
    count = 0
    for p in prop_dir.glob("*.json"):
        data = _read_json_safe(p)
        if isinstance(data, dict) and data.get("status") == "pending":
            count += 1
    return count


def _load_tracking_tiers(curated_dir: Path) -> dict[str, dict[str, Any]]:
    raw = _read_json_safe(curated_dir / "tracking_policy.json")
    if not isinstance(raw, dict):
        return {}
    tickers = raw.get("tickers")
    if isinstance(tickers, dict):
        return tickers
    # Fallback if flat dict mapping ticker -> policy
    return {k: v for k, v in raw.items() if isinstance(v, dict) and k.isupper()}


def _compute_vcs_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    ref_rows = conn.execute(
        "SELECT scope, target_id, branch, head_commit_id, updated_at FROM logic_refs"
    ).fetchall()
    head_map: dict[tuple[str, str], str] = {}
    lanes_by_scope: Counter[str] = Counter()
    for r in ref_rows:
        if r["branch"] == "main":
            head_map[(r["scope"], r["target_id"])] = r["head_commit_id"]
            lanes_by_scope[r["scope"]] += 1

    commit_rows = conn.execute(
        "SELECT commit_id, scope, target_id, action_type, source_channel, is_backfilled, "
        "commit_message, effective_date, committed_at FROM logic_commits"
    ).fetchall()
    class_counts: Counter[str] = Counter()
    source_counts: Counter[str] = Counter()
    backfilled_count = 0
    for r in commit_rows:
        class_counts[_classify_commit(r["action_type"], r["commit_message"])] += 1
        source_counts[r["source_channel"]] += 1
        if r["is_backfilled"]:
            backfilled_count += 1

    # Compute drift across active main HEAD commits
    active_heads = set(head_map.values())
    drift_by_upstream: dict[str, list[str]] = defaultdict(list)
    aligned_edges = 0
    null_upstream_edges = 0
    orphan_refs = 0

    if active_heads:
        placeholders = ",".join("?" for _ in active_heads)
        head_to_target = {cid: f"{sc}:{tid}" for (sc, tid), cid in head_map.items()}
        for u in conn.execute(
            f"SELECT commit_id, upstream_scope, upstream_target_id, upstream_commit_id "
            f"FROM commit_upstream_refs WHERE commit_id IN ({placeholders})",
            tuple(active_heads),
        ).fetchall():
            u_key = (u["upstream_scope"], u["upstream_target_id"])
            u_head = head_map.get(u_key)
            if u["upstream_commit_id"] is None:
                null_upstream_edges += 1
            elif u_head is None:
                orphan_refs += 1
            elif u["upstream_commit_id"] != u_head:
                down_label = head_to_target.get(u["commit_id"], u["commit_id"][:8])
                drift_by_upstream[f"{u['upstream_scope']}:{u['upstream_target_id']}"].append(down_label)
            else:
                aligned_edges += 1

    tag_count = conn.execute("SELECT COUNT(*) FROM logic_tags").fetchone()[0]
    claims_info: dict[str, Any] = {"table_present": _table_exists(conn, "logic_claims")}
    if claims_info["table_present"]:
        status_rows = conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM logic_claims GROUP BY status"
        ).fetchall()
        claims_info["by_status"] = {r["status"]: r["cnt"] for r in status_rows}
        claims_info["total"] = sum(claims_info["by_status"].values())

    drifted_total = sum(len(v) for v in drift_by_upstream.values())
    return {
        "lanes_total": sum(lanes_by_scope.values()),
        "lanes_by_scope": dict(lanes_by_scope),
        "commits_total": len(commit_rows),
        "commits_backfilled": backfilled_count,
        "commits_by_class": dict(class_counts),
        "commits_by_source": dict(source_counts),
        "tags_total": tag_count,
        "edges_aligned": aligned_edges,
        "edges_drifted": drifted_total,
        "edges_null_upstream": null_upstream_edges,
        "orphan_upstream_refs": orphan_refs,
        "drifted_by_upstream": [
            {
                "upstream": k,
                "count": len(v),
                "sample_downstream": sorted(v)[:6],
            }
            for k, v in sorted(drift_by_upstream.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        ],
        "claims": claims_info,
    }


def inspect_overview(data_dir: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"data_dir": str(data_dir)}

    # Layer 2: Metrics DB
    m_conn = _connect_ro(data_dir / "02_metrics_db/metrics.sqlite")
    if m_conn is not None:
        try:
            comp_rows = m_conn.execute("SELECT archetype, COUNT(*) FROM companies GROUP BY archetype").fetchall()
            out["metrics_db"] = {
                "companies": sum(r[1] for r in comp_rows),
                "by_archetype": {str(r[0] or "NULL"): r[1] for r in comp_rows},
                "financial_periods": m_conn.execute("SELECT COUNT(*) FROM financial_periods").fetchone()[0],
                "valuation_snapshots": m_conn.execute("SELECT COUNT(*) FROM valuation_snapshots").fetchone()[0],
                "latest_snapshot_date": m_conn.execute(
                    "SELECT MAX(snapshot_date) FROM valuation_snapshots"
                ).fetchone()[0],
                "insider_trades": m_conn.execute("SELECT COUNT(*) FROM insider_trades").fetchone()[0],
            }
        finally:
            m_conn.close()
    else:
        out["metrics_db"] = {"present": False}

    # Layer 3: Curated KB & Tracking Policy
    curated_dir = data_dir / "03_curated_kb"
    policy = _load_tracking_tiers(curated_dir)
    tier_counts = Counter(
        str(v.get("tier") or "watchlist") for v in policy.values() if isinstance(v, dict)
    )
    kb_dirs = [
        p for p in curated_dir.iterdir()
        if p.is_dir() and not p.name.startswith(".") and not p.name.startswith("_")
    ] if curated_dir.is_dir() else []
    out["curated_kb"] = {
        "ticker_dirs": len(kb_dirs),
        "tracking_tiers": dict(tier_counts),
        "evidence_links_present": (curated_dir / "evidence_links.json").is_file(),
    }

    # Layer 4: Owner Notes & Logic VCS
    owner_dir = data_dir / "04_owner_notes"
    history_dir = owner_dir / "_history"
    out["owner_notes"] = {
        "ticker_md_files": len(list(owner_dir.glob("*.md"))) if owner_dir.is_dir() else 0,
        "theme_md_files": len(list((owner_dir / "_themes").glob("*.md"))) if (owner_dir / "_themes").is_dir() else 0,
        "history_snapshots": len(list(history_dir.glob("*.md"))) if history_dir.is_dir() else 0,
        "pending_proposals": _count_pending_proposals(owner_dir),
    }

    v_conn = _connect_ro(owner_dir / "_vcs/logic_vcs.sqlite")
    if v_conn is not None:
        try:
            vcs = _compute_vcs_stats(v_conn)
            # Keep overview compact
            out["logic_vcs"] = {
                k: vcs[k]
                for k in (
                    "lanes_total",
                    "lanes_by_scope",
                    "commits_total",
                    "commits_by_class",
                    "tags_total",
                    "edges_aligned",
                    "edges_drifted",
                    "claims",
                )
            }
        finally:
            v_conn.close()
    else:
        out["logic_vcs"] = {"present": False}

    return out


def inspect_vcs_audit(data_dir: Path) -> dict[str, Any]:
    owner_dir = data_dir / "04_owner_notes"
    v_conn = _connect_ro(owner_dir / "_vcs/logic_vcs.sqlite")
    if v_conn is None:
        return {"present": False, "error": "logic_vcs.sqlite not found"}
    try:
        stats = _compute_vcs_stats(v_conn)
        stats["pending_proposals"] = _count_pending_proposals(owner_dir)
        return stats
    finally:
        v_conn.close()


def _extract_note_header_meta(md_path: Path) -> dict[str, Any]:
    if not md_path.is_file():
        return {"present": False}
    text = md_path.read_text(encoding="utf-8", errors="ignore")
    meta: dict[str, Any] = {"present": True, "bytes": len(text.encode("utf-8"))}
    m_upd = re.search(r"(?m)^-\s*\*\*最后确认更新时间\*\*：`([^`]+)`", text)
    if m_upd:
        meta["last_confirmed_at"] = m_upd.group(1)
    m_arch = re.search(r"已确认原型（Archetype）[^`]*`([a-z_]+)`", text)
    if m_arch:
        meta["confirmed_archetype"] = m_arch.group(1)
    themes = sorted(set(re.findall(r"Theme:([A-Za-z0-9_]+)", text)))
    if themes:
        meta["linked_themes"] = themes
    return meta


def inspect_ticker(data_dir: Path, ticker: str, limit: int = 5) -> dict[str, Any]:
    tk = ticker.strip().upper()
    out: dict[str, Any] = {"ticker": tk}

    # Layer 2: Metrics
    m_conn = _connect_ro(data_dir / "02_metrics_db/metrics.sqlite")
    if m_conn is not None:
        try:
            comp = m_conn.execute(
                "SELECT ticker, company_name, archetype, archetype_confirmed_by_owner, updated_at "
                "FROM companies WHERE ticker=?",
                (tk,),
            ).fetchone()
            out["company"] = dict(comp) if comp else None
            val = m_conn.execute(
                "SELECT snapshot_date, price, market_cap, pe_ttm, pb, ev_ebitda, "
                "pb_hist_percentile, ev_sales_hist_percentile, fcf_yield_ex_sbc "
                "FROM valuation_snapshots WHERE ticker=? ORDER BY snapshot_date DESC LIMIT 1",
                (tk,),
            ).fetchone()
            out["latest_valuation"] = dict(val) if val else None
            fp = m_conn.execute(
                "SELECT period_type, fiscal_year, fiscal_period, period_end_date, filing_date, revenue, fcf_ex_sbc "
                "FROM financial_periods WHERE ticker=? ORDER BY period_end_date DESC LIMIT 2",
                (tk,),
            ).fetchall()
            out["latest_periods"] = [dict(r) for r in fp]
        finally:
            m_conn.close()

    # Layer 3: Curated KB + Policy
    curated_dir = data_dir / "03_curated_kb"
    policy = _load_tracking_tiers(curated_dir)
    out["tracking_policy"] = policy.get(tk)
    t_kb = curated_dir / tk
    kb_json = _read_json_safe(t_kb / "knowledge.json")
    inbox_path = t_kb / "event_inbox.jsonl"
    inbox_count = 0
    if inbox_path.is_file():
        inbox_count = sum(1 for ln in inbox_path.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip())
    if isinstance(kb_json, dict):
        promises = kb_json.get("promise_tracker") or []
        pending_promises = sum(1 for p in promises if isinstance(p, dict) and p.get("status") == "pending")
        out["curated_kb"] = {
            "present": True,
            "updated_at": kb_json.get("updated_at"),
            "timeline_entries": len(kb_json.get("cycle_timeline") or []),
            "pending_promises": pending_promises,
            "inbox_events": inbox_count,
        }
    else:
        out["curated_kb"] = {"present": False, "inbox_events": inbox_count}

    # Layer 4: Owner note header + logic_vcs slice
    owner_dir = data_dir / "04_owner_notes"
    out["owner_note"] = _extract_note_header_meta(owner_dir / f"{tk}.md")

    v_conn = _connect_ro(owner_dir / "_vcs/logic_vcs.sqlite")
    if v_conn is not None:
        try:
            commits = v_conn.execute(
                "SELECT commit_id, effective_date, action_type, source_channel, is_backfilled, "
                "stance, driver_category, display_title, commit_message "
                "FROM logic_commits WHERE scope='ticker' AND target_id=? "
                "ORDER BY committed_at DESC LIMIT ?",
                (tk, limit),
            ).fetchall()
            out["recent_commits"] = [
                {
                    "id": r["commit_id"][:10],
                    "effective_date": r["effective_date"],
                    "kind": _classify_commit(r["action_type"], r["commit_message"]),
                    "stance": r["stance"],
                    "title": r["display_title"] or (r["commit_message"] or "")[:64],
                }
                for r in commits
            ]
            # Upstream drift for HEAD commit
            head_row = v_conn.execute(
                "SELECT head_commit_id FROM logic_refs WHERE scope='ticker' AND target_id=? AND branch='main'",
                (tk,),
            ).fetchone()
            upstreams: list[dict[str, Any]] = []
            if head_row:
                for u in v_conn.execute(
                    "SELECT upstream_scope, upstream_target_id, upstream_commit_id "
                    "FROM commit_upstream_refs WHERE commit_id=?",
                    (head_row["head_commit_id"],),
                ).fetchall():
                    u_head = v_conn.execute(
                        "SELECT head_commit_id FROM logic_refs WHERE scope=? AND target_id=? AND branch='main'",
                        (u["upstream_scope"], u["upstream_target_id"]),
                    ).fetchone()
                    drifted = bool(u["upstream_commit_id"] and u_head and u["upstream_commit_id"] != u_head["head_commit_id"])
                    upstreams.append(
                        {
                            "upstream": f"{u['upstream_scope']}:{u['upstream_target_id']}",
                            "drifted": drifted,
                        }
                    )
            out["upstream_refs"] = upstreams
        finally:
            v_conn.close()

    return out


def inspect_claims_due(data_dir: Path, as_of: str | None = None) -> dict[str, Any]:
    ref_date = as_of or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    v_conn = _connect_ro(data_dir / "04_owner_notes/_vcs/logic_vcs.sqlite")
    if v_conn is None:
        return {"present": False, "error": "logic_vcs.sqlite not found"}
    try:
        if not _table_exists(v_conn, "logic_claims"):
            return {
                "table_present": False,
                "as_of": ref_date,
                "note": "logic_claims table not created yet (pending RFC-002 schema migration).",
            }
        rows = v_conn.execute(
            "SELECT claim_id, scope, target_id, status, review_date, horizon_end_date, prob_estimate, short_label "
            "FROM logic_claims WHERE status IN ('open', 'under_review') "
            "ORDER BY COALESCE(review_date, horizon_end_date, '9999-12-31') ASC LIMIT 50"
        ).fetchall()
        due_review = []
        expired = []
        active = 0
        for r in rows:
            item = {
                "claim_id": r["claim_id"][:12],
                "target": f"{r['scope']}:{r['target_id']}",
                "review_date": r["review_date"],
                "horizon_end_date": r["horizon_end_date"],
                "prob": r["prob_estimate"],
                "label": r["short_label"],
            }
            if r["horizon_end_date"] and r["horizon_end_date"] <= ref_date:
                expired.append(item)
            elif r["review_date"] and r["review_date"] <= ref_date:
                due_review.append(item)
            else:
                active += 1
        return {
            "table_present": True,
            "as_of": ref_date,
            "open_total": len(rows),
            "active_not_due": active,
            "due_for_review": due_review,
            "horizon_expired": expired,
        }
    finally:
        v_conn.close()


def _format_compact(cmd: str, payload: dict[str, Any]) -> str:
    if cmd == "overview":
        m = payload.get("metrics_db", {})
        kb = payload.get("curated_kb", {})
        on = payload.get("owner_notes", {})
        v = payload.get("logic_vcs", {})
        lines = ["=== Harness Dev Inspect: OVERVIEW (read-only) ==="]
        if m.get("present") is False:
            lines.append("metrics_db : MISSING")
        else:
            lines.append(
                f"metrics_db : {m.get('companies', 0)} companies | {m.get('financial_periods', 0)} periods | "
                f"{m.get('valuation_snapshots', 0)} valuations (latest {m.get('latest_snapshot_date')}) | "
                f"{m.get('insider_trades', 0)} insider trades"
            )
            lines.append(f"  archetypes: {m.get('by_archetype')}")
        lines.append(
            f"curated_kb : {kb.get('ticker_dirs', 0)} dirs | evidence_links={kb.get('evidence_links_present')} | "
            f"tiers={kb.get('tracking_tiers')}"
        )
        lines.append(
            f"owner_notes: {on.get('ticker_md_files', 0)} tickers | {on.get('theme_md_files', 0)} themes | "
            f"{on.get('history_snapshots', 0)} _history | {on.get('pending_proposals', 0)} pending proposals"
        )
        if v.get("present") is False:
            lines.append("logic_vcs  : MISSING")
        else:
            lines.append(
                f"logic_vcs  : {v.get('lanes_total', 0)} lanes {v.get('lanes_by_scope')} | "
                f"{v.get('commits_total', 0)} commits {v.get('commits_by_class')} | "
                f"tags={v.get('tags_total', 0)}"
            )
            lines.append(
                f"  edges    : aligned={v.get('edges_aligned', 0)} | drifted={v.get('edges_drifted', 0)} | "
                f"claims_table={v.get('claims', {}).get('table_present')}"
            )
        return "\n".join(lines)

    if cmd == "vcs-audit":
        if payload.get("present") is False:
            return f"logic_vcs: {payload.get('error')}"
        lines = [
            "=== Logic VCS Audit (read-only) ===",
            f"lanes      : {payload['lanes_total']} {payload['lanes_by_scope']}",
            f"commits    : {payload['commits_total']} (backfilled={payload['commits_backfilled']}) {payload['commits_by_class']}",
            f"edges      : aligned={payload['edges_aligned']} | drifted={payload['edges_drifted']} | "
            f"null_upstream={payload['edges_null_upstream']} | orphan={payload['orphan_upstream_refs']}",
            f"pending    : {payload.get('pending_proposals', 0)} proposal(s) | tags={payload['tags_total']}",
        ]
        if payload["drifted_by_upstream"]:
            lines.append("drifted_by_upstream:")
            for item in payload["drifted_by_upstream"]:
                sample = ", ".join(item["sample_downstream"])
                lines.append(f"  - {item['upstream']}: {item['count']} ({sample})")
        claims = payload.get("claims", {})
        if claims.get("table_present"):
            lines.append(f"claims     : total={claims.get('total', 0)} {claims.get('by_status')}")
        else:
            lines.append("claims     : table not present yet")
        return "\n".join(lines)

    return json.dumps(payload, ensure_ascii=False, indent=2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only compact inspector for AI coding agents.")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR, help="Path to data directory.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("overview", help="Compact 4-layer status overview.")
    sub.add_parser("vcs-audit", help="Breakdown of logic_vcs commits, baselines, snapshots, and drift edges.")
    p_tk = sub.add_parser("ticker", help="Compact cross-layer snapshot for one ticker.")
    p_tk.add_argument("symbol", help="Ticker symbol (e.g. MU).")
    p_tk.add_argument("--limit", type=int, default=5, help="Max recent commits to show.")
    p_cl = sub.add_parser("claims-due", help="Check due/expired logic_claims as of a date.")
    p_cl.add_argument("--as-of", default=None, help="ISO date YYYY-MM-DD.")
    args = parser.parse_args(argv)

    data_dir = args.data_dir.resolve()
    if args.command == "overview":
        payload = inspect_overview(data_dir)
    elif args.command == "vcs-audit":
        payload = inspect_vcs_audit(data_dir)
    elif args.command == "ticker":
        payload = inspect_ticker(data_dir, args.symbol, limit=max(1, args.limit))
    elif args.command == "claims-due":
        payload = inspect_claims_due(data_dir, as_of=args.as_of)
    else:
        return 2

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(_format_compact(args.command, payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
