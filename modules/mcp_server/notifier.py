"""Zero-dependency SMTP email notifier with secret redaction and bilingual templates."""

from __future__ import annotations

import queue
import re
import smtplib
import ssl
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path
from typing import Any

from modules.core_store.logging_utils import get_logger
from modules.qualitative_curator.locale import normalize_output_lang, resolve_timezone
from modules.qualitative_curator.pricing import summarize_cost_ledger

from .config import SmtpConfig

EmailTransport = Callable[[SmtpConfig, str, str], None]

_JOB_TYPE_LABELS: dict[str, dict[str, str]] = {
    "en": {
        "ingest_and_metrics": "Ingest & Metrics",
        "curate": "Qualitative Curation",
        "briefing": "Research Briefing",
        "tracking_cycle": "Dynamic Tracking Cycle",
    },
    "zh": {
        "ingest_and_metrics": "数据采集与算账",
        "curate": "定性抽取与门禁",
        "briefing": "深度研究简报",
        "tracking_cycle": "动态跟踪巡检",
    },
}


def format_duration(seconds: float | None, *, lang: str = "en") -> str:
    loc = normalize_output_lang(lang)
    if seconds is None:
        return "未知" if loc == "zh" else "unknown"
    sec = max(int(round(seconds)), 0)
    if sec < 60:
        return f"{sec}秒" if loc == "zh" else f"{sec}s"
    mins, rem = divmod(sec, 60)
    if mins < 60:
        return f"{mins}分{rem:02d}秒" if loc == "zh" else f"{mins}m{rem:02d}s"
    hrs, rem_m = divmod(mins, 60)
    return f"{hrs}小时{rem_m:02d}分" if loc == "zh" else f"{hrs}h{rem_m:02d}m"


def format_duration_cn(seconds: float | None) -> str:
    """Backward-compatible Chinese duration formatter."""
    return format_duration(seconds, lang="zh")


def format_local_time(utc_iso: str | None, *, tz_spec: str = "UTC") -> str:
    if not utc_iso:
        return "-"
    try:
        raw = utc_iso.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        tz, tz_label = resolve_timezone(tz_spec)
        return f"{dt.astimezone(tz).strftime('%Y-%m-%d %H:%M:%S')} {tz_label}"
    except ValueError:
        return utc_iso


def format_cst_time(utc_iso: str | None) -> str:
    """Backward-compatible UTC+8 timestamp formatter."""
    return format_local_time(utc_iso, tz_spec="CST")


