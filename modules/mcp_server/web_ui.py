"""轻量 Web 控制台与 REST API（零前端构建依赖，复用 MCP Server 鉴权与单并发队列）。"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any, Callable

from modules.core_store import get_db_connection, init_workspace, validate_ticker
from modules.delta_monitor import (
    ALLOWED_TRACKING_TIERS,
    get_ticker_policy,
    load_event_inbox,
    load_tracking_policy,
    run_tracking_cycle,
    set_ticker_policy,
    set_tickers_policy_batch,
    should_escalate_ticker,
    sync_policy_with_db_companies,
)
from modules.delta_monitor.policy import INACTIVE_TRACKING_TIERS, TrackingPolicyError
from modules.qualitative_curator import summarize_cost_ledger

from .config import McpServerConfig
from .jobs import JobManager


class WebUiError(ValueError):
    """Web 控制台请求参数或业务校验错误。"""


def _list_patrol_briefings(config: McpServerConfig) -> list[dict[str, Any]]:
    bdir = config.app.data_dir / "05_briefings"
    if not bdir.is_dir():
        return []
    files = [
        p
        for p in bdir.glob("*.md")
        if p.is_file() and ("dynamic_tracker" in p.name or "delta_monitor" in p.name)
    ]
    files.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    return [
        {
            "name": p.name,
            "size_bytes": p.stat().st_size,
        }
        for p in files
    ]


def handle_get_briefing(config: McpServerConfig, report_name: str | None) -> dict[str, Any]:
    """按文件名安全读取 05_briefings/ 下的指定巡检简报。"""
    bdir = (config.app.data_dir / "05_briefings").resolve()
    raw = str(report_name or "").strip()
    if not raw or "/" in raw or "\\" in raw or ".." in raw:
        raise WebUiError("非法的简报文件名")
    safe_name = Path(raw).name
    if not safe_name.endswith(".md"):
        raise WebUiError("仅支持读取 .md 简报文件")
    target = (bdir / safe_name).resolve()
    if target.parent != bdir or not target.is_file():
        raise WebUiError(f"简报文件不存在: {safe_name}")
    return {
        "name": safe_name,
        "size_bytes": target.stat().st_size,
        "markdown": target.read_text(encoding="utf-8"),
    }


def _read_latest_tracker_snapshot(config: McpServerConfig) -> dict[str, Any]:
    available = _list_patrol_briefings(config)
    bdir = config.app.data_dir / "05_briefings"
    # 优先默认打开带日期方案 A 命名的最新归档简报，其次回落 dynamic_tracker_latest.md
    preferred = next(
        (
            item["name"]
            for item in available
            if item["name"] not in ("dynamic_tracker_latest.md", "delta_monitor_latest.md")
        ),
        None,
    )
    selected_name = preferred or (available[0]["name"] if available else "dynamic_tracker_latest.md")
    selected_path = bdir / selected_name
    markdown_text = ""
    if selected_path.is_file():
        try:
            markdown_text = selected_path.read_text(encoding="utf-8")
        except OSError:
            markdown_text = ""

    meta: dict[str, Any] = {}
    runs_dir = config.app.runs_dir
    if runs_dir.is_dir():
        candidates = sorted(
            (p for p in runs_dir.iterdir() if p.is_dir() and p.name.endswith("_dynamic_tracker")),
            key=lambda p: p.name,
            reverse=True,
        )
        for run_dir in candidates[:3]:
            data_path = run_dir / "tracking_data.json"
            if not data_path.is_file():
                continue
            try:
                raw = json.loads(data_path.read_text(encoding="utf-8"))
                meta = {
                    "run_dir": run_dir.name,
                    "briefing_name": raw.get("briefing_name"),
                    "generated_at": raw.get("generated_at"),
                    "tickers_count": len(raw.get("tickers") or []),
                    "challenged_tickers": raw.get("challenged_tickers") or [],
                    "escalated_tickers": raw.get("escalated_tickers") or [],
                    "paused_tickers_skipped": raw.get("paused_tickers_skipped") or [],
                    "archived_tickers_skipped": raw.get("archived_tickers_skipped") or [],
                    "excluded_tickers_skipped": raw.get("excluded_tickers_skipped") or [],
                    "theme_ripples_count": len(raw.get("theme_ripples") or []),
                    "refresh_issues_count": len(raw.get("refresh_issues") or []),
                    "llm_usage": raw.get("llm_usage") or {},
                }
                if not markdown_text:
                    rep_path = run_dir / "tracking_report.md"
                    if rep_path.is_file():
                        markdown_text = rep_path.read_text(encoding="utf-8")
                break
            except (OSError, json.JSONDecodeError):
                continue

    return {
        "exists": bool(markdown_text or meta),
        "path": str(selected_path),
        "selected_name": selected_name,
        "available_briefings": available,
        "meta": meta,
        "markdown": markdown_text,
    }


def build_dashboard_payload(config: McpServerConfig, jobs: JobManager) -> dict[str, Any]:
    """聚合全库标的配置、估值分位、事件积压、近期任务与 API 开销账本。"""
    init_workspace(config.app)
    policy_doc = load_tracking_policy(config.app)

    company_rows: list[dict[str, Any]] = []
    latest_snap_by_ticker: dict[str, dict[str, Any]] = {}
    if config.app.metrics_db_path.is_file():
        conn = get_db_connection(config.app)
        try:
            company_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT ticker, company_name, archetype, archetype_confirmed_by_owner, updated_at "
                    "FROM companies ORDER BY ticker"
                ).fetchall()
            ]
            snap_rows = conn.execute(
                "SELECT ticker, snapshot_date, price, pb, pb_hist_percentile, "
                "ev_ebitda, ev_ebitda_hist_percentile, fcf_yield_ex_sbc "
                "FROM valuation_snapshots ORDER BY ticker, snapshot_date DESC, id DESC"
            ).fetchall()
            for sr in snap_rows:
                t_sym = str(sr["ticker"])
                if t_sym not in latest_snap_by_ticker:
                    latest_snap_by_ticker[t_sym] = dict(sr)
        finally:
            conn.close()

    company_by_ticker = {str(r["ticker"]): r for r in company_rows}
    all_tickers = sorted(
        set(company_by_ticker.keys()) | set((policy_doc.get("tickers") or {}).keys())
    )

    tier_counts: dict[str, int] = {
        "core": 0,
        "strike_zone": 0,
        "watchlist": 0,
        "archived": 0,
        "excluded": 0,
    }
    patrol_enabled_count = 0
    rss_enabled_count = 0
    auto_escalate_count = 0
    would_escalate_count = 0
    total_pending_events = 0

    rows: list[dict[str, Any]] = []
    for t in all_tickers:
        pol = get_ticker_policy(policy_doc, t)
        comp = company_by_ticker.get(t) or {}
        snap = latest_snap_by_ticker.get(t) or {}
        tier = str(pol.get("tier") or "watchlist")
        tier_counts[tier] = tier_counts.get(tier, 0) + 1

        is_inactive_tier = tier in INACTIVE_TRACKING_TIERS
        patrol_on = False if is_inactive_tier else bool(pol.get("patrol_enabled", True))
        rss_on = False if is_inactive_tier else bool(pol.get("rss_enabled", True))
        auto_esc = bool(pol.get("auto_escalate", False))
        would_esc, esc_reason = should_escalate_ticker(pol, snap or None)

        if patrol_on:
            patrol_enabled_count += 1
        if rss_on:
            rss_enabled_count += 1
        if auto_esc:
            auto_escalate_count += 1
        if patrol_on and would_esc:
            would_escalate_count += 1

        try:
            inbox = load_event_inbox(config.app, t)
            pending_cnt = sum(1 for r in inbox if r.get("status") == "pending")
        except Exception:
            pending_cnt = 0
        total_pending_events += pending_cnt

        rows.append(
            {
                "ticker": t,
                "in_database": t in company_by_ticker,
                "company_name": comp.get("company_name") or "",
                "archetype": comp.get("archetype"),
                "tier": tier,
                "patrol_enabled": patrol_on,
                "rss_enabled": rss_on,
                "auto_escalate": auto_esc,
                "strike_zone_val_pctile": pol.get("strike_zone_val_pctile"),
                "notes": pol.get("notes") or "",
                "price": snap.get("price"),
                "snapshot_date": snap.get("snapshot_date"),
                "pb": snap.get("pb"),
                "pb_hist_percentile": snap.get("pb_hist_percentile"),
                "ev_ebitda": snap.get("ev_ebitda"),
                "ev_ebitda_hist_percentile": snap.get("ev_ebitda_hist_percentile"),
                "fcf_yield_ex_sbc": snap.get("fcf_yield_ex_sbc"),
                "would_escalate": would_esc,
                "escalation_reason": esc_reason,
                "pending_events_count": pending_cnt,
            }
        )

    recent_jobs = jobs.list_jobs(limit=12)
    active_job = next(
        (j for j in recent_jobs if j.get("status") in ("queued", "running")),
        None,
    )
    cost_summary = summarize_cost_ledger(config.state_dir, days=30, limit=10)
    latest_tracker = _read_latest_tracker_snapshot(config)

    return {
        "policy_updated_at": policy_doc.get("updated_at"),
        "summary": {
            "total_tickers": len(rows),
            "patrol_enabled_count": patrol_enabled_count,
            "patrol_paused_count": len(rows) - patrol_enabled_count,
            "rss_enabled_count": rss_enabled_count,
            "auto_escalate_count": auto_escalate_count,
            "would_escalate_count": would_escalate_count,
            "total_pending_events": total_pending_events,
            "tier_counts": tier_counts,
        },
        "tickers": rows,
        "jobs": recent_jobs,
        "active_job": active_job,
        "cost_summary": cost_summary,
        "latest_tracker": latest_tracker,
    }


def _parse_optional_bool(payload: dict[str, Any], key: str) -> bool | None:
    if key not in payload or payload[key] is None:
        return None
    val = payload[key]
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
    raise WebUiError(f"字段 {key} 必须为布尔值")


def _parse_optional_pctile(payload: dict[str, Any]) -> tuple[float | None, bool]:
    clear_flag = bool(payload.get("clear_strike_zone_pctile", False))
    if "strike_zone_val_pctile" not in payload:
        return None, clear_flag
    raw = payload["strike_zone_val_pctile"]
    if raw is None or raw == "":
        return None, True
    try:
        fval = float(raw)
    except (TypeError, ValueError) as exc:
        raise WebUiError(f"strike_zone_val_pctile 必须为 (0, 1] 之间的数字: {raw!r}") from exc
    if not (0.0 < fval <= 1.0):
        raise WebUiError(f"strike_zone_val_pctile 必须在 (0, 1] 之间（例如 0.30 代表 30% 分位）: {raw!r}")
    return fval, False


def handle_policy_update(config: McpServerConfig, payload: dict[str, Any]) -> dict[str, Any]:
    init_workspace(config.app)
    raw_ticker = str(payload.get("ticker") or "").strip()
    if not raw_ticker:
        raise WebUiError("缺少 ticker 参数")
    try:
        ticker = validate_ticker(raw_ticker)
        tier = payload.get("tier")
        if tier is not None:
            tier = str(tier).strip().lower()
            if tier not in ALLOWED_TRACKING_TIERS:
                raise WebUiError(f"未知分类 {tier!r}")
        patrol_enabled = _parse_optional_bool(payload, "patrol_enabled")
        auto_escalate = _parse_optional_bool(payload, "auto_escalate")
        rss_enabled = _parse_optional_bool(payload, "rss_enabled")
        sz_pctile, clear_sz = _parse_optional_pctile(payload)
        notes = str(payload["notes"]) if "notes" in payload and payload["notes"] is not None else None
        return set_ticker_policy(
            config.app,
            ticker,
            tier=tier,
            patrol_enabled=patrol_enabled,
            auto_escalate=auto_escalate,
            rss_enabled=rss_enabled,
            strike_zone_val_pctile=sz_pctile,
            clear_strike_zone_pctile=clear_sz,
            notes=notes,
        )
    except (ValueError, TrackingPolicyError) as exc:
        raise WebUiError(str(exc)) from exc


def handle_policy_batch(config: McpServerConfig, payload: dict[str, Any]) -> dict[str, Any]:
    init_workspace(config.app)
    raw_tickers = payload.get("tickers")
    if not isinstance(raw_tickers, list) or not raw_tickers:
        raise WebUiError("请至少勾选 1 家标的")
    try:
        tickers = [validate_ticker(str(t)) for t in raw_tickers]
        tier = payload.get("tier")
        if tier is not None:
            tier = str(tier).strip().lower()
            if tier not in ALLOWED_TRACKING_TIERS:
                raise WebUiError(f"未知分类 {tier!r}")
        patrol_enabled = _parse_optional_bool(payload, "patrol_enabled")
        auto_escalate = _parse_optional_bool(payload, "auto_escalate")
        rss_enabled = _parse_optional_bool(payload, "rss_enabled")
        sz_pctile, clear_sz = _parse_optional_pctile(payload)
        notes = str(payload["notes"]) if "notes" in payload and payload["notes"] is not None else None
        return set_tickers_policy_batch(
            config.app,
            tickers,
            tier=tier,
            patrol_enabled=patrol_enabled,
            auto_escalate=auto_escalate,
            rss_enabled=rss_enabled,
            strike_zone_val_pctile=sz_pctile,
            clear_strike_zone_pctile=clear_sz,
            notes=notes,
        )
    except (ValueError, TrackingPolicyError) as exc:
        raise WebUiError(str(exc)) from exc


def handle_policy_sync(config: McpServerConfig) -> dict[str, Any]:
    init_workspace(config.app)
    return sync_policy_with_db_companies(config.app)


def handle_dispatch_tracking(
    config: McpServerConfig,
    jobs: JobManager,
    payload: dict[str, Any],
) -> dict[str, Any]:
    init_workspace(config.app)
    raw_tickers = payload.get("tickers")
    tickers_opt: list[str] | None = None
    if raw_tickers:
        if not isinstance(raw_tickers, list):
            raise WebUiError("tickers 必须为字符串数组")
        try:
            tickers_opt = [validate_ticker(str(t)) for t in raw_tickers]
        except ValueError as exc:
            raise WebUiError(str(exc)) from exc

    refresh_market = bool(payload.get("refresh_market", True))
    refresh_sec = bool(payload.get("refresh_sec", False))
    refresh_rss = bool(payload.get("refresh_rss", True))
    with_ai = bool(payload.get("with_ai", True))
    force_no_escalate = bool(payload.get("force_no_escalate", False))
    commit_baseline = bool(payload.get("commit_baseline", False))

    def _job(cb: Callable[[str, str], None]) -> dict[str, Any]:
        return run_tracking_cycle(
            config.app,
            tickers_opt,
            refresh_market=refresh_market,
            refresh_sec=refresh_sec,
            refresh_rss=refresh_rss,
            with_ai=with_ai,
            force_no_escalate=force_no_escalate,
            commit_baseline=commit_baseline,
            progress_cb=cb,
        )

    return jobs.submit(
        "tracking_cycle",
        {
            "tickers": tickers_opt or "ALL",
            "refresh_market": refresh_market,
            "refresh_sec": refresh_sec,
            "refresh_rss": refresh_rss,
            "with_ai": with_ai,
            "force_no_escalate": force_no_escalate,
            "commit_baseline": commit_baseline,
            "source": "web_ui",
        },
        _job,
        deduplicate_active=True,
    )


def render_ui_login_page(csrf_token: str, *, error_msg: str | None = None) -> str:
    err_html = f'<div class="err">{html.escape(error_msg)}</div>' if error_msg else ""
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>登录 — 美股投研控制台</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ font-family: system-ui, -apple-system, "Segoe UI", sans-serif; background:#0b1120; color:#e2e8f0; display:flex; align-items:center; justify-content:center; min-height:100vh; margin:0; padding:16px; }}
    .card {{ background:#111827; border:1px solid #334155; border-radius:14px; padding:28px; width:100%; max-width:400px; box-shadow:0 16px 40px rgba(0,0,0,.5); }}
    .badge {{ display:inline-block; font-size:11px; color:#93c5fd; background:rgba(59,130,246,.15); border:1px solid rgba(59,130,246,.35); padding:3px 9px; border-radius:999px; margin-bottom:12px; }}
    h1 {{ font-size:19px; margin:0 0 8px; color:#f8fafc; }}
    p {{ font-size:13px; color:#94a3b8; margin:0 0 18px; line-height:1.5; }}
    .err {{ background:rgba(127,29,29,.65); border:1px solid #991b1b; color:#fecaca; padding:10px 12px; border-radius:8px; margin-bottom:14px; font-size:13px; }}
    label {{ display:block; font-size:13px; margin-bottom:6px; color:#cbd5e1; }}
    input[type=password] {{ width:100%; padding:11px 12px; border-radius:8px; border:1px solid #475569; background:#0f172a; color:#f8fafc; font-size:14px; margin-bottom:16px; outline:none; }}
    input[type=password]:focus {{ border-color:#3b82f6; }}
    button {{ width:100%; padding:11px; border:0; border-radius:8px; background:#2563eb; color:#fff; font-size:14px; font-weight:600; cursor:pointer; }}
    button:hover {{ background:#1d4ed8; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="badge">HARNESS · 私有投研控制台</div>
    <h1>验证 Owner 身份</h1>
    <p>请输入 <code>.env</code> 中的 <code>MCP_OWNER_PASSWORD</code>（或 Bearer Token）以管理标的分类与每日巡检开关。</p>
    {err_html}
    <form method="post" action="/ui/login">
      <input type="hidden" name="csrf_token" value="{html.escape(csrf_token)}" />
      <label for="owner_password">访问密码</label>
      <input id="owner_password" name="owner_password" type="password" required autofocus autocomplete="current-password" />
      <button type="submit">进入控制台</button>
    </form>
  </div>
</body>
</html>"""


