"""L2 bridge connecting L1 delta_monitor event_inbox.jsonl -> logic_vcs claim_event_impacts.

Respects ADR-011 blind isolation:
  - L1 (modules/delta_monitor/) NEVER imports logic_vcs or reads 04_owner_notes/.
  - This L2 bridge reads event_inbox.jsonl (read-only) and matches CHALLENGES/REINFORCES
    events against active open/under_review event_watch rules across ticker/theme/macro.
  - Uses privacy_scope='private' whenever Owner claims/rules are sent to the triage LLM.
  - Never mutates logic_claims status; writes idempotently via record_claim_impact().
  - Caps automated secondary RSS (`yahoo_rss`) impacts at `challenges` (never auto-`invalidates`).
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig
from modules.core_store.manifest import atomic_write_text
from modules.logic_vcs import (
    DEFAULT_BRANCH,
    ClockProtocol,
    ensure_clock,
    get_vcs_connection,
    record_claim_impact,
)
from modules.logic_vcs.claims_validation import claims_tables_exist
from modules.logic_vcs.clock import parse_iso_utc
from modules.logic_vcs.rules import rules_table_exists
from modules.logic_vcs.schema import resolve_vcs_db_path
from modules.logic_vcs.vocab import validate_branch
from modules.qualitative_curator.llm_client import LlmClient, summarize_llm_responses

_ALLOWED_DIRECTIONS = frozenset({"reinforces", "challenges", "invalidates", "inconclusive"})
_THESIS_IMPACT_TO_DIRECTION: dict[str, str] = {
    "favorable": "reinforces",
    "unfavorable": "challenges",
    "fatal_disproof": "invalidates",
    "unclear": "inconclusive",
}
_THESIS_IMPACT_VALID_LIGHTS: dict[str, frozenset[str]] = {
    "favorable": frozenset({"green"}),
    "unfavorable": frozenset({"yellow"}),
    "fatal_disproof": frozenset({"yellow", "red"}),
    "unclear": frozenset({"gray"}),
}
_ALLOWED_WEIGHTS = frozenset({"low", "medium", "high"})
_SECONDARY_MEDIA_SOURCES = frozenset({"yahoo_rss", "rss_auto"})
_DIRECTION_PRIORITY = {"invalidates": 4, "challenges": 3, "inconclusive": 2, "reinforces": 1}
_WEIGHT_PRIORITY = {"high": 3, "medium": 2, "low": 1}
_DEFAULT_DIRECTION_MAP = {
    "CHALLENGES": "challenges",
    "REINFORCES": "reinforces",
}


def _term_matches(term: str, haystack: str) -> bool:
    t = str(term or "").strip()
    if not t:
        return False
    # Use word-boundary matching for short/ASCII tokens to prevent 'V' or 'SEC' false hits
    if t.isascii() and (len(t) <= 4 or " " not in t):
        pat = re.compile(rf"(?<![A-Za-z0-9]){re.escape(t)}(?![A-Za-z0-9])", re.IGNORECASE)
        return bool(pat.search(haystack))
    return t.lower() in haystack.lower()


def _load_event_inbox_ro(inbox_path: Path) -> list[dict[str, Any]]:
    if not inbox_path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for lineno, line in enumerate(inbox_path.read_text(encoding="utf-8").splitlines(), start=1):
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Corrupted event_inbox JSONL ({inbox_path}:{lineno}): {exc}") from exc
        if isinstance(obj, dict):
            out.append(obj)
    return out


def load_active_event_watch_state(
    config: AppConfig,
    *,
    as_of_date: str,
    branch: str = DEFAULT_BRANCH,
    db_path: Path | None = None,
) -> tuple[list[dict[str, Any]], set[tuple[str, str, str]]]:
    """Read-only load of active open/under_review event_watch rules and existing impact keys."""
    resolved = resolve_vcs_db_path(config, db_path)
    if not resolved.is_file():
        return [], set()
    norm_branch = validate_branch(branch)
    conn = get_vcs_connection(config, db_path=resolved, read_only=True)
    try:
        if not claims_tables_exist(conn) or not rules_table_exists(conn):
            return [], set()
        rows = conn.execute(
            """
            SELECT r.rule_id, r.claim_id, r.label, r.severity, r.rule_spec_json,
                   c.scope, c.target_id, c.short_label, c.claim_text, c.claim_type, c.status
            FROM claim_rules r
            JOIN logic_claims c ON c.claim_id = r.claim_id
            WHERE r.is_active = 1
              AND r.rule_kind = 'event_watch'
              AND c.branch = ?
              AND c.status IN ('open', 'under_review')
              AND c.as_of_date <= ?
            ORDER BY c.scope ASC, c.target_id ASC, r.created_at ASC
            """,
            (norm_branch, as_of_date[:10]),
        ).fetchall()
        rules: list[dict[str, Any]] = []
        for row in rows:
            d = dict(row)
            d["rule_spec"] = json.loads(d.pop("rule_spec_json", "{}"))
            rules.append(d)

        existing_rows = conn.execute(
            "SELECT claim_id, event_source, event_ref FROM claim_event_impacts"
        ).fetchall()
        existing = {
            (str(r["claim_id"]), str(r["event_source"]), str(r["event_ref"]))
            for r in existing_rows
        }
        return rules, existing
    finally:
        conn.close()


def _rule_keyword_hits(rule: dict[str, Any], haystack: str) -> list[str]:
    spec = rule.get("rule_spec") or {}
    kws = [str(k).strip() for k in (spec.get("keywords") or []) if str(k).strip()]
    return [k for k in kws if _term_matches(k, haystack)]


def _rule_entity_hits(rule: dict[str, Any], ticker: str, haystack: str) -> list[str]:
    spec = rule.get("rule_spec") or {}
    entities = [str(e).strip() for e in (spec.get("entities") or []) if str(e).strip()]
    hits: list[str] = []
    for ent in entities:
        if ent.upper() == ticker.upper() or _term_matches(ent, haystack):
            hits.append(ent)
    return hits


def build_candidates_for_ticker(
    ticker: str,
    events: list[dict[str, Any]],
    rules: list[dict[str, Any]],
    existing_links: set[tuple[str, str, str]],
    *,
    as_of_date: str,
    as_of_now_utc: datetime | None = None,
    keyword_only: bool = False,
) -> list[dict[str, Any]]:
    """0-Token deterministic candidate matching for one ticker's triaged events."""
    norm_t = ticker.upper()
    candidates: list[dict[str, Any]] = []
    for ev in events:
        if str(ev.get("status") or "") != "triaged":
            continue
        tr = ev.get("triage_result")
        if not isinstance(tr, dict):
            continue
        verdict = str(tr.get("verdict") or "").strip().upper()
        if verdict not in _DEFAULT_DIRECTION_MAP:
            continue
        event_id = str(ev.get("event_id") or "").strip()
        pub_at = str(ev.get("published_at") or "").strip()
        if not event_id or not pub_at:
            continue
        try:
            has_time = len(pub_at) > 10
            pub_dt = parse_iso_utc(pub_at) if has_time else parse_iso_utc(f"{pub_at[:10]}T00:00:00Z")
        except Exception:
            continue
        if pub_at[:10] > as_of_date[:10] or (as_of_now_utc is not None and has_time and pub_dt > as_of_now_utc):
            continue

        title = str(ev.get("title") or "").strip()
        summary = str(ev.get("summary") or "").strip()
        rationale = str(tr.get("rationale") or "").strip()
        haystack = f"{title}\n{summary}\n{rationale}"

        matched_rules: list[dict[str, Any]] = []
        for rule in rules:
            if (rule["claim_id"], "delta_event_inbox", event_id) in existing_links:
                continue
            kw_hits = _rule_keyword_hits(rule, haystack)
            if rule["scope"] == "ticker" and rule["target_id"].upper() == norm_t:
                if keyword_only and not kw_hits:
                    continue
                matched_rules.append({**rule, "kw_hits": kw_hits, "ent_hits": [norm_t]})
            elif rule["scope"] in ("theme", "macro"):
                ent_hits = _rule_entity_hits(rule, norm_t, haystack)
                # Cross-entity theme/macro rules require keyword hit (or explicit entity mention + non-trivial rationale)
                if kw_hits and (ent_hits or rule["scope"] == "macro"):
                    matched_rules.append({**rule, "kw_hits": kw_hits, "ent_hits": ent_hits})
                elif not keyword_only and rule["scope"] == "theme" and any(
                    e.upper() == norm_t for e in (rule.get("rule_spec") or {}).get("entities") or []
                ):
                    matched_rules.append({**rule, "kw_hits": kw_hits, "ent_hits": ent_hits})

        if matched_rules:
            candidates.append(
                {
                    "ticker": norm_t,
                    "event_id": event_id,
                    "source": str(ev.get("source") or "yahoo_rss").strip(),
                    "published_at": pub_at,
                    "title": title,
                    "summary": summary,
                    "url": ev.get("url"),
                    "triage_verdict": verdict,
                    "triage_severity": str(tr.get("severity") or "NONE").strip().upper(),
                    "triage_rationale": rationale,
                    "candidate_rules": matched_rules,
                }
            )
    return candidates


