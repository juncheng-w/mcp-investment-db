"""Excel 友好的审计 CSV 导出器（金额统一按 $M 百万美元输出，便于与美股 10-K 原表 1:1 核对）。"""

from __future__ import annotations

import csv
import sqlite3
from pathlib import Path
from typing import Any


def _to_m(val: float | None) -> str:
    """将美元原值转为百万美元（保留 2 位小数），缺失值输出空字符串。"""
    if val is None:
        return ""
    return f"{val / 1_000_000.0:.2f}"


def _to_pct(val: float | None) -> str:
    """将小数比率转为百分比数值（如 0.6123 -> 61.23%），缺失值输出空字符串。"""
    if val is None:
        return ""
    return f"{val * 100.0:.2f}%"


def _to_num(val: float | None, digits: int = 2) -> str:
    if val is None:
        return ""
    return f"{val:.{digits}f}"


def _to_shares(val: float | None) -> str:
    if val is None:
        return ""
    if abs(val - round(val)) < 1e-4:
        return f"{val:.0f}"
    return f"{val:.3f}".rstrip("0").rstrip(".")


def export_ticker_csvs(conn: sqlite3.Connection, exports_dir: Path, ticker: str) -> dict[str, str]:
    """为单家公司导出年度指标、季度指标与内部人交易三张 Excel 审计表（UTF-8-BOM）。"""
    exports_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, str] = {}

    for ptype in ("annual", "quarterly"):
        rows = conn.execute(
            """
            SELECT * FROM financial_periods
            WHERE ticker = ? AND period_type = ?
            ORDER BY period_end_date DESC
            """,
            (ticker, ptype),
        ).fetchall()

        out_path = exports_dir / f"{ticker}_{ptype}_metrics.csv"
        headers = [
            "ticker",
            "fiscal_year",
            "fiscal_period",
            "period_end_date",
            "filing_date",
            "currency",
            "source",
            "revenue_usd_m",
            "gross_profit_usd_m",
            "gross_margin_pct",
            "operating_income_usd_m",
            "operating_margin_pct",
            "ebitda_usd_m",
            "net_income_usd_m",
            "eps_diluted",
            "ocf_usd_m",
            "capex_usd_m",
            "sbc_usd_m",
            "fcf_standard_usd_m",
            "fcf_ex_sbc_usd_m",
            "sbc_to_revenue_pct",
            "da_usd_m",
            "capex_to_dep",
            "ocf_to_capex",
            "cash_and_st_inv_usd_m",
            "total_debt_usd_m",
            "net_debt_usd_m",
            "equity_usd_m",
            "tbv_usd_m",
            "roic_pct",
            "net_debt_to_ebitda",
            "interest_expense_usd_m",
            "interest_coverage",
            "inventory_usd_m",
            "accounts_receivable_usd_m",
            "accounts_payable_usd_m",
            "dio_days",
            "dso_days",
            "diluted_shares_m",
            "rpo_backlog_usd_m",
        ]
        with out_path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            for r in rows:
                writer.writerow(
                    [
                        r["ticker"],
                        r["fiscal_year"],
                        r["fiscal_period"],
                        r["period_end_date"],
                        r["filing_date"] or "",
                        r["currency"] or "USD",
                        r["source"],
                        _to_m(r["revenue"]),
                        _to_m(r["gross_profit"]),
                        _to_pct(r["gross_margin"]),
                        _to_m(r["operating_income"]),
                        _to_pct(r["operating_margin"]),
                        _to_m(r["ebitda"]),
                        _to_m(r["net_income"]),
                        _to_num(r["eps_diluted"], 2),
                        _to_m(r["ocf"]),
                        _to_m(r["capex"]),
                        _to_m(r["sbc"]),
                        _to_m(r["fcf_standard"]),
                        _to_m(r["fcf_ex_sbc"]),
                        _to_pct(r["sbc_to_revenue"]),
                        _to_m(r["depreciation_amortization"]),
                        _to_num(r["capex_to_dep"], 2),
                        _to_num(r["ocf_to_capex"], 2),
                        _to_m(r["cash_and_st_inv"]),
                        _to_m(r["total_debt"]),
                        _to_m(r["net_debt"]),
                        _to_m(r["shareholders_equity"]),
                        _to_m(r["tangible_book_value"]),
                        _to_pct(r["roic"]),
                        _to_num(r["net_debt_to_ebitda"], 2),
                        _to_m(r["interest_expense"]),
                        _to_num(r["interest_coverage"], 2),
                        _to_m(r["inventory"]),
                        _to_m(r["accounts_receivable"]),
                        _to_m(r["accounts_payable"]),
                        _to_num(r["dio"], 1),
                        _to_num(r["dso"], 1),
                        _to_m(r["diluted_shares"]),
                        _to_m(r["rpo_backlog"]),
                    ]
                )
        paths[f"{ptype}_csv"] = str(out_path)

    # 内部人交易流水 CSV
    insider_rows = conn.execute(
        """
        SELECT * FROM insider_trades
        WHERE ticker = ?
        ORDER BY COALESCE(transaction_date, filing_date) DESC, trade_uid ASC
        """,
        (ticker,),
    ).fetchall()
    insider_path = exports_dir / f"{ticker}_insider_trades.csv"
    with insider_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "ticker",
                "transaction_date",
                "filing_date",
                "insider_name",
                "insider_title",
                "transaction_type",
                "is_10b5_1",
                "shares",
                "price",
                "total_value_usd",
                "source_doc",
            ]
        )
        for r in insider_rows:
            flag = "" if r["is_10b5_1"] is None else ("Yes" if r["is_10b5_1"] == 1 else "No")
            writer.writerow(
                [
                    r["ticker"],
                    r["transaction_date"] or "",
                    r["filing_date"] or "",
                    r["insider_name"] or "",
                    r["insider_title"] or "",
                    r["transaction_type"] or "",
                    flag,
                    _to_shares(r["shares"]),
                    _to_num(r["price"], 2),
                    _to_num(r["total_value"], 2),
                    r["source_doc"] or "",
                ]
            )
    paths["insider_csv"] = str(insider_path)
    return paths


