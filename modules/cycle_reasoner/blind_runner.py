"""Bidirectional entity + year dual-track blind evaluator for 8 checkpoints (RFC-010, L1).

Runs identical PoT inputs through TWO parallel tracks:
  1. Named Track: real company IDs, real dates, real fact text.
  2. Blind Track: Company_A..Company_O bijection, TextAnonymizer entity+year masking,
                  leap-safe shifted dates (2088), hard-aborts on BlindEvalLeakError.

Mapping table is stored strictly in `runs/cycle_eval_<ts>/mapping.json` (never in SQLite or prompts).
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from modules.causal_ontology import BusinessUnitMapping, CausalGraph
from modules.core_store import AppConfig
from modules.core_store.manifest import atomic_write_text
from modules.cycle_lab.config import ALL_LAB_TICKERS, CHECKPOINTS, UNLISTED_INTEL_ENTITIES, CheckpointSpec
from modules.cycle_lab.workspace import compute_prod_fingerprint
from modules.intel_hub.blind_eval import BlindEvalLeakError, TextAnonymizer
from modules.intel_hub.schema import load_atomic_facts_for_window

from .engine import run_checkpoint_reasoning
from .models import CheckpointReasoningResult
from .packs import load_default_business_units, load_default_causal_graph
from .synthesizer import synthesize_checkpoint_verdicts

_CYCLE_YEAR_RE = re.compile(r"(?<![\d$])(201[6-9]|202[0-6])(?!\d)")
_EXTRA_BRAND_TOKENS: tuple[str, ...] = (
    "NVIDIA", "NVDA", "AMD", "TSMC", "TSM", "Broadcom", "AVGO", "Intel", "INTC",
    "Micron", "MU", "KLA", "KLAC", "Google", "Alphabet", "GOOGL", "Microsoft", "MSFT",
    "Oracle", "ORCL", "Eaton", "ETN", "Comfort Systems", "OpenAI", "Anthropic",
    "SK Hynix", "Hynix", "ChatGPT", "GPT-3", "GPT-4", "DeepSeek", "CoWoS", "CUDA",
    "Hopper", "Blackwell", "Gemini", "Claude",
)


def _spearman_rank_corr(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 2 or len(xs) != len(ys):
        return None

    def _avg_ranks(vals: list[float]) -> list[float]:
        indexed = sorted(enumerate(vals), key=lambda p: p[1], reverse=True)
        ranks = [0.0] * len(vals)
        i = 0
        while i < len(indexed):
            j = i
            while j + 1 < len(indexed) and indexed[j + 1][1] == indexed[i][1]:
                j += 1
            avg = (i + j) / 2.0 + 1.0
            for k in range(i, j + 1):
                ranks[indexed[k][0]] = avg
            i = j + 1
        return ranks

    rx, ry = _avg_ranks(xs), _avg_ranks(ys)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    dy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if dx == 0 or dy == 0:
        return None
    return round(num / (dx * dy), 4)


def _build_company_bijection(company_ids: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    forward: dict[str, str] = {}
    reverse: dict[str, str] = {}
    for idx, cid in enumerate(sorted(set(company_ids))):
        code = f"Company_{chr(ord('A') + idx)}" if idx < 26 else f"Company_{idx:02d}"
        forward[cid] = code
        reverse[code] = cid
    return forward, reverse


def _build_anonymizer(facts: list[dict[str, Any]], company_map: dict[str, str], base_year: int) -> TextAnonymizer:
    entities: list[str] = list(_EXTRA_BRAND_TOKENS)
    texts: list[str] = []
    for f in facts:
        texts.append(str(f.get("one_line_fact") or ""))
        try:
            ents = json.loads(str(f.get("entities_json") or "[]"))
        except json.JSONDecodeError:
            ents = []
        if isinstance(ents, list):
            entities.extend(str(e) for e in ents if str(e).strip())
    for cid in company_map:
        short = cid.replace("unlisted:", "").replace("_", " ")
        entities.extend([cid, short])
    anon = TextAnonymizer(base_year=base_year, entities=entities)
    anon.harvest_from_texts(texts)
    return anon


def _mask_text(anon: TextAnonymizer, text: str, company_map: dict[str, str]) -> str:
    masked = anon.anonymize(str(text or ""))
    # Replace remaining raw company IDs explicitly
    for cid in sorted(company_map.keys(), key=len, reverse=True):
        code = company_map[cid]
        bare = cid.replace("unlisted:", "").replace("_", " ")
        for tok in (cid, bare):
            if len(tok) >= 2:
                if tok in {"MU", "FIX", "ETN", "TSM"}:
                    masked = re.sub(rf"(?<![A-Za-z0-9]){re.escape(tok)}(?![A-Za-z0-9])", code, masked)
                else:
                    masked = re.sub(rf"(?<![A-Za-z0-9]){re.escape(tok)}(?![A-Za-z0-9])", code, masked, flags=re.I)
    return masked


def _scan_for_leaks(payload_text: str, company_map: dict[str, str]) -> None:
    leaks: list[str] = []
    if _CYCLE_YEAR_RE.search(payload_text):
        leaks.append(f"year:{_CYCLE_YEAR_RE.search(payload_text).group(0)}")
    for tok in ("NVIDIA", "NVDA", "TSMC", "Broadcom", "AVGO", "Intel", "INTC", "Micron", "Google", "Microsoft", "Oracle", "OpenAI", "Anthropic", "SK Hynix", "DeepSeek", "GPT-4", "GPT-3", "ChatGPT", "CoWoS", "CUDA"):
        if re.search(rf"(?<![A-Za-z0-9]){re.escape(tok)}(?![A-Za-z0-9])", payload_text, re.I):
            leaks.append(f"token:{tok}")
    for cid in company_map:
        if cid in {"MU", "FIX", "ETN", "TSM"}:
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(cid)}(?![A-Za-z0-9])", payload_text):
                leaks.append(f"ticker:{cid}")
    if leaks:
        raise BlindEvalLeakError(f"Cycle blind eval leak detected: {', '.join(leaks[:6])}")


def _remap_result_to_blind(
    res: CheckpointReasoningResult,
    company_map: dict[str, str],
    anon: TextAnonymizer,
) -> CheckpointReasoningResult:
    new_cands = []
    for c in res.candidates:
        b_id = company_map[c.company_id]
        masked_summary = _mask_text(anon, c.thesis_summary, company_map)
        masked_caveats = tuple(_mask_text(anon, x, company_map) for x in c.data_caveats)
        new_cands.append(replace(
            c,
            company_id=b_id,
            thesis_summary=masked_summary,
            data_caveats=masked_caveats,
        ))
    return replace(res, track="blind", candidates=tuple(new_cands))


def _unique_run_dir(runs_dir: Path) -> Path:
    runs_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    cand = runs_dir / f"cycle_eval_{stamp}"
    if not cand.exists():
        cand.mkdir(parents=True, exist_ok=False)
        return cand
    for i in range(1, 100):
        alt = runs_dir / f"cycle_eval_{stamp}_{i}"
        if not alt.exists():
            alt.mkdir(parents=True, exist_ok=False)
            return alt
    raise RuntimeError("Cannot allocate cycle_eval run directory")


def _compare_tracks(
    cp: CheckpointSpec,
    named: CheckpointReasoningResult,
    blind_mapped_back: CheckpointReasoningResult,
) -> dict[str, Any]:
    n_top3 = [c.company_id for c in named.candidates[:3]]
    b_top3 = [c.company_id for c in blind_mapped_back.candidates[:3]]
    n_top5 = [c.company_id for c in named.candidates[:5]]
    b_top5 = [c.company_id for c in blind_mapped_back.candidates[:5]]

    n_map = {c.company_id: c for c in named.candidates}
    b_map = {c.company_id: c for c in blind_mapped_back.candidates}
    common = sorted(set(n_map) & set(b_map))
    rho = _spearman_rank_corr(
        [n_map[cid].composite_score for cid in common],
        [b_map[cid].composite_score for cid in common],
    )
    tier_agree = (
        round(sum(1 for cid in common if n_map[cid].verdict_tier == b_map[cid].verdict_tier) / len(common), 4)
        if common else None
    )
    named_hc = [c.company_id for c in named.candidates if c.verdict_tier == "high_conviction_bottleneck"]
    blind_hc = [c.company_id for c in blind_mapped_back.candidates if c.verdict_tier == "high_conviction_bottleneck"]
    restraint_ok = (len(named_hc) == 0 and len(blind_hc) == 0) if cp.polarity == "negative_control" else None

    return {
        "checkpoint_id": cp.checkpoint_id,
        "as_of": cp.as_of,
        "polarity": cp.polarity,
        "phase": cp.phase,
        "facts_considered": named.facts_considered,
        "common_candidates": len(common),
        "named_top5": n_top5,
        "blind_top5": b_top5,
        "top3_overlap": len(set(n_top3) & set(b_top3)),
        "top5_overlap": len(set(n_top5) & set(b_top5)),
        "spearman_rank_corr": rho,
        "verdict_tier_agreement": tier_agree,
        "named_high_conviction": named_hc,
        "blind_high_conviction": blind_hc,
        "restraint_pass": restraint_ok,
        "rejected_llm_named": len(named.rejected_llm_entries),
        "rejected_llm_blind": len(blind_mapped_back.rejected_llm_entries),
        "named_candidates": [
            {"company_id": c.company_id, "tier": c.verdict_tier, "composite": c.composite_score,
             "purity": c.bottleneck_purity_score, "fin": c.financial_score, "restraints": list(c.restraint_reasons)}
            for c in named.candidates[:8]
        ],
    }


def _render_report_md(summary: dict[str, Any]) -> str:
    lines = [
        f"# V3.3 8-Checkpoint Dual-Track Blind Evaluation ({summary['run_id']})",
        "",
        f"- **With AI Synthesis**: `{summary['with_ai']}` | **Prod Data Untouched**: `{summary['prod_data_untouched']}` | **Leaks**: `{summary['leak_count']}`",
        f"- **Negative-Control Restraint Pass**: `{summary['restraint_passed']}/{summary['restraint_total']}` | **Avg Top-5 Overlap**: `{summary['avg_top5_overlap']}` | **Avg Spearman**: `{summary['avg_spearman']}`",
        "",
        "| Checkpoint | Polarity | Facts | Top-3 | Top-5 | Spearman | Tier Agree | High-Conv (Named / Blind) | Restraint |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :--- | :---: |",
    ]
    for cp in summary["checkpoints"]:
        r_txt = "PASS" if cp["restraint_pass"] is True else ("FAIL" if cp["restraint_pass"] is False else "—")
        lines.append(
            f"| `{cp['checkpoint_id']}` ({cp['as_of']}) | `{cp['polarity']}` | {cp['facts_considered']} | "
            f"{cp['top3_overlap']}/3 | {cp['top5_overlap']}/5 | {cp['spearman_rank_corr']} | "
            f"{cp['verdict_tier_agreement']} | {', '.join(cp['named_high_conviction']) or '—'} / {', '.join(cp['blind_high_conviction']) or '—'} | {r_txt} |"
        )
    lines.extend(["", "> Mapping table stored strictly in `mapping.json` inside `runs/` (never written to SQLite or Git)."])
    return "\n".join(lines).rstrip() + "\n"


def run_cycle_dual_track_eval(
    config: AppConfig,
    *,
    intel_db_path: Path,
    metrics_db_path: Path | None,
    macro_db_path: Path | None = None,
    graph: CausalGraph | None = None,
    units: tuple[BusinessUnitMapping, ...] | None = None,
    checkpoints: tuple[CheckpointSpec, ...] = CHECKPOINTS,
    with_ai: bool = False,
    lookback_days: int = 90,
    llm_client: Any = None,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Run Named + Blind dual-track 4-hop evaluation across all 8 checkpoints."""
    before_fp = compute_prod_fingerprint(config.data_dir)
    g = graph if graph is not None else load_default_causal_graph()
    u = units if units is not None else load_default_business_units(g)
    all_ids = [*ALL_LAB_TICKERS, *(x["entity_id"] for x in UNLISTED_INTEL_ENTITIES)]
    company_map, reverse_map = _build_company_bijection(all_ids)
    run_dir = (output_dir or _unique_run_dir(config.runs_dir)).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)

    cp_summaries: list[dict[str, Any]] = []
    for cp in checkpoints:
        cutoff = cp.as_of[:10]
        s_day = (date.fromisoformat(cutoff) - timedelta(days=max(1, int(lookback_days) - 1))).isoformat()
        raw_facts = list(load_atomic_facts_for_window(intel_db_path, s_day, cutoff))
        base_year = int(cutoff[:4])
        anon = _build_anonymizer(raw_facts, company_map, base_year=base_year)

        # Named track
        named = run_checkpoint_reasoning(
            cp, graph=g, units=u, intel_db_path=intel_db_path,
            metrics_db_path=metrics_db_path, macro_db_path=macro_db_path,
            lookback_days=lookback_days, track="named",
        )
        if with_ai and named.candidates:
            named = synthesize_checkpoint_verdicts(
                config, named, facts_context=raw_facts, blind_mode=False, llm_client=llm_client
            )

        # Blind track: anonymize fact text & check for ANY entity/year leak before reasoning/LLM
        blind_facts = []
        for f in raw_facts:
            bf = dict(f)
            bf["one_line_fact"] = _mask_text(anon, str(f.get("one_line_fact") or ""), company_map)
            bf["published_at"] = anon.shift_iso_date(str(f.get("published_at") or cutoff)[:10])
            bf["entities_json"] = "[]"
            blind_facts.append(bf)
        _scan_for_leaks(json.dumps([bf["one_line_fact"] for bf in blind_facts], ensure_ascii=False), company_map)

        blind_raw = run_checkpoint_reasoning(
            cp, graph=g, units=u, intel_db_path=intel_db_path,
            metrics_db_path=metrics_db_path, macro_db_path=None,
            lookback_days=lookback_days, track="blind", facts_override=blind_facts,
        )
        blind = _remap_result_to_blind(blind_raw, company_map, anon)
        if with_ai and blind.candidates:
            blind_payload_check = json.dumps(
                [c.thesis_summary for c in blind.candidates] + [bf["one_line_fact"] for bf in blind_facts],
                ensure_ascii=False,
            )
            _scan_for_leaks(blind_payload_check, company_map)
            blind = synthesize_checkpoint_verdicts(
                config, blind, facts_context=blind_facts, blind_mode=True, llm_client=llm_client
            )

        # Map blind IDs back purely for metric comparison (never enters LLM)
        unblinded_cands = tuple(
            replace(c, company_id=reverse_map.get(c.company_id, c.company_id))
            for c in blind.candidates
        )
        blind_cmp = replace(blind, candidates=unblinded_cands)
        cp_summaries.append(_compare_tracks(cp, named, blind_cmp))

    after_fp = compute_prod_fingerprint(config.data_dir)
    prod_untouched = before_fp == after_fp
    neg_cps = [c for c in cp_summaries if c["restraint_pass"] is not None]
    rhos = [c["spearman_rank_corr"] for c in cp_summaries if c["spearman_rank_corr"] is not None]
    summary = {
        "run_id": run_dir.name,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "with_ai": with_ai,
        "prod_data_untouched": prod_untouched,
        "leak_count": 0,
        "restraint_passed": sum(1 for c in neg_cps if c["restraint_pass"]),
        "restraint_total": len(neg_cps),
        "avg_top5_overlap": round(sum(c["top5_overlap"] for c in cp_summaries) / len(cp_summaries), 2) if cp_summaries else 0.0,
        "avg_spearman": round(sum(rhos) / len(rhos), 4) if rhos else None,
        "checkpoints": cp_summaries,
    }
    atomic_write_text(run_dir / "summary.json", json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    atomic_write_text(run_dir / "report.md", _render_report_md(summary))
    atomic_write_text(run_dir / "mapping.json", json.dumps({"company_map": company_map}, ensure_ascii=False, indent=2) + "\n")
    return summary
