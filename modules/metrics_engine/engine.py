"""metrics_engine 主调度层：读 Raw Vault -> 算全量指标 -> 写入 Metrics DB -> 导出审计 CSV。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from modules.core_store import (
    AppConfig,
    finish_pipeline_run,
    get_db_connection,
    get_logger,
    init_workspace,
    load_manifest,
    start_pipeline_run,
    upsert_company,
    validate_ticker,
)
from modules.core_store.logging_utils import utc_now_iso

from .calculator import compute_valuation_snapshot, enrich_financial_period
from .exporter import export_summary_comparison_csv, export_ticker_csvs
from .form4_parser import parse_form4_xml
from .xbrl_parser import parse_company_facts

ProgressCallback = Callable[[str, str], None]


class MetricsEngineError(RuntimeError):
    """硬指标计算引擎业务异常。"""


def _upsert_financial_period(conn: sqlite3.Connection, ticker: str, row: dict[str, Any], now: str) -> None:
    conn.execute(
        """
        INSERT INTO financial_periods (
            ticker, period_type, fiscal_year, fiscal_period, period_end_date, filing_date,
            currency, source,
            revenue, gross_profit, operating_income, ebitda, net_income, eps_diluted, interest_expense,
            ocf, capex, sbc, depreciation_amortization, fcf_standard, fcf_ex_sbc,
            cash_and_st_inv, total_debt, net_debt, shareholders_equity, tangible_book_value,
            inventory, accounts_receivable, accounts_payable, diluted_shares, rpo_backlog,
            gross_margin, operating_margin, roic, capex_to_dep, ocf_to_capex,
            dio, dso, net_debt_to_ebitda, interest_coverage, sbc_to_revenue, updated_at
        ) VALUES (
            ?, ?, ?, ?, ?, ?,
            'USD', ?,
            ?, ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?, ?
        )
        ON CONFLICT(ticker, period_type, period_end_date) DO UPDATE SET
            fiscal_year = excluded.fiscal_year,
            fiscal_period = excluded.fiscal_period,
            filing_date = excluded.filing_date,
            source = excluded.source,
            revenue = excluded.revenue,
            gross_profit = excluded.gross_profit,
            operating_income = excluded.operating_income,
            ebitda = excluded.ebitda,
            net_income = excluded.net_income,
            eps_diluted = excluded.eps_diluted,
            interest_expense = excluded.interest_expense,
            ocf = excluded.ocf,
            capex = excluded.capex,
            sbc = excluded.sbc,
            depreciation_amortization = excluded.depreciation_amortization,
            fcf_standard = excluded.fcf_standard,
            fcf_ex_sbc = excluded.fcf_ex_sbc,
            cash_and_st_inv = excluded.cash_and_st_inv,
            total_debt = excluded.total_debt,
            net_debt = excluded.net_debt,
            shareholders_equity = excluded.shareholders_equity,
            tangible_book_value = excluded.tangible_book_value,
            inventory = excluded.inventory,
            accounts_receivable = excluded.accounts_receivable,
            accounts_payable = excluded.accounts_payable,
            diluted_shares = excluded.diluted_shares,
            rpo_backlog = excluded.rpo_backlog,
            gross_margin = excluded.gross_margin,
            operating_margin = excluded.operating_margin,
            roic = excluded.roic,
            capex_to_dep = excluded.capex_to_dep,
            ocf_to_capex = excluded.ocf_to_capex,
            dio = excluded.dio,
            dso = excluded.dso,
            net_debt_to_ebitda = excluded.net_debt_to_ebitda,
            interest_coverage = excluded.interest_coverage,
            sbc_to_revenue = excluded.sbc_to_revenue,
            updated_at = excluded.updated_at
        """,
        (
            ticker,
            row["period_type"],
            row["fiscal_year"],
            row["fiscal_period"],
            row["period_end_date"],
            row.get("filing_date"),
            row["source"],
            row.get("revenue"),
            row.get("gross_profit"),
            row.get("operating_income"),
            row.get("ebitda"),
            row.get("net_income"),
            row.get("eps_diluted"),
            row.get("interest_expense"),
            row.get("ocf"),
            row.get("capex"),
            row.get("sbc"),
            row.get("depreciation_amortization"),
            row.get("fcf_standard"),
            row.get("fcf_ex_sbc"),
            row.get("cash_and_st_inv"),
            row.get("total_debt"),
            row.get("net_debt"),
            row.get("shareholders_equity"),
            row.get("tangible_book_value"),
            row.get("inventory"),
            row.get("accounts_receivable"),
            row.get("accounts_payable"),
            row.get("diluted_shares"),
            row.get("rpo_backlog"),
            row.get("gross_margin"),
            row.get("operating_margin"),
            row.get("roic"),
            row.get("capex_to_dep"),
            row.get("ocf_to_capex"),
            row.get("dio"),
            row.get("dso"),
            row.get("net_debt_to_ebitda"),
            row.get("interest_coverage"),
            row.get("sbc_to_revenue"),
            now,
        ),
    )


def _upsert_valuation_snapshot(conn: sqlite3.Connection, snap: dict[str, Any], now: str) -> None:
    conn.execute(
        """
        INSERT INTO valuation_snapshots (
            ticker, snapshot_date, price, market_cap, enterprise_value,
            pe_ttm, pb, ev_sales, ev_ebitda, ev_ebit,
            fcf_yield_standard, fcf_yield_ex_sbc, net_buyback_yield, dividend_yield,
            pb_hist_percentile, ev_sales_hist_percentile, ev_ebitda_hist_percentile,
            fcf_yield_ex_sbc_hist_percentile, history_years_used, source, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(ticker, snapshot_date) DO UPDATE SET
            price = excluded.price,
            market_cap = excluded.market_cap,
            enterprise_value = excluded.enterprise_value,
            pe_ttm = excluded.pe_ttm,
            pb = excluded.pb,
            ev_sales = excluded.ev_sales,
            ev_ebitda = excluded.ev_ebitda,
            ev_ebit = excluded.ev_ebit,
            fcf_yield_standard = excluded.fcf_yield_standard,
            fcf_yield_ex_sbc = excluded.fcf_yield_ex_sbc,
            net_buyback_yield = excluded.net_buyback_yield,
            dividend_yield = excluded.dividend_yield,
            pb_hist_percentile = excluded.pb_hist_percentile,
            ev_sales_hist_percentile = excluded.ev_sales_hist_percentile,
            ev_ebitda_hist_percentile = excluded.ev_ebitda_hist_percentile,
            fcf_yield_ex_sbc_hist_percentile = excluded.fcf_yield_ex_sbc_hist_percentile,
            history_years_used = excluded.history_years_used,
            source = excluded.source,
            updated_at = excluded.updated_at
        """,
        (
            snap["ticker"],
            snap["snapshot_date"],
            snap.get("price"),
            snap.get("market_cap"),
            snap.get("enterprise_value"),
            snap.get("pe_ttm"),
            snap.get("pb"),
            snap.get("ev_sales"),
            snap.get("ev_ebitda"),
            snap.get("ev_ebit"),
            snap.get("fcf_yield_standard"),
            snap.get("fcf_yield_ex_sbc"),
            snap.get("net_buyback_yield"),
            snap.get("dividend_yield"),
            snap.get("pb_hist_percentile"),
            snap.get("ev_sales_hist_percentile"),
            snap.get("ev_ebitda_hist_percentile"),
            snap.get("fcf_yield_ex_sbc_hist_percentile"),
            snap.get("history_years_used"),
            snap["source"],
            now,
        ),
    )


def _upsert_insider_trade(conn: sqlite3.Connection, trade: dict[str, Any], now: str) -> None:
    conn.execute(
        """
        INSERT INTO insider_trades (
            ticker, trade_uid, filing_date, transaction_date, insider_name, insider_title,
            transaction_type, is_10b5_1, shares, price, total_value, source, source_doc, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(ticker, trade_uid) DO UPDATE SET
            filing_date = excluded.filing_date,
            transaction_date = excluded.transaction_date,
            insider_name = excluded.insider_name,
            insider_title = excluded.insider_title,
            transaction_type = excluded.transaction_type,
            is_10b5_1 = excluded.is_10b5_1,
            shares = excluded.shares,
            price = excluded.price,
            total_value = excluded.total_value,
            source = excluded.source,
            source_doc = excluded.source_doc,
            updated_at = excluded.updated_at
        """,
        (
            trade["ticker"],
            trade["trade_uid"],
            trade.get("filing_date"),
            trade.get("transaction_date"),
            trade.get("insider_name"),
            trade.get("insider_title"),
            trade.get("transaction_type"),
            trade.get("is_10b5_1"),
            trade.get("shares"),
            trade.get("price"),
            trade.get("total_value"),
            trade["source"],
            trade.get("source_doc"),
            now,
        ),
    )


def compute_ticker_metrics(
    config: AppConfig,
    ticker: str,
    *,
    min_year: int = 2014,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    """从 Raw Vault 读取底稿，计算并写入单家公司的全部硬指标与导出 CSV。"""
    logger = get_logger("metrics_engine")
    norm_ticker = validate_ticker(ticker)
    init_workspace(config)

    run_id = start_pipeline_run(config, "metrics_engine", ticker=norm_ticker)

    def emit(stage: str, msg: str) -> None:
        logger.info("[%s] %s: %s", norm_ticker, stage, msg)
        if progress_cb is not None:
            progress_cb(stage, msg)

    try:
        ticker_vault = config.raw_vault_dir / norm_ticker
        manifest = load_manifest(config, norm_ticker)
        artifacts = [a for a in manifest["artifacts"] if a.get("status") == "ok"]
        if not artifacts:
            raise MetricsEngineError(
                f"Raw Vault 中找不到 {norm_ticker} 的有效底稿，请先运行 sec_ingestor 与 market_ingestor"
            )

        # 定位必需底稿：SEC companyfacts.json 主事实库（跳过 6-K XBRL 补充附件）
        facts_art = next(
            (
                a
                for a in artifacts
                if a["doc_type"] == "sec_company_facts"
                and (
                    a.get("artifact_id") == "sec_company_facts_latest"
                    or str(a.get("relative_path") or "").endswith("companyfacts.json")
                )
            ),
            None,
        )
        if facts_art is None:
            raise MetricsEngineError(f"{norm_ticker} 缺少 SEC companyfacts.json，请先运行 sec_ingestor")
        facts_path = ticker_vault / facts_art["relative_path"]
        if not facts_path.is_file():
            raise MetricsEngineError(f"SEC companyfacts 文件不存在: {facts_path}")

        emit("xbrl", f"解析 {facts_art['relative_path']} 财务账目")
        raw_annual, raw_quarterly = parse_company_facts(
            facts_path, ticker_vault=ticker_vault, min_year=min_year
        )
        if not raw_annual:
            raise MetricsEngineError(f"从 {facts_path} 未能解析出任何年度财务记录")

        annual_enriched = [enrich_financial_period(r) for r in raw_annual]
        quarterly_enriched = [enrich_financial_period(r) for r in raw_quarterly]

        # 解析 Form 4 内部人交易
        form4_arts = [a for a in artifacts if a["doc_type"] == "sec_form4"]
        insider_trades: list[dict[str, Any]] = []
        for art in form4_arts:
            xml_path = ticker_vault / art["relative_path"]
            if xml_path.is_file():
                insider_trades.extend(
                    parse_form4_xml(
                        xml_path,
                        ticker=norm_ticker,
                        filing_date=art.get("filing_date"),
                        source_doc=art["relative_path"],
                    )
                )
            else:
                logger.warning("[%s] manifest 登记的 Form 4 文件缺失: %s", norm_ticker, xml_path)

        # 读取行情快照与历史日线（若存在多个区间历史文件，取最新 fetched_at），计算估值快照与历史分位
        hist_arts = [a for a in artifacts if a["doc_type"] == "market_quote_history"]
        hist_art = (
            max(hist_arts, key=lambda a: str(a.get("fetched_at") or ""))
            if hist_arts
            else None
        )
        snap_art = next((a for a in artifacts if a["doc_type"] == "market_snapshot"), None)
        valuation_snap: dict[str, Any] | None = None
        if hist_art and snap_art:
            hist_path = ticker_vault / hist_art["relative_path"]
            snap_path = ticker_vault / snap_art["relative_path"]
            if hist_path.is_file() and snap_path.is_file():
                emit("valuation", "结合 10 年日线股价计算估值快照与历史周期分位")
                market_history = json.loads(hist_path.read_text(encoding="utf-8"))
                market_snapshot = json.loads(snap_path.read_text(encoding="utf-8"))
                cand_snap = compute_valuation_snapshot(
                    ticker=norm_ticker,
                    annual_rows=annual_enriched,
                    quarterly_rows=quarterly_enriched,
                    market_history=market_history,
                    market_snapshot=market_snapshot,
                )
                if cand_snap.get("snapshot_date"):
                    valuation_snap = cand_snap
                else:
                    logger.warning("[%s] 行情快照缺少 snapshot_date，跳过写入 valuation_snapshots", norm_ticker)
            else:
                logger.warning("[%s] manifest 登记的行情文件缺失 (%s / %s)", norm_ticker, hist_path, snap_path)

        # 写入 SQLite Metrics DB（确保外键 companies 记录存在，并清理本次重算不再产生的废弃期间/交易）
        now = utc_now_iso()
        conn = get_db_connection(config)
        try:
            upsert_company(conn, config, norm_ticker, cik=manifest.get("cik"))
            valid_periods = {
                (r["period_type"], r["period_end_date"])
                for r in (annual_enriched + quarterly_enriched)
            }
            existing_fp = conn.execute(
                "SELECT id, period_type, period_end_date, fiscal_year FROM financial_periods WHERE ticker = ?",
                (norm_ticker,),
            ).fetchall()
            stale_fp_ids = [
                r["id"]
                for r in existing_fp
                if r["fiscal_year"] >= min_year
                and (r["period_type"], r["period_end_date"]) not in valid_periods
            ]
            if stale_fp_ids:
                conn.executemany("DELETE FROM financial_periods WHERE id = ?", [(i,) for i in stale_fp_ids])

            for row in annual_enriched:
                _upsert_financial_period(conn, norm_ticker, row, now)
            for row in quarterly_enriched:
                _upsert_financial_period(conn, norm_ticker, row, now)
            if valuation_snap is not None:
                _upsert_valuation_snapshot(conn, valuation_snap, now)

            valid_uids = {t["trade_uid"] for t in insider_trades}
            existing_it = conn.execute(
                "SELECT id, trade_uid FROM insider_trades WHERE ticker = ?", (norm_ticker,)
            ).fetchall()
            stale_it_ids = [r["id"] for r in existing_it if r["trade_uid"] not in valid_uids]
            if stale_it_ids:
                conn.executemany("DELETE FROM insider_trades WHERE id = ?", [(i,) for i in stale_it_ids])

            for trade in insider_trades:
                _upsert_insider_trade(conn, trade, now)
            conn.commit()

            csv_paths = export_ticker_csvs(conn, config.metrics_exports_dir, norm_ticker)
        finally:
            conn.close()

        total_written = (
            len(annual_enriched)
            + len(quarterly_enriched)
            + len(insider_trades)
            + (1 if valuation_snap else 0)
        )
        msg = (
            f"annual={len(annual_enriched)}, quarterly={len(quarterly_enriched)}, "
            f"insider={len(insider_trades)}, valuation={'ok' if valuation_snap else 'skipped'}"
        )
        finish_pipeline_run(
            config, run_id, "success", records_written=total_written, message=msg
        )
        emit("done", msg)
        return {
            "run_id": run_id,
            "ticker": norm_ticker,
            "status": "success",
            "annual_periods": len(annual_enriched),
            "quarterly_periods": len(quarterly_enriched),
            "insider_trades": len(insider_trades),
            "latest_annual": annual_enriched[-1],
            "valuation_snapshot": valuation_snap,
            "exports": csv_paths,
        }
    except Exception as exc:
        try:
            finish_pipeline_run(
                config,
                run_id,
                "failed",
                records_written=0,
                message=f"{type(exc).__name__}: {exc}",
            )
        except Exception as fin_exc:
            logger.warning("[%s] 写入 failed pipeline_run 失败: %s", norm_ticker, fin_exc)
        raise


def compute_tickers_metrics(
    config: AppConfig,
    tickers: list[str],
    *,
    min_year: int = 2014,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    """批量计算多家公司硬指标并生成横向对比总表 summary_comparison.csv。"""
    if not tickers:
        raise MetricsEngineError("tickers 列表不能为空")

    results: list[dict[str, Any]] = []
    issues: list[dict[str, str]] = []
    ok_tickers: list[str] = []

    for raw_t in tickers:
        try:
            res = compute_ticker_metrics(config, raw_t, min_year=min_year, progress_cb=progress_cb)
            results.append(res)
            ok_tickers.append(res["ticker"])
        except Exception as exc:
            issues.append({"ticker": str(raw_t), "reason": f"{type(exc).__name__}: {exc}"})

    summary_csv: str | None = None
    if ok_tickers:
        conn = get_db_connection(config)
        try:
            all_db_tickers = [
                str(r["ticker"])
                for r in conn.execute("SELECT ticker FROM companies ORDER BY ticker").fetchall()
            ]
            summary_csv = export_summary_comparison_csv(
                conn, config.metrics_exports_dir, all_db_tickers or ok_tickers
            )
        finally:
            conn.close()

    overall = "success"
    if issues and results:
        overall = "partial"
    elif issues and not results:
        overall = "failed"

    return {
        "overall_status": overall,
        "requested_count": len(tickers),
        "succeeded": [
            {
                "ticker": r["ticker"],
                "annual_periods": r["annual_periods"],
                "quarterly_periods": r["quarterly_periods"],
                "insider_trades": r["insider_trades"],
                "valuation_snapshot": r["valuation_snapshot"],
                "exports": r["exports"],
            }
            for r in results
        ],
        "summary_comparison_csv": summary_csv,
        "issues": issues,
    }
