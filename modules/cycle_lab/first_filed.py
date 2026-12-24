"""Read-only SEC companyfacts first-filing-date extractor for isolated Cycle Lab PoT auditing.

Diagnosed in Slice 3.0-S1: locked `metrics_engine/xbrl_parser.py` keeps the LATEST `filed`
date per period (useful for restatements, but shifts comparative periods forward 1-2 years!).
Without modifying locked `metrics_engine`, this helper scans `sec/companyfacts.json` to recover
each period's TRUE earliest public `filed` date from primary forms (10-K/10-Q/20-F/40-F).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, validate_ticker

PRIMARY_ANNUAL_FORMS = frozenset({"10-K", "20-F", "40-F"})
PRIMARY_QUARTERLY_FORMS = frozenset({"10-Q"})
ANCHOR_TAGS: tuple[str, ...] = (
    "Revenues",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "SalesRevenueNet",
    "SalesRevenueGoodsNet",
    "Revenue",
    "OperatingIncomeLoss",
    "NetIncomeLoss",
)

LAB_FIRST_FILED_DDL = """
CREATE TABLE IF NOT EXISTS lab_period_first_filed (
    ticker TEXT NOT NULL,
    period_type TEXT NOT NULL CHECK (period_type IN ('annual', 'quarterly')),
    period_end_date TEXT NOT NULL,
    first_filing_date TEXT NOT NULL,
    source_form TEXT NOT NULL,
    source_tag TEXT NOT NULL,
    PRIMARY KEY (ticker, period_type, period_end_date)
);
"""


def _extract_first_filed_from_facts(facts_doc: dict[str, Any]) -> dict[tuple[str, str], tuple[str, str, str]]:
    """Return {(period_type, period_end_date): (min_filed, form, tag)} from companyfacts JSON."""
    facts_root = facts_doc.get("facts") if isinstance(facts_doc, dict) else None
    if not isinstance(facts_root, dict):
        return {}
    best: dict[tuple[str, str], tuple[str, str, str]] = {}
    for taxonomy in ("us-gaap", "ifrs-full"):
        tax_map = facts_root.get(taxonomy)
        if not isinstance(tax_map, dict):
            continue
        for tag in ANCHOR_TAGS:
            tag_obj = tax_map.get(tag)
            if not isinstance(tag_obj, dict):
                continue
            units = tag_obj.get("units")
            if not isinstance(units, dict):
                continue
            for pts in units.values():
                if not isinstance(pts, list):
                    continue
                for pt in pts:
                    if not isinstance(pt, dict):
                        continue
                    form = str(pt.get("form") or "").strip().upper()
                    end_d = str(pt.get("end") or "").strip()[:10]
                    filed_d = str(pt.get("filed") or "").strip()[:10]
                    if not end_d or not filed_d or filed_d < end_d:
                        continue
                    if form in PRIMARY_ANNUAL_FORMS:
                        ptype = "annual"
                    elif form in PRIMARY_QUARTERLY_FORMS:
                        ptype = "quarterly"
                    else:
                        continue
                    key = (ptype, end_d)
                    prev = best.get(key)
                    if prev is None or filed_d < prev[0]:
                        best[key] = (filed_d, form, tag)
    return best


def refresh_lab_first_filed_table(
    lab_config: AppConfig,
    tickers: list[str] | tuple[str, ...],
) -> dict[str, int]:
    """Populate `lab_period_first_filed` strictly inside the isolated lab SQLite DB."""
    if not lab_config.metrics_db_path.is_file():
        return {}
    conn = sqlite3.connect(str(lab_config.metrics_db_path), timeout=15.0)
    counts: dict[str, int] = {}
    try:
        conn.executescript(LAB_FIRST_FILED_DDL)
        conn.execute("BEGIN")
        for raw_t in tickers:
            t = validate_ticker(raw_t)
            facts_path = lab_config.raw_vault_dir / t / "sec" / "companyfacts.json"
            if not facts_path.is_file():
                counts[t] = 0
                continue
            doc = json.loads(facts_path.read_text(encoding="utf-8"))
            mapping = _extract_first_filed_from_facts(doc)
            conn.execute("DELETE FROM lab_period_first_filed WHERE ticker = ?", (t,))
            rows = [
                (t, ptype, end_d, filed_d, form, tag)
                for (ptype, end_d), (filed_d, form, tag) in sorted(mapping.items())
            ]
            if rows:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO lab_period_first_filed
                        (ticker, period_type, period_end_date, first_filing_date, source_form, source_tag)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
            counts[t] = len(rows)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return counts


def load_first_filed_map(db_path: Path, ticker: str) -> dict[tuple[str, str], str]:
    """Read {(period_type, period_end_date): first_filing_date} from isolated lab DB."""
    if not db_path.is_file():
        return {}
    conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True, timeout=15.0)
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lab_period_first_filed'"
        ).fetchone()
        if not exists:
            return {}
        rows = conn.execute(
            "SELECT period_type, period_end_date, first_filing_date "
            "FROM lab_period_first_filed WHERE ticker = ?",
            (validate_ticker(ticker),),
        ).fetchall()
        return {(str(r[0]), str(r[1])): str(r[2]) for r in rows}
    finally:
        conn.close()
