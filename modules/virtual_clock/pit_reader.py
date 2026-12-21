"""L0 strict Point-in-Time read-only views (zero LLM, zero 04_owner_notes/ access).

All visibility filters enforce public availability dates:
  - financial_periods: filing_date IS NOT NULL AND filing_date <= as_of (NEVER period_end_date!)
  - insider_trades:    filing_date IS NOT NULL AND filing_date <= as_of
  - daily market bars: date <= as_of
  - event_inbox.jsonl: published_at <= as_of
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import quote

from modules.core_store import AppConfig, validate_ticker

from .clock import ClockProtocol, ensure_research_clock

POT_RULES: dict[str, str] = {
    "financial_periods": "filing_date IS NOT NULL AND filing_date <= as_of",
    "insider_trades": "filing_date IS NOT NULL AND filing_date <= as_of",
    "market_bars": "date <= as_of",
    "event_inbox": "published_at <= as_of",
}


def _open_ro_sqlite(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file():
        return None
    wal_path = db_path.with_name(db_path.name + "-wal")
    has_active_wal = wal_path.is_file() and wal_path.stat().st_size > 0
    params = "mode=ro" if has_active_wal else "mode=ro&immutable=1"
    uri = f"file:{quote(str(db_path.resolve()))}?{params}"
    conn = sqlite3.connect(uri, uri=True, timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn


def _resolve_as_of(as_of: str | None, clock: ClockProtocol | None) -> str:
    if as_of and as_of.strip():
        return as_of.strip()[:10]
    return ensure_research_clock(clock).as_of_date()


def read_financial_periods_pit(
    config: AppConfig,
    ticker: str,
    *,
    as_of: str | None = None,
    clock: ClockProtocol | None = None,
    period_type: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Read disclosed financial_periods strictly with filing_date IS NOT NULL AND filing_date <= as_of."""
    norm_t = validate_ticker(ticker)
    cutoff = _resolve_as_of(as_of, clock)
    conn = _open_ro_sqlite(config.metrics_db_path)
    if conn is None:
        return {"ticker": norm_t, "as_of": cutoff, "rows": [], "excluded_missing_filing_date": 0, "excluded_future_filed": 0}
    try:
        missing_row = conn.execute(
            "SELECT COUNT(*) FROM financial_periods WHERE ticker = ? AND filing_date IS NULL",
            (norm_t,),
        ).fetchone()
        future_row = conn.execute(
            "SELECT COUNT(*) FROM financial_periods WHERE ticker = ? AND filing_date IS NOT NULL AND filing_date > ?",
            (norm_t, cutoff),
        ).fetchone()
        clauses = ["ticker = ?", "filing_date IS NOT NULL", "filing_date <= ?"]
        params: list[Any] = [norm_t, cutoff]
        if period_type:
            clauses.append("period_type = ?")
            params.append(period_type.strip().lower())
        limit_sql = f" LIMIT {int(limit)}" if limit is not None else ""
        rows = conn.execute(
            f"SELECT * FROM financial_periods WHERE {' AND '.join(clauses)} "
            f"ORDER BY filing_date DESC, period_end_date DESC{limit_sql}",
            params,
        ).fetchall()
        return {
            "ticker": norm_t,
            "as_of": cutoff,
            "rows": [dict(r) for r in rows],
            "excluded_missing_filing_date": int(missing_row[0]) if missing_row else 0,
            "excluded_future_filed": int(future_row[0]) if future_row else 0,
        }
    finally:
        conn.close()


def read_latest_financial_period_pit(
    config: AppConfig,
    ticker: str,
    *,
    as_of: str | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any] | None:
    res = read_financial_periods_pit(config, ticker, as_of=as_of, clock=clock, limit=1)
    return res["rows"][0] if res["rows"] else None


def read_insider_trades_pit(
    config: AppConfig,
    ticker: str,
    *,
    as_of: str | None = None,
    clock: ClockProtocol | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Read disclosed insider_trades strictly with filing_date IS NOT NULL AND filing_date <= as_of."""
    norm_t = validate_ticker(ticker)
    cutoff = _resolve_as_of(as_of, clock)
    conn = _open_ro_sqlite(config.metrics_db_path)
    if conn is None:
        return {"ticker": norm_t, "as_of": cutoff, "rows": [], "excluded_missing_filing_date": 0, "excluded_future_filed": 0}
    try:
        missing_row = conn.execute(
            "SELECT COUNT(*) FROM insider_trades WHERE ticker = ? AND filing_date IS NULL",
            (norm_t,),
        ).fetchone()
        future_row = conn.execute(
            "SELECT COUNT(*) FROM insider_trades WHERE ticker = ? AND filing_date IS NOT NULL AND filing_date > ?",
            (norm_t, cutoff),
        ).fetchone()
        limit_sql = f" LIMIT {int(limit)}" if limit is not None else ""
        rows = conn.execute(
            f"SELECT * FROM insider_trades WHERE ticker = ? AND filing_date IS NOT NULL AND filing_date <= ? "
            f"ORDER BY filing_date DESC, transaction_date DESC{limit_sql}",
            (norm_t, cutoff),
        ).fetchall()
        return {
            "ticker": norm_t,
            "as_of": cutoff,
            "rows": [dict(r) for r in rows],
            "excluded_missing_filing_date": int(missing_row[0]) if missing_row else 0,
            "excluded_future_filed": int(future_row[0]) if future_row else 0,
        }
    finally:
        conn.close()


def read_latest_price_pit(
    config: AppConfig,
    ticker: str,
    *,
    as_of: str | None = None,
    clock: ClockProtocol | None = None,
) -> tuple[float | None, str | None]:
    """Return latest (close_price, price_date) from raw vault daily_bars with date <= as_of."""
    norm_t = validate_ticker(ticker)
    cutoff = _resolve_as_of(as_of, clock)
    hist_path = config.raw_vault_dir / norm_t / "market" / "quote_history_10y.json"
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
        if not isinstance(b_date, str) or b_date > cutoff or b_close is None:
            continue
        try:
            close_f = float(b_close)
        except (TypeError, ValueError):
            continue
        if best_date is None or b_date > best_date:
            best_date = b_date
            best_close = close_f
    return best_close, best_date


def read_events_pit(
    config: AppConfig,
    ticker: str,
    *,
    as_of: str | None = None,
    clock: ClockProtocol | None = None,
    include_synthetic: bool = True,
) -> dict[str, Any]:
    """Read event_inbox.jsonl strictly with published_at[:10] <= as_of."""
    norm_t = validate_ticker(ticker)
    cutoff = _resolve_as_of(as_of, clock)
    inbox_path = config.curated_kb_dir / norm_t / "event_inbox.jsonl"
    if not inbox_path.is_file():
        return {"ticker": norm_t, "as_of": cutoff, "events": [], "excluded_future_events": 0}
    events: list[dict[str, Any]] = []
    excluded_future = 0
    for line in inbox_path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        pub_day = str(obj.get("published_at") or "")[:10]
        if not pub_day or pub_day > cutoff:
            excluded_future += 1
            continue
        if not include_synthetic and obj.get("source") == "synthetic_sim":
            continue
        events.append(obj)
    return {
        "ticker": norm_t,
        "as_of": cutoff,
        "events": events,
        "excluded_future_events": excluded_future,
    }