def _build_verify_prompts(ticker: str, candidates: list[dict[str, Any]]) -> tuple[str, str]:
    sys_p = (
        "你是投研事件与监控规则关联验证器。请严格判断每个候选市场事件是否**实质命中**列出的某条 event_watch 监控规则的 trigger_pattern。"
        "宁缺毋滥：泛行业评论、无关公告、擦边词命中一律不要输出。\n"
        "请用两个直觉一致的字段回答该事件对【该公司/该主题投资逻辑】的好坏：\n"
        "- `impact_on_thesis`: "
        '`"favorable"`（好消息 / 催化落地 / 担忧缓解）| '
        '`"unfavorable"`（坏消息 / 风险兑现 / 基本面承压）| '
        '`"fatal_disproof"`（一手铁证彻底推翻核心逻辑）| '
        '`"unclear"`（相关但方向不明或报道矛盾）\n'
        "- `expected_light`: 预期监控灯色："
        '`"green"`（对应 favorable）| `"yellow"`（对应 unfavorable）| `"red"`（对应 fatal_disproof）| `"gray"`（对应 unclear）。\n'
        "严格输出单个 JSON 对象（不要代码块）："
        '{"matches": [{"event_id": "...", "rule_id": "...", '
        '"impact_on_thesis": "favorable|unfavorable|fatal_disproof|unclear", '
        '"expected_light": "green|yellow|red|gray", '
        '"weight": "low|medium|high", "summary": "1句中文（<=75字），说明事实与影响"}]}'
        "。若没有任何实质命中，返回 {\"matches\": []}。"
    )
    blocks: list[str] = []
    for c in candidates:
        rule_lines = "\n".join(
            f"    - rule_id={r['rule_id']} | [{r['scope']}:{r['target_id']}] "
            f"父预期({r.get('claim_type') or ''}): {r.get('short_label') or ''} | "
            f"监控规则: {r['label']} | trigger={(r['rule_spec'] or {}).get('trigger_pattern') or ''} | kw={r.get('kw_hits') or []}"
            for r in c["candidate_rules"]
        )
        blocks.append(
            f"- event_id={c['event_id']} | pub={c['published_at'][:10]} | src={c['source']} | triage={c['triage_verdict']}/{c['triage_severity']}\n"
            f"  标题: {c['title']}\n"
            f"  初筛理由: {c['triage_rationale']}\n"
            f"  候选规则:\n{rule_lines}"
        )
    user_p = f"标的: {ticker}\n待核验事件与候选规则:\n" + "\n\n".join(blocks)
    return sys_p, user_p


