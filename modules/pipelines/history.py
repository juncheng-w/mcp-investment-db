"""Read-only overview aggregator and safe report preview projector for modules/pipelines."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig
from modules.logic_vcs import ClockProtocol, ensure_clock, format_utc_iso, run_logic_health_tick
from modules.macro_ingestor import diagnose_sources

from .registry import (
    PIPELINE_SPECS,
    PipelineError,
    PipelineSpec,
    infer_pipeline_spec_from_report_id,
    spec_to_dict,
)
from .runner import _sanitize_apply_result, applied_marker_path, safe_report_dir


def _read_json_safe(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None, f"{path.name}: expected JSON object"
        return data, None
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"{path.name}: {exc}"


def _count_applicable(spec: PipelineSpec, payload: dict[str, Any]) -> tuple[int, int]:
    if spec.id == "event_bridge":
        matches = payload.get("matches") or []
        return len(matches), int(payload.get("candidate_events") or len(matches))
    if spec.id == "filing_backfill":
        items = payload.get("items") or []
        ok_n = sum(1 for it in items if isinstance(it, dict) and it.get("gate_ok") and it.get("extraction_status") == "found")
        return ok_n, len(items)
    if spec.id == "drift_review":
        targets = payload.get("targets") or []
        safe_n = sum(1 for t in targets if isinstance(t, dict) and t.get("safe_to_align") is True)
        return safe_n, len(targets)
    return 0, 0


def _summarize_report(spec: PipelineSpec, payload: dict[str, Any]) -> tuple[str, str]:
    """Return (status, concise Chinese summary_line) for cards and history table."""
    if spec.id == "daily_patrol":
        steps = payload.get("steps") or []
        ok_n = sum(1 for s in steps if s.get("status") == "ok")
        st = str(payload.get("status") or ("ok" if steps and ok_n == len(steps) else "partial"))
        return st, f"步骤通过 {ok_n}/{len(steps)}"
    if spec.id == "macro_sync":
        st = str(payload.get("status") or "ok")
        ok_n = int(payload.get("success") or 0)
        tot = int(payload.get("total") or 0)
        ext_n = len(payload.get("external_push_series") or [])
        return st, f"同步 {ok_n}/{tot} · 外部推送 {ext_n}"
    if spec.id == "tracking_cycle":
        issues = payload.get("refresh_issues") or []
        st = str(payload.get("status") or ("partial" if issues else "ok"))
        t_n = len(payload.get("tickers") or [])
        ch_n = int(payload.get("challenged_count") or 0)
        return st, f"标的 {t_n} · 受挑战 {ch_n}"
    if spec.id == "event_bridge":
        m_n = int(payload.get("matched_links") or len(payload.get("matches") or []))
        c_n = int(payload.get("candidate_events") or 0)
        return "ok", f"候选事件 {c_n} · 匹配 {m_n} 条"
    if spec.id == "filing_backfill":
        ok_n, tot = _count_applicable(spec, payload)
        return "ok", f"门禁通过 {ok_n}/{tot} 条规则"
    if spec.id == "drift_review":
        safe_n, tot = _count_applicable(spec, payload)
        return "ok", f"可安全对齐 {safe_n}/{tot} 个目标"
    if spec.id == "intel_daily":
        st = str(payload.get("status") or "ok")
        ok_n = int(payload.get("sources_ok") or 0)
        tot_n = int(payload.get("sources_total") or 0)
        ext_n = int((payload.get("extract_stats") or {}).get("extracted") or 0)
        return st, f"信源 {ok_n}/{tot_n} · 抽取 {ext_n} 条"
    if spec.id == "cycle_eval_8cp":
        rp = f"{payload.get('restraint_passed', 0)}/{payload.get('restraint_total', 0)}"
        leaks = int(payload.get("leak_count") or 0)
        ai_lbl = "AI" if payload.get("with_ai") else "0-LLM"
        return ("ok" if leaks == 0 else "error"), f"{ai_lbl} · 克制 {rp} · 泄露 {leaks} · Top5 {payload.get('avg_top5_overlap')}"
    return "ok", ""


def _report_json_file(run_dir: Path, prefix: str = "") -> Path:
    rp = run_dir / "report.json"
    if rp.is_file():
        return rp
    if prefix == "cycle_eval_" or run_dir.name.startswith("cycle_eval_"):
        sp = run_dir / "summary.json"
        if sp.is_file():
            return sp
    return rp


def _scan_report_dirs(runs_dir: Path, prefix: str, *, limit: int = 10) -> list[Path]:
    if not runs_dir.is_dir():
        return []
    dirs = [
        d for d in runs_dir.iterdir()
        if d.is_dir() and d.name.startswith(prefix) and _report_json_file(d, prefix).is_file()
    ]
    dirs.sort(key=lambda d: d.name, reverse=True)
    return dirs[:limit]


def _extract_macro_health(config: AppConfig, clock: ClockProtocol) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    try:
        diag = diagnose_sources(config, clock=clock)
    except Exception as exc:
        warnings.append(f"macro_ingestor diagnose failed: {exc}")
        return {"ok": False, "total": 0, "fresh": 0, "stale": 0, "external_push": []}, warnings
    series = diag.get("series") or []
    stale = [s for s in series if s.get("is_stale")]
    ext_push = [
        {
            "canonical_id": s.get("canonical_id"),
            "latest_obs_date": s.get("latest_obs_date"),
            "latest_value": s.get("latest_value"),
            "active_provider": s.get("active_provider"),
            "is_stale": bool(s.get("is_stale")),
        }
        for s in series
        if s.get("provider_chain") == ["eia_v2"]
    ]
    return {
        "ok": True,
        "total": len(series),
        "fresh": len(series) - len(stale),
        "stale": len(stale),
        "external_push": ext_push,
    }, warnings


def _extract_vcs_health(config: AppConfig, clock: ClockProtocol) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    try:
        tick = run_logic_health_tick(config, clock=clock)
    except Exception as exc:
        warnings.append(f"logic_vcs health tick failed: {exc}")
        return {"ok": False, "drifted_targets": 0, "overdue_reviews": 0, "expired_horizons": 0}, warnings
    counts = tick.get("summary_counts") or {}
    return {
        "ok": True,
        "drifted_targets": len(tick.get("drifted_targets") or []),
        "overdue_reviews": len(tick.get("overdue_reviews") or []),
        "expired_horizons": len(tick.get("expired_horizons") or []),
        "fresh_claims": int(counts.get("fresh") or 0),
        "due_claims": int(counts.get("due_for_review") or 0),
    }, warnings


def build_pipelines_overview(
    config: AppConfig,
    *,
    jobs: list[dict[str, Any]] | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Build sanitized JSON payload for the web_console Pipelines tab and CLI status."""
    clk = ensure_clock(clock)
    warnings: list[str] = []
    macro_health, w1 = _extract_macro_health(config, clk)
    vcs_health, w2 = _extract_vcs_health(config, clk)
    warnings.extend(w1)
    warnings.extend(w2)

    all_reports: list[dict[str, Any]] = []
    cards: list[dict[str, Any]] = []

    for spec in PIPELINE_SPECS:
        dirs = _scan_report_dirs(config.runs_dir, spec.report_prefix, limit=5)
        last_run: dict[str, Any] | None = None
        pending_report: dict[str, Any] | None = None

        for d in dirs:
            payload, err = _read_json_safe(_report_json_file(d, spec.report_prefix))
            if err or payload is None:
                warnings.append(err or f"unreadable {d.name}")
                continue
            marker, _ = _read_json_safe(applied_marker_path(d)) if applied_marker_path(d).is_file() else (None, None)
            status, summary_line = _summarize_report(spec, payload)
            applicable_n, total_n = _count_applicable(spec, payload)
            applied_all = False
            applied_ids_set: set[str] = set()
            if marker is not None:
                applied_ids_set = {str(x) for x in (marker.get("applied_item_ids") or [])}
                applied_all = bool(marker.get("applied_all", True))
            remaining_n = 0 if applied_all else max(0, applicable_n - len(applied_ids_set))
            created_at = str(payload.get("created_at") or payload.get("generated_at") or "")
            entry = {
                "report_id": d.name,
                "pipeline_id": spec.id,
                "pipeline_name": spec.name,
                "generated_at": created_at,
                "status": status,
                "summary_line": summary_line,
                "applicable_count": applicable_n,
                "remaining_count": remaining_n,
                "total_count": total_n,
                "supports_apply": spec.supports_apply,
                "applied": applied_all,
                "partially_applied": bool(marker is not None and not applied_all and applied_ids_set),
                "applied_at": marker.get("applied_at") if marker else None,
            }
            all_reports.append(entry)
            if last_run is None:
                last_run = entry
            if spec.supports_apply and not applied_all and remaining_n > 0 and pending_report is None:
                pending_report = entry

        card = spec_to_dict(spec)
        card["last_run"] = last_run
        card["pending_report"] = pending_report
        card["health_badge"] = _card_health_badge(spec, last_run, pending_report, macro_health, vcs_health)
        cards.append(card)

    all_reports.sort(key=lambda r: r.get("generated_at") or r.get("report_id") or "", reverse=True)
    job_list = list(jobs or [])
    active_job = next((j for j in job_list if j.get("status") in ("queued", "running")), None)
    sanitized_jobs = [
        {
            **j,
            "is_pipeline": str(j.get("job_type") or "").startswith("pipeline:"),
        }
        for j in job_list[:15]
    ]

    return {
        "generated_at": format_utc_iso(clk.wall_now_utc()),
        "schedule": {
            "enabled": True,
            "cron_label": "每日 06:30 (CST)",
            "pipeline_id": "daily_patrol",
            "steps": ["macro_sync", "tracking_cycle", "event_bridge (自动应用)", "intel_daily"],
        },
        "health": {
            "macro": macro_health,
            "vcs": vcs_health,
        },
        "active_job": active_job,
        "recent_jobs": sanitized_jobs,
        "pipelines": cards,
        "recent_reports": all_reports[:20],
        "warnings": warnings,
    }


