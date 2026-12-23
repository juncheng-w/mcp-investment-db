"""Read-only metrics menu builder and source number extractor for logic_distiller."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import quote

from modules.core_store import AppConfig
from modules.logic_vcs.rules import FINANCIAL_PERIOD_METRICS, VALUATION_SNAPSHOT_METRICS

_MONEY_RE = re.compile(
    r"(?:\$\s?\d{1,3}(?:,\d{3})*(?:\.\d+)?\s?(?:[TBMK]|万亿|千亿|百亿|十亿|亿|万)|"
    r"\$\s?\d+(?:\.\d+)?\s?(?:[TBMK]|万亿|千亿|百亿|十亿|亿|万)?)"
)
_PCT_RE = re.compile(r"[+-]?\d+(?:\.\d+)?%")
_MULT_RE = re.compile(r"\b\d+(?:\.\d+)?x\b", re.IGNORECASE)
_DAYS_RE = re.compile(r"\b\d+(?:\.\d+)?\s*天")

_NOISE_NUMBERS: frozenset[str] = frozenset({"$0", "$1", "0%", "100%", "1x", "0x"})


def _open_metrics_ro(metrics_db_path: Path) -> sqlite3.Connection | None:
    if not metrics_db_path.is_file():
        return None
    uri = f"file:{quote(str(metrics_db_path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn


def _fmt_sample(col: str, val: Any) -> str:
    if isinstance(val, float):
        if any(k in col for k in ("margin", "roic", "yield", "pct", "to_revenue", "percentile")):
            return f"{val:.4f} ({val * 100:.2f}%)"
        if abs(val) >= 1e9:
            return f"{val:.0f} (${val / 1e9:.2f}B)"
        if abs(val) >= 1e6:
            return f"{val:.0f} (${val / 1e6:.1f}M)"
        return f"{val:.4g}"
    return str(val)


def build_metrics_menu(
    config: AppConfig,
    ticker: str | None,
    *,
    as_of: str,
) -> dict[str, Any]:
    """Query metrics.sqlite read-only (PoT) to expose ONLY non-NULL allowlisted metrics."""
    empty: dict[str, Any] = {
        "ticker": ticker,
        "as_of": as_of,
        "has_db_data": False,
        "quarterly": {"period_label": None, "period_end_date": None, "filing_date": None, "metrics": {}},
        "annual": {"period_label": None, "period_end_date": None, "filing_date": None, "metrics": {}},
        "valuation": {"snapshot_date": None, "metrics": {}},
        "next_quarter_min_end_date": None,
        "next_annual_min_end_date": None,
    }
    if not ticker:
        return empty
    conn = _open_metrics_ro(config.metrics_db_path)
    if conn is None:
        return empty
    try:
        q_row = conn.execute(
            "SELECT * FROM financial_periods "
            "WHERE ticker = ? AND period_type = 'quarterly' "
            "AND filing_date IS NOT NULL AND filing_date <= ? "
            "ORDER BY period_end_date DESC LIMIT 1",
            (ticker, as_of),
        ).fetchone()
        a_row = conn.execute(
            "SELECT * FROM financial_periods "
            "WHERE ticker = ? AND period_type = 'annual' "
            "AND filing_date IS NOT NULL AND filing_date <= ? "
            "ORDER BY period_end_date DESC LIMIT 1",
            (ticker, as_of),
        ).fetchone()
        v_row = conn.execute(
            "SELECT * FROM valuation_snapshots "
            "WHERE ticker = ? AND snapshot_date <= ? "
            "ORDER BY snapshot_date DESC LIMIT 1",
            (ticker, as_of),
        ).fetchone()
    finally:
        conn.close()

    if q_row is None and a_row is None and v_row is None:
        return empty

    def _pick(row: sqlite3.Row | None, allow: frozenset[str]) -> dict[str, Any]:
        if row is None:
            return {}
        keys = set(row.keys())
        return {k: row[k] for k in sorted(allow) if k in keys and row[k] is not None}

    q_metrics = _pick(q_row, FINANCIAL_PERIOD_METRICS)
    a_metrics = _pick(a_row, FINANCIAL_PERIOD_METRICS)
    v_metrics = _pick(v_row, VALUATION_SNAPSHOT_METRICS)

    def _bump_date(iso: str | None, days: int) -> str | None:
        if not iso:
            return None
        from datetime import date, timedelta

        try:
            return (date.fromisoformat(iso[:10]) + timedelta(days=days)).isoformat()
        except ValueError:
            return None

    q_end = str(q_row["period_end_date"]) if q_row else None
    a_end = str(a_row["period_end_date"]) if a_row else None
    return {
        "ticker": ticker,
        "as_of": as_of,
        "has_db_data": True,
        "quarterly": {
            "period_label": f"FY{q_row['fiscal_year']}{q_row['fiscal_period']}" if q_row else None,
            "period_end_date": q_end,
            "filing_date": str(q_row["filing_date"]) if q_row else None,
            "metrics": q_metrics,
        },
        "annual": {
            "period_label": f"FY{a_row['fiscal_year']}{a_row['fiscal_period']}" if a_row else None,
            "period_end_date": a_end,
            "filing_date": str(a_row["filing_date"]) if a_row else None,
            "metrics": a_metrics,
        },
        "valuation": {
            "snapshot_date": str(v_row["snapshot_date"]) if v_row else None,
            "metrics": v_metrics,
        },
        "next_quarter_min_end_date": _bump_date(q_end, 60),
        "next_annual_min_end_date": _bump_date(a_end, 300),
    }


def format_metrics_menu_text(menu: dict[str, Any]) -> str:
    """Render a compact text menu of available non-NULL DB metrics for LLM prompting."""
    if not menu.get("has_db_data"):
        return "（该标的在 metrics.sqlite 暂无已披露财务或估值数据：严禁创建 metric_rule，全部使用 filing_fact 或 event_watch。）"
    lines: list[str] = [f"标的 `{menu['ticker']}` 截至 `{menu['as_of']}` 的 metrics.sqlite 可用非 NULL 指标菜单："]
    q = menu["quarterly"]
    if q["period_label"]:
        items = ", ".join(f"{k}={_fmt_sample(k, v)}" for k, v in q["metrics"].items())
        lines.append(
            f"- financial_periods(quarterly) 最新={q['period_label']} (period_end={q['period_end_date']}, filing={q['filing_date']}): {items}"
        )
        lines.append(f"  * 未来下一季 forecast 的 min_period_end_date 必须 >= {menu['next_quarter_min_end_date']}（严格晚于 {q['period_end_date']}）")
    else:
        lines.append("- financial_periods(quarterly): 无数据（严禁使用 quarterly metric_rule！）")

    a = menu["annual"]
    if a["period_label"]:
        items = ", ".join(f"{k}={_fmt_sample(k, v)}" for k, v in a["metrics"].items())
        lines.append(
            f"- financial_periods(annual) 最新={a['period_label']} (period_end={a['period_end_date']}, filing={a['filing_date']}): {items}"
        )
        lines.append(f"  * 未来下一财年 forecast 的 min_period_end_date 必须 >= {menu['next_annual_min_end_date']}（严格晚于 {a['period_end_date']}）")
    else:
        lines.append("- financial_periods(annual): 无数据（严禁使用 annual metric_rule！）")

    v = menu["valuation"]
    if v["snapshot_date"]:
        items = ", ".join(f"{k}={_fmt_sample(k, v)}" for k, v in v["metrics"].items())
        lines.append(f"- valuation_snapshots 最新={v['snapshot_date']}: {items}")
    else:
        lines.append("- valuation_snapshots: 无数据（严禁使用 valuation_snapshots metric_rule！）")
    return "\n".join(lines)


def _normalize_token(raw: str) -> str:
    return re.sub(r"\s+", "", raw).replace(",", "")


def extract_key_numbers(text: str, *, limit: int = 40) -> list[str]:
    """Extract salient numeric tokens ($ amounts, %, multiples, days) for coverage auditing."""
    seen: set[str] = set()
    out: list[str] = []
    for pattern in (_MONEY_RE, _PCT_RE, _MULT_RE, _DAYS_RE):
        for m in pattern.finditer(text or ""):
            raw = m.group(0).strip()
            norm = _normalize_token(raw)
            if norm in _NOISE_NUMBERS or norm in seen:
                continue
            if raw.startswith("$") and len(norm) <= 2:
                continue
            seen.add(norm)
            out.append(raw)
            if len(out) >= limit:
                return out
    return out


def find_missing_numbers(source_numbers: list[str], distilled_blob: str) -> list[str]:
    """Check which salient source numeric anchors are absent from the distilled output."""
    hay = _normalize_token(distilled_blob).lower()
    missing: list[str] = []
    for tok in source_numbers:
        norm = _normalize_token(tok).lower()
        core = re.sub(r"[tbmk万亿千百十天%x$]", "", norm)
        if norm in hay or (len(core) >= 2 and core in hay):
            continue
        missing.append(tok)
    return missing
