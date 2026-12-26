"""L2 domino-chain fact matcher & deterministic 4-step price-narrative attribution (RFC-015).

Follows docs/PROMPT_ENGINEERING.md strictly:
  - 0-Token deterministic pre-filter before any LLM call.
  - Mandatory privacy_scope="private" (blocks google_free because Owner domino text is sent).
  - Delete-the-Docs schema: intuitive `match_verdict` + `expected_light` cross-check.
  - Strict candidate fact_id whitelist; secondary media capped at `approaching`.
  - Respects `manual_override=True` on domino items (never overwrites Owner verdict).
  - Zero real-case leakage in prompts or pre-filter regexes (purely fictional placeholders).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

from modules.core_store import AppConfig
from modules.logic_vcs import ClockProtocol, ensure_clock, format_utc_iso
from modules.qualitative_curator import LlmClient, LlmClientError

from .market_pulse import PulseContext

MAX_CANDIDATES_PER_BATCH = 15

# Intuitive verdict -> expected light mapping (Delete-the-Docs dual-field gate).
VERDICT_EXPECTED_LIGHT: dict[str, str] = {
    "strongly_confirms": "green",
    "partially_supports": "yellow",
    "contradicts_domino": "red",
    "unrelated": "gray",
}

DOMINO_MATCH_SYSTEM_PROMPT = (
    "You are an objective research fact-matching engine. "
    "Given an explicit business date `as_of_date`, a tracked milestone (`domino`) with its expected evidence, "
    "and a numbered list of public factual records (`candidates`), judge whether each candidate record "
    "actually evidences the tracked milestone.\n"
    "Rules:\n"
    "1. Only use exact `fact_id` values present in `candidates`. Never invent IDs or facts.\n"
    "2. Distinguish direct factual occurrence from generic background noise.\n"
    "3. Output strict JSON matching:\n"
    "   {\"matches\": [{\"fact_id\": \"<exact_id>\", "
    "\"match_verdict\": \"strongly_confirms|partially_supports|contradicts_domino|unrelated\", "
    "\"expected_light\": \"green|yellow|red|gray\", "
    "\"rationale\": \"<concise neutral reason <= 140 chars>\"}]}\n"
    "4. Light mapping must stay consistent with verdict:\n"
    "   strongly_confirms -> green; partially_supports -> yellow; "
    "contradicts_domino -> red; unrelated -> gray.\n"
    "5. Use neutral analytical tone. Never output buy, sell, or price-target recommendations.\n"
    "Example placeholder only: if milestone expects 'Vendor X ships formal verification tool' "
    "and candidate reports 'Vendor X launched Product Y for automated proof checking', "
    "return strongly_confirms / green. Unrelated macro chatter is unrelated / gray."
)


def _open_ro(path: Path) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    uri = f"file:{quote(str(path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def _is_secondary_media(source_provider: str, source_grade: str) -> bool:
    prov = str(source_provider or "").strip().lower()
    grade = str(source_grade or "").strip().upper()
    return grade == "C" or "rss" in prov


def _load_candidate_pool(
    config: AppConfig,
    *,
    since_date: str,
    as_of_date: str,
    tickers: set[str],
) -> list[dict[str, Any]]:
    pool: list[dict[str, Any]] = []
    ic = _open_ro(config.curated_kb_dir / "intel_hub.sqlite")
    if ic is not None:
        try:
            rows = ic.execute(
                """
                SELECT fact_id, published_at, source_provider, source_grade,
                       wind_slug, entities_json, one_line_fact, direction_for_wind, url
                FROM atomic_facts
                WHERE substr(published_at, 1, 10) >= ? AND substr(published_at, 1, 10) <= ?
                ORDER BY published_at DESC
                LIMIT 600
                """,
                (since_date, as_of_date),
            ).fetchall()
            for r in rows:
                try:
                    ents = [str(x).strip() for x in (json.loads(r["entities_json"] or "[]") or [])]
                except json.JSONDecodeError:
                    ents = []
                pool.append({
                    "fact_id": str(r["fact_id"]),
                    "published_at": str(r["published_at"] or "")[:10],
                    "source_provider": str(r["source_provider"] or ""),
                    "source_grade": str(r["source_grade"] or "B"),
                    "track": str(r["wind_slug"] or ""),
                    "entities": ents,
                    "direction": str(r["direction_for_wind"] or "neutral"),
                    "text": str(r["one_line_fact"] or "").strip(),
                    "url": str(r["url"] or ""),
                    "origin": "intel_hub",
                })
        except sqlite3.Error:
            pass
        finally:
            ic.close()

    for t in sorted(tickers):
        ep = config.curated_kb_dir / t / "event_inbox.jsonl"
        if not ep.is_file():
            continue
        try:
            for line in ep.read_text(encoding="utf-8").splitlines()[-120:]:
                if not line.strip():
                    continue
                ev = json.loads(line)
                pub = str(ev.get("published_at") or ev.get("date") or "")[:10]
                if not pub or pub < since_date or pub > as_of_date:
                    continue
                title = str(ev.get("title") or "").strip()
                if not title:
                    continue
                eid = str(ev.get("event_id") or ev.get("id") or hashlib.sha256(f"{pub}|{title}".encode("utf-8")).hexdigest()[:16])[:24]
                pool.append({
                    "fact_id": f"inbox:{t}:{eid}",
                    "published_at": pub,
                    "source_provider": str(ev.get("source") or "yahoo_rss"),
                    "source_grade": "C",
                    "track": "",
                    "entities": [t],
                    "direction": "neutral",
                    "text": f"[{t}] {title}",
                    "url": str(ev.get("url") or ""),
                    "origin": "event_inbox",
                })
        except (OSError, json.JSONDecodeError):
            continue
    return pool


def prefilter_domino_candidates(
    domino: dict[str, Any],
    pool: list[dict[str, Any]],
    *,
    seen_ids: set[str],
    limit: int = MAX_CANDIDATES_PER_BATCH,
) -> list[dict[str, Any]]:
    """0-Token deterministic pre-filter matching tracks, tickers, or generic keywords."""
    hints = domino.get("match_hints") or {}
    tracks = {str(x).strip().lower() for x in (hints.get("tracks") or []) if str(x).strip()}
    tickers = {str(x).strip().upper() for x in (hints.get("tickers") or []) if str(x).strip()}
    keywords = [str(x).strip().lower() for x in (hints.get("keywords") or []) if str(x).strip()]
    if not (tracks or tickers or keywords):
        return []

    scored: list[tuple[int, dict[str, Any]]] = []
    for item in pool:
        if item["fact_id"] in seen_ids:
            continue
        score = 0
        if tracks and str(item.get("track") or "").lower() in tracks:
            score += 3
        ent_up = {e.upper() for e in (item.get("entities") or [])}
        if tickers and (ent_up & tickers):
            score += 3
        text_low = str(item.get("text") or "").lower()
        if keywords:
            kw_hits = sum(1 for kw in keywords if kw in text_low)
            score += min(kw_hits * 2, 4)
        if score > 0:
            scored.append((score, item))
    scored.sort(key=lambda pair: (pair[0], pair[1]["published_at"]), reverse=True)
    return [pair[1] for pair in scored[:limit]]


def _validate_match_item(
    raw: dict[str, Any],
    cand_map: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any] | None, str | None]:
    fid = str(raw.get("fact_id") or "").strip()
    if fid not in cand_map:
        return None, "rejected_hallucinated_id"
    verdict = str(raw.get("match_verdict") or "").strip().lower()
    light = str(raw.get("expected_light") or "").strip().lower()
    expected = VERDICT_EXPECTED_LIGHT.get(verdict)
    if expected is None:
        return None, "rejected_invalid_verdict"
    if light != expected:
        return None, "rejected_polarity_mismatch"
    src = cand_map[fid]
    secondary = _is_secondary_media(src["source_provider"], src["source_grade"])
    rationale = str(raw.get("rationale") or "").strip()[:160]
    return {
        "fact_id": fid,
        "published_at": src["published_at"],
        "source_provider": src["source_provider"],
        "source_grade": src["source_grade"],
        "text": src["text"][:220],
        "url": src["url"],
        "match_verdict": verdict,
        "expected_light": light,
        "secondary_media_capped": secondary,
        "rationale": rationale,
    }, None


def match_card_dominoes(
    config: AppConfig,
    card: dict[str, Any],
    *,
    prev_state: dict[str, Any] | None = None,
    with_ai: bool = False,
    llm_client: LlmClient | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Run 0-Token pre-filter + optional L2 private semantic matching for one card."""
    clk = ensure_clock(clock)
    as_of = clk.as_of_date()[:10]
    today_dt = date.fromisoformat(as_of)

    dom_widgets = [w for w in (card.get("widgets") or []) if w.get("type") == "domino_tracker"]
    if not dom_widgets:
        return {"card_id": card["card_id"], "domino_updates": [], "stats": {"candidates": 0}, "llm_usage": {}}

    origin_date = None
    all_tickers: set[str] = set(card.get("linked_entities", {}).get("tickers") or [])
    for w in dom_widgets:
        od = (w.get("origin_event") or {}).get("date")
        if od and (origin_date is None or od < origin_date):
            origin_date = od
        for dm in w.get("dominoes") or []:
            all_tickers.update((dm.get("match_hints") or {}).get("tickers") or [])

    default_since = (today_dt - timedelta(days=30)).isoformat()
    since_date = min(origin_date, default_since) if origin_date else default_since
    pool = _load_candidate_pool(config, since_date=since_date, as_of_date=as_of, tickers=all_tickers)

    prev_map = {
        str(d.get("domino_id")): d
        for d in ((prev_state or {}).get("dominoes_eval") or [])
        if isinstance(d, dict)
    }

    client = llm_client if llm_client is not None else (LlmClient(config) if with_ai else None)
    stats = {
        "candidates": 0,
        "accepted": 0,
        "rejected_hallucinated_id": 0,
        "rejected_polarity_mismatch": 0,
        "rejected_invalid_verdict": 0,
        "secondary_capped": 0,
        "llm_calls": 0,
        "llm_errors": 0,
    }
    usage_total = {"prompt_tokens": 0, "completion_tokens": 0}
    llm_errors: list[str] = []
    updates: list[dict[str, Any]] = []

    for w in dom_widgets:
        for dm in sorted(w.get("dominoes") or [], key=lambda x: int(x.get("order") or 0)):
            did = dm["domino_id"]
            prev = prev_map.get(did) or {}
            existing_facts = list(prev.get("matched_facts") or [])
            seen = {str(f.get("fact_id")) for f in existing_facts if isinstance(f, dict)}
            seen.update(str(fid) for fid in (prev.get("checked_fact_ids") or []))
            cands = prefilter_domino_candidates(dm, pool, seen_ids=seen)
            stats["candidates"] += len(cands)
            new_hits: list[dict[str, Any]] = []
            newly_checked: list[str] = []

            if with_ai and client is not None and cands:
                cand_map = {c["fact_id"]: c for c in cands}
                payload = {
                    "as_of_date": as_of,
                    "domino": {
                        "title": dm["title"],
                        "expected_evidence": dm["expected_evidence"],
                    },
                    "candidates": [
                        {
                            "fact_id": c["fact_id"],
                            "published_at": c["published_at"],
                            "source_grade": c["source_grade"],
                            "text": c["text"][:260],
                        }
                        for c in cands
                    ],
                }
                try:
                    out, resp = client.chat_json(
                        "triage",
                        DOMINO_MATCH_SYSTEM_PROMPT,
                        json.dumps(payload, ensure_ascii=False),
                        max_tokens=4096,
                        privacy_scope="private",
                    )
                    stats["llm_calls"] += 1
                    usage_total["prompt_tokens"] += int(resp.prompt_tokens or 0)
                    usage_total["completion_tokens"] += int(resp.completion_tokens or 0)
                    for raw_m in (out.get("matches") or []):
                        if not isinstance(raw_m, dict):
                            continue
                        cleaned, err = _validate_match_item(raw_m, cand_map)
                        if err:
                            stats[err] = stats.get(err, 0) + 1
                            continue
                        if cleaned["match_verdict"] == "unrelated":
                            newly_checked.append(cleaned["fact_id"])
                            continue
                        if cleaned["secondary_media_capped"]:
                            stats["secondary_capped"] += 1
                        new_hits.append(cleaned)
                        newly_checked.append(cleaned["fact_id"])
                        stats["accepted"] += 1
                except LlmClientError as exc:
                    stats["llm_errors"] += 1
                    llm_errors.append(f"{did}: {str(exc)[:160]}")

            proposed_status = dm["status"] if dm.get("manual_override") else (prev.get("effective_status") or dm["status"])
            if not dm.get("manual_override") and new_hits:
                if any(h["match_verdict"] == "contradicts_domino" and not h["secondary_media_capped"] for h in new_hits):
                    proposed_status = "invalidated"
                elif any(h["match_verdict"] == "strongly_confirms" and not h["secondary_media_capped"] for h in new_hits):
                    proposed_status = "confirmed"
                else:
                    if proposed_status == "pending":
                        proposed_status = "approaching"

            updates.append({
                "domino_id": did,
                "order": dm["order"],
                "title": dm["title"],
                "manual_override": bool(dm.get("manual_override", False)),
                "candidate_count": len(cands),
                "proposed_status": proposed_status,
                "new_matched_facts": new_hits,
                "newly_checked_fact_ids": newly_checked,
            })

    return {
        "card_id": card["card_id"],
        "as_of_date": as_of,
        "generated_at": format_utc_iso(clk.wall_now_utc()),
        "domino_updates": updates,
        "stats": stats,
        "errors": llm_errors,
        "llm_usage": usage_total,
    }


