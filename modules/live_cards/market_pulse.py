"""Deterministic cross-asset market pulse & MetricSourceResolver (RFC-015, L2, 0-LLM).

Reads strictly read-only from:
  - macro_series.sqlite (?mode=ro)
  - metrics.sqlite (?mode=ro)
  - 01_raw_vault/_macro/yahoo_v8/*.json (volume ratios)
  - 01_raw_vault/<TICKER>/market/quote_history_10y.json (momentum & volume ratios)
Never modifies databases, never guesses missing values (returns None).
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

from modules.core_store import AppConfig
from modules.logic_vcs import ClockProtocol, ensure_clock, format_utc_iso
from modules.macro_ingestor.schema import MACRO_DB_FILENAME

_SPREAD_SPLIT_RE = re.compile(r"-(?=(?:macro|ticker):)")

PULSE_CROSS_ASSET_IDS: tuple[str, ...] = (
    "index.ndx",
    "index.spx",
    "index.rut",
    "index.sox",
    "index.vix",
    "rates.ust_10y",
    "rates.ust_real_10y",
    "credit.us_hy_oas",
    "credit.us_ig_oas",
    "commodity.brent_spot",
    "commodity.gold_spot",
    "crypto.btc_usd",
)

PULSE_SECTOR_ETF_IDS: tuple[str, ...] = (
    "etf.spy",
    "etf.rsp",
    "etf.qqq",
    "etf.qqqe",
    "etf.iwm",
    "etf.xlk",
    "etf.smh",
    "etf.cibr",
    "etf.igv",
    "etf.xlp",
    "etf.hyg",
    "etf.tlt",
    "etf.iei",
)

MetricResolverFn = Callable[["PulseContext", str], dict[str, Any]]


def _open_ro(path: Path) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    uri = f"file:{quote(str(path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def _safe_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if num == num and abs(num) != float("inf") else None


def _pct_ret(cur: float | None, prev: float | None) -> float | None:
    if cur is None or prev is None or prev == 0:
        return None
    return (cur / prev) - 1.0


def _vol_ratio_from_bars(bars: list[dict[str, Any]]) -> float | None:
    if len(bars) < 25:
        return None
    recent = [float(b["volume"]) for b in bars[-5:] if _safe_float(b.get("volume")) and float(b["volume"]) > 0]
    base = [float(b["volume"]) for b in bars[-25:-5] if _safe_float(b.get("volume")) and float(b["volume"]) > 0]
    if not recent or not base:
        return None
    avg_r = sum(recent) / len(recent)
    avg_b = sum(base) / len(base)
    return (avg_r / avg_b) if avg_b > 0 else None


class PulseContext:
    """In-memory read-only snapshot cache shared across market_pulse & card evaluations."""

    def __init__(self, config: AppConfig, *, as_of_date: str) -> None:
        self.config = config
        self.as_of_date = as_of_date[:10]
        self._macro_stats: dict[str, dict[str, Any]] = {}
        self._macro_loaded: set[str] = set()
        self._ticker_stats: dict[str, dict[str, Any]] = {}
        self._tickers_loaded = False

    def _load_macro_raw_vol(self, canonical_id: str) -> float | None:
        raw_dir = self.config.raw_vault_dir / "_macro" / "yahoo_v8"
        if not raw_dir.is_dir():
            return None
        prefix = canonical_id.replace(".", "_") + "_"
        candidates = sorted(raw_dir.glob(f"{prefix}*.json"), reverse=True)
        for p in candidates:
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
                bars = [
                    b for b in (doc.get("daily_bars") or [])
                    if str(b.get("date") or "")[:10] <= self.as_of_date
                ]
                vr = _vol_ratio_from_bars(bars)
                if vr is not None:
                    return vr
            except (OSError, json.JSONDecodeError):
                continue
        return None

    def get_macro(self, canonical_id: str) -> dict[str, Any]:
        cid = canonical_id.strip().lower()
        if cid in self._macro_loaded:
            return self._macro_stats.get(cid) or {}
        self._macro_loaded.add(cid)
        db_path = self.config.metrics_db_dir / MACRO_DB_FILENAME
        conn = _open_ro(db_path)
        if conn is None:
            return {}
        try:
            rows = list(
                conn.execute(
                    """
                    SELECT obs_date, value
                    FROM (
                        SELECT obs_date, value,
                               ROW_NUMBER() OVER (
                                   PARTITION BY obs_date ORDER BY vintage_date DESC, ingested_at DESC
                               ) AS rn
                        FROM series_observations
                        WHERE canonical_id = ? AND obs_date <= ? AND vintage_date <= ?
                    )
                    WHERE rn = 1
                    ORDER BY obs_date DESC
                    LIMIT 25
                    """,
                    (cid, self.as_of_date, self.as_of_date),
                )
            )
        except sqlite3.Error:
            rows = []
        finally:
            conn.close()
        if not rows:
            return {}
        latest = _safe_float(rows[0]["value"])
        obs_date = str(rows[0]["obs_date"])
        v1 = _safe_float(rows[1]["value"]) if len(rows) > 1 else None
        v5 = _safe_float(rows[5]["value"]) if len(rows) > 5 else None
        v10 = _safe_float(rows[10]["value"]) if len(rows) > 10 else None
        v20 = _safe_float(rows[20]["value"]) if len(rows) > 20 else None
        stats = {
            "canonical_id": cid,
            "obs_date": obs_date,
            "latest": latest,
            "ret_1d": _pct_ret(latest, v1),
            "ret_5d": _pct_ret(latest, v5),
            "ret_10d": _pct_ret(latest, v10),
            "ret_20d": _pct_ret(latest, v20),
            "chg_5d": (latest - v5) if (latest is not None and v5 is not None) else None,
            "vol_ratio_5_20": self._load_macro_raw_vol(cid),
        }
        self._macro_stats[cid] = stats
        return stats

    def _ensure_tickers(self) -> None:
        if self._tickers_loaded:
            return
        self._tickers_loaded = True
        conn = _open_ro(self.config.metrics_db_path)
        vals: dict[str, dict[str, Any]] = {}
        fins: dict[str, dict[str, Any]] = {}
        names: dict[str, tuple[str, str]] = {}
        if conn is not None:
            try:
                for r in conn.execute("SELECT ticker, company_name, archetype FROM companies"):
                    names[str(r["ticker"])] = (str(r["company_name"] or ""), str(r["archetype"] or ""))
                for r in conn.execute(
                    """
                    SELECT ticker, snapshot_date, price, ev_sales, ev_sales_hist_percentile,
                           ev_ebitda, ev_ebitda_hist_percentile, fcf_yield_ex_sbc, net_buyback_yield
                    FROM valuation_snapshots
                    WHERE snapshot_date <= ?
                    ORDER BY ticker, snapshot_date DESC, id DESC
                    """,
                    (self.as_of_date,),
                ):
                    t = str(r["ticker"])
                    if t not in vals:
                        vals[t] = dict(r)
                for r in conn.execute(
                    """
                    SELECT ticker, period_end_date, filing_date, roic, net_debt_to_ebitda, sbc_to_revenue
                    FROM financial_periods
                    WHERE filing_date <= ?
                    ORDER BY ticker, period_end_date DESC, id DESC
                    """,
                    (self.as_of_date,),
                ):
                    t = str(r["ticker"])
                    if t not in fins:
                        fins[t] = dict(r)
            except sqlite3.Error:
                pass
            finally:
                conn.close()

        for t in sorted(set(names) | set(vals) | set(fins)):
            v = vals.get(t) or {}
            f = fins.get(t) or {}
            cname, arch = names.get(t, ("", ""))
            entry: dict[str, Any] = {
                "ticker": t,
                "company_name": cname,
                "archetype": arch,
                "obs_date": v.get("snapshot_date"),
                "latest_filing_date": f.get("filing_date"),
                "price": _safe_float(v.get("price")),
                "ret_1d": None,
                "ret_5d": None,
                "ret_10d": None,
                "ret_20d": None,
                "vol_ratio_5_20": None,
                "vs_ma20": None,
                "vs_52h": None,
                "ev_sales": _safe_float(v.get("ev_sales")),
                "ev_sales_pctile": _safe_float(v.get("ev_sales_hist_percentile")),
                "ev_ebitda": _safe_float(v.get("ev_ebitda")),
                "ev_ebitda_pctile": _safe_float(v.get("ev_ebitda_hist_percentile")),
                "fcf_yield_ex_sbc": _safe_float(v.get("fcf_yield_ex_sbc")),
                "net_buyback_yield": _safe_float(v.get("net_buyback_yield")),
                "roic": _safe_float(f.get("roic")),
                "net_debt_to_ebitda": _safe_float(f.get("net_debt_to_ebitda")),
                "sbc_to_revenue": _safe_float(f.get("sbc_to_revenue")),
            }
            qpath = self.config.raw_vault_dir / t / "market" / "quote_history_10y.json"
            if qpath.is_file():
                try:
                    bars = [
                        b for b in (json.loads(qpath.read_text(encoding="utf-8")).get("daily_bars") or [])
                        if str(b.get("date") or "")[:10] <= self.as_of_date and _safe_float(b.get("close")) is not None
                    ]
                    if bars:
                        c0 = float(bars[-1]["close"])
                        if entry["price"] is None:
                            entry["price"] = c0
                            entry["obs_date"] = str(bars[-1].get("date") or entry["obs_date"])[:10]
                        entry["bar_date"] = str(bars[-1].get("date") or "")[:10]
                        if len(bars) > 1:
                            entry["ret_1d"] = _pct_ret(c0, float(bars[-2]["close"]))
                        if len(bars) > 5:
                            entry["ret_5d"] = _pct_ret(c0, float(bars[-6]["close"]))
                        if len(bars) > 10:
                            entry["ret_10d"] = _pct_ret(c0, float(bars[-11]["close"]))
                        if len(bars) > 20:
                            entry["ret_20d"] = _pct_ret(c0, float(bars[-21]["close"]))
                            ma20 = sum(float(b["close"]) for b in bars[-20:]) / 20.0
                            entry["vs_ma20"] = _pct_ret(c0, ma20)
                        highs = [float(b["high"]) for b in bars[-min(252, len(bars)):] if _safe_float(b.get("high"))]
                        if highs:
                            entry["vs_52h"] = _pct_ret(c0, max(highs))
                        entry["vol_ratio_5_20"] = _vol_ratio_from_bars(bars)
                except (OSError, json.JSONDecodeError):
                    pass
            self._ticker_stats[t] = entry

    def get_ticker(self, ticker: str) -> dict[str, Any]:
        self._ensure_tickers()
        return self._ticker_stats.get(ticker.strip().upper()) or {}

    def all_tickers(self) -> list[dict[str, Any]]:
        self._ensure_tickers()
        return list(self._ticker_stats.values())


def _resolve_macro(ctx: PulseContext, body: str) -> dict[str, Any]:
    parts = body.split(":")
    cid = parts[0].strip().lower()
    field = parts[1].strip().lower() if len(parts) > 1 and parts[1].strip() else "latest"
    stats = ctx.get_macro(cid)
    return {
        "value": stats.get(field) if stats else None,
        "obs_date": stats.get("obs_date") if stats else None,
        "windows": {
            "1d": stats.get("ret_1d"),
            "5d": stats.get("ret_5d"),
            "10d": stats.get("ret_10d"),
            "20d": stats.get("ret_20d"),
            "vol_ratio_5_20": stats.get("vol_ratio_5_20"),
        } if stats else {},
    }


def _resolve_ticker(ctx: PulseContext, body: str) -> dict[str, Any]:
    parts = body.split(":")
    sym = parts[0].strip().upper()
    field = parts[1].strip().lower() if len(parts) > 1 and parts[1].strip() else "price"
    stats = ctx.get_ticker(sym)
    return {
        "value": stats.get(field) if stats else None,
        "obs_date": stats.get("obs_date") if stats else None,
        "windows": {
            "1d": stats.get("ret_1d"),
            "5d": stats.get("ret_5d"),
            "10d": stats.get("ret_10d"),
            "20d": stats.get("ret_20d"),
            "vol_ratio_5_20": stats.get("vol_ratio_5_20"),
        } if stats else {},
    }


def _resolve_spread(ctx: PulseContext, body: str) -> dict[str, Any]:
    parts = _SPREAD_SPLIT_RE.split(body, maxsplit=1)
    if len(parts) != 2:
        return {"value": None, "obs_date": None, "windows": {}}
    left = resolve_metric_ref(ctx, parts[0])
    right = resolve_metric_ref(ctx, parts[1])
    lv, rv = left.get("value"), right.get("value")
    val = (lv - rv) if (lv is not None and rv is not None) else None
    obs = min(filter(None, [left.get("obs_date"), right.get("obs_date")]), default=None)
    return {"value": val, "obs_date": obs, "windows": {}}


METRIC_RESOLVERS: dict[str, MetricResolverFn] = {
    "macro": _resolve_macro,
    "ticker": _resolve_ticker,
    "spread": _resolve_spread,
}


def resolve_metric_ref(ctx: PulseContext, ref: str) -> dict[str, Any]:
    """Dispatch a declarative metric reference through the registered resolver table."""
    text = str(ref or "").strip()
    if ":" not in text:
        return {"value": None, "obs_date": None, "windows": {}}
    prefix, body = text.split(":", 1)
    resolver = METRIC_RESOLVERS.get(prefix.lower())
    if resolver is None:
        return {"value": None, "obs_date": None, "windows": {}}
    return resolver(ctx, body)


def _round_opt(val: float | None, digits: int = 4) -> float | None:
    return round(val, digits) if val is not None else None


def _fragility_flags(row: dict[str, Any]) -> list[str]:
    flags: list[str] = []
    if row.get("ev_sales_pctile") is not None and row["ev_sales_pctile"] >= 0.85:
        flags.append("high_ev_sales_pctile")
    if row.get("fcf_yield_ex_sbc") is not None and row["fcf_yield_ex_sbc"] < 0.01:
        flags.append("weak_or_neg_real_fcf")
    if row.get("net_buyback_yield") is not None and row["net_buyback_yield"] < -0.03:
        flags.append("heavy_dilution")
    if row.get("net_debt_to_ebitda") is not None and row["net_debt_to_ebitda"] > 2.0:
        flags.append("elevated_leverage")
    if row.get("vs_ma20") is not None and row["vs_ma20"] > 0.10:
        flags.append("stretched_above_ma20")
    if row.get("vol_ratio_5_20") is not None and row["vol_ratio_5_20"] < 0.90:
        flags.append("thin_volume_rally")
    return flags


def build_market_pulse(
    config: AppConfig,
    *,
    clock: ClockProtocol | None = None,
    as_of_date: str | None = None,
) -> dict[str, Any]:
    """Build deterministic cross-asset market structure & fragility snapshot (0-LLM)."""
    clk = ensure_clock(clock)
    as_of = (as_of_date or clk.as_of_date())[:10]
    ctx = PulseContext(config, as_of_date=as_of)

    cross_assets = []
    for cid in PULSE_CROSS_ASSET_IDS:
        st = ctx.get_macro(cid)
        if st:
            cross_assets.append({
                "canonical_id": cid,
                "obs_date": st["obs_date"],
                "latest": _round_opt(st["latest"], 4),
                "ret_1d": _round_opt(st["ret_1d"], 4),
                "ret_5d": _round_opt(st["ret_5d"], 4),
                "ret_20d": _round_opt(st["ret_20d"], 4),
                "chg_5d": _round_opt(st["chg_5d"], 4),
                "vol_ratio_5_20": _round_opt(st["vol_ratio_5_20"], 2),
            })

    spy = ctx.get_macro("etf.spy")
    rsp = ctx.get_macro("etf.rsp")
    qqq = ctx.get_macro("etf.qqq")
    qqqe = ctx.get_macro("etf.qqqe")
    sectors = []
    for cid in PULSE_SECTOR_ETF_IDS:
        st = ctx.get_macro(cid)
        if st:
            rel_5d = (st["ret_5d"] - spy["ret_5d"]) if (st["ret_5d"] is not None and spy.get("ret_5d") is not None) else None
            rel_20d = (st["ret_20d"] - spy["ret_20d"]) if (st["ret_20d"] is not None and spy.get("ret_20d") is not None) else None
            sectors.append({
                "canonical_id": cid,
                "obs_date": st["obs_date"],
                "latest": _round_opt(st["latest"], 2),
                "ret_1d": _round_opt(st["ret_1d"], 4),
                "ret_5d": _round_opt(st["ret_5d"], 4),
                "ret_20d": _round_opt(st["ret_20d"], 4),
                "rel_spy_5d": _round_opt(rel_5d, 4),
                "rel_spy_20d": _round_opt(rel_20d, 4),
                "vol_ratio_5_20": _round_opt(st["vol_ratio_5_20"], 2),
            })
    sectors.sort(key=lambda r: (r["ret_5d"] if r["ret_5d"] is not None else -999.0), reverse=True)

    breadth = {
        "spy_minus_rsp_5d": _round_opt(
            (spy["ret_5d"] - rsp["ret_5d"]) if (spy.get("ret_5d") is not None and rsp.get("ret_5d") is not None) else None, 4
        ),
        "spy_minus_rsp_20d": _round_opt(
            (spy["ret_20d"] - rsp["ret_20d"]) if (spy.get("ret_20d") is not None and rsp.get("ret_20d") is not None) else None, 4
        ),
        "qqq_minus_qqqe_5d": _round_opt(
            (qqq["ret_5d"] - qqqe["ret_5d"]) if (qqq.get("ret_5d") is not None and qqqe.get("ret_5d") is not None) else None, 4
        ),
        "qqq_minus_qqqe_20d": _round_opt(
            (qqq["ret_20d"] - qqqe["ret_20d"]) if (qqq.get("ret_20d") is not None and qqqe.get("ret_20d") is not None) else None, 4
        ),
    }

    ndx_st = ctx.get_macro("index.ndx")
    ticker_board = []
    thin_vol_count = 0
    priced_count = 0
    for t in ctx.all_tickers():
        flags = _fragility_flags(t)
        if t.get("vol_ratio_5_20") is not None:
            priced_count += 1
            if t["vol_ratio_5_20"] < 0.90:
                thin_vol_count += 1
        rel_ndx_10d = (
            t["ret_10d"] - ndx_st["ret_10d"]
            if (t.get("ret_10d") is not None and ndx_st.get("ret_10d") is not None)
            else None
        )
        ticker_board.append({
            "ticker": t["ticker"],
            "archetype": t["archetype"],
            "obs_date": t["obs_date"],
            "price": _round_opt(t["price"], 2),
            "ret_5d": _round_opt(t["ret_5d"], 4),
            "ret_10d": _round_opt(t["ret_10d"], 4),
            "ret_20d": _round_opt(t["ret_20d"], 4),
            "rel_ndx_10d": _round_opt(rel_ndx_10d, 4),
            "vol_ratio_5_20": _round_opt(t["vol_ratio_5_20"], 2),
            "vs_ma20": _round_opt(t["vs_ma20"], 4),
            "vs_52h": _round_opt(t["vs_52h"], 4),
            "ev_sales_pctile": _round_opt(t["ev_sales_pctile"], 2),
            "ev_ebitda_pctile": _round_opt(t["ev_ebitda_pctile"], 2),
            "fcf_yield_ex_sbc": _round_opt(t["fcf_yield_ex_sbc"], 4),
            "net_buyback_yield": _round_opt(t["net_buyback_yield"], 4),
            "roic": _round_opt(t["roic"], 4),
            "net_debt_to_ebitda": _round_opt(t["net_debt_to_ebitda"], 2),
            "fragility_flags": flags,
            "fragility_count": len(flags),
        })
    ticker_board.sort(key=lambda r: (r["fragility_count"], r["ret_10d"] if r["ret_10d"] is not None else -999.0), reverse=True)

    return {
        "as_of_date": as_of,
        "generated_at": format_utc_iso(clk.wall_now_utc()),
        "disclaimer": "Pure objective market structure snapshot; no trading advice.",
        "cross_assets": cross_assets,
        "breadth": breadth,
        "sector_rotation": sectors,
        "volume_regime": {
            "thin_volume_tickers": thin_vol_count,
            "priced_tickers": priced_count,
            "is_thin_tape": bool(priced_count >= 5 and (thin_vol_count / priced_count) >= 0.65),
        },
        "ticker_board": ticker_board,
    }
