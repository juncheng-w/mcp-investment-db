"""Three-mode lifecycle classification, structured entity view, and high-SNR Markdown projection (L2, zero LLM)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig

from .claims_validation import TERMINAL_CLAIM_STATUSES, claims_tables_exist, row_to_claim
from .clock import ClockProtocol, ensure_clock
from .queries import compute_drift, display_title_for, fetch_upstream_refs_map
from .rule_evaluator import evaluate_entity_rules, worst_verdict
from .schema import get_vcs_connection, resolve_vcs_db_path
from .vocab import DEFAULT_BRANCH, normalize_scope_target, validate_branch

LIFECYCLE_MODES: tuple[str, ...] = ("standing", "guardrail", "forecast")

_GUARDRAIL_CLAIM_TYPES: frozenset[str] = frozenset({"kill_condition"})
_FORECAST_CLAIM_TYPES: frozenset[str] = frozenset({"fundamental_metric", "catalyst_event"})
_STANDING_CLAIM_TYPES: frozenset[str] = frozenset(
    {"competitive_moat", "industry_cycle", "macro_regime"}
)

_HISTORY_SECTION_RE = re.compile(
    r"(?m)^##\s*判断演变与推翻记录(?:（Append-Only）|\(Append-Only\))?\s*$"
)
_META_BULLET_ARCHETYPE_RE = re.compile(r"^-\s*\*\*已确认原型(?:（Archetype）|\(Archetype\))?\*\*\s*[：:]")
_META_BULLET_THEMES_RE = re.compile(r"^-\s*\*\*挂载的行业/宏观主题(?:（Themes）|\(Themes\))?\*\*\s*[：:]")
_META_BULLET_UPDATED_RE = re.compile(r"^-\s*\*\*最后确认更新时间\*\*\s*[：:]")

_HEALTH_LABELS: dict[str, str] = {
    "fresh": "正常",
    "due_for_review": "待复核",
    "stale": "久未复核",
    "horizon_expired": "已到期",
    "upstream_drifted": "上游漂移",
    "resolved": "已结案",
}

_LIFECYCLE_STATUS_CN: dict[str, str] = {
    "watching": "监控中",
    "due_check": "待随报核验",
    "under_review": "复核中",
    "triggered": "已触线",
    "retired": "已退役",
    "cleared": "已解除",
    "active": "生效中",
    "evolved": "已替代演进",
    "invalidated": "已推翻",
    "open": "待验证",
    "due_settlement": "待结案",
    "confirmed": "已证实",
    "partially_confirmed": "部分证实",
    "falsified": "已证伪",
    "expired_unresolved": "超时未决",
    "superseded": "已替代",
}

_VERDICT_BADGE: dict[str, str] = {
    "breached": "🔴",
    "approaching": "🟡",
    "safe": "🟢",
    "unverified": "⚪",
    "insufficient_data": "⚪",
}


def classify_lifecycle_mode(
    claim_type: str | None, horizon_precision: str | None = None
) -> str:
    """Map a claim_type / horizon_precision pair to its lifecycle mode."""
    ct = (claim_type or "").strip().lower()
    if ct in _GUARDRAIL_CLAIM_TYPES:
        return "guardrail"
    if ct in _FORECAST_CLAIM_TYPES:
        return "forecast"
    if ct in _STANDING_CLAIM_TYPES:
        return "standing"
    return "standing" if (horizon_precision or "").strip().lower() == "open_ended" else "forecast"


def lifecycle_status_label(
    lifecycle_mode: str, status: str, health_status: str | None = None
) -> str:
    """Compute lifecycle-specific status code without mutating underlying DB status enum."""
    mode = (lifecycle_mode or "").strip().lower()
    st = (status or "").strip().lower()
    hs = (health_status or "").strip().lower()
    if mode == "guardrail":
        if st == "open":
            return "due_check" if hs == "due_for_review" else "watching"
        if st == "under_review":
            return "under_review"
        if st == "falsified":
            return "triggered"
        if st in ("superseded", "expired_unresolved"):
            return "retired"
        if st in ("confirmed", "partially_confirmed"):
            return "cleared"
        return st
    if mode == "standing":
        if st == "open":
            return "active"
        if st == "under_review":
            return "under_review"
        if st == "superseded":
            return "evolved"
        if st == "falsified":
            return "invalidated"
        return st
    # forecast
    if st == "open" and hs == "horizon_expired":
        return "due_settlement"
    return st


def strip_redundant_history_section(markdown: str) -> str:
    """Strip legacy trailing Append-Only history log section for high-SNR projection."""
    text = (markdown or "").strip()
    if not text:
        return ""
    match = _HISTORY_SECTION_RE.search(text)
    if match is None:
        return text
    return text[: match.start()].rstrip()


def strip_redundant_note_header(
    markdown: str,
    *,
    strip_archetype: bool = False,
    strip_themes: bool = False,
    strip_updated_at: bool = False,
) -> str:
    """Strip top H1 title and duplicated metadata bullets already rendered by Entity View."""
    lines = (markdown or "").strip().splitlines()
    if not lines:
        return ""
    idx = 0
    # Drop single leading H1 title so projection does not emit stacked `#` headings.
    if lines[0].lstrip().startswith("# ") and not lines[0].lstrip().startswith("##"):
        idx = 1
        while idx < len(lines) and not lines[idx].strip():
            idx += 1

    kept_header_bullets: list[str] = []
    while idx < len(lines):
        stripped = lines[idx].strip()
        if not stripped:
            idx += 1
            break
        if not stripped.startswith("- "):
            break
        is_dup = (
            (strip_archetype and bool(_META_BULLET_ARCHETYPE_RE.match(stripped)))
            or (strip_themes and bool(_META_BULLET_THEMES_RE.match(stripped)))
            or (strip_updated_at and bool(_META_BULLET_UPDATED_RE.match(stripped)))
        )
        if not is_dup:
            kept_header_bullets.append(lines[idx])
        idx += 1

    rest = lines[idx:]
    while rest and not rest[0].strip():
        rest.pop(0)
    out_parts: list[str] = []
    if kept_header_bullets:
        out_parts.append("\n".join(kept_header_bullets))
    if rest:
        out_parts.append("\n".join(rest))
    return "\n\n".join(out_parts).strip()


def _parse_json_list(raw: Any) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(x) for x in parsed if str(x).strip()]


def _empty_entity_view(
    *,
    scope: str,
    target_id: str,
    branch: str,
    as_of: str,
    clock_mode: str,
) -> dict[str, Any]:
    return {
        "schema_version": "1.0.0",
        "scope": scope,
        "target_id": target_id,
        "branch": branch,
        "as_of": as_of,
        "clock_mode": clock_mode,
        "has_vcs_history": False,
        "head_commit": None,
        "is_drifted": False,
        "drifted_upstreams": [],
        "recent_commits": [],
        "claims_by_lifecycle": {"standing": [], "guardrail": [], "forecast": []},
        "resolved_claims": [],
        "counts": {
            "total_open": 0,
            "standing": 0,
            "guardrail": 0,
            "forecast": 0,
            "alerts": 0,
            "drifted_upstreams": 0,
            "rules_breached": 0,
            "rules_approaching": 0,
        },
    }


def _enrich_claim_entry(
    raw_claim: dict[str, Any],
    *,
    as_of: str,
    health_map: dict[str, dict[str, Any]],
    impact_counts: dict[str, dict[str, int]],
) -> tuple[dict[str, Any], bool]:
    cid = str(raw_claim["claim_id"])
    raw_status = str(raw_claim["status"])
    resolved_at = str(raw_claim["resolved_at"]) if raw_claim.get("resolved_at") else None
    is_open = not (
        raw_status in TERMINAL_CLAIM_STATUSES and (resolved_at is None or resolved_at[:10] <= as_of)
    )
    eff_status = (
        "open"
        if (resolved_at and resolved_at[:10] > as_of and raw_status in TERMINAL_CLAIM_STATUSES)
        else raw_status
    )
    mode = classify_lifecycle_mode(raw_claim.get("claim_type"), raw_claim.get("horizon_precision"))
    h_info = health_map.get(cid) if is_open else None
    health_status = str(h_info["health_status"]) if h_info else ("resolved" if not is_open else "fresh")
    overdue = bool(h_info["overdue"]) if h_info else False
    reasons = list(h_info["reasons"]) if h_info else []
    imp = impact_counts.get(cid, {})
    enriched = {
        "claim_id": cid,
        "claim_group_id": raw_claim.get("claim_group_id"),
        "supersedes_claim_id": raw_claim.get("supersedes_claim_id"),
        "created_commit_id": raw_claim.get("created_commit_id"),
        "short_label": raw_claim.get("short_label"),
        "claim_text": raw_claim.get("claim_text"),
        "claim_type": raw_claim.get("claim_type"),
        "lifecycle_mode": mode,
        "status": eff_status,
        "lifecycle_status": lifecycle_status_label(mode, eff_status, health_status),
        "health_status": health_status,
        "overdue": overdue,
        "reasons": reasons,
        "as_of_date": raw_claim.get("as_of_date"),
        "horizon_start_date": raw_claim.get("horizon_start_date"),
        "horizon_end_date": raw_claim.get("horizon_end_date"),
        "horizon_precision": raw_claim.get("horizon_precision"),
        "review_date": raw_claim.get("review_date"),
        "milestones": raw_claim.get("milestones", []),
        "prob_estimate": raw_claim.get("prob_estimate"),
        "uncertainty_band": raw_claim.get("uncertainty_band"),
        "observable_metric": raw_claim.get("observable_metric"),
        "falsification_rule": raw_claim.get("falsification_rule"),
        "resolved_at": None if eff_status == "open" else resolved_at,
        "resolution_note": None if eff_status == "open" else raw_claim.get("resolution_note"),
        "impacts_count": imp.get("total", 0),
        "challenge_impacts_count": imp.get("challenges", 0),
    }
    return enriched, is_open


def build_entity_view(
    config: AppConfig,
    *,
    scope: str,
    target_id: str | None = None,
    branch: str = DEFAULT_BRANCH,
    include_resolved: bool = False,
    recent_commits_limit: int = 5,
    clock: ClockProtocol | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Build a structured three-mode lifecycle entity view (read-only, 0 LLM)."""
    from .tick import _load_as_of_heads, run_logic_health_tick

    clk = ensure_clock(clock)
    as_of = clk.as_of_date()
    norm_scope, norm_target = normalize_scope_target(scope, target_id)
    norm_branch = validate_branch(branch)
    resolved_db = resolve_vcs_db_path(config, db_path)
    if not resolved_db.is_file():
        return _empty_entity_view(
            scope=norm_scope,
            target_id=norm_target,
            branch=norm_branch,
            as_of=as_of,
            clock_mode=clk.mode,
        )

    tick_res = run_logic_health_tick(
        config,
        clock=clk,
        branch=norm_branch,
        db_path=resolved_db,
    )
    health_map: dict[str, dict[str, Any]] = {
        str(c["claim_id"]): c
        for c in tick_res.get("claims_health", [])
        if c.get("scope") == norm_scope and c.get("target_id") == norm_target
    }

    rules_res = evaluate_entity_rules(
        config,
        scope=norm_scope,
        target_id=norm_target,
        branch=norm_branch,
        include_resolved=include_resolved,
        clock=clk,
        db_path=resolved_db,
    )
    rules_by_claim: dict[str, list[dict[str, Any]]] = rules_res.get("rules_by_claim", {})

    conn = get_vcs_connection(config, db_path=resolved_db, read_only=True)
    try:
        heads_rows = _load_as_of_heads(conn, norm_branch, as_of)
        heads_map = {k: str(v["commit_id"]) for k, v in heads_rows.items()}
        head_row = heads_rows.get((norm_scope, norm_target))

        head_commit: dict[str, Any] | None = None
        is_drifted = False
        drifted_ups: list[dict[str, Any]] = []
        if head_row is not None:
            head_cid = str(head_row["commit_id"])
            refs_map = fetch_upstream_refs_map(conn, [head_cid])
            is_drifted, drifted_ups = compute_drift(refs_map.get(head_cid, []), heads_map)
            head_commit = {
                "commit_id": head_cid,
                "effective_date": head_row["effective_date"],
                "action_type": head_row["action_type"],
                "driver_category": head_row["driver_category"],
                "stance": head_row["stance"],
                "confidence": head_row["confidence"],
                "holding_horizon": head_row["holding_horizon"],
                "next_review_date": head_row["next_review_date"],
                "archetype": head_row["archetype"],
                "risk_traits": _parse_json_list(head_row["risk_traits_json"]),
                "linked_themes": _parse_json_list(head_row["linked_themes_json"]),
                "display_title": display_title_for(head_row["display_title"], head_row["commit_message"]),
                "commit_message": head_row["commit_message"],
                "is_backfilled": bool(head_row["is_backfilled"]),
            }

        recent_rows = conn.execute(
            """
            SELECT commit_id, effective_date, action_type, stance,
                   display_title, commit_message, is_backfilled
            FROM logic_commits
            WHERE scope = ? AND target_id = ? AND branch = ? AND effective_date <= ?
            ORDER BY effective_date DESC, committed_at DESC, rowid DESC
            LIMIT ?
            """,
            (norm_scope, norm_target, norm_branch, as_of, max(0, int(recent_commits_limit))),
        ).fetchall()
        recent_commits = [
            {
                "commit_id": r["commit_id"],
                "effective_date": r["effective_date"],
                "action_type": r["action_type"],
                "stance": r["stance"],
                "display_title": display_title_for(r["display_title"], r["commit_message"]),
                "commit_message": r["commit_message"],
                "is_backfilled": bool(r["is_backfilled"]),
            }
            for r in recent_rows
        ]

        claims_by_lifecycle: dict[str, list[dict[str, Any]]] = {m: [] for m in LIFECYCLE_MODES}
        resolved_claims: list[dict[str, Any]] = []
        if claims_tables_exist(conn):
            c_rows = conn.execute(
                "SELECT * FROM logic_claims "
                "WHERE scope = ? AND target_id = ? AND branch = ? AND as_of_date <= ? "
                "ORDER BY as_of_date ASC, recorded_at ASC",
                (norm_scope, norm_target, norm_branch, as_of),
            ).fetchall()
            claim_ids = [str(r["claim_id"]) for r in c_rows]
            impact_counts: dict[str, dict[str, int]] = {}
            if claim_ids:
                ph = ", ".join("?" for _ in claim_ids)
                for ir in conn.execute(
                    f"SELECT claim_id, COUNT(*) AS total, "
                    f"SUM(CASE WHEN impact_direction IN ('challenges', 'invalidates') THEN 1 ELSE 0 END) AS chal "
                    f"FROM claim_event_impacts WHERE claim_id IN ({ph}) "
                    f"AND substr(event_published_at, 1, 10) <= ? "
                    f"AND substr(observed_at, 1, 10) <= ? "
                    f"GROUP BY claim_id",
                    [*claim_ids, as_of, as_of],
                ).fetchall():
                    impact_counts[str(ir["claim_id"])] = {
                        "total": int(ir["total"] or 0),
                        "challenges": int(ir["chal"] or 0),
                    }

            for cr in c_rows:
                raw_claim = row_to_claim(cr)
                enriched, is_open = _enrich_claim_entry(
                    raw_claim,
                    as_of=as_of,
                    health_map=health_map,
                    impact_counts=impact_counts,
                )
                attached_rules = rules_by_claim.get(enriched["claim_id"], [])
                enriched["rules"] = attached_rules
                enriched["rule_verdict"] = worst_verdict([r["verdict"] for r in attached_rules])
                if is_open:
                    claims_by_lifecycle[enriched["lifecycle_mode"]].append(enriched)
                elif include_resolved:
                    resolved_claims.append(enriched)

        total_open = sum(len(v) for v in claims_by_lifecycle.values())
        alerts = sum(
            1
            for bucket in claims_by_lifecycle.values()
            for item in bucket
            if item["health_status"] in ("due_for_review", "horizon_expired", "upstream_drifted")
        )
        rules_counts = rules_res.get("summary_counts", {})
        return {
            "schema_version": "1.0.0",
            "scope": norm_scope,
            "target_id": norm_target,
            "branch": norm_branch,
            "as_of": as_of,
            "clock_mode": clk.mode,
            "has_vcs_history": bool(head_commit or recent_commits or total_open or resolved_claims),
            "head_commit": head_commit,
            "is_drifted": is_drifted,
            "drifted_upstreams": drifted_ups,
            "recent_commits": recent_commits,
            "claims_by_lifecycle": claims_by_lifecycle,
            "resolved_claims": resolved_claims,
            "counts": {
                "total_open": total_open,
                "standing": len(claims_by_lifecycle["standing"]),
                "guardrail": len(claims_by_lifecycle["guardrail"]),
                "forecast": len(claims_by_lifecycle["forecast"]),
                "alerts": alerts,
                "drifted_upstreams": len(drifted_ups),
                "rules_breached": int(rules_counts.get("breached", 0)),
                "rules_approaching": int(rules_counts.get("approaching", 0)),
            },
        }
    finally:
        conn.close()