def _card_health_badge(
    spec: PipelineSpec,
    last_run: dict[str, Any] | None,
    pending: dict[str, Any] | None,
    macro_health: dict[str, Any],
    vcs_health: dict[str, Any],
) -> dict[str, str]:
    if pending is not None:
        rem = int(pending.get("remaining_count", pending["applicable_count"]))
        return {"tone": "warn", "text": f"待应用 {rem} 条"}
    if spec.id == "macro_sync" and macro_health.get("ok"):
        stale = int(macro_health.get("stale") or 0)
        tot = int(macro_health.get("total") or 0)
        fresh = int(macro_health.get("fresh") or 0)
        if stale > 0:
            return {"tone": "warn", "text": f"新鲜 {fresh}/{tot} (陈旧 {stale})"}
        return {"tone": "ok", "text": f"新鲜 {fresh}/{tot}"}
    if spec.id == "drift_review" and vcs_health.get("ok"):
        drifted = int(vcs_health.get("drifted_targets") or 0)
        if drifted > 0:
            return {"tone": "warn", "text": f"当前漂移目标 {drifted}"}
        return {"tone": "ok", "text": "无漂移目标"}
    if last_run is not None:
        st = last_run.get("status")
        if st == "error":
            return {"tone": "err", "text": "上次失败"}
        if st == "partial":
            return {"tone": "warn", "text": "部分完成"}
        return {"tone": "ok", "text": "就绪"}
    return {"tone": "idle", "text": "尚未运行"}


