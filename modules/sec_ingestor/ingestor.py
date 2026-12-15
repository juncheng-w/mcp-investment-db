"""SEC EDGAR 主采集流程：将一手底稿落盘 Raw Vault 并登记 manifest 与审计日志。"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from modules.core_store import (
    AppConfig,
    atomic_write_bytes,
    atomic_write_text,
    finish_pipeline_run,
    get_db_connection,
    get_logger,
    init_workspace,
    load_manifest,
    record_artifact,
    start_pipeline_run,
    upsert_company,
    validate_ticker,
)

from .client import SecClient, SecIngestError
from .parser import extract_clean_text

# V1 默认抓取数量（兼顾历史周期覆盖与本地体积克制；外企 FPI 自动覆盖 20-F / 40-F / 6-K，美股本土公司 0 额外请求）
DEFAULT_FORM_LIMITS: dict[str, int] = {
    "10-K": 2,
    "20-F": 2,
    "40-F": 2,
    "10-Q": 4,
    "DEF 14A": 1,
    "8-K": 5,
    "6-K": 16,
    "4": 15,
}

# 注：20-F / 40-F / 6-K 在 manifest 中分别复用 sec_10k / sec_8k 契约类型，保持 core_store 零破坏且下游 L1 切片自动生效
FORM_TO_DOC_TYPE: dict[str, str] = {
    "10-K": "sec_10k",
    "20-F": "sec_10k",
    "40-F": "sec_10k",
    "10-Q": "sec_10q",
    "DEF 14A": "sec_def14a",
    "8-K": "sec_8k",
    "6-K": "sec_8k",
    "4": "sec_form4",
}

FORM_TO_SUBDIR: dict[str, str] = {
    "10-K": "10-K",
    "20-F": "20-F",
    "40-F": "40-F",
    "10-Q": "10-Q",
    "DEF 14A": "DEF14A",
    "8-K": "8-K",
    "6-K": "6-K",
    "4": "Form4",
}

ProgressCallback = Callable[[str, str], None]


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    atomic_write_bytes(path, payload)


def _atomic_write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _select_recent_filings(
    submissions: dict[str, Any], form_limits: dict[str, int]
) -> list[dict[str, Any]]:
    """从 SEC submissions.filings.recent 按表单类型挑出最新 N 份披露。"""
    recent = submissions.get("filings", {}).get("recent", {})
    forms = recent.get("form") or []
    accessions = recent.get("accessionNumber") or []
    filing_dates = recent.get("filingDate") or []
    report_dates = recent.get("reportDate") or []
    primary_docs = recent.get("primaryDocument") or []

    total = min(len(forms), len(accessions), len(filing_dates), len(primary_docs))
    counts: dict[str, int] = {form: 0 for form in form_limits}
    selected: list[dict[str, Any]] = []

    for i in range(total):
        form = str(forms[i]).strip()
        if form not in form_limits:
            continue
        limit = form_limits[form]
        if limit <= 0 or counts[form] >= limit:
            continue

        primary_doc = str(primary_docs[i] or "").strip()
        acc = str(accessions[i] or "").strip()
        fdate = str(filing_dates[i] or "").strip()
        rdate = str(report_dates[i] or "").strip() if i < len(report_dates) else ""
        if not primary_doc or not acc:
            continue

        selected.append(
            {
                "form": form,
                "accession_number": acc,
                "filing_date": fdate or None,
                "report_date": rdate or None,
                "primary_document": primary_doc,
            }
        )
        counts[form] += 1

    return selected


def ingest_ticker(
    config: AppConfig,
    ticker: str,
    *,
    form_limits: dict[str, int] | None = None,
    force: bool = False,
    client: SecClient | None = None,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    """采集单家美股公司的 SEC 一手数据写入 Layer 1 Raw Vault（返回结构化摘要，便于 CLI/UI 复用）。"""
    logger = get_logger("sec_ingestor")
    norm_ticker = validate_ticker(ticker)
    init_workspace(config)

    if client is None:
        config.require_credentials(["SEC_USER_AGENT"])
        assert config.sec_user_agent is not None
        client = SecClient(config.sec_user_agent)

    limits = dict(DEFAULT_FORM_LIMITS)
    if form_limits is not None:
        for k, v in form_limits.items():
            if k not in FORM_TO_DOC_TYPE:
                raise SecIngestError(
                    f"不支持的 SEC 表单类型: {k!r}，允许值为: {', '.join(sorted(FORM_TO_DOC_TYPE))}"
                )
            limits[k] = int(v)

    run_id = start_pipeline_run(config, "sec_ingestor", ticker=norm_ticker)
    downloaded = 0
    skipped = 0
    errors: list[dict[str, str]] = []

    def emit(stage: str, msg: str) -> None:
        logger.info("[%s] %s: %s", norm_ticker, stage, msg)
        if progress_cb is not None:
            progress_cb(stage, msg)

    try:
        # 1. 解析官方 CIK（兼容点号/连字符代码，如 BRK.B <-> BRK-B；未命中时强制刷新一次缓存）
        cache_path = config.raw_vault_dir / "_sec_cache" / "company_tickers.json"
        ticker_map = client.load_ticker_to_cik_map(cache_path, force_refresh=force)

        def _lookup_cik(tmap: dict[str, str], sym: str) -> str | None:
            return (
                tmap.get(sym)
                or tmap.get(sym.replace(".", "-"))
                or tmap.get(sym.replace("-", "."))
            )

        cik10 = _lookup_cik(ticker_map, norm_ticker)
        if not cik10 and not force:
            ticker_map = client.load_ticker_to_cik_map(cache_path, force_refresh=True)
            cik10 = _lookup_cik(ticker_map, norm_ticker)
        if not cik10:
            raise SecIngestError(f"SEC 官方公司名单中未找到股票代码: {norm_ticker}")

        ticker_vault = config.raw_vault_dir / norm_ticker
        existing_manifest = load_manifest(config, norm_ticker)
        existing_ok = {
            a["artifact_id"]: a
            for a in existing_manifest["artifacts"]
            if a.get("status") == "ok"
        }

        # 2. 拉取 submissions.json（始终刷新以获取最新公告索引）
        emit("submissions", f"拉取 CIK {cik10} 最新公告索引")
        sub_url, submissions = client.fetch_submissions(cik10)
        sub_rel = "sec/submissions.json"
        _atomic_write_json(ticker_vault / sub_rel, submissions)
        record_artifact(
            config,
            norm_ticker,
            {
                "artifact_id": "sec_submissions_latest",
                "source": "sec_edgar",
                "doc_type": "sec_submissions",
                "source_url": sub_url,
                "relative_path": sub_rel,
                "status": "ok",
            },
            cik=cik10,
        )
        downloaded += 1

        # 同步权威元数据到 companies 表（绝不覆盖已确认的 archetype）
        exchanges = submissions.get("exchanges") or []
        primary_exchange = next((str(e).strip() for e in exchanges if str(e or "").strip()), None)
        conn = get_db_connection(config)
        try:
            upsert_company(
                conn,
                config,
                norm_ticker,
                company_name=submissions.get("name") or None,
                cik=cik10,
                industry=submissions.get("sicDescription") or None,
                exchange=primary_exchange,
            )
        finally:
            conn.close()

        # 3. 拉取 companyfacts.json（全历史 XBRL 财务数字金矿）
        emit("companyfacts", f"拉取 CIK {cik10} 全历史 XBRL 财报事实")
        facts_url, facts = client.fetch_company_facts(cik10)
        facts_rel = "sec/companyfacts.json"
        _atomic_write_json(ticker_vault / facts_rel, facts)
        record_artifact(
            config,
            norm_ticker,
            {
                "artifact_id": "sec_company_facts_latest",
                "source": "sec_edgar",
                "doc_type": "sec_company_facts",
                "source_url": facts_url,
                "relative_path": facts_rel,
                "status": "ok",
            },
            cik=cik10,
        )
        downloaded += 1

        # 4. 拉取各类一手公告原文（10-K/10-Q/DEF 14A/8-K 清洗为可读 .txt；Form 4 保存原始 .xml）
        selected = _select_recent_filings(submissions, limits)
        emit("filings", f"匹配到 {len(selected)} 份目标披露文件，开始按幂等规则增量拉取")

        def _ingest_text_exhibit(
            *,
            ex_aid: str,
            ex_rel: str,
            ex_doc: str,
            doc_type_val: str,
            form_label: str,
            acc: str,
            fdate: str,
            rdate: str | None,
            filing_date_val: str | None,
            idx: int,
        ) -> None:
            nonlocal downloaded, skipped
            ex_target = ticker_vault / ex_rel
            if not force and ex_aid in existing_ok and ex_target.is_file():
                skipped += 1
                return
            ex_url = client.build_filing_url(cik10, acc, ex_doc, is_form4=False)
            emit("filings", f"[{idx}/{len(selected)}] 下载 {form_label} ({fdate}: {ex_doc})")
            try:
                ex_bytes = client.fetch_bytes(ex_url)
                if not ex_bytes.strip():
                    raise SecIngestError("SEC 返回空附件内容")
                ex_clean = extract_clean_text(
                    ex_bytes,
                    ticker=norm_ticker,
                    form=form_label,
                    filing_date=fdate,
                    report_date=rdate,
                    accession_number=acc,
                    source_url=ex_url,
                )
                _atomic_write_bytes(ex_target, ex_clean.encode("utf-8"))
                record_artifact(
                    config,
                    norm_ticker,
                    {
                        "artifact_id": ex_aid,
                        "source": "sec_edgar",
                        "doc_type": doc_type_val,
                        "period_end_date": rdate,
                        "filing_date": filing_date_val,
                        "source_url": ex_url,
                        "relative_path": ex_rel,
                        "status": "ok",
                    },
                    cik=cik10,
                )
                downloaded += 1
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
                errors.append({"artifact_id": ex_aid, "url": ex_url, "error": err_msg})
                logger.warning("[%s] %s 拉取失败 (%s): %s", norm_ticker, form_label, ex_aid, err_msg)
                record_artifact(
                    config,
                    norm_ticker,
                    {
                        "artifact_id": ex_aid,
                        "source": "sec_edgar",
                        "doc_type": doc_type_val,
                        "period_end_date": rdate,
                        "filing_date": filing_date_val,
                        "source_url": ex_url,
                        "relative_path": ex_rel,
                        "sha256": "0" * 64,
                        "status": "error",
                        "error_message": err_msg,
                    },
                    cik=cik10,
                    verify_file_exists=False,
                )

        for idx, item in enumerate(selected, start=1):
            form = item["form"]
            doc_type = FORM_TO_DOC_TYPE[form]
            subdir = FORM_TO_SUBDIR[form]
            acc = item["accession_number"]
            fdate = item["filing_date"] or "unknown-date"
            rdate = item["report_date"]
            is_form4 = form == "4"
            ext = "xml" if is_form4 else "txt"
            artifact_id = f"{doc_type}_{fdate}_{acc}"
            rel_path = f"sec/{subdir}/{fdate}_{acc}.{ext}"
            target_path = ticker_vault / rel_path
            primary_cached = not force and artifact_id in existing_ok and target_path.is_file()

            if primary_cached:
                skipped += 1
            else:
                doc_url = client.build_filing_url(
                    cik10, acc, item["primary_document"], is_form4=is_form4
                )
                emit("filings", f"[{idx}/{len(selected)}] 下载 {form} ({fdate})")
                try:
                    raw_bytes = client.fetch_bytes(doc_url)
                    if not raw_bytes.strip():
                        raise SecIngestError("SEC 返回空文档内容")

                    if is_form4:
                        _atomic_write_bytes(target_path, raw_bytes)
                    else:
                        clean_text = extract_clean_text(
                            raw_bytes,
                            ticker=norm_ticker,
                            form=form,
                            filing_date=fdate,
                            report_date=rdate,
                            accession_number=acc,
                            source_url=doc_url,
                        )
                        _atomic_write_bytes(target_path, clean_text.encode("utf-8"))

                    record_artifact(
                        config,
                        norm_ticker,
                        {
                            "artifact_id": artifact_id,
                            "source": "sec_edgar",
                            "doc_type": doc_type,
                            "period_end_date": rdate,
                            "filing_date": item["filing_date"],
                            "source_url": doc_url,
                            "relative_path": rel_path,
                            "status": "ok",
                        },
                        cik=cik10,
                    )
                    downloaded += 1
                except Exception as exc:
                    # 零静默失败：显式记录单文档失败状态并向汇总汇报
                    err_msg = f"{type(exc).__name__}: {exc}"
                    errors.append({"artifact_id": artifact_id, "url": doc_url, "error": err_msg})
                    logger.warning("[%s] 单个披露拉取失败 (%s): %s", norm_ticker, artifact_id, err_msg)
                    record_artifact(
                        config,
                        norm_ticker,
                        {
                            "artifact_id": artifact_id,
                            "source": "sec_edgar",
                            "doc_type": doc_type,
                            "period_end_date": rdate,
                            "filing_date": item["filing_date"],
                            "source_url": doc_url,
                            "relative_path": rel_path,
                            "sha256": "0" * 64,
                            "status": "error",
                            "error_message": err_msg,
                        },
                        cik=cik10,
                        verify_file_exists=False,
                    )

            # ADR-010 / ADR-013: 8-K 探测 Exhibit 99.1；外企 6-K 同时探测 EX-99.1~99.3（MD&A/中期财报）及 XBRL XML
            if form == "8-K":
                ex_aid = f"sec_8k_ex99_1_{fdate}_{acc}"
                ex_rel = f"sec/{subdir}/{fdate}_{acc}_ex99_1.txt"
                ex_target = ticker_vault / ex_rel
                if not force and ex_aid in existing_ok and ex_target.is_file():
                    skipped += 1
                else:
                    try:
                        ex_doc = client.find_exhibit_99_1(cik10, acc, item["primary_document"])
                    except Exception as exc:
                        err_msg = f"{type(exc).__name__}: {exc}"
                        errors.append({"artifact_id": ex_aid, "url": f"index:{acc}", "error": err_msg})
                        logger.warning("[%s] 8-K index.json 查询失败 (%s): %s", norm_ticker, acc, err_msg)
                        ex_doc = None
                    if ex_doc:
                        _ingest_text_exhibit(
                            ex_aid=ex_aid,
                            ex_rel=ex_rel,
                            ex_doc=ex_doc,
                            doc_type_val="sec_8k",
                            form_label="8-K EX-99.1",
                            acc=acc,
                            fdate=fdate,
                            rdate=rdate,
                            filing_date_val=item["filing_date"],
                            idx=idx,
                        )

            if form == "6-K":
                cached_supps = [
                    a
                    for aid, a in existing_ok.items()
                    if aid != artifact_id
                    and aid.startswith("sec_6k_")
                    and aid.endswith(f"_{acc}")
                    and (ticker_vault / a["relative_path"]).is_file()
                ]
                if primary_cached and cached_supps:
                    skipped += len(cached_supps)
                else:
                    try:
                        supps = client.find_6k_supplements(cik10, acc, item["primary_document"])
                    except Exception as exc:
                        err_msg = f"{type(exc).__name__}: {exc}"
                        errors.append({"artifact_id": f"sec_6k_index_{acc}", "url": f"index:{acc}", "error": err_msg})
                        logger.warning("[%s] 6-K index.json 查询失败 (%s): %s", norm_ticker, acc, err_msg)
                        supps = {"exhibits": [], "xbrl_xml": None}
                    for ex_tag, ex_doc in supps["exhibits"]:
                        slot_num = ex_tag.split("_")[-1]
                        _ingest_text_exhibit(
                            ex_aid=f"sec_6k_{ex_tag}_{fdate}_{acc}",
                            ex_rel=f"sec/{subdir}/{fdate}_{acc}_{ex_tag}.txt",
                            ex_doc=ex_doc,
                            doc_type_val="sec_8k",
                            form_label=f"6-K EX-99.{slot_num}",
                            acc=acc,
                            fdate=fdate,
                            rdate=rdate,
                            filing_date_val=item["filing_date"],
                            idx=idx,
                        )
                    xbrl_doc = supps.get("xbrl_xml")
                    if xbrl_doc:
                        xml_aid = f"sec_6k_xbrl_{fdate}_{acc}"
                        xml_rel = f"sec/{subdir}/{fdate}_{acc}_xbrl.xml"
                        xml_target = ticker_vault / xml_rel
                        if not force and xml_aid in existing_ok and xml_target.is_file():
                            skipped += 1
                        else:
                            xml_url = client.build_filing_url(cik10, acc, xbrl_doc, is_form4=False)
                            emit("filings", f"[{idx}/{len(selected)}] 下载 6-K XBRL ({fdate}: {xbrl_doc})")
                            try:
                                xml_bytes = client.fetch_bytes(xml_url)
                                if not xml_bytes.strip():
                                    raise SecIngestError("SEC 返回空 6-K XBRL 内容")
                                _atomic_write_bytes(xml_target, xml_bytes)
                                record_artifact(
                                    config,
                                    norm_ticker,
                                    {
                                        "artifact_id": xml_aid,
                                        "source": "sec_edgar",
                                        "doc_type": "sec_company_facts",
                                        "period_end_date": rdate,
                                        "filing_date": item["filing_date"],
                                        "source_url": xml_url,
                                        "relative_path": xml_rel,
                                        "status": "ok",
                                    },
                                    cik=cik10,
                                )
                                downloaded += 1
                            except Exception as exc:
                                err_msg = f"{type(exc).__name__}: {exc}"
                                errors.append({"artifact_id": xml_aid, "url": xml_url, "error": err_msg})
                                logger.warning("[%s] 6-K XBRL 拉取失败 (%s): %s", norm_ticker, xml_aid, err_msg)
                                record_artifact(
                                    config,
                                    norm_ticker,
                                    {
                                        "artifact_id": xml_aid,
                                        "source": "sec_edgar",
                                        "doc_type": "sec_company_facts",
                                        "period_end_date": rdate,
                                        "filing_date": item["filing_date"],
                                        "source_url": xml_url,
                                        "relative_path": xml_rel,
                                        "sha256": "0" * 64,
                                        "status": "error",
                                        "error_message": err_msg,
                                    },
                                    cik=cik10,
                                    verify_file_exists=False,
                                )

            # 加拿大 MJDS 40-F 正文通常仅为封面，实质 AIF / 财务报表 / MD&A 在 Exhibit 99.1–99.3
            if form == "40-F":
                cached_40f_ex = [
                    a
                    for aid, a in existing_ok.items()
                    if aid.startswith("sec_40f_ex")
                    and aid.endswith(f"_{acc}")
                    and (ticker_vault / a["relative_path"]).is_file()
                ]
                if primary_cached and cached_40f_ex:
                    skipped += len(cached_40f_ex)
                else:
                    try:
                        ex_list = client.find_40f_exhibits(
                            cik10, acc, item["primary_document"]
                        )
                    except Exception as exc:
                        err_msg = f"{type(exc).__name__}: {exc}"
                        errors.append({"artifact_id": f"sec_40f_index_{acc}", "url": f"index:{acc}", "error": err_msg})
                        logger.warning("[%s] 40-F index.json 查询失败 (%s): %s", norm_ticker, acc, err_msg)
                        ex_list = []
                    for ex_tag, ex_doc in ex_list:
                        _ingest_text_exhibit(
                            ex_aid=f"sec_40f_{ex_tag}_{fdate}_{acc}",
                            ex_rel=f"sec/{subdir}/{fdate}_{acc}_{ex_tag}.txt",
                            ex_doc=ex_doc,
                            doc_type_val="sec_10k",
                            form_label=f"40-F {ex_tag.upper()}",
                            acc=acc,
                            fdate=fdate,
                            rdate=rdate,
                            filing_date_val=item["filing_date"],
                            idx=idx,
                        )

        final_status = "partial" if errors else "success"
        summary_msg = f"downloaded={downloaded}, skipped={skipped}, errors={len(errors)}"
        finish_pipeline_run(
            config,
            run_id,
            final_status,
            records_written=downloaded,
            message=summary_msg,
        )
        return {
            "run_id": run_id,
            "ticker": norm_ticker,
            "cik": cik10,
            "company_name": submissions.get("name"),
            "status": final_status,
            "downloaded": downloaded,
            "skipped": skipped,
            "error_count": len(errors),
            "errors": errors,
            "vault_dir": str(ticker_vault),
            "manifest_path": str(ticker_vault / "manifest.json"),
        }

    except Exception as exc:
        try:
            finish_pipeline_run(
                config,
                run_id,
                "failed",
                records_written=downloaded,
                message=f"{type(exc).__name__}: {exc}",
            )
        except Exception as fin_exc:
            logger.warning("[%s] 写入 failed pipeline_run 失败: %s", norm_ticker, fin_exc)
        raise


def ingest_tickers(
    config: AppConfig,
    tickers: list[str],
    *,
    form_limits: dict[str, int] | None = None,
    force: bool = False,
    client: SecClient | None = None,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    """批量采集多家公司的 SEC 一手数据，单家失败不阻断其余公司，同时在总结果中显式汇报。"""
    if not tickers:
        raise SecIngestError("tickers 列表不能为空")

    results: list[dict[str, Any]] = []
    failed_tickers: list[dict[str, str]] = []

    for raw_ticker in tickers:
        try:
            res = ingest_ticker(
                config,
                raw_ticker,
                form_limits=form_limits,
                force=force,
                client=client,
                progress_cb=progress_cb,
            )
            results.append(res)
            if res["status"] != "success":
                failed_tickers.append(
                    {"ticker": res["ticker"], "reason": f"partial ({res['error_count']} doc errors)"}
                )
        except Exception as exc:
            failed_tickers.append({"ticker": str(raw_ticker), "reason": f"{type(exc).__name__}: {exc}"})

    overall = "success"
    if failed_tickers and results:
        overall = "partial"
    elif failed_tickers and not results:
        overall = "failed"

    return {
        "overall_status": overall,
        "requested_count": len(tickers),
        "succeeded_or_partial": results,
        "issues": failed_tickers,
    }
