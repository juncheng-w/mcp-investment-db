"""Two-phase atomic-fact extractor strictly following docs/PROMPT_ENGINEERING.md.

- Phase 0: 0-Token deterministic pre-filter (drops promo/roundup fluff while preserving high-signal news).
- Phase 1: Batch LLM extraction over L1 public sources (`privacy_scope="public"`) with 1x repair retry.
- Phase 2: Deterministic validation gate:
    * `item_id` whitelist (rejects hallucinations)
    * SSOT controlled enum validation + forbids `signal_dimension` names as `wind_slug`
    * dual-field polarity cross-check (`headwind_fade` <-> `headwind`; `supply_policy` accepts any polarity)
    * system-sourced `published_at` / `url` / `source_grade` / `engagement_score`
    * audit log of `rejected_entries` inside report.json
- Two-stage decoupling: default `dry_run=True` writes report.json + summary.md; `apply` commits with 0 LLM.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig
from modules.core_store.logging_utils import utc_now_iso
from modules.core_store.manifest import atomic_write_text
from modules.qualitative_curator.llm_client import LlmClient, summarize_llm_responses

from .models import (
    CANONICAL_WIND_ANCHORS,
    NOVELTY_TIERS,
    SIGNAL_DIMENSIONS,
    WIND_DIRECTIONS,
    AtomicFact,
)
from .schema import apply_extraction_results, load_raw_items_for_window

_PROMO_MARKERS: tuple[str, ...] = (
    "techcrunch disrupt",
    "week in review:",
    "dear sophie:",
    "podcast:",
    "equity podcast",
    "strictlyvc:",
    "extra crunch live",
    "giveaway",
    "early bird tickets",
    "event promo",
    "register now for",
    "newsletter:",
    "weekend crunch",
)
_ROUNDUP_PREFIX_RE = re.compile(r"^\s*daily crunch:\s*", re.IGNORECASE)
_HIGH_SIGNAL_KEEP_RE = re.compile(
    r"\b(gpt|openai|anthropic|llm|chatgpt|nvidia|micron|hbm|tsmc|chip|semiconductor|export|ban|sec|ftc|doj|svb|bank|collapse|layoff|raises|funding|\$\d+[mb])\b",
    re.IGNORECASE,
)

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")
_NON_WORD_RE = re.compile(r"[^a-z0-9 ]+")
_FORBIDDEN_WIND_SLUGS = frozenset(SIGNAL_DIMENSIONS) | frozenset(WIND_DIRECTIONS) | frozenset(NOVELTY_TIERS)


def _build_system_prompt() -> str:
    dims_str = "|".join(SIGNAL_DIMENSIONS)
    dirs_str = "|".join(WIND_DIRECTIONS)
    novs_str = "|".join(NOVELTY_TIERS)
    return f"""You are a neutral institutional intelligence analyst extracting atomic factual signals from public tech, venture, hardware, and regulatory sources.

Rules:
1. Extract ONLY concrete, verifiable facts (who + what concrete action, release, funding, policy, supply shift, or adoption number).
2. Discard opinion columns, price-target chatter, event promos, hiring ads, personal essays, obituaries, game releases, generic lifestyle posts, or routine notices by setting is_hard_signal=false.
3. No hindsight bias: report only what is stated in the item as of its publication date. Never give buy/sell advice or declare a single "winner".
4. Choose `signal_dimension` and `direction_for_wind` (meaning: net effect ON the named `wind_slug`) consistently:
   - `headwind_fade` MUST use `direction_for_wind="headwind"` (layoffs, budget cuts, crypto crashes, fraud/bankruptcy, declining demand, inventory gluts, canceled projects).
   - `supply_policy` MAY use `"tailwind"` (subsidies, capacity expansion, favorable deregulation), `"headwind"` (export controls, sanctions, bans, restrictive antitrust/enforcement), or `"neutral"` (informational filings/hearings).
   - `tech_spark`, `vc_capital`, `organic_pmf`, `incumbent_pivot` MUST use `"tailwind"` (material positive momentum) or `"neutral"` (informational announcement without clear positive momentum) — NEVER `"headwind"`.
