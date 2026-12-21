"""Point-in-Time objective context snapshot capture & Markdown metadata extraction."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import quote

from modules.briefing_engine import extract_theme_mentions
from modules.core_store import AppConfig
from modules.delta_monitor.policy import load_tracking_policy
from modules.qualitative_curator import ALLOWED_RISK_TRAITS

from .clock import ClockProtocol, ensure_clock, format_utc_iso

_ARCHETYPE_RE = re.compile(r"已确认原型（Archetype）[^`]*`([a-z_]+)`")
_LAST_UPDATED_RE = re.compile(r"(?m)^-\s*\*\*最后确认更新时间\*\*：`([^`]+)`")
_LINKED_THEMES_LINE_RE = re.compile(r"(?m)^-\s*\*\*挂载的行业/宏观主题（Themes）\*\*：(.+)$")
_RISK_TRAITS_LINE_RE = re.compile(r"(?m)^-\s*\*\*辅助风控标签（Risk Traits）\*\*：(.+)$")

_KB_HASH_SECTIONS = ("profile", "cycle_timeline", "promise_tracker", "red_team")
_VALUATION_COLS = (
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
)


def _empty_snapshot(captured_at: str) -> dict[str, Any]:
    return {
        "captured_at": captured_at,
        "price": None,
        "price_date": None,
        "market_cap": None,
        "enterprise_value": None,
        "pe_ttm": None,
        "pb": None,
        "ev_sales": None,
        "ev_ebitda": None,
        "fcf_yield_ex_sbc": None,
        "pb_hist_percentile": None,
        "ev_sales_hist_percentile": None,
        "ev_ebitda_hist_percentile": None,
        "fcf_yield_ex_sbc_hist_percentile": None,
        "latest_fiscal_period": None,
        "latest_filing_date": None,
        "tracking_tier": None,
        "strike_zone_val_pctile": None,
        "curated_kb_updated_at": None,
        "curated_kb_sha256": None,
        "evidence_links_sha256": None,
        "context_extra_json": None,
    }


def _sha256_file_if_exists(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _open_metrics_ro(config: AppConfig) -> sqlite3.Connection | None:
    if not config.metrics_db_path.is_file():
        return None
    uri = f"file:{quote(str(config.metrics_db_path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn


def _capture_raw_vault_price(
    config: AppConfig, ticker: str, effective_date: str
) -> tuple[float | None, str | None]:
    hist_path = config.raw_vault_dir / ticker / "market" / "quote_history_10y.json"
    if not hist_path.is_file():
        return None, None
    try:
        doc = json.loads(hist_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, None
    bars = doc.get("daily_bars") if isinstance(doc, dict) else None
    if not isinstance(bars, list):
        return None, None

    best_date: str | None = None
    best_close: float | None = None
    for bar in bars:
        if not isinstance(bar, dict):
            continue
        b_date = bar.get("date")
        b_close = bar.get("close")
        if not isinstance(b_date, str) or b_date > effective_date:
            continue
        if b_close is None:
            continue
        try:
            close_f = float(b_close)
        except (TypeError, ValueError):
            continue
        if best_date is None or b_date > best_date:
            best_date = b_date
            best_close = close_f
    return best_close, best_date


def _format_fiscal_period(fiscal_year: Any, fiscal_period: Any) -> str | None:
    if fiscal_year is None or not fiscal_period:
        return None
    fp = str(fiscal_period).strip().upper()
    if fp == "FY":
        return f"FY{fiscal_year}"
    return f"FY{fiscal_year}{fp}"


def _capture_curated_kb_fingerprint(
    config: AppConfig, ticker: str
) -> tuple[str | None, str | None]:
    kb_path = config.curated_kb_dir / ticker / "knowledge.json"
    if not kb_path.is_file():
        return None, None
    try:
        doc = json.loads(kb_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, None
    if not isinstance(doc, dict):
        return None, None
    updated_at = str(doc["updated_at"]) if doc.get("updated_at") else None
    subset = {k: doc.get(k) for k in _KB_HASH_SECTIONS}
    canonical = json.dumps(subset, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return updated_at, hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def capture_context_snapshot(
    config: AppConfig,
    *,
    scope: str,
    target_id: str,
    effective_date: str,
    is_backfilled: bool = False,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Capture a strictly Point-in-Time objective context snapshot.

    Invariants:
    - Financial period lookups filter STRICTLY by `filing_date IS NOT NULL AND filing_date <= effective_date`
      (never by `period_end_date`).
    - When `is_backfilled=True`, current valuation ratios/percentiles, tracking tier, curated KB
      fingerprint, and evidence_links hash are strictly left as None to avoid today-to-past leakage.
    - Missing data is always stored as None, never fabricated as 0.
    """
    clk = ensure_clock(clock)
    snap = _empty_snapshot(format_utc_iso(clk.now_utc()))

    if not is_backfilled:
        snap["evidence_links_sha256"] = _sha256_file_if_exists(
            config.curated_kb_dir / "evidence_links.json"
        )

    if scope != "ticker":
        return snap

    price, price_date = _capture_raw_vault_price(config, target_id, effective_date)
    snap["price"] = price
    snap["price_date"] = price_date

    conn = _open_metrics_ro(config)
    if conn is not None:
        try:
            # Strict PoT: filter by public filing_date, NEVER period_end_date
            fp_row = conn.execute(
                """
                SELECT fiscal_year, fiscal_period, filing_date
                FROM financial_periods
                WHERE ticker = ? AND filing_date IS NOT NULL AND filing_date <= ?
                ORDER BY filing_date DESC, period_end_date DESC
                LIMIT 1
                """,
                (target_id, effective_date),
            ).fetchone()
            if fp_row is not None:
                snap["latest_fiscal_period"] = _format_fiscal_period(
                    fp_row["fiscal_year"], fp_row["fiscal_period"]
                )
                snap["latest_filing_date"] = str(fp_row["filing_date"])

            if not is_backfilled:
                col_sql = ", ".join(_VALUATION_COLS)
                vs_row = conn.execute(
                    f"""
                    SELECT snapshot_date, price, {col_sql}
                    FROM valuation_snapshots
                    WHERE ticker = ? AND snapshot_date <= ?
                    ORDER BY snapshot_date DESC
                    LIMIT 1
                    """,
                    (target_id, effective_date),
                ).fetchone()
                if vs_row is not None:
                    for col in _VALUATION_COLS:
                        snap[col] = vs_row[col]
                    vs_date = str(vs_row["snapshot_date"])
                    vs_price = vs_row["price"]
                    if vs_price is not None and (
                        snap["price_date"] is None or vs_date > str(snap["price_date"])
                    ):
                        snap["price"] = float(vs_price)
                        snap["price_date"] = vs_date
        finally:
            conn.close()

    if not is_backfilled:
        policy_file = config.curated_kb_dir / "tracking_policy.json"
        if policy_file.is_file():
            policy_doc = load_tracking_policy(config)
            entry = (policy_doc.get("tickers") or {}).get(target_id)
            if isinstance(entry, dict):
                snap["tracking_tier"] = entry.get("tier")
                snap["strike_zone_val_pctile"] = entry.get("strike_zone_val_pctile")

        kb_updated, kb_sha = _capture_curated_kb_fingerprint(config, target_id)
        snap["curated_kb_updated_at"] = kb_updated
        snap["curated_kb_sha256"] = kb_sha

    return snap


