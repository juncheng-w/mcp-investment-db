"""零依赖 QQ 邮箱（SMTP_SSL）异步/同步通知器，含脱敏保护与容错隔离。"""

from __future__ import annotations

import queue
import smtplib
import ssl
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path
from typing import Any

from modules.core_store.logging_utils import get_logger
from modules.qualitative_curator.pricing import summarize_cost_ledger

from .config import SmtpConfig

_CST_TZ = timezone(timedelta(hours=8))
EmailTransport = Callable[[SmtpConfig, str, str], None]

_JOB_TYPE_LABEL = {
    "ingest_and_metrics": "数据采集与算账",
    "curate": "定性抽取与门禁",
    "briefing": "深度研究简报",
    "tracking_cycle": "动态跟踪巡检",
}


def format_duration_cn(seconds: float | None) -> str:
    if seconds is None:
        return "未知"
    sec = max(int(round(seconds)), 0)
    if sec < 60:
        return f"{sec}秒"
    mins, rem = divmod(sec, 60)
    if mins < 60:
        return f"{mins}分{rem:02d}秒"
    hrs, rem_m = divmod(mins, 60)
    return f"{hrs}小时{rem_m:02d}分"


def format_cst_time(utc_iso: str | None) -> str:
    if not utc_iso:
        return "-"
    try:
        raw = utc_iso.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_CST_TZ).strftime("%Y-%m-%d %H:%M:%S CST")
    except ValueError:
        return utc_iso


def send_smtp_email_direct(smtp_cfg: SmtpConfig, subject: str, body: str) -> None:
    """使用 Python 标准库 smtplib 发送纯文本邮件（465 强制 SMTP_SSL，587 走 STARTTLS）。"""
    if not smtp_cfg.is_configured:
        raise RuntimeError("SMTP 配置不完整，无法发送邮件")
    assert smtp_cfg.host and smtp_cfg.user and smtp_cfg.password

    msg = EmailMessage()
    msg["Subject"] = subject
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


def _format_tickers_brief(params: dict[str, Any]) -> str:
    tickers = params.get("tickers")
    if isinstance(tickers, list) and tickers:
        if len(tickers) <= 4:
            return ",".join(str(t) for t in tickers)
        return f"{tickers[0]},{tickers[1]}等{len(tickers)}家"
    if tickers == "ALL":
        return "全市场跟踪池"
    mandate_id = params.get("mandate_id")
    if mandate_id:
        return str(mandate_id)
    return "-"


def _format_cost_lines(
    cost_summary: dict[str, Any] | None,
    ledger_summary: dict[str, Any] | None,
) -> list[str]:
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


def _format_job_result_summary(job: dict[str, Any]) -> list[str]:
    job_type = str(job.get("job_type") or "")
    res = job.get("result")
    err = job.get("error")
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
            f"- 巡检标的：{len(res.get('tickers') or [])} 家 | 撞针事件：{res.get('triaged_events_total', 0)} 条 | "
            f"滤除噪音：{res.get('filtered_noise_total', 0)} 条"
        )
        lines.append(
            f"- 假设受挑战：{res.get('challenged_tickers') or '无'} | "
            f"高阶复核：{res.get('escalated_tickers') or '无'} | 跨公司传导：{res.get('theme_ripples_count', 0)} 条"
        )
        if res.get("refresh_issues_count"):
            lines.append(f"- ⚠️ 刷新异常：{res.get('refresh_issues_count')} 项")
    return lines


