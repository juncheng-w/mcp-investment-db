"""Deterministic Live Card widget evaluator & brief renderer (RFC-015, L2, 0-LLM)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

from modules.core_store import AppConfig
from modules.logic_vcs import ClockProtocol, ensure_clock, format_utc_iso

from .expr_eval import evaluate_expression
from .market_pulse import PulseContext, _round_opt, resolve_metric_ref
from .store import get_card, list_cards, load_runtime_state, save_runtime_state

MAX_OBSERVATION_LOG = 90

WidgetEvalFn = Callable[[dict[str, Any], PulseContext, dict[str, Any], dict[str, Any]], dict[str, Any]]


def _eval_metric_strip(
    widget: dict[str, Any],
    ctx: PulseContext,
    env: dict[str, Any],
    _prev_state: dict[str, Any],
) -> dict[str, Any]:
    rows = []
    for item in widget.get("items") or []:
        res = resolve_metric_ref(ctx, item["ref"])
        val = res.get("value")
        env[item["alias"]] = val
        rows.append({
            "alias": item["alias"],
            "label": item["label"],
            "ref": item["ref"],
            "format": item["format"],
            "value": _round_opt(val, 4),
            "obs_date": res.get("obs_date"),
            "windows": {k: _round_opt(v, 4) for k, v in (res.get("windows") or {}).items()},
            "highlight_expr": item.get("highlight_expr"),
            "highlighted": False,
        })
    # Evaluate highlight expressions after all aliases in strip are populated
    for r in rows:
        if r["highlight_expr"]:
            ev = evaluate_expression(r["highlight_expr"], env)
            r["highlighted"] = bool(ev["status"] == "ok" and ev["result"])
    return {"type": "metric_strip", "title": widget.get("title"), "items": rows}


def _eval_signal_matrix(
    widget: dict[str, Any],
    _ctx: PulseContext,
    env: dict[str, Any],
    _prev_state: dict[str, Any],
) -> dict[str, Any]:
    signals_out = []
    for sg in widget.get("signals") or []:
        conds_out = []
        hits = 0
        unverified = 0
        for cd in sg.get("conditions") or []:
            ev = evaluate_expression(cd["expr"], env)
            if ev["status"] == "unverified":
                unverified += 1
                state = "unverified"
            elif ev["result"]:
                hits += 1
                state = "hit"
            else:
                state = "miss"
            conds_out.append({
                "label": cd["label"],
                "expr": cd["expr"],
                "state": state,
                "error": ev.get("error"),
            })
        total = len(conds_out)
        mode = sg.get("trigger_mode") or "all"
        min_hits = int(sg.get("min_hits") or (total if mode == "all" else 1))
        if unverified == total:
            triggered = False
            light = "gray"
            status_label = "unverified"
        elif mode == "all":
            triggered = (hits == total and unverified == 0)
            light = ("red" if sg["tone"] == "alert" else "yellow" if sg["tone"] == "watch" else "green") if triggered else ("gray" if unverified > 0 else "neutral")
            status_label = "triggered" if triggered else ("partial_unverified" if unverified > 0 else "watching")
        elif mode == "any":
            triggered = hits >= 1
            light = ("red" if sg["tone"] == "alert" else "yellow" if sg["tone"] == "watch" else "green") if triggered else ("gray" if unverified > 0 else "neutral")
            status_label = "triggered" if triggered else ("partial_unverified" if unverified > 0 else "watching")
        else:  # at_least
            triggered = hits >= min_hits
            light = ("red" if sg["tone"] == "alert" else "yellow" if sg["tone"] == "watch" else "green") if triggered else ("gray" if unverified > 0 else "neutral")
            status_label = "triggered" if triggered else ("partial_unverified" if unverified > 0 else "watching")
        signals_out.append({
            "signal_id": sg["signal_id"],
            "label": sg["label"],
            "tone": sg["tone"],
            "description": sg.get("description") or "",
            "hits": hits,
            "total": total,
            "unverified": unverified,
            "triggered": triggered,
            "light": light,
            "status": status_label,
            "conditions": conds_out,
        })
    return {"type": "signal_matrix", "title": widget.get("title"), "signals": signals_out}


def _eval_catalyst_timeline(
    widget: dict[str, Any],
    ctx: PulseContext,
    _env: dict[str, Any],
    _prev_state: dict[str, Any],
) -> dict[str, Any]:
    today = date.fromisoformat(ctx.as_of_date)
    events_out = []
    for ev in widget.get("events") or []:
        sd = date.fromisoformat(ev["start_date"])
        ed = date.fromisoformat(ev["end_date"]) if ev.get("end_date") else sd
        if today < sd:
            days_to = (sd - today).days
            window_state = "upcoming"
            countdown = f"T-{days_to}d"
        elif sd <= today <= ed:
            days_to = 0
            window_state = "active_window"
            countdown = "NOW"
        else:
            days_to = (sd - today).days
            window_state = "past"
            countdown = f"T+{abs((today - ed).days)}d"
        events_out.append({
            **ev,
            "window_state": window_state,
            "days_to_start": days_to,
            "countdown": countdown,
        })
    events_out.sort(key=lambda r: (r["start_date"], r["event_id"]))
    return {"type": "catalyst_timeline", "title": widget.get("title"), "events": events_out}


def _eval_domino_tracker(
    widget: dict[str, Any],
    _ctx: PulseContext,
    _env: dict[str, Any],
    prev_state: dict[str, Any],
) -> dict[str, Any]:
    prev_dom_map = {
        str(d.get("domino_id")): d
        for d in (prev_state.get("dominoes_eval") or [])
        if isinstance(d, dict)
    }
    doms_out = []
    for dm in sorted(widget.get("dominoes") or [], key=lambda x: int(x.get("order") or 0)):
        did = dm["domino_id"]
        prev = prev_dom_map.get(did) or {}
        if dm.get("manual_override"):
            eff_status = dm["status"]
        else:
            eff_status = prev.get("effective_status") or dm["status"]
        doms_out.append({
            "domino_id": did,
            "order": dm["order"],
            "title": dm["title"],
            "expected_evidence": dm["expected_evidence"],
            "match_hints": dm["match_hints"],
            "manual_override": bool(dm.get("manual_override", False)),
            "effective_status": eff_status,
            "matched_facts": list(prev.get("matched_facts") or []),
            "checked_fact_ids": list(prev.get("checked_fact_ids") or [])[-500:],
            "candidate_count": int(prev.get("candidate_count") or 0),
        })
    return {
        "type": "domino_tracker",
        "title": widget.get("title"),
        "origin_event": widget.get("origin_event") or {},
        "dominoes": doms_out,
    }


def _eval_live_markdown(
    widget: dict[str, Any],
    _ctx: PulseContext,
    _env: dict[str, Any],
    _prev_state: dict[str, Any],
) -> dict[str, Any]:
    return {
        "type": "live_markdown",
        "title": widget.get("title"),
        "auto_log_enabled": bool(widget.get("auto_log_enabled", True)),
    }


WIDGET_EVALUATORS: dict[str, WidgetEvalFn] = {
    "metric_strip": _eval_metric_strip,
    "signal_matrix": _eval_signal_matrix,
    "catalyst_timeline": _eval_catalyst_timeline,
    "domino_tracker": _eval_domino_tracker,
    "live_markdown": _eval_live_markdown,
}


def _build_daily_log_entry(as_of: str, evals: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for w in evals:
        wt = w.get("type")
        if wt == "signal_matrix":
            trig = [s["label"] for s in (w.get("signals") or []) if s.get("triggered")]
            if trig:
                parts.append(f"信号触发: {', '.join(trig)}")
            else:
                best = max((w.get("signals") or []), key=lambda s: s["hits"], default=None)
                if best:
                    parts.append(f"信号观察({best['label']} {best['hits']}/{best['total']})")
        elif wt == "catalyst_timeline":
            act = [e["title"] for e in (w.get("events") or []) if e["window_state"] == "active_window"]
            nxt = next((e for e in (w.get("events") or []) if e["window_state"] == "upcoming"), None)
            if act:
                parts.append(f"当前窗: {act[0]}")
            if nxt:
                parts.append(f"下一节点: {nxt['start_date']} {nxt['title']} ({nxt['countdown']})")
        elif wt == "domino_tracker":
            doms = w.get("dominoes") or []
            conf = sum(1 for d in doms if d["effective_status"] == "confirmed")
            appr = sum(1 for d in doms if d["effective_status"] == "approaching")
            parts.append(f"骨牌进度: 确认 {conf} / 逼近 {appr} / 总 {len(doms)}")
    return " | ".join(parts) if parts else f"{as_of} 指标快照已刷新"


def evaluate_card(
    config: AppConfig,
    card_id: str,
    *,
    clock: ClockProtocol | None = None,
    persist: bool = True,
    card_override: dict[str, Any] | None = None,
    ctx: PulseContext | None = None,
) -> dict[str, Any]:
    """Evaluate all widgets of a Live Card strictly deterministically (0-LLM)."""
    clk = ensure_clock(clock)
    as_of = clk.as_of_date()[:10]
    card = card_override if card_override is not None else get_card(config, card_id)
    prev = load_runtime_state(config, card["card_id"]) if card_override is None else None
    prev = prev or {}
    pulse_ctx = ctx or PulseContext(config, as_of_date=as_of)

    env: dict[str, Any] = {}
    widgets_eval: list[dict[str, Any]] = []
    auto_log_enabled = False
    dominoes_flat: list[dict[str, Any]] = []

    # First evaluate metric_strip widgets so env aliases are populated for signals anywhere
    for w in card.get("widgets") or []:
        if w.get("type") == "metric_strip":
            widgets_eval.append(WIDGET_EVALUATORS["metric_strip"](w, pulse_ctx, env, prev))
    ordered_eval: list[dict[str, Any]] = []
    ms_iter = iter(widgets_eval)
    for w in card.get("widgets") or []:
        wt = w.get("type")
        if wt == "metric_strip":
            ordered_eval.append(next(ms_iter))
            continue
        res = WIDGET_EVALUATORS[wt](w, pulse_ctx, env, prev)
        ordered_eval.append(res)
        if wt == "live_markdown" and res.get("auto_log_enabled"):
            auto_log_enabled = True
        if wt == "domino_tracker":
            dominoes_flat.extend(res.get("dominoes") or [])

    obs_log = list(prev.get("observation_log") or [])
    if auto_log_enabled:
        summary = _build_daily_log_entry(as_of, ordered_eval)
        obs_log = [e for e in obs_log if e.get("date") != as_of]
        obs_log.insert(0, {"date": as_of, "summary": summary, "source": "auto_eval"})
        obs_log = obs_log[:MAX_OBSERVATION_LOG]

    has_alert = any(
        s.get("light") == "red"
        for w in ordered_eval
        if w.get("type") == "signal_matrix"
        for s in (w.get("signals") or [])
    )
    has_watch = any(
        s.get("light") == "yellow"
        for w in ordered_eval
        if w.get("type") == "signal_matrix"
        for s in (w.get("signals") or [])
    )
    state = {
        "card_id": card["card_id"],
        "card_revision": int(card.get("revision") or 0),
        "as_of_date": as_of,
        "evaluated_at": format_utc_iso(clk.wall_now_utc()),
        "alert_level": "alert" if has_alert else ("watch" if has_watch else "normal"),
        "env_resolved": {k: _round_opt(v, 4) for k, v in env.items()},
        "widgets_eval": ordered_eval,
        "dominoes_eval": dominoes_flat,
        "price_narrative_attribution": prev.get("price_narrative_attribution"),
        "observation_log": obs_log,
        "llm_usage": prev.get("llm_usage") or {},
    }
    if persist and card_override is None:
        save_runtime_state(config, card["card_id"], state, clock=clk)
    return state


def evaluate_all_active_cards(
    config: AppConfig,
    *,
    clock: ClockProtocol | None = None,
) -> list[dict[str, Any]]:
    clk = ensure_clock(clock)
    ctx = PulseContext(config, as_of_date=clk.as_of_date()[:10])
    results = []
    for card in list_cards(config, status="active"):
        results.append(evaluate_card(config, card["card_id"], clock=clk, ctx=ctx))
    return results


def render_card_brief_markdown(card: dict[str, Any], state: dict[str, Any] | None) -> str:
    """Render a compact, copy-paste-friendly live snapshot for external AI conversations."""
    lines = [
        f"# Live Card: {card['title']} (`{card['card_id']}`)",
        f"- Type: `{card['card_kind']}` | Status: `{card['status']}` | Rev: `v{card.get('revision', 0)}`",
    ]
    if state:
        lines.append(f"- As-of: `{state.get('as_of_date')}` | Alert: `{state.get('alert_level', 'normal')}`")
        for w in state.get("widgets_eval") or []:
            wt = w.get("type")
            if wt == "metric_strip":
                pairs = [f"{r['label']}={r['value']}" for r in (w.get("items") or [])]
                lines.append(f"- Metrics ({w.get('title')}): " + ", ".join(pairs))
            elif wt == "signal_matrix":
                lines.append(f"\n## {w.get('title')}")
                for s in w.get("signals") or []:
                    lines.append(f"- [{s['light'].upper()}] {s['label']} ({s['hits']}/{s['total']}): {s.get('description','')}")
            elif wt == "catalyst_timeline":
                lines.append(f"\n## {w.get('title')}")
                for e in (w.get("events") or [])[:8]:
                    lines.append(f"- `{e['start_date']}` ({e['countdown']}) {e['title']}")
            elif wt == "domino_tracker":
                lines.append(f"\n## {w.get('title')}")
                for d in w.get("dominoes") or []:
                    mf = len(d.get("matched_facts") or [])
                    lines.append(f"- #{d['order']} [{d['effective_status']}] {d['title']} (facts={mf})")
        if state.get("price_narrative_attribution"):
            lines.append(f"\n## 价格-叙事归因\n{state['price_narrative_attribution']}")
        obs = (state.get("observation_log") or [])[:3]
        if obs:
            lines.append("\n## 最近自动观察")
            for o in obs:
                lines.append(f"- `{o['date']}`: {o['summary']}")
    body = (card.get("markdown_body") or "").strip()
    if body:
        lines.append(f"\n## 卡片正文\n{body[:2500]}")
    return "\n".join(lines) + "\n"