5. Prefer reusing a canonical `wind_slug` from the anchor list. NEVER use a `signal_dimension` name (like `vc_capital`) as `wind_slug`. Put generic PCs, laptops, mini-PCs, or non-AI OS tools in `general_compute_pc`, NOT `ai_silicon_hardware`.
6. Return STRICT JSON ONLY matching:
{{
  "results": [
    {{
      "item_id": "<exact input item_id>",
      "is_hard_signal": true,
      "discard_reason": "",
      "one_line_fact": "<=160 chars neutral factual sentence",
      "signal_dimension": "{dims_str}",
      "direction_for_wind": "{dirs_str}",
      "wind_slug": "canonical_snake_case_theme",
      "wind_label": "Concise Human Label",
      "entities": ["Entity1", "Entity2"],
      "novelty_tier": "{novs_str}"
    }}
  ]
}}"""


def prefilter_raw_item(item: dict[str, Any]) -> tuple[bool, str]:
    """0-Token deterministic filter. Preserves roundup headlines mentioning high-signal catalysts."""
    title = str(item.get("title") or "").strip()
    body = str(item.get("body_text") or "").strip()
    provider = str(item.get("source_provider") or "").strip()
    if not title or len(title) < 6:
        return False, "prefilter_empty_title"
    lower_t = title.lower()
    if _ROUNDUP_PREFIX_RE.match(title):
        if _HIGH_SIGNAL_KEEP_RE.search(title):
            return True, ""
        return False, "prefilter_promo:daily crunch"
    for marker in _PROMO_MARKERS:
        if marker in lower_t:
            return False, f"prefilter_promo:{marker.rstrip(':')}"
    if provider != "hn_algolia" and len(body) < 40:
        return False, "prefilter_short_body"
    return True, ""


def _normalize_slug(raw_slug: str) -> str:
    slug = _SLUG_CLEAN_RE.sub("_", str(raw_slug or "").strip().lower()).strip("_")
    return slug[:64] if slug else "uncategorized"


def _compute_cluster_key(wind_slug: str, signal_dim: str, entities: list[str], one_line: str) -> str:
    if entities:
        stem = _SLUG_CLEAN_RE.sub("_", entities[0].strip().lower()).strip("_")[:24]
    else:
        words = _NON_WORD_RE.sub(" ", one_line.lower()).split()[:4]
        stem = "_".join(words)[:24]
    raw = f"{wind_slug}|{signal_dim}|{stem}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def _make_fact_id(item_id: str, one_line_fact: str) -> str:
    digest = hashlib.sha256(f"{item_id}|{one_line_fact}".encode("utf-8")).hexdigest()[:14]
    return f"fct_{digest}"


def validate_and_normalize_extraction(
    raw_batch: dict[str, dict[str, Any]],
    llm_results: list[dict[str, Any]],
    *,
    model_tag: str,
    observed_at: str,
) -> tuple[
    list[AtomicFact],
    list[tuple[str, str, str | None]],
    dict[str, int],
    list[dict[str, Any]],
    list[str],
]:
    """Apply strict deterministic whitelist & dual-field polarity checks to LLM outputs."""
    facts: list[AtomicFact] = []
    status_updates: list[tuple[str, str, str | None]] = []
    rejected_entries: list[dict[str, Any]] = []
    stats = {
        "extracted": 0,
        "discarded": 0,
        "rejected_hallucinated_id": 0,
        "rejected_invalid_enum": 0,
        "rejected_invalid_wind_slug": 0,
        "rejected_polarity_mismatch": 0,
        "rejected_empty_fact": 0,
        "missing_from_llm": 0,
    }
    seen_ids: set[str] = set()

    for entry in llm_results:
        if not isinstance(entry, dict):
            continue
        item_id = str(entry.get("item_id") or "").strip()
        if item_id not in raw_batch:
            stats["rejected_hallucinated_id"] += 1
            rejected_entries.append({"item_id": item_id, "reason": "rejected_hallucinated_id", "raw": entry})
            continue
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)
        src = raw_batch[item_id]

        if not bool(entry.get("is_hard_signal")):
            reason = str(entry.get("discard_reason") or "llm_non_signal").strip()[:120]
            status_updates.append((item_id, "discarded", reason))
            stats["discarded"] += 1
            continue

        dim = str(entry.get("signal_dimension") or "").strip().lower()
        direction = str(entry.get("direction_for_wind") or "").strip().lower()
        novelty = str(entry.get("novelty_tier") or "").strip().lower()
        if dim not in SIGNAL_DIMENSIONS or direction not in WIND_DIRECTIONS or novelty not in NOVELTY_TIERS:
            status_updates.append((item_id, "rejected", "rejected_invalid_enum"))
            stats["rejected_invalid_enum"] += 1
            rejected_entries.append({"item_id": item_id, "reason": "rejected_invalid_enum", "raw": entry})
            continue

        # Dual-field polarity cross-check:
        #   - `headwind_fade` MUST be `headwind`
        #   - `supply_policy` accepts `tailwind` / `headwind` / `neutral` (bans vs subsidies)
        #   - other dimensions MUST NOT be `headwind`
        if dim == "headwind_fade" and direction != "headwind":
            status_updates.append((item_id, "rejected", "rejected_polarity_mismatch"))
            stats["rejected_polarity_mismatch"] += 1
            rejected_entries.append({"item_id": item_id, "reason": "rejected_polarity_mismatch", "raw": entry})
            continue
        if dim not in {"headwind_fade", "supply_policy"} and direction == "headwind":
            status_updates.append((item_id, "rejected", "rejected_polarity_mismatch"))
            stats["rejected_polarity_mismatch"] += 1
            rejected_entries.append({"item_id": item_id, "reason": "rejected_polarity_mismatch", "raw": entry})
            continue

        wind_slug = _normalize_slug(str(entry.get("wind_slug") or ""))
        if wind_slug in _FORBIDDEN_WIND_SLUGS:
            status_updates.append((item_id, "rejected", "rejected_invalid_wind_slug"))
            stats["rejected_invalid_wind_slug"] += 1
            rejected_entries.append({"item_id": item_id, "reason": "rejected_invalid_wind_slug", "raw": entry})
            continue

        one_line = " ".join(str(entry.get("one_line_fact") or "").split()).strip()
        if len(one_line) < 12:
            status_updates.append((item_id, "rejected", "rejected_empty_fact"))
            stats["rejected_empty_fact"] += 1
            rejected_entries.append({"item_id": item_id, "reason": "rejected_empty_fact", "raw": entry})
            continue
        if len(one_line) > 200:
            one_line = one_line[:197].rstrip() + "..."

        wind_label = (
            CANONICAL_WIND_ANCHORS.get(wind_slug, "").split(" (")[0]
            or str(entry.get("wind_label") or "").strip()[:80]
            or wind_slug.replace("_", " ").title()
        )
        raw_entities = entry.get("entities") if isinstance(entry.get("entities"), list) else []
        entities = [str(e).strip()[:50] for e in raw_entities if str(e).strip()][:6]

        # System metadata ALWAYS overrides any LLM output
        facts.append(
            AtomicFact(
                fact_id=_make_fact_id(item_id, one_line),
                item_id=item_id,
                source_provider=str(src["source_provider"]),
                source_grade=str(src["source_grade"]),
                published_at=str(src["published_at"]),
                observed_at=observed_at,
                one_line_fact=one_line,
                signal_dimension=dim,
                direction_for_wind=direction,
                wind_slug=wind_slug,
                wind_label=wind_label,
                entities_json=json.dumps(entities, ensure_ascii=False),
                novelty_tier=novelty,
                engagement_score=float(src["engagement_score"]) if src.get("engagement_score") is not None else None,
                cluster_key=_compute_cluster_key(wind_slug, dim, entities, one_line),
                url=str(src.get("url") or ""),
                model_tag=model_tag,
            )
        )
        status_updates.append((item_id, "extracted", None))
        stats["extracted"] += 1

    missing_ids = [iid for iid in raw_batch if iid not in seen_ids]
    stats["missing_from_llm"] = len(missing_ids)
    return facts, status_updates, stats, rejected_entries, missing_ids


def _build_user_prompt(batch: list[dict[str, Any]], start_date: str, end_date: str) -> str:
    anchors = "\n".join(f"- `{k}`: {v}" for k, v in CANONICAL_WIND_ANCHORS.items())
    payload = [
        {
            "item_id": str(it["item_id"]),
            "source_provider": str(it["source_provider"]),
            "source_grade": str(it["source_grade"]),
            "published_at": str(it["published_at"])[:10],
            "engagement_score": it.get("engagement_score"),
            "title": str(it["title"]),
            "excerpt": str(it.get("body_text") or "")[:900],
        }
        for it in batch
    ]
    return (
        f"Window: {start_date} to {end_date}\n\n"
        f"Canonical wind_slug anchors:\n{anchors}\n\n"
        f"Items to classify (return exactly one entry per item_id):\n"
        f"{json.dumps(payload, ensure_ascii=False, indent=2)}"
    )


def _render_extract_summary_md(report: dict[str, Any]) -> str:
    st = report["stats"]
    usage = report.get("llm_usage") or {}
    lines = [
        f"# Intel Hub Extraction Report ({report['window_start']} .. {report['window_end']})",
        "",
        f"- **DB Path**: `{report['db_path']}`",
        f"- **Dry Run**: `{report['dry_run']}`",
        f"- **Pending Loaded**: `{st['pending_loaded']}` | **Prefilter Dropped**: `{st['prefilter_dropped']}`",
        f"- **Extracted**: `{st['extracted']}` | **Discarded (LLM)**: `{st['discarded']}`",
        f"- **Rejected**: hallucinated_id=`{st['rejected_hallucinated_id']}`, invalid_enum=`{st['rejected_invalid_enum']}`, invalid_wind_slug=`{st['rejected_invalid_wind_slug']}`, polarity_mismatch=`{st['rejected_polarity_mismatch']}`, empty_fact=`{st['rejected_empty_fact']}`",
        f"- **Missing From LLM (after 1x retry)**: `{st['missing_from_llm']}`",
        f"- **LLM Calls**: `{usage.get('total_calls', usage.get('calls', 0))}` | **Tokens**: `{usage.get('total_prompt_tokens', 0)}` in / `{usage.get('total_completion_tokens', 0)}` out",
        "",
        "## Sample Extracted Atomic Facts",
        "",
    ]
    for f in report["facts"][:25]:
        lines.append(
            f"- [{f['published_at'][:10]} · `{f['source_grade']}` · `{f['source_provider']}` · `{f['wind_slug']}` · `{f['signal_dimension']}/{f['direction_for_wind']}`] {f['one_line_fact']}"
        )
    return "\n".join(lines).rstrip() + "\n"


def _run_batch_with_retry(
    client: LlmClient,
    system_prompt: str,
    batch: list[dict[str, Any]],
    start_date: str,
    end_date: str,
    *,
    tier: str,
    observed_at: str,
) -> tuple[
    list[AtomicFact],
    list[tuple[str, str, str | None]],
    dict[str, int],
    list[dict[str, Any]],
    list[Any],
]:
    raw_map = {str(it["item_id"]): it for it in batch}
    responses: list[Any] = []
    parsed, resp = client.chat_json(
        tier,
        system_prompt,
        _build_user_prompt(batch, start_date[:10], end_date[:10]),
        max_tokens=8192,
        privacy_scope="public",
    )
    responses.append(resp)
    raw_results = parsed.get("results") if isinstance(parsed, dict) and isinstance(parsed.get("results"), list) else []
    facts, updates, stats, rejected, missing_ids = validate_and_normalize_extraction(
        raw_map, raw_results, model_tag=resp.model_tag, observed_at=observed_at
    )

    # 1x targeted retry for any missing items (e.g., truncated or malformed batch response)
    if missing_ids:
        retry_batch = [raw_map[mid] for mid in missing_ids]
        r_parsed, r_resp = client.chat_json(
            "repair",
            system_prompt,
            _build_user_prompt(retry_batch, start_date[:10], end_date[:10]),
            max_tokens=8192,
            privacy_scope="public",
        )
        responses.append(r_resp)
        r_results = (
            r_parsed.get("results")
            if isinstance(r_parsed, dict) and isinstance(r_parsed.get("results"), list)
            else []
        )
        r_facts, r_updates, r_stats, r_rejected, r_missing = validate_and_normalize_extraction(
            {str(it["item_id"]): it for it in retry_batch},
            r_results,
            model_tag=r_resp.model_tag,
            observed_at=observed_at,
        )
        facts.extend(r_facts)
        updates.extend(r_updates)
        rejected.extend(r_rejected)
        for k in (
            "extracted",
            "discarded",
            "rejected_hallucinated_id",
            "rejected_invalid_enum",
            "rejected_invalid_wind_slug",
            "rejected_polarity_mismatch",
            "rejected_empty_fact",
        ):
            stats[k] += r_stats[k]
        stats["missing_from_llm"] = len(r_missing)

    return facts, updates, stats, rejected, responses


def extract_window(
    config: AppConfig,
    db_path: Path,
    start_date: str,
    end_date: str,
    *,
    batch_size: int = 10,
    tier: str = "triage",
    dry_run: bool = True,
    llm_client: LlmClient | None = None,
    report_dir: Path | None = None,
    sources: list[str] | None = None,
) -> dict[str, Any]:
    """Run Phase 0 prefilter + Phase 1 public LLM extraction (1x retry) + Phase 2 gate."""
    pending = load_raw_items_for_window(db_path, start_date, end_date, statuses=("pending",), sources=sources)
    to_extract: list[dict[str, Any]] = []
    status_updates: list[tuple[str, str, str | None]] = []
    rejected_entries: list[dict[str, Any]] = []
    stats = {
        "pending_loaded": len(pending),
        "prefilter_dropped": 0,
        "extracted": 0,
        "discarded": 0,
        "rejected_hallucinated_id": 0,
        "rejected_invalid_enum": 0,
        "rejected_invalid_wind_slug": 0,
        "rejected_polarity_mismatch": 0,
        "rejected_empty_fact": 0,
        "missing_from_llm": 0,
    }
    for it in pending:
        keep, reason = prefilter_raw_item(it)
        if keep:
            to_extract.append(it)
        else:
            status_updates.append((str(it["item_id"]), "discarded", reason))
            stats["prefilter_dropped"] += 1

    client = llm_client or LlmClient(config)
    system_prompt = _build_system_prompt()
    responses: list[Any] = []
    all_facts: list[AtomicFact] = []
    observed_at = utc_now_iso()

    for i in range(0, len(to_extract), max(1, batch_size)):
        batch = to_extract[i : i + max(1, batch_size)]
        b_facts, b_updates, b_stats, b_rej, b_resps = _run_batch_with_retry(
            client, system_prompt, batch, start_date, end_date, tier=tier, observed_at=observed_at
        )
        all_facts.extend(b_facts)
        status_updates.extend(b_updates)
        rejected_entries.extend(b_rej)
        responses.extend(b_resps)
        for k, v in b_stats.items():
            stats[k] += v

    usage_summary = summarize_llm_responses(responses) if responses else {"total_calls": 0}
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_dir = (report_dir or (config.runs_dir / f"intel_extract_{ts}")).resolve()
    report_path = out_dir / "report.json"

    report: dict[str, Any] = {
        "schema_version": "1.1.0",
        "db_path": str(db_path.resolve()),
        "window_start": start_date[:10],
        "window_end": end_date[:10],
        "dry_run": bool(dry_run),
        "generated_at": observed_at,
        "stats": stats,
        "llm_usage": usage_summary,
        "status_updates": [
            {"item_id": iid, "status": st, "reason": rsn} for iid, st, rsn in status_updates
        ],
        "rejected_entries": rejected_entries,
        "facts": [f.to_dict() for f in all_facts],
        "report_path": str(report_path),
    }

    atomic_write_text(report_path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    atomic_write_text(out_dir / "summary.md", _render_extract_summary_md(report))

    if not dry_run:
        apply_res = apply_extraction_results(db_path, facts=all_facts, status_updates=status_updates)
        report["applied"] = apply_res
    return report


def apply_extraction_report(db_path: Path, report_path: Path) -> dict[str, Any]:
    """Commit a dry-run extraction report into SQLite with 0 LLM calls."""
    doc = json.loads(report_path.read_text(encoding="utf-8"))
    facts = [
        AtomicFact(
            fact_id=str(f["fact_id"]),
            item_id=str(f["item_id"]),
            source_provider=str(f["source_provider"]),
            source_grade=str(f["source_grade"]),
            published_at=str(f["published_at"]),
            observed_at=str(f["observed_at"]),
            one_line_fact=str(f["one_line_fact"]),
            signal_dimension=str(f["signal_dimension"]),
            direction_for_wind=str(f["direction_for_wind"]),
            wind_slug=str(f["wind_slug"]),
            wind_label=str(f["wind_label"]),
            entities_json=str(f["entities_json"]),
            novelty_tier=str(f["novelty_tier"]),
            engagement_score=float(f["engagement_score"]) if f.get("engagement_score") is not None else None,
            cluster_key=str(f["cluster_key"]),
            url=str(f.get("url") or ""),
            model_tag=str(f.get("model_tag") or ""),
        )
        for f in (doc.get("facts") or [])
    ]
    updates = [
        (str(u["item_id"]), str(u["status"]), u.get("reason"))
        for u in (doc.get("status_updates") or [])
    ]
    res = apply_extraction_results(db_path, facts=facts, status_updates=updates)
    return {"status": "ok", "db_path": str(db_path.resolve()), "report_path": str(report_path.resolve()), **res}
