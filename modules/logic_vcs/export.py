"""Deterministic JSONL / CSV backtest wide-table export for Logic VCS."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig
from modules.core_store.manifest import atomic_write_text

from .queries import fetch_upstream_refs_map
from .schema import get_vcs_connection, resolve_vcs_db_path
from .vocab import DEFAULT_BRANCH, LogicVcsError, validate_branch

EXPORT_COLUMNS: tuple[str, ...] = (
    "commit_id",
    "parent_commit_id",
    "branch",
    "effective_date",
    "committed_at",
    "recorded_at",
    "scope",
    "target_id",
    "action_type",
    "source_channel",
    "display_title",
    "commit_message",
    "driver_category",
    "stance",
    "confidence",
    "holding_horizon",
    "next_review_date",
    "archetype",
    "risk_traits_json",
    "linked_themes_json",
    "is_backfilled",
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
    "curated_kb_sha256",
    "evidence_links_sha256",
    "upstream_refs_json",
)


def export_backtest_dataset(
    config: AppConfig,
    *,
    output_path: Path,
    fmt: str = "jsonl",
    include_backfilled: bool = True,
    branch: str = DEFAULT_BRANCH,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Export deterministic Point-in-Time wide table of commits + frozen context + upstream refs."""
    norm_fmt = str(fmt or "jsonl").strip().lower()
    if norm_fmt not in {"jsonl", "csv"}:
        raise LogicVcsError(f"Unsupported export format: {fmt!r} (expected 'jsonl' or 'csv')")
    norm_branch = validate_branch(branch)
    resolved_db = resolve_vcs_db_path(config, db_path)
    if not resolved_db.is_file():
        raise LogicVcsError(f"Logic VCS database does not exist: {resolved_db}")

    clauses = ["c.branch = ?"]
    params: list[Any] = [norm_branch]
    if not include_backfilled:
        clauses.append("c.is_backfilled = 0")

    conn = get_vcs_connection(config, db_path=resolved_db, read_only=True)
    try:
        rows = conn.execute(
            f"""
            SELECT c.*, s.price, s.price_date, s.market_cap, s.enterprise_value,
                   s.pe_ttm, s.pb, s.ev_sales, s.ev_ebitda, s.fcf_yield_ex_sbc,
                   s.pb_hist_percentile, s.ev_sales_hist_percentile,
                   s.ev_ebitda_hist_percentile, s.fcf_yield_ex_sbc_hist_percentile,
                   s.latest_fiscal_period, s.latest_filing_date,
                   s.tracking_tier, s.strike_zone_val_pctile,
                   s.curated_kb_sha256, s.evidence_links_sha256
            FROM logic_commits c
            LEFT JOIN commit_context_snapshots s ON s.commit_id = c.commit_id
            WHERE {' AND '.join(clauses)}
            ORDER BY c.effective_date ASC, c.committed_at ASC, c.scope ASC, c.target_id ASC, c.commit_id ASC
            """,
            params,
        ).fetchall()
        refs_map = fetch_upstream_refs_map(conn, [str(r["commit_id"]) for r in rows])
    finally:
        conn.close()

    records: list[dict[str, Any]] = []
    for r in rows:
        rec = {col: (r[col] if col != "upstream_refs_json" else None) for col in EXPORT_COLUMNS}
        rec["upstream_refs_json"] = json.dumps(
            refs_map.get(str(r["commit_id"]), []), ensure_ascii=False, sort_keys=True
        )
        records.append(rec)

    out_path = Path(output_path).resolve()
    if norm_fmt == "jsonl":
        body = "".join(json.dumps(rec, ensure_ascii=False) + "\n" for rec in records)
        atomic_write_text(out_path, body)
    else:
        import io

        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=list(EXPORT_COLUMNS), lineterminator="\n")
        writer.writeheader()
        for rec in records:
            writer.writerow(rec)
        atomic_write_text(out_path, buf.getvalue())

    return {
        "output_path": str(out_path),
        "format": norm_fmt,
        "branch": norm_branch,
        "include_backfilled": include_backfilled,
        "row_count": len(records),
    }