def _format_claim_bullet(item: dict[str, Any]) -> str:
    st_code = str(item.get("lifecycle_status") or item.get("status") or "")
    st_label = _LIFECYCLE_STATUS_CN.get(st_code, st_code)
    hs_code = str(item.get("health_status") or "")
    hs_label = _HEALTH_LABELS.get(hs_code, hs_code)
    head = f"- **`{item['claim_id']}` · {item.get('short_label') or ''}** [{st_label} / {hs_label}]"
    meta_parts: list[str] = []
    if item.get("horizon_start_date") or item.get("horizon_end_date"):
        meta_parts.append(
            f"窗口: {item.get('horizon_start_date') or '—'} → {item.get('horizon_end_date') or 'open-ended'}"
        )
    if item.get("review_date"):
        meta_parts.append(f"复核日: {item['review_date']}")
    if item.get("observable_metric"):
        meta_parts.append(f"指标: {item['observable_metric']}")
    if item.get("falsification_rule"):
        meta_parts.append(f"红线/判定: {item['falsification_rule']}")
    if item.get("challenge_impacts_count"):
        meta_parts.append(f"挑战事件: {item['challenge_impacts_count']}")
    lines = [head]
    if meta_parts:
        lines.append("  " + " | ".join(meta_parts))
    for rule_ev in item.get("rules") or []:
        badge = _VERDICT_BADGE.get(str(rule_ev.get("verdict") or ""), "⚪")
        lines.append(
            f"  - {badge} `{rule_ev.get('rule_kind')}` **{rule_ev.get('label')}**: {rule_ev.get('detail')}"
        )
    return "\n".join(lines)


