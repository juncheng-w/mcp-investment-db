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


CLAIMS_CALIBRATION_COLUMNS: tuple[str, ...] = (
    "claim_id",
    "claim_group_id",
    "supersedes_claim_id",
    "scope",
    "target_id",
    "branch",
    "claim_type",
    "short_label",
    "as_of_date",
    "horizon_start_date",
    "horizon_end_date",
    "horizon_precision",
    "review_date",
    "prob_estimate",
    "uncertainty_band",
    "status",
    "resolved_at",
    "days_to_resolution",
    "impact_count",
    "reinforce_count",
    "challenge_count",
    "invalidate_count",
    "created_commit_id",
    "resolved_by_commit_id",
    "recorded_at",
)


def export_claims_calibration(
    config: AppConfig,
    *,
    output_path: Path,
    fmt: str = "jsonl",
    branch: str = DEFAULT_BRANCH,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Export deterministic claims calibration dataset (JSONL or CSV) for future Brier scoring."""
    from datetime import date
    from .claims import _claims_tables_exist

    norm_fmt = str(fmt or "jsonl").strip().lower()
    if norm_fmt not in {"jsonl", "csv"}:
        raise LogicVcsError(f"Unsupported export format: {fmt!r} (expected 'jsonl' or 'csv')")
    norm_branch = validate_branch(branch)
    resolved_db = resolve_vcs_db_path(config, db_path)
    if not resolved_db.is_file():
        raise LogicVcsError(f"Logic VCS database does not exist: {resolved_db}")

    records: list[dict[str, Any]] = []
    conn = get_vcs_connection(config, db_path=resolved_db, read_only=True)
    try:
        if _claims_tables_exist(conn):
            rows = conn.execute(
                "SELECT * FROM logic_claims WHERE branch = ? ORDER BY as_of_date ASC, claim_id ASC",
                (norm_branch,),
            ).fetchall()
            imp_stats: dict[str, dict[str, int]] = {}
            for ir in conn.execute(
                "SELECT claim_id, impact_direction, COUNT(*) AS cnt FROM claim_event_impacts "
                "GROUP BY claim_id, impact_direction"
            ).fetchall():
                cid_s = str(ir["claim_id"])
                bucket = imp_stats.setdefault(
                    cid_s, {"total": 0, "reinforces": 0, "challenges": 0, "invalidates": 0}
                )
                cnt = int(ir["cnt"])
                bucket["total"] += cnt
                d_key = str(ir["impact_direction"])
                if d_key in bucket:
                    bucket[d_key] += cnt

            for r in rows:
                cid_s = str(r["claim_id"])
                stats = imp_stats.get(cid_s, {"total": 0, "reinforces": 0, "challenges": 0, "invalidates": 0})
                d_res: int | None = None
                if r["resolved_at"]:
                    d_res = (
                        date.fromisoformat(str(r["resolved_at"])[:10])
                        - date.fromisoformat(str(r["as_of_date"])[:10])
                    ).days
                records.append(
                    {
                        "claim_id": cid_s,
                        "claim_group_id": r["claim_group_id"],
                        "supersedes_claim_id": r["supersedes_claim_id"],
                        "scope": r["scope"],
                        "target_id": r["target_id"],
                        "branch": r["branch"],
                        "claim_type": r["claim_type"],
                        "short_label": r["short_label"],
                        "as_of_date": r["as_of_date"],
                        "horizon_start_date": r["horizon_start_date"],
                        "horizon_end_date": r["horizon_end_date"],
                        "horizon_precision": r["horizon_precision"],
                        "review_date": r["review_date"],
                        "prob_estimate": r["prob_estimate"],
                        "uncertainty_band": r["uncertainty_band"],
                        "status": r["status"],
                        "resolved_at": r["resolved_at"],
                        "days_to_resolution": d_res,
                        "impact_count": stats["total"],
                        "reinforce_count": stats["reinforces"],
                        "challenge_count": stats["challenges"],
                        "invalidate_count": stats["invalidates"],
                        "created_commit_id": r["created_commit_id"],
                        "resolved_by_commit_id": r["resolved_by_commit_id"],
                        "recorded_at": r["recorded_at"],
                    }
                )
    finally:
        conn.close()

    out_path = Path(output_path).resolve()
    if norm_fmt == "jsonl":
        body = "".join(json.dumps(rec, ensure_ascii=False) + "\n" for rec in records)
        atomic_write_text(out_path, body)
    else:
        import io

        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=list(CLAIMS_CALIBRATION_COLUMNS), lineterminator="\n")
        writer.writeheader()
        for rec in records:
            writer.writerow(rec)
        atomic_write_text(out_path, buf.getvalue())

    return {
        "output_path": str(out_path),
        "format": norm_fmt,
        "branch": norm_branch,
        "row_count": len(records),
    }
