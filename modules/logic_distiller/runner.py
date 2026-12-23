"""Runner for single/batch distillation and zero-LLM apply to owner_notes/logic_vcs."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig
from modules.core_store.manifest import atomic_write_text
from modules.logic_vcs import (
    ClockProtocol,
    build_entity_view,
    create_claim_rule,
    ensure_clock,
    render_entity_markdown,
)
from modules.mcp_server.owner_notes import commit_owner_note_update, propose_owner_note_update
from modules.qualitative_curator.llm_client import LlmClient, summarize_llm_responses

from .context import build_metrics_menu, format_metrics_menu_text
from .gate import validate_and_dry_eval
from .prompt import build_distill_prompts, build_repair_prompts


def resolve_privacy_scope(source_mode: str) -> str:
    """Hard privacy binding: owner_note -> private (blocks google_free); article -> public."""
    if source_mode == "owner_note":
        return "private"
    if source_mode == "external_article":
        return "public"
    raise ValueError(f"Unsupported source_mode: {source_mode!r}")


def _resolve_owner_note_path(config: AppConfig, scope: str, target_id: str) -> Path:
    if scope == "macro":
        return config.owner_notes_dir / "_macro" / f"{target_id}.md"
    if scope == "theme":
        slug = target_id.split(":", 1)[1] if target_id.startswith("Theme:") else target_id
        return config.owner_notes_dir / "_themes" / f"{slug}.md"
    return config.owner_notes_dir / f"{target_id}.md"


def distill_document(
    config: AppConfig,
    *,
    source_mode: str,
    scope: str,
    target_id: str,
    source_text: str,
    client: LlmClient | None = None,
    source_meta: dict[str, Any] | None = None,
    max_repairs: int = 1,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Distill one document via low-cost LLM + deterministic PoT dry-run gate (+1 repair)."""
    clk = ensure_clock(clock)
    as_of = clk.as_of_date()
    privacy_scope = resolve_privacy_scope(source_mode)
    ticker = target_id if scope == "ticker" else None
    menu = build_metrics_menu(config, ticker, as_of=as_of)
    menu_text = format_metrics_menu_text(menu)

    llm = client or LlmClient(config)
    start_idx = len(llm.call_history)
    sys_p, user_p = build_distill_prompts(
        config,
        source_mode=source_mode,
        scope=scope,
        target_id=target_id,
        source_text=source_text,
        metrics_menu_text=menu_text,
        as_of=as_of,
        source_meta=source_meta,
    )
    raw_payload, _ = llm.chat_json(
        "extractor", sys_p, user_p, max_tokens=32768, privacy_scope=privacy_scope
    )
    gate = validate_and_dry_eval(
        config,
        raw_payload,
        source_mode=source_mode,
        scope=scope,
        target_id=target_id,
        source_text=source_text,
        metrics_menu=menu,
        as_of=as_of,
    )
    repairs_used = 0
    current_payload = raw_payload
    while not gate["ok"] and repairs_used < max_repairs:
        repairs_used += 1
        r_sys, r_user = build_repair_prompts(
            current_payload, gate["hard_errors"], menu_text, as_of=as_of, config=config
        )
        current_payload, _ = llm.chat_json(
            "repair", r_sys, r_user, max_tokens=32768, privacy_scope=privacy_scope
        )
        gate = validate_and_dry_eval(
            config,
            current_payload,
            source_mode=source_mode,
            scope=scope,
            target_id=target_id,
            source_text=source_text,
            metrics_menu=menu,
            as_of=as_of,
        )

    doc_responses = llm.call_history[start_idx:]
    usage = summarize_llm_responses(doc_responses)
    return {
        "source_mode": source_mode,
        "privacy_scope": privacy_scope,
        "scope": scope,
        "target_id": target_id,
        "as_of": as_of,
        "source_meta": source_meta,
        "repairs_used": repairs_used,
        "gate": gate,
        "usage": usage,
    }


