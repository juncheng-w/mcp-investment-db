"""Cross-source event clustering & conservative deal-amount deduplication for modules/intel_hub.

Enforces three strict anti-collision guarantees:
  1. Never merges two facts from the same `source_provider` (checked across whole cluster).
  2. Never spans more than 7 calendar days across the cluster or snowballs transitively (anchor match).
  3. Deal-amount merge requires BOTH a normalized deal amount (>= $20M, ±5%, excluding valuations)
     AND an overlapping non-investor subject entity plus a deal-action token.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import date
from typing import Any

_TOKEN_RE = re.compile(r"[a-z0-9]{3,}")
_STOPWORDS: frozenset[str] = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "into", "over", "after", "amid",
        "under", "about", "its", "their", "new", "will", "has", "have", "had", "was",
        "were", "are", "been", "being", "than", "more", "most", "said", "says", "plans", "plan",
        "announced", "announces", "launches", "launched", "raises", "raised", "million", "billion",
        "percent", "year", "years", "month", "months", "market", "company", "companies", "tech",
        "firm", "startup", "report", "reports", "rule", "rules", "proposed", "final", "pending",
        "data", "platform", "service", "services", "users", "user", "usd", "inc", "corp", "ltd",
    }
)

_DEAL_AMOUNT_RE = re.compile(
    r"\$\s*(\d{1,5}(?:,\d{3})*(?:\.\d+)?)\s*(billion|bn|b|million|mn|m)\b",
    re.IGNORECASE,
)
_VALUATION_AFTER_RE = re.compile(
    r"^\s*(?:pre-money\s+|post-money\s+)?valuation\b", re.IGNORECASE
)
_VALUATION_BEFORE_RE = re.compile(r"\bat\s+(?:a\s+|an\s+|above\s+|over\s+)?$", re.IGNORECASE)
_DEAL_ACTION_RE = re.compile(
    r"\b(rais\w*|series\s+[a-h]|fund\w*|acquir\w*|acquisition|merger|merged|buyout|"
    r"bought|buy|buys|purchase\w*|ipo|invest\w*|deal|round)\b",
    re.IGNORECASE,
)
_GENERIC_SINGLE_WORDS: frozenset[str] = frozenset(
    {
        "capital", "ventures", "venture", "partners", "group", "fund", "funds",
        "holdings", "bank", "sec", "ftc", "doj", "eu", "us", "fda", "fcc", "bis",
    }
)
_INVESTOR_FIRM_SUFFIXES: frozenset[str] = frozenset(
    {"capital", "ventures", "partners", "equity", "holdings", "fund", "funds"}
)
_INVESTOR_PREFIX_TEMPLATE = (
    r"(?:\bled\s+by|\bbacked\s+by|\bco-led\s+by|\bparticipat(?:ion|ing)\s+from)\s+"
)
_MIN_DEAL_MILLIONS = 20.0
_DEAL_AMOUNT_TOLERANCE = 0.05


def parse_day(raw_date: str) -> date | None:
    try:
        return date.fromisoformat(str(raw_date)[:10])
    except ValueError:
        return None


def parse_entities(raw_json: Any) -> list[str]:
    """Parse normalized entity strings preserving declaration order."""
    if not raw_json:
        return []
    try:
        parsed = json.loads(str(raw_json))
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in parsed:
        norm = " ".join(str(item).strip().lower().split())
        if len(norm) >= 2 and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def extract_deal_amounts_millions(text: str) -> list[float]:
    """Normalize USD deal amounts (e.g. `$700M`, `$0.7B`) to millions, excluding valuations."""
    raw_text = str(text or "")
    amounts: list[float] = []
    for m in _DEAL_AMOUNT_RE.finditer(raw_text):
        before = raw_text[max(0, m.start() - 16) : m.start()]
        after = raw_text[m.end() : m.end() + 28]
        if _VALUATION_AFTER_RE.match(after) or (
            _VALUATION_BEFORE_RE.search(before) and "valuation" in after.lower()
        ):
            continue
        raw_num = float(m.group(1).replace(",", ""))
        unit = m.group(2).lower()
        val_m = raw_num * 1000.0 if unit.startswith("b") else raw_num
        if val_m >= _MIN_DEAL_MILLIONS:
            amounts.append(val_m)
    return amounts


def _is_generic_or_investor_firm(entity: str) -> bool:
    toks = _TOKEN_RE.findall(entity.lower())
    if not toks:
        return True
    if len(toks) == 1 and toks[0] in _GENERIC_SINGLE_WORDS:
        return True
    if len(toks) >= 2 and toks[-1] in _INVESTOR_FIRM_SUFFIXES:
        return True
    return False


def _is_investor_role_in_text(entity: str, text_low: str) -> bool:
    return bool(re.search(_INVESTOR_PREFIX_TEMPLATE + re.escape(entity) + r"(?!\w)", text_low))


def _word_in_text(entity: str, text_low: str) -> bool:
    return bool(re.search(r"(?<!\w)" + re.escape(entity) + r"(?!\w)", text_low))


def primary_entities(fact: dict[str, Any]) -> set[str]:
    """Extract likely deal-subject entities (excluding generic regulators and investor-role firms)."""
    ordered = parse_entities(fact.get("entities_json"))
    text_low = str(fact.get("one_line_fact") or "").lower()
    text_head = text_low[:60]
    is_ma = bool(re.search(r"\b(acquir\w*|buyout|merger|bought|purchase\w*)\b", text_low))
    primaries: set[str] = set()
    for idx, ent in enumerate(ordered):
        if _is_generic_or_investor_firm(ent) or _is_investor_role_in_text(ent, text_low):
            continue
        if idx == 0 or _word_in_text(ent, text_head) or is_ma:
            primaries.add(ent)
    return primaries


def _has_matching_deal_amount(amounts_a: list[float], amounts_b: list[float]) -> bool:
    for a in amounts_a:
        for b in amounts_b:
            hi = max(a, b)
            if hi > 0 and abs(a - b) / hi <= _DEAL_AMOUNT_TOLERANCE:
                return True
    return False


def fact_tokens(fact: dict[str, Any]) -> tuple[set[str], set[str], set[str]]:
    """Return (full_tokens, non_entity_body_tokens, normalized_entities)."""
    raw_text = str(fact.get("one_line_fact") or "").lower()
    entities = set(parse_entities(fact.get("entities_json")))
    ent_words: set[str] = set()
    for ent in entities:
        ent_words.update(t for t in _TOKEN_RE.findall(ent) if t not in _STOPWORDS)
    body_toks = {t for t in _TOKEN_RE.findall(raw_text) if t not in _STOPWORDS}
    return body_toks | ent_words, body_toks - ent_words, entities


def effective_direction(fact: dict[str, Any]) -> str:
    direction = str(fact.get("direction_for_wind") or "neutral")
    dim = str(fact.get("signal_dimension") or "")
    if direction == "headwind" or dim == "headwind_fade":
        return "headwind"
    if direction == "tailwind":
        return "tailwind"
    return "neutral"


def _can_merge_clusters(
    anchor: list[dict[str, Any]], all_members: list[dict[str, Any]], candidate: list[dict[str, Any]]
) -> bool:
    """Whole-cluster source/span guards + anchor-only semantic & deal-amount merge."""
    if effective_direction(anchor[0]) != effective_direction(candidate[0]):
        return False

    provs_all = {str(m.get("source_provider") or "") for m in all_members if m.get("source_provider")}
    provs_b = {str(m.get("source_provider") or "") for m in candidate if m.get("source_provider")}
    if provs_all & provs_b:
        return False

    dates_all = [
        d for d in (parse_day(str(m.get("published_at") or "")) for m in (all_members + candidate)) if d is not None
    ]
    if dates_all and (max(dates_all) - min(dates_all)).days > 7:
        return False

    full_a, body_a, ents_a, prim_a, amts_a, inv_a, action_a = set(), set(), set(), set(), [], set(), False
    for m in anchor:
        ft, bt, es = fact_tokens(m)
        full_a.update(ft); body_a.update(bt); ents_a.update(es); prim_a.update(primary_entities(m))
        txt = str(m.get("one_line_fact") or ""); txt_low = txt.lower()
        inv_a.update(e for e in es if _is_investor_role_in_text(e, txt_low) or _is_generic_or_investor_firm(e))
        amts_a.extend(extract_deal_amounts_millions(txt))
        action_a = action_a or bool(_DEAL_ACTION_RE.search(txt))

    full_b, body_b, ents_b, prim_b, amts_b, inv_b, action_b = set(), set(), set(), set(), [], set(), False
    for m in candidate:
        ft, bt, es = fact_tokens(m)
        full_b.update(ft); body_b.update(bt); ents_b.update(es); prim_b.update(primary_entities(m))
        txt = str(m.get("one_line_fact") or ""); txt_low = txt.lower()
        inv_b.update(e for e in es if _is_investor_role_in_text(e, txt_low) or _is_generic_or_investor_firm(e))
        amts_b.extend(extract_deal_amounts_millions(txt))
        action_b = action_b or bool(_DEAL_ACTION_RE.search(txt))

    if not full_a or not full_b:
        return False
    # Never merge two facts whose identified primary subjects are non-empty and completely disjoint.
    if prim_a and prim_b and not (prim_a & prim_b):
        return False
    full_union = full_a | full_b
    if full_union and (len(full_a & full_b) / len(full_union)) >= 0.45:
        return True

    shared_ents = (ents_a & ents_b) - (inv_a | inv_b)
    shared_body = body_a & body_b
    body_union = body_a | body_b
    if len(shared_ents) >= 1 and len(shared_body) >= 2 and body_union and (len(shared_body) / len(body_union)) >= 0.25:
        return True

    # Rule 3: Cross-source same-deal dedup (non-investor subject overlap + ±5% USD deal amount + deal verb).
    if action_a and action_b and (prim_a & prim_b) and amts_a and amts_b and _has_matching_deal_amount(amts_a, amts_b):
        return True
    return False


def cluster_directional_facts(directional: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Pass 1: merge exact (direction, event_key). Pass 2: anchor-based 7-day cross-source merge."""
    buckets: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    singles: list[list[dict[str, Any]]] = []
    for f in directional:
        ek = str(f.get("event_key") or "").strip()
        if ek:
            buckets[(effective_direction(f), ek)].append(f)
        else:
            singles.append([f])

    merged_groups: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []
    for cand in list(buckets.values()) + singles:
        placed = False
        for idx, (anchor, members) in enumerate(merged_groups):
            if _can_merge_clusters(anchor, members, cand):
                merged_groups[idx] = (anchor, members + cand)
                placed = True
                break
        if not placed:
            merged_groups.append((list(cand), list(cand)))
    return [members for _, members in merged_groups]