def render_entity_markdown(
    entity_view: dict[str, Any], *, raw_note_content: str | None = None
) -> str:
    """Render a compact, high-SNR Markdown projection for MCP/external AI consumption."""
    scope = str(entity_view.get("scope") or "")
    target_id = str(entity_view.get("target_id") or "")
    head = entity_view.get("head_commit") or {}
    parts: list[str] = [f"# Entity View: {scope}:{target_id}"]

    status_bits: list[str] = []
    if head.get("stance"):
        status_bits.append(f"stance=`{head['stance']}`")
    if head.get("confidence"):
        status_bits.append(f"confidence=`{head['confidence']}`")
    if head.get("holding_horizon"):
        status_bits.append(f"horizon=`{head['holding_horizon']}`")
    if head.get("next_review_date"):
        status_bits.append(f"next_review=`{head['next_review_date']}`")
    if head.get("archetype"):
        status_bits.append(f"archetype=`{head['archetype']}`")
    if head.get("effective_date"):
        status_bits.append(f"updated=`{head['effective_date']}`")
    if status_bits:
        parts.append("- **状态**：" + " · ".join(status_bits))
    if head.get("linked_themes"):
        parts.append(
            "- **关联主题**：" + "、".join(f"`{t}`" for t in head["linked_themes"])
        )
    if entity_view.get("is_drifted"):
        ups = [
            f"`{d['upstream_scope']}:{d['upstream_target_id']}`"
            for d in (entity_view.get("drifted_upstreams") or [])
        ]
        parts.append(f"- **上游漂移待复核**：{', '.join(ups) or '存在漂移'}")

    thesis_body = strip_redundant_history_section(raw_note_content or "")
    if thesis_body:
        thesis_body = strip_redundant_note_header(
            thesis_body,
            strip_archetype=bool(head.get("archetype")),
            strip_themes=bool(head.get("linked_themes")),
            strip_updated_at=bool(head.get("effective_date")),
        )
    if thesis_body:
        parts.extend(["", thesis_body])

    by_mode = entity_view.get("claims_by_lifecycle") or {}
    for mode, heading in (
        ("guardrail", "## 哨兵红线 (Guardrails)"),
        ("forecast", "## 限时预期与必查项 (Forecasts)"),
        ("standing", "## 演进态核心判断 (Standing)"),
    ):
        items = by_mode.get(mode) or []
        parts.extend(["", heading])
        if items:
            parts.extend(_format_claim_bullet(it) for it in items)
        else:
            parts.append("- （暂无活跃条目）")

    recent = entity_view.get("recent_commits") or []
    if recent:
        parts.extend(["", "## 最近演进记录 (Logic VCS)"])
        for c in recent:
            cid_short = str(c.get("commit_id") or "")[:10]
            title = str(c.get("display_title") or c.get("commit_message") or "")
            parts.append(
                f"- `{c.get('effective_date') or '—'}` · `{c.get('action_type')}` · {title} (`{cid_short}`)"
            )

    return "\n".join(parts).rstrip() + "\n"