class EmailNotifier:
    """线程安全的非阻塞邮件发送器（独立队列线程发送，绝不拖垮主任务）。"""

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
        self._worker = threading.Thread(
            target=self._loop, name="email-notifier-worker", daemon=True
        )
        self._worker.start()

    @property
    def enabled(self) -> bool:
        return self.smtp_cfg.enabled

    def _safe_send(self, subject: str, body: str) -> str | None:
        if not self.enabled:
            return None
        try:
            self._transport(self.smtp_cfg, subject, body)
            self._logger.info("QQ 邮件通知发送成功: %s", subject)
            return None
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            if self.smtp_cfg.password:
                msg = msg.replace(self.smtp_cfg.password, "***")
            self._logger.warning("QQ 邮件通知发送失败（不影响主任务）: %s", msg)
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
        job_id = str(job.get("job_id") or "")
        job_type = str(job.get("job_type") or "")
        type_cn = _JOB_TYPE_LABEL.get(job_type, job_type)
        params = job.get("params") or {}
        target = _format_tickers_brief(params)
        est_sec = job.get("estimated_total_sec")
        eta_rem = job.get("eta_remaining_sec")
        q_pos = int(job.get("queue_position") or 0)
        finish_cst = job.get("estimated_finish_at_cst") or "-"

        eta_txt = format_duration_cn(eta_rem or est_sec)
        subject = f"[Harness 🚀已接单] {type_cn} ({target}) · 预计 {eta_txt}"
        lines = [
            f"大模型已向研究系统派发后台任务，正在按单并发队列处理：",
            "",
            f"- 任务 ID：{job_id}",
            f"- 任务类型：{type_cn} (`{job_type}`)",
            f"- 目标标的：{target}",
            f"- 当前排队：{'立即开始执行' if q_pos == 0 else f'前方还有 {q_pos} 个任务排队'}",
            f"- 预计总耗时：{format_duration_cn(eta_rem or est_sec)}（估算来源：{job.get('eta_source', 'baseline')}）",
            f"- 预计完成时间：{finish_cst}",
            f"- 接单时间：{format_cst_time(job.get('created_at'))}",
            "",
            "任务执行完毕或中途报错时，系统会再次发送 QQ 邮件通知你结果与实际 API 开销。",
        ]
        return self.notify_async(subject, "\n".join(lines))

    def notify_job_finished(self, job: dict[str, Any]) -> bool:
        if not self.enabled:
            return False
        job_id = str(job.get("job_id") or "")
        job_type = str(job.get("job_type") or "")
        type_cn = _JOB_TYPE_LABEL.get(job_type, job_type)
        params = job.get("params") or {}
        target = _format_tickers_brief(params)
        status = str(job.get("status") or "unknown")
        res = job.get("result") if isinstance(job.get("result"), dict) else {}
        overall = res.get("overall_status") if res else None

        if status == "failed":
            badge = "❌失败"
        elif overall in ("partial", "failed"):
            badge = "⚠️部分异常" if overall == "partial" else "❌失败"
        else:
            badge = "✅完成"

        elapsed_txt = format_duration_cn(job.get("elapsed_sec"))
        cost_summary = job.get("cost_summary")
        cost_tag = "开销 $0.00"
        if isinstance(cost_summary, dict) and int(cost_summary.get("total_calls") or 0) > 0:
            usd = cost_summary.get("cost_usd")
            cny = cost_summary.get("cost_cny")
            if usd is not None and cny is not None:
                cost_tag = f"开销 ${usd:.4f} (¥{cny:.2f})"
            else:
                cost_tag = f"调用 {cost_summary['total_calls']} 次（部分未定价）"

        subject = f"[Harness {badge}] {type_cn} ({target}) · 耗时 {elapsed_txt} · {cost_tag}"
        ledger = summarize_cost_ledger(self.state_dir)

        lines = [
            "【任务概览】",
            f"- 任务 ID：{job_id}",
            f"- 任务类型：{type_cn} (`{job_type}`)",
            f"- 目标标的：{target}",
            f"- 最终状态：{badge}（status={status}）",
            f"- 实际耗时：{elapsed_txt}（预估 {format_duration_cn(job.get('estimated_total_sec'))}）",
            f"- 完成时间：{format_cst_time(job.get('finished_at'))}",
            "",
        ]
        lines.extend(_format_job_result_summary(job))
        lines.append("")
        lines.extend(_format_cost_lines(cost_summary, ledger))
        lines.extend(
            [
                "",
                "【下一步建议】",
                f"你可以直接回到大模型对话，复制发送以下口令继续分析：",
                f"后台任务 {job_id} 已结束，请调用 get_job_status(job_id=\"{job_id}\") 读取结果并汇报结论。",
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
        """由每日定时巡检（harness-tracker.service）同步发送巡检日报或异常告警。"""
        if not self.enabled or not self.smtp_cfg.notify_on_daily_tracker:
            return None

        ledger = summarize_cost_ledger(self.state_dir)
        dur_txt = format_duration_cn(duration_sec)

        if error is not None or summary is None:
            subject = f"[Harness ❌每日巡检失败] 耗时 {dur_txt}"
            lines = [
                "每日定时动态跟踪巡检（harness-tracker.service）运行异常退出：",
                "",
                f"- 失败时间：{datetime.now(_CST_TZ).strftime('%Y-%m-%d %H:%M:%S CST')}",
                f"- 耗时：{dur_txt}",
                f"- 错误信息：{error or '未知错误'}",
                "",
            ]
            lines.extend(_format_cost_lines(cost_summary, ledger))
            return self.send_sync(subject, "\n".join(lines))

        tickers = summary.get("tickers") or []
        challenged = summary.get("challenged_tickers") or []
        escalated = summary.get("escalated_tickers") or []
        ripples = int(summary.get("theme_ripples_count") or 0)
        issues_cnt = int(summary.get("refresh_issues_count") or 0)
        has_alert = bool(challenged or escalated or issues_cnt > 0)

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
            f"- 巡检时间：{datetime.now(_CST_TZ).strftime('%Y-%m-%d %H:%M:%S CST')}",
            f"- 覆盖标的：{len(tickers)} 家（{', '.join(tickers[:8])}{'...' if len(tickers) > 8 else ''}）",
            f"- 耗时：{dur_txt}",
            f"- 事件漏斗：批量撞针 {summary.get('triaged_events_total', 0)} 条 · 0 Token 滤噪 {summary.get('filtered_noise_total', 0)} 条",
            f"- 假设挑战：{challenged or '无'}",
            f"- 高阶复核：{escalated or '无'} | 跨公司 Theme 传导：{ripples} 条",
            f"- 数据刷新异常：{issues_cnt} 项",
        ]
        for iss in (summary.get("refresh_issues") or [])[:6]:
            lines.append(f"  · [{iss.get('ticker')}/{iss.get('stage')}] {iss.get('reason')}")
        if summary.get("obsidian_tracker_md"):
            lines.append(f"- 完整简报：{summary.get('obsidian_tracker_md')}")
        lines.append("")
        lines.extend(_format_cost_lines(cost_summary, ledger))
        return self.send_sync(subject, "\n".join(lines))
