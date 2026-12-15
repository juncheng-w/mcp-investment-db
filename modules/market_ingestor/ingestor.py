"""免费行情落盘与手工电话会底稿登记流程。"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from modules.core_store import (
    AppConfig,
    atomic_write_text,
    finish_pipeline_run,
    get_logger,
    init_workspace,
    record_artifact,
    start_pipeline_run,
    validate_ticker,
)
from modules.core_store.logging_utils import utc_now_iso

from .client import MarketIngestError, YahooChartClient

ProgressCallback = Callable[[str, str], None]
_FISCAL_PERIOD_RE = re.compile(r"^FY\d{4}Q[1-4]$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ALLOWED_RANGES = frozenset({"1d", "5d", "1mo", "3mo", "6mo", "1y", "2y", "5y", "10y", "ytd", "max"})


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _atomic_write_text(path: Path, content: str) -> None:
    atomic_write_text(path, content)


def ingest_market_ticker(
    config: AppConfig,
    ticker: str,
    *,
    range_str: str = "10y",
    client: YahooChartClient | None = None,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    """拉取单家公司 10 年历史日线行情与最新快照写入 Layer 1 Raw Vault。"""
    logger = get_logger("market_ingestor")
    norm_ticker = validate_ticker(ticker)
    range_clean = str(range_str or "").strip()
    if range_clean not in ALLOWED_RANGES:
        raise MarketIngestError(
            f"不支持的行情区间 range_str={range_str!r}，允许值为: {', '.join(sorted(ALLOWED_RANGES))}"
        )
    range_str = range_clean
    init_workspace(config)

    if client is None:
        client = YahooChartClient()

    run_id = start_pipeline_run(config, "market_ingestor", ticker=norm_ticker)

    def emit(stage: str, msg: str) -> None:
        logger.info("[%s] %s: %s", norm_ticker, stage, msg)
        if progress_cb is not None:
            progress_cb(stage, msg)

    try:
        emit("yahoo_chart", f"拉取 {range_str} 历史日线行情与股息/拆股事件")
        url, raw_result = client.fetch_chart_raw(norm_ticker, range_str=range_str, interval="1d")
        fetched_at = utc_now_iso()
        history_doc, snapshot_doc = client.normalize_chart(norm_ticker, url, raw_result, fetched_at)

        ticker_vault = config.raw_vault_dir / norm_ticker
        hist_rel = f"market/quote_history_{range_str}.json"
        snap_rel = "market/snapshot_latest.json"

        _atomic_write_json(ticker_vault / hist_rel, history_doc)
        record_artifact(
            config,
            norm_ticker,
            {
                "artifact_id": f"yahoo_quote_history_{range_str}",
                "source": "yahoo_finance",
                "doc_type": "market_quote_history",
                "period_end_date": history_doc["last_date"],
                "source_url": url,
                "relative_path": hist_rel,
                "fetched_at": fetched_at,
                "status": "ok",
            },
        )

        _atomic_write_json(ticker_vault / snap_rel, snapshot_doc)
        record_artifact(
            config,
            norm_ticker,
            {
                "artifact_id": "yahoo_snapshot_latest",
                "source": "yahoo_finance",
                "doc_type": "market_snapshot",
                "period_end_date": snapshot_doc["snapshot_date"],
                "source_url": url,
                "relative_path": snap_rel,
                "fetched_at": fetched_at,
                "status": "ok",
            },
        )

        msg = (
            f"price={snapshot_doc['price']} ({snapshot_doc['snapshot_date']}), "
            f"days={history_doc['trading_days']} ({history_doc['first_date']}..{history_doc['last_date']})"
        )
        finish_pipeline_run(
            config,
            run_id,
            "success",
            records_written=2,
            message=msg,
        )
        emit("done", msg)
        return {
            "run_id": run_id,
            "ticker": norm_ticker,
            "status": "success",
            "price": snapshot_doc["price"],
            "snapshot_date": snapshot_doc["snapshot_date"],
            "currency": snapshot_doc["currency"],
            "first_date": history_doc["first_date"],
            "last_date": history_doc["last_date"],
            "trading_days": history_doc["trading_days"],
            "dividends_count": snapshot_doc["dividends_count"],
            "splits_count": snapshot_doc["splits_count"],
            "history_path": str(ticker_vault / hist_rel),
            "snapshot_path": str(ticker_vault / snap_rel),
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


def ingest_market_tickers(
    config: AppConfig,
    tickers: list[str],
    *,
    range_str: str = "10y",
    client: YahooChartClient | None = None,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    """批量拉取多家公司历史日线行情。"""
    if not tickers:
        raise MarketIngestError("tickers 列表不能为空")

    results: list[dict[str, Any]] = []
    issues: list[dict[str, str]] = []

    for raw_ticker in tickers:
        try:
            res = ingest_market_ticker(
                config,
                raw_ticker,
                range_str=range_str,
                client=client,
                progress_cb=progress_cb,
            )
            results.append(res)
        except Exception as exc:
            issues.append({"ticker": str(raw_ticker), "reason": f"{type(exc).__name__}: {exc}"})

    overall = "success"
    if issues and results:
        overall = "partial"
    elif issues and not results:
        overall = "failed"

    return {
        "overall_status": overall,
        "requested_count": len(tickers),
        "succeeded": results,
        "issues": issues,
    }


def register_manual_transcript(
    config: AppConfig,
    ticker: str,
    source_file: str | Path,
    *,
    fiscal_period: str,
    period_end_date: str | None = None,
    call_date: str | None = None,
    source_note: str | None = None,
) -> dict[str, Any]:
    """将 Owner 手工准备的电话会文本（.txt/.md）规范导入 Raw Vault 并登记 manifest。"""
    norm_ticker = validate_ticker(ticker)
    init_workspace(config)

    fp = fiscal_period.strip().upper()
    if not _FISCAL_PERIOD_RE.match(fp):
        raise MarketIngestError(
            f"fiscal_period 格式必须为 FY<年份>Q<季度>（如 FY2026Q2），当前为: {fiscal_period!r}"
        )
    if period_end_date is not None and not _DATE_RE.match(period_end_date):
        raise MarketIngestError(f"period_end_date 格式必须为 YYYY-MM-DD: {period_end_date!r}")
    if call_date is not None and not _DATE_RE.match(call_date):
        raise MarketIngestError(f"call_date 格式必须为 YYYY-MM-DD: {call_date!r}")

    src = Path(source_file).resolve()
    if not src.is_file():
        raise MarketIngestError(f"电话会源文件不存在: {src}")

    run_id = start_pipeline_run(config, "market_ingestor_manual", ticker=norm_ticker)
    try:
        try:
            raw_text = src.read_text(encoding="utf-8-sig").strip()
        except UnicodeDecodeError as exc:
            raise MarketIngestError(f"电话会源文件不是有效 UTF-8 编码 ({src}): {exc}") from exc
        if len(raw_text) < 20:
            raise MarketIngestError(f"电话会源文件内容过短（<20 字符），拒绝入库: {src}")

        ticker_vault = config.raw_vault_dir / norm_ticker
        rel_path = f"manual/{fp}_transcript.txt"
        target = ticker_vault / rel_path

        # 若源文件还没有审计头，自动补齐元数据头，方便 AI 引文溯源
        if not raw_text.startswith("=== MANUAL TRANSCRIPT METADATA ==="):
            header = "\n".join(
                [
                    "=== MANUAL TRANSCRIPT METADATA ===",
                    f"Ticker: {norm_ticker}",
                    f"FiscalPeriod: {fp}",
                    f"PeriodEndDate: {period_end_date or 'N/A'}",
                    f"CallDate: {call_date or 'N/A'}",
                    f"SourceNote: {source_note or src.name}",
                    "==================================",
                    "",
                ]
            )
            final_text = header + raw_text + "\n"
        else:
            final_text = raw_text + "\n"

        _atomic_write_text(target, final_text)
        artifact_id = f"manual_transcript_{fp}"
        record_artifact(
            config,
            norm_ticker,
            {
                "artifact_id": artifact_id,
                "source": "manual",
                "doc_type": "manual_transcript",
                "fiscal_period": fp,
                "period_end_date": period_end_date,
                "filing_date": call_date,
                "source_url": source_note or str(src.name),
                "relative_path": rel_path,
                "status": "ok",
            },
        )
        finish_pipeline_run(
            config,
            run_id,
            "success",
            records_written=1,
            message=f"manual_transcript={fp} ({len(final_text)} chars)",
        )
        return {
            "ticker": norm_ticker,
            "artifact_id": artifact_id,
            "fiscal_period": fp,
            "target_path": str(target),
            "char_count": len(final_text),
            "status": "ok",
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
        except Exception:
            pass
        raise