def send_smtp_email_direct(smtp_cfg: SmtpConfig, subject: str, body: str) -> None:
    """Send plain-text email via stdlib smtplib (465 -> SMTP_SSL, other ports -> STARTTLS)."""
    if not smtp_cfg.is_configured:
        raise RuntimeError("SMTP configuration is incomplete; cannot send email")
    assert smtp_cfg.host and smtp_cfg.user and smtp_cfg.password

    msg = EmailMessage()
    msg["Subject"] = re.sub(r"[\r\n]+", " ", str(subject)).strip()
    msg["From"] = formataddr(("US Equity Harness", smtp_cfg.user))
    msg["To"] = ", ".join(smtp_cfg.to_emails)
    msg.set_content(body, subtype="plain", charset="utf-8")

    context = ssl.create_default_context()
    if smtp_cfg.port == 465:
        with smtplib.SMTP_SSL(smtp_cfg.host, smtp_cfg.port, timeout=20, context=context) as server:
            server.login(smtp_cfg.user, smtp_cfg.password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(smtp_cfg.host, smtp_cfg.port, timeout=20) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(smtp_cfg.user, smtp_cfg.password)
            server.send_message(msg)


def _format_tickers_brief(params: dict[str, Any], *, lang: str = "en") -> str:
    tickers = params.get("tickers")
    if isinstance(tickers, list) and tickers:
        if len(tickers) <= 4:
            return ",".join(str(t) for t in tickers)
        if lang == "zh":
            return f"{tickers[0]},{tickers[1]}等{len(tickers)}家"
        return f"{tickers[0]},{tickers[1]}+{len(tickers)-2}"
    if tickers == "ALL":
        return "全市场跟踪池" if lang == "zh" else "ALL"
    mandate_id = params.get("mandate_id")
    if mandate_id:
        return str(mandate_id)
    return "-"


def _format_cost_lines(
    cost_summary: dict[str, Any] | None,
    ledger_summary: dict[str, Any] | None,
    *,
    lang: str = "en",
) -> list[str]:
    if lang == "zh":
        lines: list[str] = ["【API 开销】"]
        if not cost_summary or int(cost_summary.get("total_calls") or 0) == 0:
            lines.append("- 本次任务：0 次 LLM 调用（纯确定性处理，开销 $0.00 / ¥0.00）")
        else:
            calls = int(cost_summary.get("total_calls") or 0)
            p_tok = int(cost_summary.get("total_prompt_tokens") or 0)
            ca_tok = int(cost_summary.get("total_cached_tokens") or 0)
            c_tok = int(cost_summary.get("total_completion_tokens") or 0)
            usd = cost_summary.get("cost_usd")
            cny = cost_summary.get("cost_cny")
            cost_txt = (
                f"${usd:.4f} (约 ¥{cny:.2f})"
                if usd is not None and cny is not None
                else "未定价"
            )
            cache_note = f" / 缓存命中 {ca_tok:,}" if ca_tok > 0 else ""
            lines.append(
                f"- 本次开销：{cost_txt} · 共 {calls} 次调用（输入 {p_tok:,}{cache_note} / 输出 {c_tok:,} Token）"
            )
            for m_tag, ms in (cost_summary.get("by_model") or {}).items():
                m_usd = ms.get("cost_usd")
                m_cny = ms.get("cost_cny")
                m_cost = (
                    f"${m_usd:.4f} (¥{m_cny:.2f})"
                    if m_usd is not None and m_cny is not None
                    else "未配置单价"
                )
                lines.append(
                    f"  · {m_tag}: {ms.get('calls', 0)}次 | "
                    f"In {ms.get('prompt_tokens', 0):,} / Out {ms.get('completion_tokens', 0):,} | {m_cost}"
                )
            if cost_summary.get("unpriced_models"):
                lines.append(
                    f"  ⚠️ 以下模型尚未配置单价：{', '.join(cost_summary['unpriced_models'])}"
                )

        if ledger_summary:
            td = ledger_summary.get("today") or {}
            tm = ledger_summary.get("this_month") or {}
            lines.append(
                f"- 今日累计：${float(td.get('cost_usd') or 0.0):.4f} (¥{float(td.get('cost_cny') or 0.0):.2f}) · "
                f"{int(td.get('calls') or 0)} 次调用"
            )
            lines.append(
                f"- 本月累计：${float(tm.get('cost_usd') or 0.0):.4f} (¥{float(tm.get('cost_cny') or 0.0):.2f}) · "
                f"{int(tm.get('calls') or 0)} 次调用"
            )
        return lines

    lines = ["[API Cost Summary]"]
    if not cost_summary or int(cost_summary.get("total_calls") or 0) == 0:
        lines.append("- Job usage: 0 LLM calls (deterministic execution, $0.00)")
    else:
        calls = int(cost_summary.get("total_calls") or 0)
        p_tok = int(cost_summary.get("total_prompt_tokens") or 0)
        ca_tok = int(cost_summary.get("total_cached_tokens") or 0)
        c_tok = int(cost_summary.get("total_completion_tokens") or 0)
        usd = cost_summary.get("cost_usd")
        cost_txt = f"${usd:.4f}" if usd is not None else "unpriced"
        cache_note = f" / cached {ca_tok:,}" if ca_tok > 0 else ""
        lines.append(
            f"- Job usage: {cost_txt} · {calls} calls (in {p_tok:,}{cache_note} / out {c_tok:,} tokens)"
        )
        for m_tag, ms in (cost_summary.get("by_model") or {}).items():
            m_usd = ms.get("cost_usd")
            m_cost = f"${m_usd:.4f}" if m_usd is not None else "unpriced"
            lines.append(
                f"  · {m_tag}: {ms.get('calls', 0)} calls | "
                f"In {ms.get('prompt_tokens', 0):,} / Out {ms.get('completion_tokens', 0):,} | {m_cost}"
            )
        if cost_summary.get("unpriced_models"):
            lines.append(f"  - Unpriced models: {', '.join(cost_summary['unpriced_models'])}")

    if ledger_summary:
        td = ledger_summary.get("today") or {}
        tm = ledger_summary.get("this_month") or {}
        lines.append(
            f"- Today cumulative: ${float(td.get('cost_usd') or 0.0):.4f} · {int(td.get('calls') or 0)} calls"
        )
        lines.append(
            f"- Month-to-date: ${float(tm.get('cost_usd') or 0.0):.4f} · {int(tm.get('calls') or 0)} calls"
        )
    return lines


def _format_job_result_summary(job: dict[str, Any], *, lang: str = "en") -> list[str]:
    job_type = str(job.get("job_type") or "")
    res = job.get("result")
    err = job.get("error")

    if lang == "zh":
        lines: list[str] = ["【执行结果摘要】"]
        if err:
            lines.append(f"- 错误原因：{err}")
        if not isinstance(res, dict):
            if not err:
                lines.append("- 无额外产出摘要")
            return lines

        if job_type in ("ingest_and_metrics", "curate"):
            overall = res.get("overall_status", "unknown")
            failed = res.get("failed_tickers") or []
            partial = res.get("partial_tickers") or []
            lines.append(
                f"- 总体结论：{overall} | 失败标的：{failed or '无'} | 部分异常：{partial or '无'}"
            )
            for t, item in (res.get("results") or {}).items():
                if not isinstance(item, dict):
                    continue
                if job_type == "ingest_and_metrics":
                    met = item.get("metrics") or {}
                    lines.append(
                        f"  · {t}: {item.get('status')} | 行情={item.get('market_price')} | "
                        f"年报={met.get('annual_periods', '-')}期 / 季报={met.get('quarterly_periods', '-')}期"
                    )
                else:
                    lines.append(
                        f"  · {t}: {item.get('status')} | 模型={item.get('model', '-')} | "
                        f"核验引文={item.get('verified_citations', '-')}条 | 时间线={item.get('timeline_entries', '-')}条"
                    )
        elif job_type == "briefing":
            lines.append(
                f"- 委托单：{res.get('mandate_id')} | 推理模型：{res.get('reasoner_model')}"
            )
            lines.append(
                f"- 采纳双链：{res.get('accepted_links_count', 0)} 条 | 驳回：{res.get('rejected_links_count', 0)} 条"
            )
            if res.get("obsidian_briefing_md"):
                lines.append(f"- 简报路径：{res.get('obsidian_briefing_md')}")
        elif job_type == "tracking_cycle":
            lines.append(
                f"- 巡检标的：{len(res.get('tickers') or [])} 家 | 事件初筛：{res.get('triaged_events_total', 0)} 条 | "
                f"滤除噪音：{res.get('filtered_noise_total', 0)} 条"
            )
            lines.append(
                f"- 假设受挑战：{res.get('challenged_tickers') or '无'} | "
                f"高阶复核：{res.get('escalated_tickers') or '无'} | 跨公司传导：{res.get('theme_ripples_count', 0)} 条"
            )
            if res.get("refresh_issues_count"):
                lines.append(f"- ⚠️ 刷新异常：{res.get('refresh_issues_count')} 项")
        return lines

    lines = ["[Execution Summary]"]
    if err:
        lines.append(f"- Error: {err}")
    if not isinstance(res, dict):
        if not err:
            lines.append("- No additional result summary")
        return lines

    if job_type in ("ingest_and_metrics", "curate"):
        overall = res.get("overall_status", "unknown")
        failed = res.get("failed_tickers") or []
        partial = res.get("partial_tickers") or []
        lines.append(
            f"- Overall status: {overall} | Failed: {failed or 'none'} | Partial: {partial or 'none'}"
        )
        for t, item in (res.get("results") or {}).items():
            if not isinstance(item, dict):
                continue
            if job_type == "ingest_and_metrics":
                met = item.get("metrics") or {}
                lines.append(
                    f"  · {t}: {item.get('status')} | price={item.get('market_price')} | "
                    f"annuals={met.get('annual_periods', '-')} / quarterlies={met.get('quarterly_periods', '-')}"
                )
            else:
                lines.append(
                    f"  · {t}: {item.get('status')} | model={item.get('model', '-')} | "
                    f"citations={item.get('verified_citations', '-')} | timeline={item.get('timeline_entries', '-')}"
                )
    elif job_type == "briefing":
        lines.append(
            f"- Mandate: {res.get('mandate_id')} | Reasoner: {res.get('reasoner_model')}"
        )
        lines.append(
            f"- Evidence links: {res.get('accepted_links_count', 0)} accepted / {res.get('rejected_links_count', 0)} rejected"
        )
        if res.get("obsidian_briefing_md"):
            lines.append(f"- Briefing path: {res.get('obsidian_briefing_md')}")
    elif job_type == "tracking_cycle":
        lines.append(
            f"- Tickers checked: {len(res.get('tickers') or [])} | Events triaged: {res.get('triaged_events_total', 0)} | "
            f"Noise filtered: {res.get('filtered_noise_total', 0)}"
        )
        lines.append(
            f"- Challenged: {res.get('challenged_tickers') or 'none'} | "
            f"Escalated: {res.get('escalated_tickers') or 'none'} | Theme ripples: {res.get('theme_ripples_count', 0)}"
        )
        if res.get("refresh_issues_count"):
            lines.append(f"- Refresh errors: {res.get('refresh_issues_count')}")
    return lines


class EmailNotifier:
    """Thread-safe non-blocking SMTP email sender."""

    def __init__(
        self,
        smtp_cfg: SmtpConfig,
        state_dir: Path,
        *,
        transport: EmailTransport | None = None,
    ) -> None:
        self.smtp_cfg = smtp_cfg
        self.state_dir = state_dir
        self._transport = transport or send_smtp_email_direct
        self._logger = get_logger("mcp_server")
        self._queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self._worker_lock = threading.Lock()
        self._worker: threading.Thread | None = None
        if self.enabled:
            self._ensure_worker_started()

    def _ensure_worker_started(self) -> None:
        with self._worker_lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(
                    target=self._loop, name="email-notifier-worker", daemon=True
                )
                self._worker.start()

    @property
    def enabled(self) -> bool:
        return self.smtp_cfg.enabled

    @property
    def language(self) -> str:
        return normalize_output_lang(self.smtp_cfg.language)

    @property
    def tz_spec(self) -> str:
        return self.smtp_cfg.timezone or "UTC"

    def _safe_send(self, subject: str, body: str) -> str | None:
        if not self.enabled:
            return None
        try:
            self._transport(self.smtp_cfg, subject, body)
            self._logger.info("SMTP notification sent: %s", subject)
            return None
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            if self.smtp_cfg.password:
                msg = msg.replace(self.smtp_cfg.password, "***")
            self._logger.warning("SMTP notification failed (non-fatal): %s", msg)
            return msg

    def _loop(self) -> None:
        while True:
            subject, body = self._queue.get()
            try:
                self._safe_send(subject, body)
            finally:
                self._queue.task_done()

    def notify_async(self, subject: str, body: str) -> bool:
        if not self.enabled:
            return False
        self._ensure_worker_started()
        self._queue.put((subject, body))
        return True

    def send_sync(self, subject: str, body: str) -> str | None:
        return self._safe_send(subject, body)

    def wait_idle(self, timeout: float = 5.0) -> None:
        done = threading.Event()
        t = threading.Thread(target=lambda: (self._queue.join(), done.set()), daemon=True)
        t.start()
        done.wait(timeout=timeout)

    def notify_job_started(self, job: dict[str, Any]) -> bool:
        if not self.enabled or not self.smtp_cfg.notify_on_job_start:
            return False
        lang = self.language
        tz_spec = self.tz_spec
        job_id = str(job.get("job_id") or "")
        job_type = str(job.get("job_type") or "")
        type_label = _JOB_TYPE_LABELS[lang].get(job_type, job_type)
        params = job.get("params") or {}
        target = _format_tickers_brief(params, lang=lang)
        est_sec = job.get("estimated_total_sec")
        eta_rem = job.get("eta_remaining_sec")
        q_pos = int(job.get("queue_position") or 0)
        finish_at = job.get("estimated_finish_at") or format_local_time(
            job.get("created_at"), tz_spec=tz_spec
        )
        eta_txt = format_duration(eta_rem or est_sec, lang=lang)

        if lang == "zh":
            subject = f"[Harness 🚀已接单] {type_label} ({target}) · 预计 {eta_txt}"
            lines = [
                "研究系统已接收后台任务，正在按单并发队列处理：",
                "",
                f"- 任务 ID：{job_id}",
                f"- 任务类型：{type_label} (`{job_type}`)",
                f"- 目标标的：{target}",
                f"- 当前排队：{'立即开始执行' if q_pos == 0 else f'前方还有 {q_pos} 个任务排队'}",
                f"- 预计总耗时：{eta_txt}（估算来源：{job.get('eta_source', 'baseline')}）",
                f"- 预计完成时间：{finish_at}",
                f"- 接单时间：{format_local_time(job.get('created_at'), tz_spec=tz_spec)}",
                "",
                "任务执行完毕或中途报错时，系统会再次发送邮件通知结果与实际 API 开销。",
            ]
            return self.notify_async(subject, "\n".join(lines))

        subject = f"[Harness Started] {type_label} ({target}) · est. {eta_txt}"
        lines = [
            "A background job has been queued on the single-concurrency worker:",
            "",
            f"- Job ID: {job_id}",
            f"- Job Type: {type_label} (`{job_type}`)",
            f"- Target: {target}",
            f"- Queue Position: {'starting immediately' if q_pos == 0 else f'{q_pos} job(s) ahead'}",
            f"- Estimated Duration: {eta_txt} (source: {job.get('eta_source', 'baseline')})",
            f"- Estimated Completion: {finish_at}",
            f"- Submitted At: {format_local_time(job.get('created_at'), tz_spec=tz_spec)}",
            "",
            "An email notification with execution results and API costs will be sent upon completion.",
        ]
        return self.notify_async(subject, "\n".join(lines))

    def notify_job_finished(self, job: dict[str, Any]) -> bool:
        if not self.enabled:
            return False
        lang = self.language
        tz_spec = self.tz_spec
        job_id = str(job.get("job_id") or "")
        job_type = str(job.get("job_type") or "")
        type_label = _JOB_TYPE_LABELS[lang].get(job_type, job_type)
        params = job.get("params") or {}
        target = _format_tickers_brief(params, lang=lang)
        status = str(job.get("status") or "unknown")
        res = job.get("result") if isinstance(job.get("result"), dict) else {}
        overall = res.get("overall_status") if res else None
        elapsed_txt = format_duration(job.get("elapsed_sec"), lang=lang)
        cost_summary = job.get("cost_summary")
        ledger = summarize_cost_ledger(self.state_dir)

        if lang == "zh":
            if status == "failed":
                badge = "❌失败"
            elif overall in ("partial", "failed"):
                badge = "⚠️部分异常" if overall == "partial" else "❌失败"
            else:
                badge = "✅完成"

            cost_tag = "开销 $0.00"
            if isinstance(cost_summary, dict) and int(cost_summary.get("total_calls") or 0) > 0:
                usd = cost_summary.get("cost_usd")
                cny = cost_summary.get("cost_cny")
                if usd is not None and cny is not None:
                    cost_tag = f"开销 ${usd:.4f} (¥{cny:.2f})"
                else:
                    cost_tag = f"调用 {cost_summary['total_calls']} 次（部分未定价）"

            subject = f"[Harness {badge}] {type_label} ({target}) · 耗时 {elapsed_txt} · {cost_tag}"
            lines = [
                "【任务概览】",
                f"- 任务 ID：{job_id}",
                f"- 任务类型：{type_label} (`{job_type}`)",
                f"- 目标标的：{target}",
                f"- 最终状态：{badge}（status={status}）",
                f"- 实际耗时：{elapsed_txt}（预估 {format_duration(job.get('estimated_total_sec'), lang='zh')}）",
                f"- 完成时间：{format_local_time(job.get('finished_at'), tz_spec=tz_spec)}",
                "",
            ]
            lines.extend(_format_job_result_summary(job, lang="zh"))
            lines.append("")
            lines.extend(_format_cost_lines(cost_summary, ledger, lang="zh"))
            lines.extend(
                [
                    "",
                    "【下一步建议】",
                    "可回到客户端继续分析：",
                    f'后台任务 {job_id} 已结束，请调用 get_job_status(job_id="{job_id}") 读取结果并汇报结论。',
                ]
            )
            return self.notify_async(subject, "\n".join(lines))

        if status == "failed":
            badge = "Failed"
        elif overall in ("partial", "failed"):
            badge = "Partial" if overall == "partial" else "Failed"
        else:
            badge = "Completed"

        cost_tag = "$0.00"
        if isinstance(cost_summary, dict) and int(cost_summary.get("total_calls") or 0) > 0:
            usd = cost_summary.get("cost_usd")
            if usd is not None:
                cost_tag = f"${usd:.4f}"
            else:
                cost_tag = f"{cost_summary['total_calls']} calls (unpriced)"

        subject = f"[Harness {badge}] {type_label} ({target}) · {elapsed_txt} · {cost_tag}"
        lines = [
            "[Job Overview]",
            f"- Job ID: {job_id}",
            f"- Job Type: {type_label} (`{job_type}`)",
            f"- Target: {target}",
            f"- Final Status: {badge} (status={status})",
            f"- Duration: {elapsed_txt} (est. {format_duration(job.get('estimated_total_sec'), lang='en')})",
            f"- Finished At: {format_local_time(job.get('finished_at'), tz_spec=tz_spec)}",
            "",
        ]
        lines.extend(_format_job_result_summary(job, lang="en"))
        lines.append("")
        lines.extend(_format_cost_lines(cost_summary, ledger, lang="en"))
        lines.extend(
            [
                "",
                "[Next Step]",
                f'Ask your AI client to call `get_job_status(job_id="{job_id}")` to inspect the full results.',
            ]
        )
        return self.notify_async(subject, "\n".join(lines))

    def send_daily_tracker_report(
        self,
        summary: dict[str, Any] | None = None,
        *,
        cost_summary: dict[str, Any] | None = None,
        duration_sec: float | None = None,
        error: str | None = None,
    ) -> str | None:
        """Send scheduled daily tracking summary or failure alert synchronously."""
        if not self.enabled or not self.smtp_cfg.notify_on_daily_tracker:
            return None

        lang = self.language
        tz, tz_label = resolve_timezone(self.tz_spec)
        now_str = f"{datetime.now(tz).strftime('%Y-%m-%d %H:%M:%S')} {tz_label}"
        ledger = summarize_cost_ledger(self.state_dir)
        dur_txt = format_duration(duration_sec, lang=lang)

        if error is not None or summary is None:
            if lang == "zh":
                subject = f"[Harness ❌每日巡检失败] 耗时 {dur_txt}"
                lines = [
                    "每日定时动态跟踪巡检（harness-tracker.service）运行异常退出：",
                    "",
                    f"- 失败时间：{now_str}",
                    f"- 耗时：{dur_txt}",
                    f"- 错误信息：{error or '未知错误'}",
                    "",
                ]
                lines.extend(_format_cost_lines(cost_summary, ledger, lang="zh"))
                return self.send_sync(subject, "\n".join(lines))

            subject = f"[Harness Daily Tracker: Failed] {dur_txt}"
            lines = [
                "The scheduled daily tracking cycle exited with an error:",
                "",
                f"- Failed At: {now_str}",
                f"- Duration: {dur_txt}",
                f"- Error: {error or 'Unknown error'}",
                "",
            ]
            lines.extend(_format_cost_lines(cost_summary, ledger, lang="en"))
            return self.send_sync(subject, "\n".join(lines))

        if summary.get("status") == "skipped_all_paused":
            paused = summary.get("paused_tickers_skipped") or []
            if lang == "zh":
                subject = f"[Harness ⏸️每日巡检跳过] 全部 {len(paused)} 家标的已暂停巡检"
                lines = [
                    "【每日定时巡检跳过通知】",
                    f"- 巡检时间：{now_str}",
                    f"- 说明：当前所有活跃分类标的（{len(paused)} 家）均已手动关闭「每日巡检」开关，本次定时任务安全跳过（0 抓取、0 Token 开销）。",
                    f"- 已暂停标的：{', '.join(paused[:15])}{'...' if len(paused) > 15 else ''}",
                    "",
                ]
                lines.extend(_format_cost_lines(cost_summary, ledger, lang="zh"))
                return self.send_sync(subject, "\n".join(lines))
            subject = f"[Harness Daily Tracker: Skipped] All {len(paused)} tickers paused"
            lines = [
                "[Daily Tracking Skipped]",
                f"- Checked At: {now_str}",
                f"- Note: All {len(paused)} active-tier tickers have daily patrol paused (0 requests, 0 tokens).",
                f"- Paused Tickers: {', '.join(paused[:15])}{'...' if len(paused) > 15 else ''}",
                "",
            ]
            lines.extend(_format_cost_lines(cost_summary, ledger, lang="en"))
            return self.send_sync(subject, "\n".join(lines))

        tickers = summary.get("tickers") or []
        challenged = summary.get("challenged_tickers") or []
        escalated = summary.get("escalated_tickers") or []
        ripples = int(summary.get("theme_ripples_count") or 0)
        issues_cnt = int(summary.get("refresh_issues_count") or 0)
        has_alert = bool(challenged or escalated or issues_cnt > 0)

        if lang == "zh":
            cost_tag = "开销 $0.00"
            if isinstance(cost_summary, dict) and int(cost_summary.get("total_calls") or 0) > 0:
                usd = cost_summary.get("cost_usd")
                cny = cost_summary.get("cost_cny")
                if usd is not None and cny is not None:
                    cost_tag = f"开销 ${usd:.4f} (¥{cny:.2f})"

            badge = "⚠️每日巡检预警" if has_alert else "✅每日巡检平稳"
            subject = f"[Harness {badge}] {len(tickers)}家标的 · 耗时 {dur_txt} · {cost_tag}"
            lines = [
                "【每日定时巡检摘要】",
                f"- 巡检时间：{now_str}",
                f"- 覆盖标的：{len(tickers)} 家（{', '.join(tickers[:8])}{'...' if len(tickers) > 8 else ''}）",
                f"- 耗时：{dur_txt}",
                f"- 事件漏斗：批量初筛 {summary.get('triaged_events_total', 0)} 条 · 0 Token 滤噪 {summary.get('filtered_noise_total', 0)} 条",
                f"- 假设挑战：{challenged or '无'}",
                f"- 高阶复核：{escalated or '无'} | 跨公司 Theme 传导：{ripples} 条",
                f"- 数据刷新异常：{issues_cnt} 项",
            ]
            for iss in (summary.get("refresh_issues") or [])[:6]:
                lines.append(f"  · [{iss.get('ticker')}/{iss.get('stage')}] {iss.get('reason')}")
            report_ref = summary.get("obsidian_tracker_archive_md") or summary.get("obsidian_tracker_md")
            if report_ref:
                lines.append(f"- 完整简报：{report_ref}")
            lines.append("")
            lines.extend(_format_cost_lines(cost_summary, ledger, lang="zh"))
            return self.send_sync(subject, "\n".join(lines))

        cost_tag = "$0.00"
        if isinstance(cost_summary, dict) and int(cost_summary.get("total_calls") or 0) > 0:
            usd = cost_summary.get("cost_usd")
            if usd is not None:
                cost_tag = f"${usd:.4f}"

        badge = "Alert" if has_alert else "OK"
        subject = f"[Harness Daily Tracker: {badge}] {len(tickers)} tickers · {dur_txt} · {cost_tag}"
        lines = [
            "[Daily Tracking Summary]",
            f"- Checked At: {now_str}",
            f"- Tickers: {len(tickers)} ({', '.join(tickers[:8])}{'...' if len(tickers) > 8 else ''})",
            f"- Duration: {dur_txt}",
            f"- Event Funnel: {summary.get('triaged_events_total', 0)} triaged · {summary.get('filtered_noise_total', 0)} noise filtered (0 tokens)",
            f"- Challenged Tickers: {challenged or 'none'}",
            f"- Escalated Tickers: {escalated or 'none'} | Theme Ripples: {ripples}",
            f"- Refresh Errors: {issues_cnt}",
        ]
        for iss in (summary.get("refresh_issues") or [])[:6]:
            lines.append(f"  · [{iss.get('ticker')}/{iss.get('stage')}] {iss.get('reason')}")
        report_ref = summary.get("obsidian_tracker_archive_md") or summary.get("obsidian_tracker_md")
        if report_ref:
            lines.append(f"- Full Report: {report_ref}")
        lines.append("")
        lines.extend(_format_cost_lines(cost_summary, ledger, lang="en"))
        return self.send_sync(subject, "\n".join(lines))