def _cap_direction(direction: str, source: str) -> str:
    norm_src = str(source or "").strip().lower()
    if direction == "invalidates" and norm_src in _SECONDARY_MEDIA_SOURCES:
        return "challenges"
    return direction


def _match_priority(match: dict[str, Any]) -> tuple[int, int]:
    return (
        _DIRECTION_PRIORITY.get(str(match.get("impact_direction") or ""), 0),
        _WEIGHT_PRIORITY.get(str(match.get("impact_weight") or ""), 0),
    )


def _record_best_match(
    best_map: dict[tuple[str, str], dict[str, Any]], candidate: dict[str, Any]
) -> None:
    key = (candidate["claim_id"], candidate["event_id"])
    prev = best_map.get(key)
    if prev is None or _match_priority(candidate) > _match_priority(prev):
        best_map[key] = candidate


def _validate_match_item(
    item: dict[str, Any],
    allowed_pairs: dict[tuple[str, str], tuple[dict[str, Any], dict[str, Any]]],
    *,
    llm_verified: bool,
    rejections: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    eid = str(item.get("event_id") or "").strip()
    rid = str(item.get("rule_id") or "").strip()
    pair = allowed_pairs.get((eid, rid))
    if pair is None:
        return None
    ev, rule = pair
    thesis_impact: str | None = None
    expected_light: str | None = None
    if llm_verified:
        raw_imp = str(item.get("impact_on_thesis") or "").strip().lower()
        if raw_imp not in _THESIS_IMPACT_TO_DIRECTION:
            if rejections is not None:
                rejections.append(
                    {"event_id": eid, "rule_id": rid, "reason": f"invalid_impact_on_thesis:{raw_imp!r}"}
                )
            return None
        raw_light = str(item.get("expected_light") or "").strip().lower()
        valid_lights = _THESIS_IMPACT_VALID_LIGHTS[raw_imp]
        if raw_light not in valid_lights:
            if rejections is not None:
                rejections.append(
                    {
                        "event_id": eid,
                        "rule_id": rid,
                        "reason": f"polarity_light_mismatch: impact_on_thesis={raw_imp!r} vs expected_light={raw_light!r}",
                    }
                )
            return None
        thesis_impact = raw_imp
        expected_light = raw_light
        raw_dir = _THESIS_IMPACT_TO_DIRECTION[raw_imp]
    else:
        raw_dir = str(item.get("direction") or "").strip().lower()
        if raw_dir not in _ALLOWED_DIRECTIONS:
            return None
    raw_w = str(item.get("weight") or "medium").strip().lower()
    if raw_w not in _ALLOWED_WEIGHTS:
        raw_w = "medium"
    raw_summary = str(item.get("summary") or "").strip()
    summary = (raw_summary or ev["triage_rationale"] or ev["title"]).strip()[:120]
    if not summary:
        return None
    capped_dir = _cap_direction(raw_dir, ev["source"])
    return {
        "ticker": ev["ticker"],
        "event_id": eid,
        "event_source": "delta_event_inbox",
        "origin_source": ev["source"],
        "event_published_at": ev["published_at"],
        "event_title": ev["title"],
        "rule_id": rid,
        "claim_id": rule["claim_id"],
        "scope": rule["scope"],
        "target_id": rule["target_id"],
        "rule_label": rule["label"],
        "impact_on_thesis": thesis_impact,
        "expected_light": expected_light,
        "impact_direction": capped_dir,
        "direction_capped_from": raw_dir if capped_dir != raw_dir else None,
        "impact_weight": raw_w,
        "summary": summary,
        "matched_by": "triage_llm" if llm_verified else "deterministic_keyword",
    }


def scan_event_bridge_candidates(
    config: AppConfig,
    *,
    tickers: list[str] | None = None,
    use_ai: bool = True,
    client: LlmClient | None = None,
    out_dir: Path | None = None,
    clock: ClockProtocol | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Scan event_inbox.jsonl files and produce a verified candidate-links report under runs/."""
    clk = ensure_clock(clock)
    as_of_date = clk.as_of_date()
    rules, existing_links = load_active_event_watch_state(
        config, as_of_date=as_of_date, db_path=db_path
    )

    if tickers:
        target_tickers = sorted({t.strip().upper() for t in tickers if t.strip()})
    elif config.curated_kb_dir.is_dir():
        target_tickers = sorted(
            p.parent.name for p in config.curated_kb_dir.glob("*/event_inbox.jsonl")
        )
    else:
        target_tickers = []

    llm = (client or LlmClient(config)) if use_ai else None
    start_idx = len(llm.call_history) if llm is not None else 0

    best_by_claim_event: dict[tuple[str, str], dict[str, Any]] = {}
    rejected_polarity_mismatch: list[dict[str, Any]] = []
    total_candidates = 0
    per_ticker_stats: list[dict[str, Any]] = []
    as_of_now_utc = clk.now_utc()

    for ticker in target_tickers:
        inbox_path = config.curated_kb_dir / ticker / "event_inbox.jsonl"
        events = _load_event_inbox_ro(inbox_path)
        cands = build_candidates_for_ticker(
            ticker,
            events,
            rules,
            existing_links,
            as_of_date=as_of_date,
            as_of_now_utc=as_of_now_utc,
            keyword_only=not use_ai,
        )
        total_candidates += len(cands)
        if not cands:
            continue

        allowed_pairs: dict[tuple[str, str], tuple[dict[str, Any], dict[str, Any]]] = {}
        for c in cands:
            for r in c["candidate_rules"]:
                allowed_pairs[(c["event_id"], r["rule_id"])] = (c, r)

        ticker_best: dict[tuple[str, str], dict[str, Any]] = {}
        if llm is None:
            for c in cands:
                default_dir = _DEFAULT_DIRECTION_MAP[c["triage_verdict"]]
                default_w = "medium" if c["triage_severity"] in ("WATCH", "HIGH", "CRITICAL") else "low"
                for r in c["candidate_rules"]:
                    validated = _validate_match_item(
                        {
                            "event_id": c["event_id"],
                            "rule_id": r["rule_id"],
                            "direction": default_dir,
                            "weight": default_w,
                            "summary": c["triage_rationale"] or c["title"],
                        },
                        allowed_pairs,
                        llm_verified=False,
                    )
                    if validated is not None:
                        _record_best_match(ticker_best, validated)
                        _record_best_match(best_by_claim_event, validated)
        else:
            # Batch up to 15 candidate events per ticker call to stay compact
            for i in range(0, len(cands), 15):
                chunk = cands[i : i + 15]
                chunk_pairs = {
                    (c["event_id"], r["rule_id"]): (c, r)
                    for c in chunk
                    for r in c["candidate_rules"]
                }
                sys_p, user_p = _build_verify_prompts(ticker, chunk)
                payload, _ = llm.chat_json(
                    "triage", sys_p, user_p, max_tokens=4096, privacy_scope="private"
                )
                raw_matches = payload.get("matches") if isinstance(payload, dict) else None
                if not isinstance(raw_matches, list):
                    continue
                for raw_m in raw_matches:
                    if not isinstance(raw_m, dict):
                        continue
                    validated = _validate_match_item(
                        raw_m, chunk_pairs, llm_verified=True, rejections=rejected_polarity_mismatch
                    )
                    if validated is not None:
                        _record_best_match(ticker_best, validated)
                        _record_best_match(best_by_claim_event, validated)

        per_ticker_stats.append(
            {"ticker": ticker, "candidate_events": len(cands), "matched_links": len(ticker_best)}
        )

    all_matches = list(best_by_claim_event.values())

    usage = summarize_llm_responses(llm.call_history[start_idx:]) if llm is not None else {}
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    target_dir = out_dir or (config.runs_dir / f"event_bridge_{ts}")
    target_dir.mkdir(parents=True, exist_ok=True)
    report_path = target_dir / "report.json"

    report = {
        "schema_version": "1.0.0",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "as_of": as_of_date,
        "use_ai": use_ai,
        "report_path": str(report_path),
        "tickers_scanned": len(target_tickers),
        "active_event_watch_rules": len(rules),
        "candidate_events": total_candidates,
        "matched_links": len(all_matches),
        "rejected_polarity_mismatch": rejected_polarity_mismatch,
        "usage": usage,
        "per_ticker": per_ticker_stats,
        "matches": all_matches,
    }
    atomic_write_text(report_path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return report


def apply_event_bridge_report(
    config: AppConfig,
    report_path: Path,
    *,
    clock: ClockProtocol | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Idempotently write verified matches from a report.json into claim_event_impacts (0 LLM)."""
    clk = ensure_clock(clock)
    payload = json.loads(Path(report_path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("matches"), list):
        raise ValueError(f"Invalid event_bridge report JSON: {report_path}")
    matches = payload["matches"]
    inserted = 0
    reused = 0
    errors: list[dict[str, Any]] = []

    for m in matches:
        try:
            direction = _cap_direction(
                str(m["impact_direction"]), str(m.get("origin_source") or "yahoo_rss")
            )
            res = record_claim_impact(
                config,
                claim_id=str(m["claim_id"]),
                event_source="delta_event_inbox",
                event_ref=str(m["event_id"]),
                event_published_at=str(m["event_published_at"]),
                impact_direction=direction,
                impact_weight=str(m.get("impact_weight") or "medium"),
                summary=str(m["summary"]),
                clock=clk,
                db_path=db_path,
            )
            if res.get("idempotent_reused"):
                reused += 1
            else:
                inserted += 1
        except Exception as exc:
            errors.append({"event_id": m.get("event_id"), "claim_id": m.get("claim_id"), "error": str(exc)})

    return {
        "report_path": str(report_path),
        "total_matches": len(matches),
        "inserted": inserted,
        "reused": reused,
        "errors": errors,
    }