def _project_items(spec: PipelineSpec, payload: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if spec.id == "event_bridge":
        for m in payload.get("matches") or []:
            if not isinstance(m, dict):
                continue
            eid = str(m.get("event_id") or "")
            rid = str(m.get("rule_id") or "")
            direction = str(m.get("impact_direction") or "")
            items.append(
                {
                    "item_id": f"{eid}|{rid}",
                    "target": str(m.get("ticker") or m.get("target_id") or ""),
                    "rule_label": str(m.get("rule_label") or rid),
                    "value_display": direction,
                    "light": _direction_light(direction),
                    "gate_ok": True,
                    "gate_reason": str(m.get("matched_by") or ""),
                    "quote_or_summary": str(m.get("summary") or m.get("event_title") or ""),
                }
            )
    elif spec.id == "filing_backfill":
        for it in payload.get("items") or []:
            if not isinstance(it, dict):
                continue
            val = it.get("extracted_value")
            unit = str(it.get("unit") or "")
            period = str(it.get("period_label") or "")
            val_disp = f"{val} {unit}".strip() if val is not None else str(it.get("extraction_status") or "—")
            if period and val is not None:
                val_disp = f"{val_disp} ({period})"
            items.append(
                {
                    "item_id": str(it.get("rule_id") or ""),
                    "target": str(it.get("ticker") or ""),
                    "rule_label": str(it.get("label") or it.get("rule_id") or ""),
                    "value_display": val_disp,
                    "light": str(it.get("engine_light") or "gray"),
                    "gate_ok": bool(it.get("gate_ok") and it.get("extraction_status") == "found"),
                    "gate_reason": "；".join(str(x) for x in (it.get("reject_reasons") or [])),
                    "quote_or_summary": str(it.get("quote_snippet") or it.get("observed_summary") or ""),
                }
            )
    elif spec.id == "drift_review":
        for t in payload.get("targets") or []:
            if not isinstance(t, dict):
                continue
            scope = str(t.get("scope") or "")
            tid = str(t.get("target_id") or "")
            safe = bool(t.get("safe_to_align"))
            edges = t.get("edges") or []
            summary = "；".join(
                f"{e.get('upstream_target_id', '')}:{e.get('verdict', '')}" for e in edges[:4] if isinstance(e, dict)
            )
            items.append(
                {
                    "item_id": f"{scope}:{tid}",
                    "target": f"{scope}:{tid}",
                    "rule_label": f"漂移边 {t.get('drifted_count', len(edges))} 条",
                    "value_display": "可安全对齐" if safe else "需人工复核",
                    "light": "green" if safe else "yellow",
                    "gate_ok": safe,
                    "gate_reason": "" if safe else "存在 IMPACTED 或 NEEDS_REVIEW 边",
                    "quote_or_summary": summary,
                }
            )
    elif spec.id == "daily_patrol":
        for s in payload.get("steps") or []:
            if not isinstance(s, dict):
                continue
            st = str(s.get("status") or "")
            items.append(
                {
                    "item_id": str(s.get("step") or ""),
                    "target": str(s.get("step") or ""),
                    "rule_label": str(s.get("report_id") or "—"),
                    "value_display": st,
                    "light": "green" if st == "ok" else ("yellow" if st == "partial" else "red"),
                    "gate_ok": st == "ok",
                    "gate_reason": "；".join(str(x) for x in (s.get("errors") or [])[:3]),
                    "quote_or_summary": json.dumps(s.get("metrics") or {}, ensure_ascii=False),
                }
            )
    elif spec.id == "macro_sync":
        for r in payload.get("results") or []:
            if not isinstance(r, dict):
                continue
            st = str(r.get("status") or "")
            items.append(
                {
                    "item_id": str(r.get("canonical_id") or ""),
                    "target": str(r.get("canonical_id") or ""),
                    "rule_label": str(r.get("used_provider") or r.get("active_provider") or r.get("provider") or "—"),
                    "value_display": f"{r.get('latest_obs_date') or '—'}",
                    "light": "green" if st == "success" else "red",
                    "gate_ok": st == "success",
                    "gate_reason": str(r.get("error") or ""),
                    "quote_or_summary": "fallback" if r.get("fallback_used") else st,
                }
            )
        for ext in payload.get("external_push_series") or []:
            if not isinstance(ext, dict):
                continue
            stale = bool(ext.get("is_stale"))
            val = ext.get("latest_value")
            date_str = str(ext.get("latest_obs_date") or "—")
            items.append(
                {
                    "item_id": f"ext:{ext.get('canonical_id') or ''}",
                    "target": str(ext.get("canonical_id") or ""),
                    "rule_label": f"{ext.get('active_provider') or 'external_push'} (外部推送)",
                    "value_display": f"{val} ({date_str})" if val is not None else date_str,
                    "light": "yellow" if stale else "green",
                    "gate_ok": not stale,
                    "gate_reason": "外部推送已陈旧" if stale else "",
                    "quote_or_summary": f"age_days={ext.get('age_days')}" if ext.get("age_days") is not None else "external_push",
                }
            )
    elif spec.id == "tracking_cycle":
        tickers = payload.get("tickers") or []
        issues = payload.get("refresh_issues") or []
        items.append(
            {
                "item_id": "summary",
                "target": f"覆盖 {len(tickers)} 家标的",
                "rule_label": str(payload.get("briefing_name") or "巡检摘要"),
                "value_display": f"受挑战 {payload.get('challenged_count', 0)} · 升级 {payload.get('escalated_count', 0)} · 传导 {payload.get('theme_ripples_count', 0)}",
                "light": "yellow" if issues else "green",
                "gate_ok": not issues,
                "gate_reason": f"刷新异常 {len(issues)} 项" if issues else "",
                "quote_or_summary": ", ".join(str(t) for t in tickers[:12]),
            }
        )
        for idx, iss in enumerate(issues[:20]):
            if isinstance(iss, dict):
                items.append(
                    {
                        "item_id": f"issue:{idx}",
                        "target": str(iss.get("ticker") or "—"),
                        "rule_label": str(iss.get("stage") or "refresh"),
                        "value_display": "error",
                        "light": "red",
                        "gate_ok": False,
                        "gate_reason": "刷新异常",
                        "quote_or_summary": str(iss.get("reason") or iss.get("error") or ""),
                    }
                )
    elif spec.id == "intel_daily":
        for c in payload.get("top_tracks") or []:
            if not isinstance(c, dict):
                continue
            tier = str(c.get("rating_tier") or "Unrated")
            light = "green" if tier in {"S", "A", "B"} else ("red" if tier == "Risk-Alert" else ("yellow" if tier in {"C", "Watch"} else "gray"))
            items.append(
                {
                    "item_id": f"track:{c.get('wind_slug') or ''}",
                    "target": str(c.get("wind_slug") or ""),
                    "rule_label": str(c.get("wind_label") or ""),
                    "value_display": f"{tier} ({float(c.get('net_index') or 0.0):+.1f})",
                    "light": light,
                    "gate_ok": True,
                    "gate_reason": ",".join(str(x) for x in (c.get("flags") or [])),
                    "quote_or_summary": f"TW {c.get('tailwind_score')} / HW {c.get('headwind_alert')} / src {c.get('source_diversity')}",
                }
            )
        for ex in payload.get("exogenous_cards") or []:
            if not isinstance(ex, dict):
                continue
            tier = str(ex.get("rating_tier") or "Unrated")
            light = "red" if tier == "Risk-Alert" else ("yellow" if tier in {"C", "Watch"} else "gray")
            items.append(
                {
                    "item_id": f"exog:{ex.get('wind_slug') or ''}",
                    "target": str(ex.get("wind_slug") or ""),
                    "rule_label": f"[外生] {ex.get('wind_label') or ''}",
                    "value_display": f"{tier} ({float(ex.get('net_index') or 0.0):+.1f})",
                    "light": light,
                    "gate_ok": True,
                    "gate_reason": ",".join(str(x) for x in (ex.get("flags") or [])),
                    "quote_or_summary": f"TW {ex.get('tailwind_score')} / HW {ex.get('headwind_alert')}",
                }
            )
        for idx, err in enumerate(payload.get("errors") or []):
            items.append(
                {
                    "item_id": f"err:{idx}",
                    "target": "intel_daily",
                    "rule_label": "采集/抽取异常",
                    "value_display": "error",
                    "light": "red",
                    "gate_ok": False,
                    "gate_reason": "partial",
                    "quote_or_summary": str(err)[:200],
                }
            )
    elif spec.id == "cycle_eval_8cp":
        for cp in payload.get("checkpoints") or []:
            if not isinstance(cp, dict):
                continue
            r_ok = cp.get("restraint_pass")
            light = "green" if r_ok is True else ("red" if r_ok is False else "gray")
            items.append(
                {
                    "item_id": str(cp.get("checkpoint_id") or ""),
                    "target": str(cp.get("checkpoint_id") or ""),
                    "rule_label": str(cp.get("polarity") or ""),
                    "value_display": f"Top5 {cp.get('top5_overlap')}/5 · ρ={cp.get('spearman_rank_corr')}",
                    "light": light,
                    "gate_ok": r_ok is not False,
                    "gate_reason": "克制 PASS" if r_ok is True else ("克制 FAIL" if r_ok is False else ""),
                    "quote_or_summary": f"High-Conv: {', '.join(cp.get('named_high_conviction') or []) or '—'} / {', '.join(cp.get('blind_high_conviction') or []) or '—'}",
                }
            )
    return items


def _direction_light(direction: str) -> str:
    low = direction.lower()
    if low == "reinforces":
        return "green"
    if low == "challenges":
        return "yellow"
    if low == "invalidates":
        return "red"
    return "gray"


def load_pipeline_report_preview(config: AppConfig, report_id: str) -> dict[str, Any]:
    """Safely load and project a single run report for modal review (no absolute paths)."""
    spec = infer_pipeline_spec_from_report_id(report_id)
    if spec.id == "cycle_eval_8cp":
        root = config.runs_dir.resolve()
        rid = str(report_id or "").strip()
        if not rid.startswith("cycle_eval_") or ".." in rid or "/" in rid:
            raise PipelineError(f"Invalid report_id: {report_id!r}")
        cand = (root / rid).resolve()
        if cand.parent != root or not cand.is_dir() or not (cand / "summary.json").is_file():
            raise PipelineNotFoundError(f"Report directory not found: {rid}")
        report_dir = cand
    else:
        report_dir = safe_report_dir(config.runs_dir, report_id)
    payload, err = _read_json_safe(_report_json_file(report_dir, spec.report_prefix))
    if err or payload is None:
        raise PipelineError(err or f"Unable to read report {report_id}")
    marker_file = applied_marker_path(report_dir)
    marker, _ = _read_json_safe(marker_file) if marker_file.is_file() else (None, None)
    status, summary_line = _summarize_report(spec, payload)
    applicable_n, total_n = _count_applicable(spec, payload)
    applied_all = bool(marker.get("applied_all", True)) if marker is not None else False
    applied_item_ids = {str(x) for x in (marker.get("applied_item_ids") or [])} if marker is not None else set()
    items = _project_items(spec, payload)
    for it in items:
        it["already_applied"] = applied_all or (str(it.get("item_id") or "") in applied_item_ids)
    remaining_n = 0 if applied_all else sum(1 for it in items if it.get("gate_ok") and not it.get("already_applied"))
    return {
        "report_id": report_dir.name,
        "pipeline_id": spec.id,
        "pipeline_name": spec.name,
        "generated_at": str(payload.get("created_at") or payload.get("generated_at") or ""),
        "as_of": str(payload.get("as_of") or ""),
        "status": status,
        "summary_line": summary_line,
        "supports_apply": spec.supports_apply,
        "applicable_count": applicable_n,
        "remaining_count": remaining_n,
        "total_count": total_n,
        "applied": applied_all,
        "partially_applied": bool(marker is not None and not applied_all and applied_item_ids),
        "applied_at": marker.get("applied_at") if marker else None,
        "applied_item_ids": sorted(applied_item_ids),
        "applied_result": _sanitize_apply_result(marker.get("result")) if marker else None,
        "usage": payload.get("usage") or payload.get("llm_usage") or {},
        "items": items,
    }