def build_price_narrative_attribution(
    config: AppConfig,
    card: dict[str, Any],
    state: dict[str, Any],
    *,
    ctx: PulseContext | None = None,
) -> str:
    """Deterministic 4-step exclusion-based price-narrative attribution (0-LLM, objective)."""
    as_of = str(state.get("as_of_date") or "")[:10]
    if not as_of:
        return ""
    pctx = ctx or PulseContext(config, as_of_date=as_of)
    today_dt = date.fromisoformat(as_of)
    tickers = list((card.get("linked_entities") or {}).get("tickers") or [])[:8]
    if not tickers:
        return ""

    ndx = pctx.get_macro("index.ndx")
    ndx_10d = ndx.get("ret_10d")
    recent_filings: list[str] = []
    rel_moves: list[tuple[str, float, float | None]] = []
    high_val: list[str] = []
    for sym in tickers:
        st = pctx.get_ticker(sym)
        if not st:
            continue
        fd = str(st.get("latest_filing_date") or "")[:10]
        if fd:
            try:
                if 0 <= (today_dt - date.fromisoformat(fd)).days <= 14:
                    recent_filings.append(f"{sym}({fd})")
            except ValueError:
                pass
        if st.get("ret_10d") is not None and ndx_10d is not None:
            rel_moves.append((sym, st["ret_10d"] - ndx_10d, st.get("vol_ratio_5_20")))
        if st.get("ev_sales_pctile") is not None and st["ev_sales_pctile"] >= 0.85:
            high_val.append(sym)

    parts: list[str] = []
    if recent_filings:
        parts.append(f"① 财报核验：近14天有新申报 {', '.join(recent_filings)}")
    else:
        parts.append("① 财报核验：近14天关联标的无新财报申报（排除已兑现业绩驱动）")

    if rel_moves:
        rel_moves.sort(key=lambda x: x[1], reverse=True)
        top = rel_moves[:3]
        top_txt = "、".join(
            f"{s} 相对NDX {r*100:+.1f}%" + (f"(量比{vr:.2f}x)" if vr is not None else "")
            for s, r, vr in top
        )
        parts.append(f"② 相对强弱：{top_txt}")

    doms = state.get("dominoes_eval") or []
    conf = sum(1 for d in doms if d.get("effective_status") == "confirmed")
    appr = sum(1 for d in doms if d.get("effective_status") == "approaching")
    fact_cnt = sum(len(d.get("matched_facts") or []) for d in doms)
    if doms:
        parts.append(f"③ 事件簇/骨牌：确认 {conf} / 逼近 {appr}（累计挂接真实事实 {fact_cnt} 条）")

    if high_val:
        parts.append(f"④ 估值约束：{', '.join(high_val)} 处于 EV/Sales 10年85%+ 高分位区间")

    return "；".join(parts) + "。"