def distill_owner_notes_batch(
    config: AppConfig,
    targets: list[tuple[str, str]],
    *,
    client: LlmClient | None = None,
    out_dir: Path | None = None,
    max_repairs: int = 1,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Serially distill owner notes into a dry-run batch JSON under runs/ (never mutates DB)."""
    clk = ensure_clock(clock)
    llm = client or LlmClient(config)
    start_idx = len(llm.call_history)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    target_dir = out_dir or (config.runs_dir / f"distill_{ts}")
    target_dir.mkdir(parents=True, exist_ok=True)
    batch_path = target_dir / "batch.json"

    def _build_summary(items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "schema_version": "1.0.0",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_mode": "owner_note",
            "as_of": clk.as_of_date(),
            "batch_path": str(batch_path),
            "total_items": len(items),
            "passed_items": sum(1 for r in items if r["gate"]["ok"]),
            "total_usage": summarize_llm_responses(llm.call_history[start_idx:]),
            "items": items,
        }

    results: list[dict[str, Any]] = []
    for idx, (scope, target_id) in enumerate(targets, 1):
        note_path = _resolve_owner_note_path(config, scope, target_id)
        if not note_path.is_file():
            results.append(
                {
                    "source_mode": "owner_note",
                    "scope": scope,
                    "target_id": target_id,
                    "repairs_used": 0,
                    "gate": {
                        "ok": False,
                        "hard_errors": [f"找不到笔记文件: {note_path}"],
                        "warnings": [],
                        "normalized": {},
                        "rule_evaluations": [],
                        "missing_numbers": [],
                    },
                    "usage": {},
                }
            )
            continue
        t_start = datetime.now(timezone.utc)
        print(f"[{idx}/{len(targets)}] Distilling {scope}:{target_id} ...", flush=True)
        source_text = note_path.read_text(encoding="utf-8")
        try:
            res = distill_document(
                config,
                source_mode="owner_note",
                scope=scope,
                target_id=target_id,
                source_text=source_text,
                client=llm,
                max_repairs=max_repairs,
                clock=clk,
            )
        except Exception as exc:
            res = {
                "source_mode": "owner_note",
                "privacy_scope": "private",
                "scope": scope,
                "target_id": target_id,
                "as_of": clk.as_of_date(),
                "repairs_used": 0,
                "gate": {
                    "ok": False,
                    "hard_errors": [f"{type(exc).__name__}: {exc}"],
                    "warnings": [],
                    "normalized": {},
                    "rule_evaluations": [],
                    "missing_numbers": [],
                },
                "usage": {},
            }
        elapsed = (datetime.now(timezone.utc) - t_start).total_seconds()
        st = "PASS" if res["gate"]["ok"] else "FAIL"
        print(
            f"   -> {st} ({elapsed:.1f}s, repairs={res['repairs_used']}, "
            f"errors={len(res['gate']['hard_errors'])})",
            flush=True,
        )
        results.append(res)
        atomic_write_text(batch_path, json.dumps(_build_summary(results), ensure_ascii=False, indent=2) + "\n")

    summary = _build_summary(results)
    atomic_write_text(batch_path, json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    return summary


def apply_distilled_batch(
    config: AppConfig,
    batch_path: Path,
    *,
    tickers: set[str] | None = None,
    clock: ClockProtocol | None = None,
) -> list[dict[str, Any]]:
    """Apply validated owner_note items from a dry-run batch JSON (zero extra LLM cost)."""
    data = json.loads(batch_path.read_text(encoding="utf-8"))
    items = data.get("items") or []
    applied: list[dict[str, Any]] = []
    for item in items:
        if item.get("source_mode") != "owner_note":
            raise ValueError(
                f"安全拦截：拒绝将 {item.get('source_mode')!r} 模式结果写入 04_owner_notes/"
            )
        scope = str(item["scope"])
        target_id = str(item["target_id"])
        if tickers and target_id.upper() not in tickers:
            continue
        gate = item.get("gate") or {}
        if not gate.get("ok"):
            raise ValueError(
                f"门禁拦截：{scope}:{target_id} 未通过试算门禁，禁止落库: {gate.get('hard_errors')}"
            )
        norm = gate["normalized"]
        meta = norm["vcs_meta"]
        claim_entries = norm["claims"]
        claims_ops = [ce["claim"] for ce in claim_entries]
        prop = propose_owner_note_update(
            config,
            scope=scope,
            ticker=target_id if scope == "ticker" else "",
            theme_id=target_id if scope == "theme" else None,
            action_type="revise",
            patch_mode="replace",
            reason_summary="经 logic_distiller 低成本蒸馏并通过 PoT 试算门禁后批量迁入三态生命周期与 claim_rules",
            investment_thesis_and_horizon=norm["thesis"],
            valuation_anchor_and_kill_criteria=norm["anchor"],
            driver_category="periodic_review",
            stance=meta.get("stance"),
            confidence=meta.get("confidence"),
            holding_horizon=meta.get("holding_horizon"),
            next_review_date=meta.get("next_review_date"),
            display_title=norm.get("display_title") or "个股瘦身：拆入三态生命周期",
            claims_ops=claims_ops,
        )
        res = commit_owner_note_update(config, proposal_id=prop["proposal_id"], confirmed=True)
        created = (res.get("claims_result") or {}).get("created") or []
        rule_ids: list[str] = []
        for c_obj, c_entry in zip(created, claim_entries):
            for r in c_entry["rules"]:
                created_r = create_claim_rule(
                    config,
                    claim_id=c_obj["claim_id"],
                    rule_kind=r["rule_kind"],
                    severity=r["severity"],
                    label=r["label"],
                    rule_spec=r["rule_spec"],
                    last_observed_value=r.get("last_observed_value"),
                    last_observed_text=r.get("last_observed_text"),
                    last_observed_period=r.get("last_observed_period"),
                    last_observed_source=r.get("last_observed_source"),
                    clock=clock,
                )
                rule_ids.append(created_r["rule_id"])

        ev = build_entity_view(config, scope=scope, target_id=target_id, clock=clock)
        raw_md = _resolve_owner_note_path(config, scope, target_id).read_text(encoding="utf-8")
        md_proj = render_entity_markdown(ev, raw_note_content=raw_md)
        h1_cnt = sum(1 for ln in md_proj.splitlines() if ln.startswith("# ") and not ln.startswith("##"))
        applied.append(
            {
                "scope": scope,
                "target_id": target_id,
                "commit_id": res["logic_commit_id"],
                "claims_created": len(created),
                "rules_created": len(rule_ids),
                "h1_count": h1_cnt,
                "counts": ev["counts"],
            }
        )
    return applied