def export_summary_comparison_csv(
    conn: sqlite3.Connection, exports_dir: Path, tickers: list[str]
) -> str:
    """导出多公司横向对比总表（包含估值分位与最新关键年度指标）。"""
    exports_dir.mkdir(parents=True, exist_ok=True)
    out_path = exports_dir / "summary_comparison.csv"

    headers = [
        "ticker",
        "company_name",
        "archetype",
        "snapshot_date",
        "price_usd",
        "market_cap_usd_b",
        "ev_usd_b",
        "pe_ttm",
        "pb",
        "pb_hist_pctile",
        "ev_sales",
        "ev_sales_hist_pctile",
        "ev_ebitda",
        "ev_ebitda_hist_pctile",
        "ev_ebit",
        "fcf_yield_std_pct",
        "fcf_yield_ex_sbc_pct",
        "fcf_yield_ex_sbc_pctile",
        "net_buyback_yield_pct",
        "dividend_yield_pct",
        "history_years",
        "latest_fy",
        "fy_revenue_usd_m",
        "fy_gross_margin_pct",
        "fy_operating_margin_pct",
        "fy_roic_pct",
        "fy_fcf_standard_usd_m",
        "fy_fcf_ex_sbc_usd_m",
        "fy_capex_to_dep",
        "fy_dio_days",
        "fy_net_debt_to_ebitda",
        "fy_interest_coverage",
        "latest_rpo_usd_m",
    ]

    def _to_b(val: float | None) -> str:
        return "" if val is None else f"{val / 1_000_000_000.0:.2f}"

    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        for ticker in tickers:
            comp = conn.execute("SELECT * FROM companies WHERE ticker = ?", (ticker,)).fetchone()
            snap = conn.execute(
                """
                SELECT * FROM valuation_snapshots
                WHERE ticker = ? ORDER BY snapshot_date DESC LIMIT 1
                """,
                (ticker,),
            ).fetchone()
            ann = conn.execute(
                """
                SELECT * FROM financial_periods
                WHERE ticker = ? AND period_type = 'annual'
                ORDER BY period_end_date DESC LIMIT 1
                """,
                (ticker,),
            ).fetchone()
            # RPO 取最新一期（可能来自最新季报或年报）
            rpo_row = conn.execute(
                """
                SELECT rpo_backlog FROM financial_periods
                WHERE ticker = ? AND rpo_backlog IS NOT NULL
                ORDER BY period_end_date DESC LIMIT 1
                """,
                (ticker,),
            ).fetchone()

            def s(col: str) -> Any:
                return snap[col] if snap is not None else None

            def a(col: str) -> Any:
                return ann[col] if ann is not None else None

            writer.writerow(
                [
                    ticker,
                    comp["company_name"] if comp else "",
                    comp["archetype"] if comp else "",
                    s("snapshot_date") or "",
                    _to_num(s("price"), 2),
                    _to_b(s("market_cap")),
                    _to_b(s("enterprise_value")),
                    _to_num(s("pe_ttm"), 2),
                    _to_num(s("pb"), 2),
                    _to_pct(s("pb_hist_percentile")),
                    _to_num(s("ev_sales"), 2),
                    _to_pct(s("ev_sales_hist_percentile")),
                    _to_num(s("ev_ebitda"), 2),
                    _to_pct(s("ev_ebitda_hist_percentile")),
                    _to_num(s("ev_ebit"), 2),
                    _to_pct(s("fcf_yield_standard")),
                    _to_pct(s("fcf_yield_ex_sbc")),
                    _to_pct(s("fcf_yield_ex_sbc_hist_percentile")),
                    _to_pct(s("net_buyback_yield")),
                    _to_pct(s("dividend_yield")),
                    _to_num(s("history_years_used"), 0),
                    a("fiscal_year") or "",
                    _to_m(a("revenue")),
                    _to_pct(a("gross_margin")),
                    _to_pct(a("operating_margin")),
                    _to_pct(a("roic")),
                    _to_m(a("fcf_standard")),
                    _to_m(a("fcf_ex_sbc")),
                    _to_num(a("capex_to_dep"), 2),
                    _to_num(a("dio"), 1),
                    _to_num(a("net_debt_to_ebitda"), 2),
                    _to_num(a("interest_coverage"), 2),
                    _to_m(rpo_row["rpo_backlog"] if rpo_row else None),
                ]
            )
    return str(out_path)
