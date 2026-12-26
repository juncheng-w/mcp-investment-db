"""Dashboard, tracking policy, briefing, and job API handlers for modules/web_console."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote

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
from modules.mcp_server.config import McpServerConfig
from modules.mcp_server.jobs import JobManager
from modules.qualitative_curator import summarize_cost_ledger


class WebUiError(ValueError):
    """Web 控制台请求参数或业务校验错误（HTTP 400）。"""


class WebUiNotFoundError(WebUiError):
    """Web 控制台请求的资源或路由不存在（HTTP 404）。"""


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
    return [{"name": p.name, "size_bytes": p.stat().st_size} for p in files]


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
        "core": 0, "strike_zone": 0, "watchlist": 0, "archived": 0, "excluded": 0,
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


def dispatch_ui_get_api(path: str, qs: dict[str, str], *, config: McpServerConfig, jobs: JobManager) -> dict[str, Any]:
    """Unified dispatcher for authenticated GET /api/ui/* endpoints."""
    if path == "/api/ui/dashboard":
        return build_dashboard_payload(config, jobs)
    if path == "/api/ui/jobs":
        recent_jobs = jobs.list_jobs(limit=12)
        active_job = next((j for j in recent_jobs if j.get("status") in ("queued", "running")), None)
        return {"jobs": recent_jobs, "active_job": active_job}
    if path == "/api/ui/briefing":
        return handle_get_briefing(config, qs.get("name"))
    if path == "/api/ui/logic-horizon":
        from .horizon_api import handle_get_logic_horizon
        return handle_get_logic_horizon(config, qs)
    if path.startswith("/api/ui/logic-commit/"):
        suffix = unquote(path[len("/api/ui/logic-commit/"):]).strip()
        if not suffix:
            raise WebUiNotFoundError("Missing commit_id")
        from .horizon_api import handle_get_logic_commit
        return handle_get_logic_commit(config, suffix, qs)
    if path.startswith("/api/ui/logic-claim/"):
        suffix = unquote(path[len("/api/ui/logic-claim/"):]).strip()
        if not suffix:
            raise WebUiNotFoundError("Missing claim_id")
        from .horizon_api import handle_get_logic_claim
        return handle_get_logic_claim(config, suffix, qs)
    if path == "/api/ui/forward-ledger/report":
        from .forward_ledger_api import handle_get_forward_ledger_report
        return handle_get_forward_ledger_report(config, qs)
    if path.startswith("/api/ui/cards"):
        from .cards_api import dispatch_cards_get
        if (res := dispatch_cards_get(path, qs, config)) is not None:
            return res
    if path.startswith("/api/ui/cockpit"):
        from .cockpit_api import dispatch_cockpit_get
        if (res := dispatch_cockpit_get(path, qs, config)) is not None:
            return res
    if path.startswith("/api/ui/pipelines"):
        from .pipelines_api import dispatch_pipelines_get
        if (res := dispatch_pipelines_get(path, qs, config, jobs)) is not None:
            return res
    if path.startswith("/api/ui/history"):
        from .history_api import dispatch_history_get
        if (res := dispatch_history_get(path, qs, config, jobs)) is not None:
            return res
    from .entity_api import dispatch_entity_get
    if (res := dispatch_entity_get(path, qs, config)) is not None:
        return res
    raise WebUiNotFoundError(f"Unknown endpoint: {path}")


def dispatch_ui_post_api(path: str, body: dict[str, Any], *, config: McpServerConfig, jobs: JobManager) -> dict[str, Any]:
    """Unified dispatcher for authenticated + CSRF-checked POST /api/ui/* endpoints."""
    simple = {
        "/api/ui/policy/update": lambda: handle_policy_update(config, body),
        "/api/ui/policy/batch": lambda: handle_policy_batch(config, body),
        "/api/ui/policy/sync": lambda: handle_policy_sync(config),
        "/api/ui/tracking/run": lambda: handle_dispatch_tracking(config, jobs, body),
    }
    if path in simple:
        return simple[path]()
    if path.startswith("/api/ui/cards"):
        from .cards_api import dispatch_cards_post
        if (res := dispatch_cards_post(path, body, config, jobs=jobs)) is not None:
            return res
    if path.startswith("/api/ui/pipelines"):
        from .pipelines_api import dispatch_pipelines_post
        if (res := dispatch_pipelines_post(path, body, config, jobs)) is not None:
            return res
    if path.startswith("/api/ui/history"):
        from .history_api import dispatch_history_post
        if (res := dispatch_history_post(path, body, config, jobs)) is not None:
            return res
    from .entity_api import dispatch_entity_post
    if (res := dispatch_entity_post(path, body, config)) is not None:
        return res
    raise WebUiNotFoundError(f"Unknown endpoint: {path}")