def extract_note_metadata(scope: str, content: str) -> dict[str, Any]:
    """Extract archetype, risk_traits, linked_themes, and embedded last_updated from Markdown."""
    text = content or ""
    last_updated: str | None = None
    m_upd = _LAST_UPDATED_RE.search(text)
    if m_upd:
        last_updated = m_upd.group(1).strip()

    if scope != "ticker":
        return {
            "archetype": None,
            "risk_traits": [],
            "linked_themes": [],
            "last_updated": last_updated,
        }

    archetype: str | None = None
    m_arch = _ARCHETYPE_RE.search(text)
    if m_arch and m_arch.group(1) != "待确认":
        archetype = m_arch.group(1)

    linked: set[str] = set()
    m_themes = _LINKED_THEMES_LINE_RE.search(text)
    if m_themes:
        linked.update(extract_theme_mentions(m_themes.group(1)))
    linked.update(extract_theme_mentions(text))

    traits: set[str] = set()
    m_traits = _RISK_TRAITS_LINE_RE.search(text)
    if m_traits:
        for tok in re.findall(r"[A-Za-z0-9_]+", m_traits.group(1)):
            low = tok.lower()
            if low in ALLOWED_RISK_TRAITS:
                traits.add(low)

    return {
        "archetype": archetype,
        "risk_traits": sorted(traits),
        "linked_themes": sorted(linked),
        "last_updated": last_updated,
    }