def render_ui_app_page(*, csrf_secret: str, auth_required: bool) -> str:
    csrf_json = json.dumps(csrf_secret)
    auth_req_json = "true" if auth_required else "false"
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>美股投研数据库 · 巡检与标的控制台</title>
  <style>
    :root {{
      --bg: #0b1120;
      --panel: #111827;
      --panel-2: #1e293b;
      --border: #293548;
      --text: #e2e8f0;
      --muted: #94a3b8;
      --blue: #3b82f6;
      --blue-d: #2563eb;
      --green: #10b981;
      --amber: #f59e0b;
      --red: #ef4444;
      --purple: #a855f7;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: system-ui, -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
      font-size: 13px;
      line-height: 1.5;
    }}
    .wrap {{ max-width: 1380px; margin: 0 auto; padding: 16px 20px 60px; }}
    .topbar {{
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
      gap: 12px; margin-bottom: 16px; padding-bottom: 14px; border-bottom: 1px solid var(--border);
    }}
    .title-area h1 {{ margin: 0; font-size: 18px; font-weight: 700; color: #f8fafc; }}
    .title-area .sub {{ color: var(--muted); font-size: 12px; margin-top: 2px; }}
    .top-actions {{ display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }}
    .btn {{
      display: inline-flex; align-items: center; gap: 6px;
      padding: 7px 12px; border-radius: 8px; border: 1px solid var(--border);
      background: var(--panel-2); color: var(--text); font-size: 12px; font-weight: 600;
      cursor: pointer; transition: background .15s, border-color .15s, opacity .15s;
    }}
    .btn:hover {{ background: #263449; border-color: #475569; }}
    .btn:disabled {{ opacity: .5; cursor: not-allowed; }}
    .btn-primary {{ background: var(--blue-d); border-color: var(--blue); color: #fff; }}
    .btn-primary:hover {{ background: #1d4ed8; }}
    .btn-emerald {{ background: #065f46; border-color: #10b981; color: #ecfdf5; }}
    .btn-emerald:hover {{ background: #047857; }}
    .btn-amber {{ background: #78350f; border-color: #f59e0b; color: #fef3c7; }}
    .btn-amber:hover {{ background: #92400e; }}
    .btn-danger {{ background: #7f1d1d; border-color: #ef4444; color: #fee2e2; }}
    .btn-danger:hover {{ background: #991b1b; }}
    .btn-sm {{ padding: 4px 9px; font-size: 11px; border-radius: 6px; }}

    .tabs {{ display: flex; gap: 6px; margin-bottom: 14px; flex-wrap: wrap; }}
    .tab {{
      padding: 8px 14px; border-radius: 8px; border: 1px solid transparent;
      background: transparent; color: var(--muted); font-size: 13px; font-weight: 600; cursor: pointer;
    }}
    .tab.active {{ background: var(--panel-2); border-color: var(--border); color: #f8fafc; }}
    .tab:hover:not(.active) {{ color: var(--text); }}

    .kpis {{
      display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
      gap: 10px; margin-bottom: 14px;
    }}
    .kpi {{
      background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 11px 14px;
    }}
    .kpi .label {{ font-size: 11px; color: var(--muted); }}
    .kpi .val {{ font-size: 20px; font-weight: 700; color: #f8fafc; margin-top: 2px; }}
    .kpi .hint {{ font-size: 11px; color: var(--muted); margin-top: 2px; }}

    .job-banner {{
      display: none; background: rgba(30, 58, 138, .32); border: 1px solid rgba(59, 130, 246, .55);
      border-radius: 10px; padding: 12px 14px; margin-bottom: 14px;
    }}
    .job-banner.show {{ display: block; }}
    .job-row {{ display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }}
    .prog-track {{ width: 100%; height: 7px; background: #0f172a; border-radius: 999px; overflow: hidden; margin-top: 8px; }}
    .prog-fill {{ height: 100%; background: linear-gradient(90deg, #3b82f6, #10b981); width: 0%; transition: width .35s; }}

    .toolbar {{
      background: var(--panel); border: 1px solid var(--border); border-radius: 10px;
      padding: 12px 14px; margin-bottom: 12px; display: flex; flex-direction: column; gap: 10px;
    }}
    .filter-row {{ display: flex; flex-wrap: wrap; align-items: center; gap: 8px; justify-content: space-between; }}
    .pills {{ display: flex; flex-wrap: wrap; gap: 6px; }}
    .pill {{
      padding: 5px 10px; border-radius: 999px; border: 1px solid var(--border);
      background: #0f172a; color: var(--muted); font-size: 12px; cursor: pointer;
    }}
    .pill.active {{ background: rgba(59, 130, 246, .2); border-color: var(--blue); color: #bfdbfe; font-weight: 600; }}
    .search-box {{
      background: #0f172a; border: 1px solid var(--border); color: var(--text);
      padding: 6px 10px; border-radius: 8px; font-size: 12px; min-width: 220px; outline: none;
    }}
    .search-box:focus {{ border-color: var(--blue); }}

    .batch-bar {{
      display: none; flex-wrap: wrap; align-items: center; gap: 8px;
      padding-top: 10px; border-top: 1px dashed var(--border);
    }}
    .batch-bar.show {{ display: flex; }}
    .sel-badge {{ background: rgba(59,130,246,.22); color: #93c5fd; border: 1px solid rgba(59,130,246,.4); padding: 4px 10px; border-radius: 999px; font-weight: 600; font-size: 12px; }}

    .table-wrap {{
      background: var(--panel); border: 1px solid var(--border); border-radius: 10px; overflow-x: auto;
    }}
    table {{ width: 100%; border-collapse: collapse; min-width: 980px; }}
    th, td {{ padding: 10px 10px; border-bottom: 1px solid #1f2937; text-align: left; vertical-align: middle; }}
    th {{
      background: #0f172a; color: var(--muted); font-size: 11px; font-weight: 600;
      text-transform: uppercase; letter-spacing: .03em; white-space: nowrap;
    }}
    tr:hover td {{ background: rgba(30, 41, 59, .45); }}
    tr.row-paused td {{ opacity: .72; }}
    .ticker-sym {{ font-size: 14px; font-weight: 700; color: #f8fafc; }}
    .company-sub {{ font-size: 11px; color: var(--muted); max-width: 190px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
    .arch-tag {{ display: inline-block; font-size: 10px; padding: 1px 6px; border-radius: 4px; background: #1e293b; color: #cbd5e1; border: 1px solid #334155; margin-top: 2px; }}

    select.tier-sel {{
      background: #0f172a; color: var(--text); border: 1px solid var(--border);
      border-radius: 6px; padding: 4px 8px; font-size: 12px; font-weight: 600; cursor: pointer;
    }}
    select.tier-core {{ border-color: #f59e0b; color: #fde68a; }}
    select.tier-strike_zone {{ border-color: #10b981; color: #a7f3d0; }}
    select.tier-watchlist {{ border-color: #3b82f6; color: #bfdbfe; }}
    select.tier-archived {{ border-color: #64748b; color: #cbd5e1; }}
    select.tier-excluded {{ border-color: #ef4444; color: #fca5a5; }}

    .switch {{ position: relative; display: inline-block; width: 38px; height: 21px; vertical-align: middle; }}
    .switch input {{ opacity: 0; width: 0; height: 0; }}
    .slider {{
      position: absolute; cursor: pointer; inset: 0; background: #334155; border-radius: 999px; transition: .2s;
    }}
    .slider:before {{
      position: absolute; content: ""; height: 15px; width: 15px; left: 3px; bottom: 3px;
      background: #f8fafc; border-radius: 50%; transition: .2s;
    }}
    .switch input:checked + .slider {{ background: var(--green); }}
    .switch.sw-blue input:checked + .slider {{ background: var(--blue); }}
    .switch.sw-amber input:checked + .slider {{ background: var(--amber); }}
    .switch input:checked + .slider:before {{ transform: translateX(17px); }}
    .switch input:disabled + .slider {{ opacity: .35; cursor: not-allowed; }}

    .pct-box {{ display: inline-flex; align-items: center; gap: 4px; }}
    .pct-input {{
      width: 64px; padding: 4px 6px; border-radius: 6px; border: 1px solid var(--border);
      background: #0f172a; color: var(--text); font-size: 12px;
    }}
    .esc-hit {{
      display: inline-block; margin-top: 3px; font-size: 10px; padding: 2px 6px; border-radius: 4px;
      background: rgba(245,158,11,.18); border: 1px solid rgba(245,158,11,.45); color: #fcd34d;
    }}
    .val-txt {{ font-size: 12px; color: #cbd5e1; white-space: nowrap; }}
    .pending-badge {{
      display: inline-block; font-size: 11px; padding: 2px 7px; border-radius: 999px; font-weight: 600;
      background: rgba(59,130,246,.16); color: #93c5fd; border: 1px solid rgba(59,130,246,.35);
    }}
    .pending-badge.zero {{ background: #1e293b; color: #64748b; border-color: #334155; }}
    .notes-cell {{ max-width: 240px; }}
    .notes-preview {{ font-size: 11px; color: var(--muted); display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }}

    .panel-box {{
      background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 16px;
    }}
    .md-pre {{
      white-space: pre-wrap; word-break: break-word; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 12px; line-height: 1.6; color: #cbd5e1; background: #0f172a; padding: 14px; border-radius: 8px; border: 1px solid var(--border); max-height: 70vh; overflow: auto;
    }}

    .modal-backdrop {{
      display: none; position: fixed; inset: 0; background: rgba(0,0,0,.65);
      align-items: center; justify-content: center; padding: 16px; z-index: 50;
    }}
    .modal-backdrop.show {{ display: flex; }}
    .modal {{
      background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
      padding: 20px; width: 100%; max-width: 480px; box-shadow: 0 20px 50px rgba(0,0,0,.6);
    }}
    .modal h3 {{ margin: 0 0 10px; font-size: 16px; }}
    .modal textarea {{
      width: 100%; min-height: 96px; padding: 10px; border-radius: 8px; border: 1px solid var(--border);
      background: #0f172a; color: var(--text); font-size: 13px; resize: vertical;
    }}
    .chk-row {{ display: flex; align-items: center; gap: 8px; margin: 8px 0; font-size: 13px; color: #cbd5e1; cursor: pointer; }}
    .modal-foot {{ display: flex; justify-content: flex-end; gap: 8px; margin-top: 14px; }}

    .toast {{
      position: fixed; right: 20px; bottom: 20px; z-index: 60;
      background: #1e293b; border: 1px solid #475569; color: #f8fafc;
      padding: 10px 14px; border-radius: 9px; font-size: 12px; font-weight: 600;
      box-shadow: 0 12px 28px rgba(0,0,0,.45); display: none;
    }}
    .toast.show {{ display: block; }}
    .toast.ok {{ border-color: var(--green); background: #064e3b; }}
    .toast.err {{ border-color: var(--red); background: #7f1d1d; }}
    .hidden {{ display: none !important; }}
  </style>
</head>
<body>
<div class="wrap">
  <div class="topbar">
    <div class="title-area">
      <h1>美股投研数据库 · 巡检与标的控制台</h1>
      <div class="sub" id="sub-meta">加载中...</div>
    </div>
    <div class="top-actions">
      <button class="btn" id="btn-sync" onclick="syncFromDb()">同步数据库标的</button>
      <button class="btn btn-primary" onclick="openRunModal(false)">手动触发全池巡检</button>
      <button class="btn" onclick="loadDashboard()">刷新</button>
      <form method="post" action="/ui/logout" style="margin:0" id="logout-form">
        <input type="hidden" name="csrf_token" value="{html.escape(csrf_secret)}" />
        <button class="btn" type="submit">退出登录</button>
      </form>
    </div>
  </div>

  <div class="job-banner" id="job-banner">
    <div class="job-row">
      <div>
        <strong id="job-title">后台巡检运行中</strong>
        <span style="color:var(--muted); margin-left:8px" id="job-msg"></span>
      </div>
      <div style="font-size:12px; color:#bfdbfe" id="job-eta"></div>
    </div>
    <div class="prog-track"><div class="prog-fill" id="job-prog"></div></div>
  </div>

  <div class="tabs">
    <button class="tab active" data-tab="policy" onclick="switchTab('policy')">标的分类与巡检开关</button>
    <button class="tab" data-tab="briefing" onclick="switchTab('briefing')">巡检简报</button>
    <button class="tab" data-tab="ops" onclick="switchTab('ops')">任务队列 &amp; API 开销</button>
  </div>

  <div id="tab-policy">
    <div class="kpis" id="kpi-grid"></div>

    <div class="toolbar">
      <div class="filter-row">
        <div class="pills" id="filter-pills">
          <button class="pill active" data-filter="all" onclick="setFilter('all')">全部</button>
          <button class="pill" data-filter="patrol_on" onclick="setFilter('patrol_on')">巡检开启</button>
          <button class="pill" data-filter="patrol_off" onclick="setFilter('patrol_off')">已暂停巡检</button>
          <button class="pill" data-filter="core" onclick="setFilter('core')">core</button>
          <button class="pill" data-filter="strike_zone" onclick="setFilter('strike_zone')">strike_zone</button>
          <button class="pill" data-filter="watchlist" onclick="setFilter('watchlist')">watchlist</button>
          <button class="pill" data-filter="archived" onclick="setFilter('archived')">archived</button>
          <button class="pill" data-filter="excluded" onclick="setFilter('excluded')">excluded</button>
          <button class="pill" data-filter="pending" onclick="setFilter('pending')">有积压事件</button>
        </div>
        <div style="display:flex; gap:8px; align-items:center;">
          <input class="search-box" id="search-input" placeholder="搜索代码 / 公司名 / 备注..." oninput="renderTable()" />
          <button class="btn btn-sm" onclick="selectVisible()">全选当前筛选</button>
          <button class="btn btn-sm" onclick="clearSelection()">清空勾选</button>
        </div>
      </div>

      <div class="batch-bar" id="batch-bar">
        <span class="sel-badge" id="sel-count">已选 0 家</span>
        <select class="tier-sel" id="batch-tier">
          <option value="">-- 批量切换分类 --</option>
          <option value="core">core（核心持仓）</option>
          <option value="strike_zone">strike_zone（击球区）</option>
          <option value="watchlist">watchlist（观察池）</option>
          <option value="archived">archived（冷处理归档）</option>
          <option value="excluded">excluded（已排除淘汰）</option>
        </select>
        <button class="btn btn-sm btn-primary" onclick="applyBatchTier()">应用分类</button>
        <button class="btn btn-sm btn-emerald" onclick="applyBatch({{patrol_enabled: true}})">批量开启巡检</button>
        <button class="btn btn-sm btn-amber" onclick="applyBatch({{patrol_enabled: false}})">批量暂停巡检</button>
        <button class="btn btn-sm" onclick="applyBatch({{rss_enabled: true}})">批量开 RSS</button>
        <button class="btn btn-sm" onclick="applyBatch({{rss_enabled: false}})">批量关 RSS</button>
        <button class="btn btn-sm" onclick="applyBatch({{auto_escalate: false, clear_strike_zone_pctile: true}})">批量禁用高阶升级</button>
        <button class="btn btn-sm btn-primary" onclick="openRunModal(true)">巡检选中标的</button>
      </div>
    </div>

    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th style="width:36px;"><input type="checkbox" id="chk-all" onchange="toggleSelectAllVisible(this.checked)" /></th>
            <th>标的 / 原型</th>
            <th>分类（Tier）</th>
            <th title="独立总开关：关闭后每日定时巡检直接跳过该标的，但保留原有分类">每日巡检</th>
            <th title="是否抓取 Yahoo 个股 RSS 新闻并做 AI 初筛">Yahoo RSS</th>
            <th title="是否允许在发现 CHALLENGES 时升级调用高阶模型（如 hydrogen），或设置估值分位阈值">高阶升级 / 击球阈值</th>
            <th>估值分位 &amp; 事件积压</th>
            <th>策略备注</th>
          </tr>
        </thead>
        <tbody id="ticker-tbody"></tbody>
      </table>
    </div>
  </div>

  <div id="tab-briefing" class="hidden">
    <div class="panel-box">
      <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:10px;">
        <div>
          <strong style="font-size:15px;">巡检简报归档浏览</strong>
          <div style="font-size:12px; color:var(--muted)" id="briefing-meta"></div>
        </div>
        <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
          <select class="tier-sel" id="briefing-select" onchange="selectBriefing(this.value)"></select>
          <button class="btn btn-sm" onclick="loadDashboard()">刷新简报</button>
        </div>
      </div>
      <pre class="md-pre" id="briefing-md">暂无简报记录</pre>
    </div>
  </div>

  <div id="tab-ops" class="hidden">
    <div class="kpis" id="cost-kpis"></div>
    <div class="panel-box" style="margin-bottom:14px;">
      <strong style="font-size:14px;">本月分模型调用明细</strong>
      <div class="table-wrap" style="margin-top:10px;">
        <table>
          <thead>
            <tr><th>模型</th><th>调用次数</th><th>输入 Token（命中缓存）</th><th>输出 Token</th><th>估算开销</th></tr>
          </thead>
          <tbody id="model-cost-tbody"></tbody>
        </table>
      </div>
    </div>
    <div class="panel-box">
      <strong style="font-size:14px;">最近后台任务队列</strong>
      <div class="table-wrap" style="margin-top:10px;">
        <table>
          <thead>
            <tr><th>Job ID</th><th>类型</th><th>标的</th><th>状态</th><th>进度 / 耗时</th><th>模型开销</th></tr>
          </thead>
          <tbody id="jobs-tbody"></tbody>
        </table>
      </div>
    </div>
  </div>
</div>

<!-- 备注编辑弹窗 -->
<div class="modal-backdrop" id="notes-modal">
  <div class="modal">
    <h3 id="notes-modal-title">编辑策略备注</h3>
    <textarea id="notes-textarea" placeholder="填写该标的的跟踪关注重点..."></textarea>
    <div class="modal-foot">
      <button class="btn" onclick="closeModal('notes-modal')">取消</button>
      <button class="btn btn-primary" onclick="saveNotesModal()">保存备注</button>
    </div>
  </div>
</div>

<!-- 触发巡检弹窗 -->
<div class="modal-backdrop" id="run-modal">
  <div class="modal">
    <h3 id="run-modal-title">手动触发动态巡检</h3>
    <p style="font-size:12px; color:var(--muted); margin:0 0 12px;" id="run-modal-desc"></p>
    <label class="chk-row"><input type="checkbox" id="opt-sec" /> 同时增量抓取 SEC 披露与重算（较慢，约每家多耗时 10–15 秒）</label>
    <label class="chk-row"><input type="checkbox" id="opt-market" checked /> 刷新 Yahoo 行情与估值分位</label>
    <label class="chk-row"><input type="checkbox" id="opt-rss" checked /> 抓取 Yahoo 个股 RSS 新闻</label>
    <label class="chk-row"><input type="checkbox" id="opt-ai" checked /> 启用 AI 初筛与门控复核（不勾选则仅 0 Token 采集与 Diff）</label>
    <label class="chk-row"><input type="checkbox" id="opt-no-esc" /> 强制仅跑轻量 Triage（禁止触发高阶模型）</label>
    <div class="modal-foot">
      <button class="btn" onclick="closeModal('run-modal')">取消</button>
      <button class="btn btn-primary" onclick="submitRunTracking()">加入后台单并发队列</button>
    </div>
  </div>
</div>

<div class="toast" id="toast"></div>

<script>
const CSRF_SECRET = {csrf_json};
const AUTH_REQUIRED = {auth_req_json};
let state = {{
  dashboard: null,
  filter: 'all',
  selected: new Set(),
  notesTicker: null,
  runSubsetMode: false,
  pollTimer: null
}};

if (!AUTH_REQUIRED) {{
  document.getElementById('logout-form').classList.add('hidden');
}}

function escapeHtml(s) {{
  return String(s ?? '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
}}

function showToast(msg, type = 'ok') {{
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.className = 'toast show ' + type;
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 3200);
}}

async function apiFetch(url, options = {{}}) {{
  const headers = Object.assign({{}}, options.headers || {{}});
  if (options.method && options.method !== 'GET') {{
    headers['Content-Type'] = 'application/json';
    if (CSRF_SECRET) headers['X-CSRF-Token'] = CSRF_SECRET;
  }}
  const resp = await fetch(url, Object.assign({{}}, options, {{ headers }}));
  if (resp.status === 401) {{
    location.reload();
    throw new Error('登录已过期');
  }}
  const data = await resp.json().catch(() => ({{}}));
  if (!resp.ok) {{
    throw new Error(data.error_description || data.error || ('HTTP ' + resp.status));
  }}
  return data;
}}

function switchTab(name) {{
  document.querySelectorAll('.tab').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
  ['policy', 'briefing', 'ops'].forEach(t => {{
    document.getElementById('tab-' + t).classList.toggle('hidden', t !== name);
  }});
}}

function setFilter(f) {{
  state.filter = f;
  document.querySelectorAll('#filter-pills .pill').forEach(p => p.classList.toggle('active', p.dataset.filter === f));
  renderTable();
}}

function filteredTickers() {{
  if (!state.dashboard) return [];
  const q = document.getElementById('search-input').value.trim().toLowerCase();
  return state.dashboard.tickers.filter(row => {{
    if (state.filter === 'patrol_on' && !row.patrol_enabled) return false;
    if (state.filter === 'patrol_off' && row.patrol_enabled) return false;
    if (['core', 'strike_zone', 'watchlist', 'archived', 'excluded'].includes(state.filter) && row.tier !== state.filter) return false;
    if (state.filter === 'pending' && !(row.pending_events_count > 0)) return false;
    if (q) {{
      const hay = (row.ticker + ' ' + row.company_name + ' ' + row.notes + ' ' + (row.archetype || '')).toLowerCase();
      if (!hay.includes(q)) return false;
    }}
    return true;
  }});
}}

function updateBatchBar() {{
  const bar = document.getElementById('batch-bar');
  const n = state.selected.size;
  bar.classList.toggle('show', n > 0);
  document.getElementById('sel-count').textContent = `已选 ${{n}} 家`;
  const vis = filteredTickers();
  const chkAll = document.getElementById('chk-all');
  chkAll.checked = vis.length > 0 && vis.every(r => state.selected.has(r.ticker));
}}

function toggleRowSelect(ticker, checked) {{
  if (checked) state.selected.add(ticker);
  else state.selected.delete(ticker);
  updateBatchBar();
}}

function toggleSelectAllVisible(checked) {{
  filteredTickers().forEach(r => {{
    if (checked) state.selected.add(r.ticker);
    else state.selected.delete(r.ticker);
  }});
  renderTable();
}}

function selectVisible() {{
  toggleSelectAllVisible(true);
}}

function clearSelection() {{
  state.selected.clear();
  renderTable();
}}

function fmtPctile(v) {{
  if (v === null || v === undefined) return '—';
  return Math.round(Number(v) * 100) + '%';
}}

function renderKpis() {{
  const d = state.dashboard;
  const s = d.summary;
  const cs = d.cost_summary || {{}};
  const m = cs.this_month || {{}};
  const today = cs.today || {{}};
  const monthCost = m.cost_usd !== undefined && m.cost_usd !== null ? `$${{Number(m.cost_usd).toFixed(4)}} (¥${{Number(m.cost_cny || 0).toFixed(2)}})` : '—';
  const todayCost = today.cost_usd !== undefined && today.cost_usd !== null ? `$${{Number(today.cost_usd).toFixed(4)}} (¥${{Number(today.cost_cny || 0).toFixed(2)}})` : '—';

  document.getElementById('kpi-grid').innerHTML = `
    <div class="kpi"><div class="label">每日巡检已开启</div><div class="val">${{s.patrol_enabled_count}} / ${{s.total_tickers}}</div><div class="hint">已暂停 ${{s.patrol_paused_count}} 家</div></div>
    <div class="kpi"><div class="label">分类分布</div><div class="val" style="font-size:15px;">C:${{s.tier_counts.core}} · SZ:${{s.tier_counts.strike_zone}} · W:${{s.tier_counts.watchlist}}</div><div class="hint">归档 ${{s.tier_counts.archived}} · 排除 ${{s.tier_counts.excluded}}</div></div>
    <div class="kpi"><div class="label">会触发高阶复核</div><div class="val" style="color:${{s.would_escalate_count > 0 ? '#fbbf24' : '#f8fafc'}}">${{s.would_escalate_count}} 家</div><div class="hint">含估值已落入阈值区的标的</div></div>
    <div class="kpi"><div class="label">待初筛事件积压</div><div class="val">${{s.total_pending_events}} 条</div><div class="hint">RSS 已开启 ${{s.rss_enabled_count}} 家</div></div>
    <div class="kpi"><div class="label">本月 API 开销</div><div class="val" style="font-size:16px;">${{monthCost}}</div><div class="hint">今日 ${{todayCost}} · 本月 ${{m.calls || 0}} 次调用</div></div>
  `;

  document.getElementById('sub-meta').textContent =
    `策略更新：${{d.policy_updated_at || '—'}} · 总计 ${{s.total_tickers}} 家标的 · 单并发队列保护已启用`;
}}

function renderTable() {{
  const tbody = document.getElementById('ticker-tbody');
  const rows = filteredTickers();
  if (!rows.length) {{
    tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;color:var(--muted);padding:28px;">没有匹配的标的</td></tr>';
    updateBatchBar();
    return;
  }}

  tbody.innerHTML = rows.map(r => {{
    const isInactiveTier = r.tier === 'archived' || r.tier === 'excluded';
    const checked = state.selected.has(r.ticker) ? 'checked' : '';
    const pctVal = r.strike_zone_val_pctile !== null && r.strike_zone_val_pctile !== undefined ? r.strike_zone_val_pctile : '';
    const escBadge = (r.patrol_enabled && r.would_escalate)
      ? `<div class="esc-hit" title="${{escapeHtml(r.escalation_reason)}}">⚡ 命中门控：会调高阶模型</div>`
      : '';
    const pendingCls = r.pending_events_count > 0 ? 'pending-badge' : 'pending-badge zero';
    const rowCls = r.patrol_enabled ? '' : 'row-paused';

    return `<tr class="${{rowCls}}">
      <td><input type="checkbox" ${{checked}} onchange="toggleRowSelect('${{escapeHtml(r.ticker)}}', this.checked)" /></td>
      <td>
        <div class="ticker-sym">${{escapeHtml(r.ticker)}}</div>
        <div class="company-sub" title="${{escapeHtml(r.company_name)}}">${{escapeHtml(r.company_name || '未入库名称')}}</div>
        ${{r.archetype ? `<span class="arch-tag">${{escapeHtml(r.archetype)}}</span>` : ''}}
      </td>
      <td>
        <select class="tier-sel tier-${{escapeHtml(r.tier)}}" onchange="updateSingle('${{escapeHtml(r.ticker)}}', {{tier: this.value}})">
          <option value="core" ${{r.tier==='core'?'selected':''}}>core（核心）</option>
          <option value="strike_zone" ${{r.tier==='strike_zone'?'selected':''}}>strike_zone（击球区）</option>
          <option value="watchlist" ${{r.tier==='watchlist'?'selected':''}}>watchlist（观察池）</option>
          <option value="archived" ${{r.tier==='archived'?'selected':''}}>archived（归档）</option>
          <option value="excluded" ${{r.tier==='excluded'?'selected':''}}>excluded（排除）</option>
        </select>
      </td>
      <td>
        <label class="switch" title="${{isInactiveTier ? '归档/排除档位自动停用每日巡检，切换回活跃分类即可恢复' : '开启/暂停每日定时巡检'}}">
          <input type="checkbox" ${{r.patrol_enabled?'checked':''}} ${{isInactiveTier?'disabled':''}}
            onchange="updateSingle('${{escapeHtml(r.ticker)}}', {{patrol_enabled: this.checked}})" />
          <span class="slider"></span>
        </label>
      </td>
      <td>
        <label class="switch sw-blue" title="开启/关闭每日 Yahoo 个股 RSS 新闻抓取">
          <input type="checkbox" ${{r.rss_enabled?'checked':''}} ${{isInactiveTier?'disabled':''}}
            onchange="updateSingle('${{escapeHtml(r.ticker)}}', {{rss_enabled: this.checked}})" />
          <span class="slider"></span>
        </label>
      </td>
      <td>
        <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
          <label class="switch sw-amber" title="无条件自动升级高阶模型（auditor）">
            <input type="checkbox" ${{r.auto_escalate?'checked':''}} ${{isInactiveTier?'disabled':''}}
              onchange="updateSingle('${{escapeHtml(r.ticker)}}', {{auto_escalate: this.checked}})" />
            <span class="slider"></span>
          </label>
          <div class="pct-box" title="估值分位触发阈值（0~1，例如 0.35 表示 P/B 或 EV/EBITDA 低于 35% 分位时升级）">
            <input class="pct-input" type="number" step="0.05" min="0.01" max="1" placeholder="分位阈值"
              value="${{escapeHtml(pctVal)}}" ${{isInactiveTier?'disabled':''}}
              onchange="updatePctile('${{escapeHtml(r.ticker)}}', this.value)" />
            ${{pctVal !== '' && !isInactiveTier ? `<button class="btn btn-sm" title="清除阈值" onclick="updateSingle('${{escapeHtml(r.ticker)}}', {{clear_strike_zone_pctile: true}})">×</button>` : ''}}
          </div>
        </div>
        ${{escBadge}}
      </td>
      <td>
        <div class="val-txt">P/B <strong>${{fmtPctile(r.pb_hist_percentile)}}</strong> · EV/EBITDA <strong>${{fmtPctile(r.ev_ebitda_hist_percentile)}}</strong></div>
        <div style="margin-top:4px;"><span class="${{pendingCls}}">待筛 ${{r.pending_events_count}} 条</span></div>
      </td>
      <td class="notes-cell">
        <div class="notes-preview" title="${{escapeHtml(r.notes)}}">${{escapeHtml(r.notes || '—')}}</div>
        <button class="btn btn-sm" style="margin-top:4px;" onclick="openNotesModal('${{escapeHtml(r.ticker)}}')">编辑</button>
      </td>
    </tr>`;
  }}).join('');
  updateBatchBar();
}}

function renderBriefingAndOps() {{
  const d = state.dashboard;
  const lt = d.latest_tracker || {{}};
  const meta = lt.meta || {{}};
  const avail = lt.available_briefings || [];
  const selEl = document.getElementById('briefing-select');
  if (avail.length) {{
    const currSel = selEl.value && avail.some(x => x.name === selEl.value) ? selEl.value : lt.selected_name;
    selEl.innerHTML = avail.map(b =>
      `<option value="${{escapeHtml(b.name)}}" ${{b.name===currSel?'selected':''}}>${{escapeHtml(b.name)}} (${{(b.size_bytes/1024).toFixed(1)}} KB)</option>`
    ).join('');
  }} else {{
    selEl.innerHTML = '<option value="">暂无简报文件</option>';
  }}
  document.getElementById('briefing-meta').textContent = lt.exists
    ? `当前显示：${{lt.selected_name || '—'}} · 最近巡检：${{meta.generated_at || '—'}} · 标的：${{meta.tickers_count ?? '—'}} 家 · 挑战：${{(meta.challenged_tickers || []).join(', ') || '无'}} · 升级：${{(meta.escalated_tickers || []).join(', ') || '无'}}`
    : '尚未生成简报';
  document.getElementById('briefing-md').textContent = lt.markdown || '暂无最新简报内容。';

  const cs = d.cost_summary || {{}};
  const renderBucket = (lbl, b) => `
    <div class="kpi">
      <div class="label">${{lbl}}</div>
      <div class="val" style="font-size:16px;">$${{Number(b?.cost_usd || 0).toFixed(4)}} (¥${{Number(b?.cost_cny || 0).toFixed(2)}})</div>
      <div class="hint">${{b?.runs || 0}} 次任务 · ${{b?.calls || 0}} 次调用</div>
    </div>`;
  document.getElementById('cost-kpis').innerHTML =
    renderBucket('今日开销', cs.today) +
    renderBucket('近 7 日开销', cs.last_7_days) +
    renderBucket('本月开销', cs.this_month) +
    renderBucket('历史累计', cs.all_time);

  const byMod = cs.by_model_this_month || {{}};
  const modRows = Object.entries(byMod);
  document.getElementById('model-cost-tbody').innerHTML = modRows.length ? modRows.map(([m, s]) => `
    <tr>
      <td><code>${{escapeHtml(m)}}</code></td>
      <td>${{s.calls}}</td>
      <td>${{Number(s.prompt_tokens || 0).toLocaleString()}} (${{Number(s.cached_tokens || 0).toLocaleString()}})</td>
      <td>${{Number(s.completion_tokens || 0).toLocaleString()}}</td>
      <td>$${{Number(s.cost_usd || 0).toFixed(4)}} / ¥${{Number(s.cost_cny || 0).toFixed(2)}}</td>
    </tr>`).join('') : '<tr><td colspan="5" style="color:var(--muted);text-align:center;">本月暂无 API 调用记录</td></tr>';

  const jobs = d.jobs || [];
  document.getElementById('jobs-tbody').innerHTML = jobs.length ? jobs.map(j => {{
    const tickers = Array.isArray(j.params?.tickers) ? j.params.tickers.join(', ') : (j.params?.tickers || 'ALL');
    const cost = j.cost_summary ? `$${{Number(j.cost_summary.cost_usd || 0).toFixed(4)}} (¥${{Number(j.cost_summary.cost_cny || 0).toFixed(2)}})` : '—';
    return `<tr>
      <td><code>${{escapeHtml(j.job_id)}}</code></td>
      <td>${{escapeHtml(j.job_type)}}</td>
      <td style="max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${{escapeHtml(tickers)}}">${{escapeHtml(tickers)}}</td>
      <td>${{escapeHtml(j.status)}}</td>
      <td>${{escapeHtml(j.progress_summary || '')}}</td>
      <td>${{cost}}</td>
    </tr>`;
  }}).join('') : '<tr><td colspan="6" style="color:var(--muted);text-align:center;">暂无任务记录</td></tr>';
}}

function updateJobBanner(activeJob) {{
  const banner = document.getElementById('job-banner');
  if (!activeJob) {{
    banner.classList.remove('show');
    if (state.pollTimer) {{
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }}
    return;
  }}
  banner.classList.add('show');
  document.getElementById('job-title').textContent = `后台任务 ${{activeJob.job_id}} (${{activeJob.status}})`;
  document.getElementById('job-msg').textContent = activeJob.progress_message || '';
  document.getElementById('job-eta').textContent = activeJob.progress_summary || '';
  document.getElementById('job-prog').style.width = `${{Math.min(100, Math.max(3, activeJob.progress_pct || 0))}}%`;
  if (!state.pollTimer) {{
    state.pollTimer = setInterval(pollActiveJob, 2500);
  }}
}}

async function pollActiveJob() {{
  try {{
    const data = await apiFetch('/api/ui/jobs');
    if (data.active_job) {{
      updateJobBanner(data.active_job);
    }} else {{
      updateJobBanner(null);
      showToast('后台巡检任务已完成，已刷新最新数据');
      await loadDashboard();
    }}
  }} catch (e) {{
    // 轮询偶发网络抖动不弹窗打扰
  }}
}}

async function selectBriefing(name) {{
  if (!name) return;
  try {{
    const res = await apiFetch('/api/ui/briefing?name=' + encodeURIComponent(name));
    document.getElementById('briefing-md').textContent = res.markdown || '';
    if (state.dashboard?.latest_tracker) {{
      state.dashboard.latest_tracker.selected_name = res.name;
      state.dashboard.latest_tracker.markdown = res.markdown;
    }}
  }} catch (e) {{
    showToast('读取简报失败: ' + e.message, 'err');
  }}
}}

async function loadDashboard() {{
  try {{
    state.dashboard = await apiFetch('/api/ui/dashboard');
    renderKpis();
    renderTable();
    renderBriefingAndOps();
    updateJobBanner(state.dashboard.active_job);
  }} catch (e) {{
    showToast('加载失败: ' + e.message, 'err');
  }}
}}

async function updateSingle(ticker, patch) {{
  try {{
    await apiFetch('/api/ui/policy/update', {{
      method: 'POST',
      body: JSON.stringify(Object.assign({{ ticker }}, patch))
    }});
    showToast(`已更新 ${{ticker}}`);
    await loadDashboard();
  }} catch (e) {{
    showToast(e.message, 'err');
    await loadDashboard();
  }}
}}

function updatePctile(ticker, rawVal) {{
  const s = String(rawVal || '').trim();
  if (!s) {{
    updateSingle(ticker, {{ clear_strike_zone_pctile: true }});
    return;
  }}
  updateSingle(ticker, {{ strike_zone_val_pctile: Number(s) }});
}}

async function applyBatch(patch) {{
  const tickers = Array.from(state.selected);
  if (!tickers.length) return;
  try {{
    const res = await apiFetch('/api/ui/policy/batch', {{
      method: 'POST',
      body: JSON.stringify(Object.assign({{ tickers }}, patch))
    }});
    showToast(`已批量更新 ${{res.updated_count}} 家标的`);
    await loadDashboard();
  }} catch (e) {{
    showToast(e.message, 'err');
  }}
}}

function applyBatchTier() {{
  const tier = document.getElementById('batch-tier').value;
  if (!tier) {{
    showToast('请先选择目标分类', 'err');
    return;
  }}
  applyBatch({{ tier }});
}}

async function syncFromDb() {{
  try {{
    const res = await apiFetch('/api/ui/policy/sync', {{ method: 'POST', body: '{{}}' }});
    const added = (res.added_tickers || []).length;
    showToast(added ? `已同步新增 ${{added}} 家标的` : '策略表已与数据库一致，无新增标的');
    await loadDashboard();
  }} catch (e) {{
    showToast(e.message, 'err');
  }}
}}

function openNotesModal(ticker) {{
  const row = state.dashboard?.tickers.find(x => x.ticker === ticker);
  state.notesTicker = ticker;
  document.getElementById('notes-modal-title').textContent = `编辑 ${{ticker}} 策略备注`;
  document.getElementById('notes-textarea').value = row?.notes || '';
  document.getElementById('notes-modal').classList.add('show');
}}

async function saveNotesModal() {{
  if (!state.notesTicker) return;
  const notes = document.getElementById('notes-textarea').value;
  closeModal('notes-modal');
  await updateSingle(state.notesTicker, {{ notes }});
}}

function openRunModal(subsetOnly) {{
  state.runSubsetMode = subsetOnly;
  const sel = Array.from(state.selected);
  if (subsetOnly && !sel.length) {{
    showToast('请先勾选需要巡检的标的', 'err');
    return;
  }}
  document.getElementById('run-modal-title').textContent = subsetOnly
    ? `手动巡检选中标的 (${{sel.length}} 家)`
    : '手动触发全池活跃巡检';
  document.getElementById('run-modal-desc').textContent = subsetOnly
    ? `将仅对已勾选标的 [${{sel.join(', ')}}] 执行串行增量巡检。`
    : '将对全部「每日巡检已开启」的活跃标的串行执行增量巡检（自动跳过已暂停、archived 与 excluded）。';
  document.getElementById('run-modal').classList.add('show');
}}

async function submitRunTracking() {{
  const payload = {{
    tickers: state.runSubsetMode ? Array.from(state.selected) : null,
    refresh_sec: document.getElementById('opt-sec').checked,
    refresh_market: document.getElementById('opt-market').checked,
    refresh_rss: document.getElementById('opt-rss').checked,
    with_ai: document.getElementById('opt-ai').checked,
    force_no_escalate: document.getElementById('opt-no-esc').checked,
  }};
  closeModal('run-modal');
  try {{
    const snap = await apiFetch('/api/ui/tracking/run', {{
      method: 'POST',
      body: JSON.stringify(payload)
    }});
    showToast(snap.deduplicated ? `复用了进行中的任务 ${{snap.job_id}}` : `已加入后台队列 (${{snap.job_id}})`);
    updateJobBanner(snap);
  }} catch (e) {{
    showToast(e.message, 'err');
  }}
}}

function closeModal(id) {{
  document.getElementById(id).classList.remove('show');
}}

loadDashboard();
</script>
</body>
</html>"""
