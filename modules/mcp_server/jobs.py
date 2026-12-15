"""全局单并发异步任务队列：支持结构化进度百分比、历史耗时 ETA 预估、实时 LLM 开销统计与完成通知。"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import statistics
import threading
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from modules.core_store.logging_utils import get_logger, utc_now_iso
from modules.core_store.manifest import atomic_write_text
from modules.qualitative_curator.llm_client import (
    LlmResponse,
    observe_llm_responses,
    observe_llm_stream_progress,
    summarize_llm_responses,
)
from modules.qualitative_curator.locale import resolve_timezone
from modules.qualitative_curator.pricing import (
    calculate_usage_cost,
    record_cost_ledger_entry,
)

if TYPE_CHECKING:
    from .notifier import EmailNotifier

_CST_TZ = timezone(timedelta(hours=8))
_STEP_FRACTION_RE = re.compile(r"\[(\d+)/(\d+)\]")

# 冷启动经验耗时基线（仅在无同类型历史成功样本时使用）
_BASELINE_SECONDS_PER_TICKER = {
    "ingest_and_metrics": 20.0,
    "curate": 55.0,
    "briefing": 45.0,
    "tracking_cycle": 12.0,
}
_BASELINE_BASE_OVERHEAD = {
    "ingest_and_metrics": 5.0,
    "curate": 10.0,
    "briefing": 40.0,
    "tracking_cycle": 8.0,
}

# 各流水线阶段对应的默认进度百分比映射
_STAGE_PCT_HINTS = {
    "queued": 0,
    "starting": 3,
    "slice": 15,
    "triage": 35,
    "extractor": 60,
    "auditor": 82,
    "repair": 92,
    "gather": 18,
    "map_checkpoint": 25,
    "map_batch": 55,
    "reduce_reasoner": 82,
    "tier3_reasoner": 62,
    "repair_links": 92,
    "refresh": 15,
    "refresh_sec": 22,
    "refresh_market": 35,
    "detect": 50,
    "kill_check": 75,
    "done": 100,
}


def _parse_utc_iso(iso_str: str | None) -> datetime | None:
    if not iso_str:
        return None
    try:
        raw = iso_str.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _extract_ticker_count(params: dict[str, Any] | None) -> int:
    if not isinstance(params, dict):
        return 1
    tickers = params.get("tickers")
    if isinstance(tickers, list) and tickers:
        return len(tickers)
    if tickers == "ALL":
        return 6
    return 1


def _extract_ticker_list(params: dict[str, Any] | None) -> list[str]:
    if not isinstance(params, dict):
        return []
    tickers = params.get("tickers")
    if isinstance(tickers, list):
        return [str(t) for t in tickers]
    if isinstance(tickers, str) and tickers:
        return [tickers]
    return []


def _format_duration_brief(sec: float | None) -> str:
    if sec is None:
        return "unknown"
    s = max(int(round(sec)), 0)
    if s < 60:
        return f"{s}s"
    m, rem = divmod(s, 60)
    if m < 60:
        return f"{m}m{rem:02d}s"
    h, rem_m = divmod(m, 60)
    return f"{h}h{rem_m:02d}m"


def _canonical_dedup_key(job_type: str, params: dict[str, Any] | None) -> str:
    """将 job_type 与参数归一化为去重指纹（忽略 tickers 顺序差异）。"""
    norm: dict[str, Any] = {}
    if isinstance(params, dict):
        for k, v in sorted(params.items()):
            if k == "tickers" and isinstance(v, list):
                norm[k] = sorted(str(x).upper() for x in v)
            else:
                norm[k] = v
    return json.dumps({"job_type": job_type, "params": norm}, ensure_ascii=False, sort_keys=True)


class JobManager:
    """线程安全的单 Worker 串行任务执行器（状态持久化到 data/_mcp_state/jobs.json）。"""

    def __init__(
        self,
        state_dir: Path,
        *,
        notifier: EmailNotifier | None = None,
        timezone_spec: str | None = None,
    ) -> None:
        self._state_dir = state_dir
        self._state_path = state_dir / "jobs.json"
        self._notifier = notifier
        self._timezone_spec = timezone_spec or (
            notifier.smtp_cfg.timezone if notifier is not None else "UTC"
        )
        self._logger = get_logger("mcp_server")
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = self._load_persisted()
        self._active_job_id: str | None = None
        self._queue: queue.Queue[
            tuple[str, Callable[[Callable[[str, str], None]], dict[str, Any]]]
        ] = queue.Queue()
        self._worker = threading.Thread(
            target=self._run_loop, name="mcp-job-worker", daemon=True
        )
        self._worker.start()

    def set_notifier(self, notifier: EmailNotifier | None) -> None:
        self._notifier = notifier

    def _load_persisted(self) -> dict[str, dict[str, Any]]:
        if not self._state_path.is_file():
            return {}
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            self._logger.warning("Corrupt jobs.json (%s); backing up and resetting", exc)
            try:
                bak = self._state_path.with_name(f"jobs.json.corrupt.{int(time.time())}")
                shutil.copy2(self._state_path, bak)
            except OSError:
                pass
            return {}
        if not isinstance(raw, list):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for item in raw:
            if isinstance(item, dict) and item.get("job_id"):
                # 若上次进程异常退出时仍有 running/queued 任务，显式标为 failed
                if item.get("status") in ("queued", "running"):
                    item["status"] = "failed"
                    item["error"] = "Background job interrupted by MCP server restart; please re-dispatch"
                out[str(item["job_id"])] = item
        return out

    def _save_locked(self) -> None:
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        ordered = sorted(
            self._jobs.values(),
            key=lambda j: j.get("created_at") or "",
            reverse=True,
        )
        active_keep = [j for j in ordered if j.get("status") in ("queued", "running")]
        active_ids = {str(j["job_id"]) for j in active_keep}
        rest_keep = [j for j in ordered if str(j["job_id"]) not in active_ids][: max(100 - len(active_keep), 0)]
        kept = active_keep + rest_keep
        self._jobs = {str(j["job_id"]): j for j in kept}
        atomic_write_text(
            self._state_path,
            json.dumps(kept[:100], ensure_ascii=False, indent=2) + "\n",
        )

    def _estimate_duration_locked(
        self,
        job_type: str,
        params: dict[str, Any] | None,
    ) -> tuple[int, str]:
        """根据同类历史成功任务的中位单标的耗时预估总耗时（ingest_and_metrics 区分 force_sec 口径）。"""
        n_tickers = _extract_ticker_count(params)
        req_force_sec = bool((params or {}).get("force_sec", False)) if job_type == "ingest_and_metrics" else None
        per_ticker_samples: list[float] = []
        newest_first = sorted(
            self._jobs.values(),
            key=lambda j: j.get("created_at") or "",
            reverse=True,
        )
        for j in newest_first:
            if j.get("job_type") != job_type or j.get("status") != "succeeded":
                continue
            j_res = j.get("result")
            if isinstance(j_res, dict) and j_res.get("overall_status") in ("failed", "partial"):
                continue
            if req_force_sec is not None:
                j_force = bool((j.get("params") or {}).get("force_sec", False))
                if j_force != req_force_sec:
                    continue
            st = _parse_utc_iso(j.get("started_at"))
            ft = _parse_utc_iso(j.get("finished_at"))
            if st is None or ft is None:
                continue
            dur = (ft - st).total_seconds()
            if dur <= 0:
                continue
            k = _extract_ticker_count(j.get("params"))
            per_ticker_samples.append(dur / max(k, 1))
            if len(per_ticker_samples) >= 12:
                break

        if per_ticker_samples:
            med_per_ticker = statistics.median(per_ticker_samples)
            est = max(5, int(round(med_per_ticker * n_tickers)))
            return est, "history"

        if job_type == "ingest_and_metrics" and req_force_sec:
            per_t = 80.0
        else:
            per_t = _BASELINE_SECONDS_PER_TICKER.get(job_type, 30.0)
        overhead = _BASELINE_BASE_OVERHEAD.get(job_type, 10.0)
        return max(10, int(round(overhead + per_t * n_tickers))), "baseline"

    def _compute_queue_wait_locked(
        self,
        target_job_id: str,
        now_utc: datetime,
    ) -> tuple[int, int]:
        """计算排在 target_job_id 前面的任务数量与预计排队等待秒数。"""
        target = self._jobs.get(target_job_id)
        if not target or target.get("status") != "queued":
            return 0, 0
        target_created = target.get("created_at") or ""

        ahead_count = 0
        wait_sec = 0.0
        for jid, j in self._jobs.items():
            if jid == target_job_id:
                continue
            st = j.get("status")
            if st == "running":
                ahead_count += 1
                est = float(j.get("estimated_total_sec") or 60)
                started = _parse_utc_iso(j.get("started_at")) or now_utc
                elapsed = max((now_utc - started).total_seconds(), 0.0)
                pct = int(j.get("progress_pct") or 0)
                if pct >= 10 and pct < 100:
                    rem = max(5.0, est * (100 - pct) / 100.0)
                else:
                    rem = max(5.0, est - elapsed)
                wait_sec += rem
            elif st == "queued" and (j.get("created_at") or "") < target_created:
                ahead_count += 1
                wait_sec += float(j.get("estimated_total_sec") or 60)
        return ahead_count, int(round(wait_sec))

    def _decorate_job_locked(
        self,
        record: dict[str, Any],
        *,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        now = now_utc or datetime.now(timezone.utc)
        # 隐藏内部下划线字段（如 _dedup_key），保持对外返回体简洁
        out = {k: v for k, v in record.items() if not str(k).startswith("_")}
        status = out.get("status")
        est_total = int(
            out.get("estimated_total_sec")
            or self._estimate_duration_locked(str(out.get("job_type") or ""), out.get("params"))[0]
        )
        out["estimated_total_sec"] = est_total
        out.setdefault("eta_source", "baseline")

        started = _parse_utc_iso(out.get("started_at"))
        finished = _parse_utc_iso(out.get("finished_at"))

        tz, tz_label = resolve_timezone(self._timezone_spec)
        if status == "queued":
            elapsed_sec = 0.0
            q_pos, q_wait = self._compute_queue_wait_locked(str(out["job_id"]), now)
            eta_rem = q_wait + est_total
            est_dt = now + timedelta(seconds=eta_rem)
            finish_local = f"{est_dt.astimezone(tz).strftime('%Y-%m-%d %H:%M:%S')} {tz_label}"
            finish_cst = est_dt.astimezone(_CST_TZ).strftime("%Y-%m-%d %H:%M:%S CST")
        elif status == "running":
            elapsed_sec = max((now - (started or now)).total_seconds(), 0.0)
            q_pos = 0
            pct = int(out.get("progress_pct") or 0)
            if pct >= 15 and pct < 100:
                eta_rem = max(5, int(round(est_total * (100 - pct) / 100.0)))
            else:
                eta_rem = max(5, int(round(est_total - elapsed_sec)))
            est_dt = now + timedelta(seconds=eta_rem)
            finish_local = f"{est_dt.astimezone(tz).strftime('%Y-%m-%d %H:%M:%S')} {tz_label}"
            finish_cst = est_dt.astimezone(_CST_TZ).strftime("%Y-%m-%d %H:%M:%S CST")
        else:
            if started and finished:
                elapsed_sec = max((finished - started).total_seconds(), 0.0)
            else:
                elapsed_sec = 0.0
            q_pos = 0
            eta_rem = 0
            finish_local = (
                f"{finished.astimezone(tz).strftime('%Y-%m-%d %H:%M:%S')} {tz_label}"
                if finished
                else None
            )
            finish_cst = (
                finished.astimezone(_CST_TZ).strftime("%Y-%m-%d %H:%M:%S CST")
                if finished
                else None
            )

        out["elapsed_sec"] = round(elapsed_sec, 1)
        out["queue_position"] = q_pos
        out["eta_remaining_sec"] = eta_rem
        out["estimated_finish_at"] = finish_local
        out["estimated_finish_at_cst"] = finish_cst

        pct_val = int(out.get("progress_pct") or (100 if status == "succeeded" else 0))
        step_cur = out.get("step_current")
        step_tot = out.get("step_total")
        step_txt = f" ({step_cur}/{step_tot})" if step_tot else ""
        if status == "queued":
            out["progress_summary"] = (
                f"Queued ({q_pos} ahead) · est. {_format_duration_brief(eta_rem)}"
            )
        elif status == "running":
            over_note = " (over baseline, finalizing)" if elapsed_sec > est_total else ""
            out["progress_summary"] = (
                f"{pct_val}%{step_txt} · elapsed {_format_duration_brief(elapsed_sec)} · "
                f"est. remaining {_format_duration_brief(eta_rem)}{over_note}"
            )
        else:
            out["progress_summary"] = (
                f"{status} · duration {_format_duration_brief(elapsed_sec)}"
            )
        return out

    def submit(
        self,
        job_type: str,
        params: dict[str, Any],
        fn: Callable[[Callable[[str, str], None]], dict[str, Any]],
        *,
        step_total: int | None = None,
        deduplicate_active: bool = False,
    ) -> dict[str, Any]:
        dedup_fp = _canonical_dedup_key(job_type, params)
        with self._lock:
            if deduplicate_active:
                for existing in self._jobs.values():
                    if existing.get("status") not in ("queued", "running"):
                        continue
                    ex_fp = existing.get("_dedup_key") or _canonical_dedup_key(
                        str(existing.get("job_type") or ""), existing.get("params")
                    )
                    if ex_fp == dedup_fp:
                        snap = self._decorate_job_locked(existing)
                        snap["deduplicated"] = True
                        snap["dedup_note"] = (
                            f"Identical job {existing['job_id']} is already {existing['status']}; "
                            "reusing the existing job to avoid duplicate queuing and API spend."
                        )
                        return snap

            job_id = f"job_{uuid.uuid4().hex[:12]}"
            est_total, eta_source = self._estimate_duration_locked(job_type, params)
            record: dict[str, Any] = {
                "job_id": job_id,
                "job_type": job_type,
                "params": params,
                "_dedup_key": dedup_fp,
                "status": "queued",
                "stage": "queued",
                "progress_message": "Queued on single-concurrency worker",
                "step_current": 0,
                "step_total": step_total,
                "progress_pct": 0,
                "current_ticker": None,
                "estimated_total_sec": est_total,
                "eta_source": eta_source,
                "milestones": [
                    {
                        "at": utc_now_iso(),
                        "stage": "queued",
                        "message": "Job queued",
                    }
                ],
                "llm_usage": None,
                "cost_summary": None,
                "created_at": utc_now_iso(),
                "started_at": None,
                "finished_at": None,
                "result": None,
                "error": None,
            }
            self._jobs[job_id] = record
            self._save_locked()
            snap = self._decorate_job_locked(record)

        self._queue.put((job_id, fn))
        if self._notifier is not None:
            self._notifier.notify_job_started(snap)
        return snap

    def update_active_progress(
        self,
        *,
        step_current: int | None = None,
        step_total: int | None = None,
        progress_pct: int | None = None,
        current_ticker: str | None = None,
    ) -> None:
        """供当前运行中的串行任务细化步骤计数与完成百分比。"""
        with self._lock:
            jid = self._active_job_id
            if not jid or jid not in self._jobs:
                return
            j = self._jobs[jid]
            if step_total is not None and step_total > 0:
                j["step_total"] = int(step_total)
            if step_current is not None:
                j["step_current"] = max(int(step_current), 0)
            if current_ticker is not None:
                j["current_ticker"] = current_ticker
            if progress_pct is not None:
                j["progress_pct"] = max(0, min(99, int(progress_pct)))
            elif j.get("step_total"):
                tot = max(int(j["step_total"]), 1)
                cur = int(j.get("step_current") or 0)
                j["progress_pct"] = max(1, min(99, int(round(cur * 100 / tot))))
            self._save_locked()

    def _infer_pct_from_stage_msg(self, stage: str, msg: str, current_pct: int) -> int:
        base_stage = stage.split(":", 1)[-1] if ":" in stage else stage
        m = _STEP_FRACTION_RE.search(msg)
        if m:
            cur_i = int(m.group(1))
            tot_i = max(int(m.group(2)), 1)
            return max(current_pct, min(95, int(round((cur_i - 0.3) * 100 / tot_i))))
        if base_stage in _STAGE_PCT_HINTS:
            hint = _STAGE_PCT_HINTS[base_stage]
            if hint < 100:
                return max(current_pct, hint)
            return 98
        return current_pct

    def _run_loop(self) -> None:
        while True:
            job_id, fn = self._queue.get()
            observed_responses: list[LlmResponse] = []
            try:
                with self._lock:
                    self._active_job_id = job_id
                    job = self._jobs[job_id]
                    job["status"] = "running"
                    job["started_at"] = utc_now_iso()
                    job["stage"] = "starting"
                    job["progress_message"] = "Running background pipeline sequentially"
                    job["progress_pct"] = max(int(job.get("progress_pct") or 0), 3)
                    job.setdefault("milestones", []).append(
                        {"at": utc_now_iso(), "stage": "starting", "message": "Execution started"}
                    )
                    self._save_locked()
                self._logger.info("[%s] Started background job (%s)", job_id, job.get("job_type"))

                def progress_cb(stage: str, msg: str) -> None:
                    with self._lock:
                        j = self._jobs[job_id]
                        j["stage"] = stage
                        j["progress_message"] = msg
                        if not j.get("step_total"):
                            j["progress_pct"] = self._infer_pct_from_stage_msg(
                                stage, msg, int(j.get("progress_pct") or 0)
                            )
                        ms = j.setdefault("milestones", [])
                        ms.append({"at": utc_now_iso(), "stage": stage, "message": msg})
                        if len(ms) > 15:
                            del ms[:-15]
                        self._save_locked()
                    self._logger.info("[%s][%s] %s", job_id, stage, msg)

                def on_llm_resp(resp: LlmResponse) -> None:
                    observed_responses.append(resp)
                    usage = summarize_llm_responses(observed_responses)
                    cost = calculate_usage_cost(usage, state_dir=self._state_dir)
                    with self._lock:
                        j = self._jobs[job_id]
                        j["llm_usage"] = usage
                        j["cost_summary"] = cost
                        self._save_locked()

                def on_stream_progress(ev: dict[str, Any]) -> None:
                    c_chars = int(ev.get("content_chars") or 0)
                    r_chars = int(ev.get("reasoning_chars") or 0)
                    elapsed_s = int(round(float(ev.get("elapsed_sec") or 0.0)))
                    r_note = f" ({r_chars:,} reasoning chars)" if r_chars > 0 else ""
                    live_msg = (
                        f"[{ev.get('model')}] Streaming: {c_chars:,} chars received{r_note} · {elapsed_s}s elapsed"
                    )
                    with self._lock:
                        j = self._jobs[job_id]
                        j["progress_message"] = live_msg
                        self._save_locked()

                with observe_llm_responses(on_llm_resp), observe_llm_stream_progress(on_stream_progress):
                    result = fn(progress_cb)

                finished_at = utc_now_iso()
                final_usage = (
                    summarize_llm_responses(observed_responses)
                    if observed_responses
                    else (result.get("llm_usage") if isinstance(result, dict) else None)
                )
                final_cost = (
                    calculate_usage_cost(final_usage, state_dir=self._state_dir)
                    if final_usage
                    else calculate_usage_cost(None, state_dir=self._state_dir)
                )

                overall_failed = isinstance(result, dict) and result.get("overall_status") == "failed"
                final_status = "failed" if overall_failed else "succeeded"

                with self._lock:
                    job = self._jobs[job_id]
                    job["status"] = final_status
                    job["stage"] = "error" if overall_failed else "done"
                    job["progress_message"] = "Failed (overall_status=failed)" if overall_failed else "Completed"
                    job["progress_pct"] = int(job.get("progress_pct") or 0) if overall_failed else 100
                    if not overall_failed and job.get("step_total"):
                        job["step_current"] = job["step_total"]
                    if overall_failed:
                        job["error"] = job.get("error") or "Background job reported overall_status=failed"
                    job["finished_at"] = finished_at
                    job["result"] = result
                    job["llm_usage"] = final_usage
                    job["cost_summary"] = final_cost
                    ms = job.setdefault("milestones", [])
                    ms.append(
                        {
                            "at": finished_at,
                            "stage": job["stage"],
                            "message": job["progress_message"],
                        }
                    )
                    if len(ms) > 15:
                        del ms[:-15]
                    self._save_locked()
                    snap = self._decorate_job_locked(job)

                try:
                    record_cost_ledger_entry(
                        self._state_dir,
                        source="mcp",
                        job_id=job_id,
                        job_type=str(snap.get("job_type") or ""),
                        tickers=_extract_ticker_list(snap.get("params")),
                        status=final_status,
                        llm_usage=final_usage,
                        duration_sec=snap.get("elapsed_sec"),
                    )
                except Exception as ledger_exc:
                    self._logger.warning("[%s] Non-fatal cost ledger write failed: %s", job_id, ledger_exc)
                self._logger.info("[%s] Background job %s (%.1fs)", job_id, final_status, snap.get("elapsed_sec") or 0.0)
                if self._notifier is not None:
                    try:
                        self._notifier.notify_job_finished(snap)
                    except Exception as notify_exc:
                        self._logger.warning("[%s] Non-fatal notification dispatch failed: %s", job_id, notify_exc)

            except Exception as exc:
                finished_at = utc_now_iso()
                partial_usage = (
                    summarize_llm_responses(observed_responses)
                    if observed_responses
                    else None
                )
                partial_cost = (
                    calculate_usage_cost(partial_usage, state_dir=self._state_dir)
                    if partial_usage
                    else None
                )
                err_txt = f"{type(exc).__name__}: {exc}"
                with self._lock:
                    job = self._jobs[job_id]
                    job["status"] = "failed"
                    job["stage"] = "error"
                    job["progress_message"] = f"Failed: {err_txt}"
                    job["finished_at"] = finished_at
                    job["error"] = err_txt
                    if partial_usage is not None:
                        job["llm_usage"] = partial_usage
                        job["cost_summary"] = partial_cost
                    ms = job.setdefault("milestones", [])
                    ms.append({"at": finished_at, "stage": "error", "message": err_txt})
                    if len(ms) > 15:
                        del ms[:-15]
                    self._save_locked()
                    snap = self._decorate_job_locked(job)

                if partial_usage is not None:
                    try:
                        record_cost_ledger_entry(
                            self._state_dir,
                            source="mcp",
                            job_id=job_id,
                            job_type=str(snap.get("job_type") or ""),
                            tickers=_extract_ticker_list(snap.get("params")),
                            status="failed",
                            llm_usage=partial_usage,
                            duration_sec=snap.get("elapsed_sec"),
                        )
                    except Exception as ledger_exc:
                        self._logger.warning("[%s] Non-fatal failure ledger write failed: %s", job_id, ledger_exc)
                self._logger.warning("[%s] Background job failed: %s", job_id, err_txt)
                if self._notifier is not None:
                    try:
                        self._notifier.notify_job_finished(snap)
                    except Exception as notify_exc:
                        self._logger.warning("[%s] Non-fatal failure notification failed: %s", job_id, notify_exc)
            finally:
                with self._lock:
                    self._active_job_id = None
                self._queue.task_done()

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            j = self._jobs.get(job_id)
            return self._decorate_job_locked(j) if j else None

    def list_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            ordered = sorted(
                self._jobs.values(),
                key=lambda j: j.get("created_at") or "",
                reverse=True,
            )
            return [self._decorate_job_locked(j) for j in ordered[:limit]]

    def wait_idle(self, timeout: float = 10.0) -> None:
        """测试辅助：等待队列清空。"""
        deadline = threading.Event()
        t = threading.Thread(target=lambda: (self._queue.join(), deadline.set()), daemon=True)
        t.start()
        deadline.wait(timeout=timeout)
