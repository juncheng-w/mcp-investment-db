"""L2 semi-automated SEC Raw Vault -> claim_rules(filing_fact) backfill extractor.

Follows docs/PROMPT_ENGINEERING.md strictly:
  - 0-Token deterministic keyword window slicing from 01_raw_vault/<TICKER>/manifest.json
    with strict PoT filtering (filing_date <= as_of_date).
  - Skips forecast rules by default so prior-quarter filings never pollute future targets.
  - Locks privacy_scope='private' (Prompt includes Owner's claim_rules thresholds/labels).
  - Enforces disk-backed verbatim quote anchoring (reusing qualitative_curator.gate),
    unit-scale sanity checks, and expected_light_now deterministic cross-check.
  - Two-stage workflow: dry-run report in runs/ -> 0-LLM-cost apply via record_rule_observation().
"""

from __future__ import annotations

import json
import math
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, load_manifest
from modules.core_store.manifest import atomic_write_text
from modules.logic_vcs import (
    DEFAULT_BRANCH,
    ClockProtocol,
    ensure_clock,
    get_vcs_connection,
    record_rule_observation,
)
from modules.logic_vcs.claims_validation import claims_tables_exist
from modules.logic_vcs.entity_view import classify_lifecycle_mode
from modules.logic_vcs.rule_evaluator import _compare
from modules.logic_vcs.rules import rules_table_exists
from modules.logic_vcs.schema import resolve_vcs_db_path
from modules.logic_vcs.vocab import validate_branch
from modules.qualitative_curator.gate import (
    _normalize_alnum,
    _normalize_ws,
    _snippet_exists_in_text,
)
from modules.qualitative_curator.llm_client import LlmClient, summarize_llm_responses

_DOC_TYPE_QUOTAS: dict[str, int] = {
    "sec_10q": 1,
    "sec_10k": 1,
    "sec_8k": 3,
    "sec_def14a": 1,
}
_DEF14A_HINT_RE = re.compile(
    r"(?i)\b(?:compensation|psu|rsu|proxy|def\s*14a|ceo|executive|incentive|grant|clawback|buyback|repurchase)\b"
)
_TOC_DOTS_RE = re.compile(r"\.{5,}")
_VERDICT_TO_LIGHT = {
    "safe": "green",
    "approaching": "yellow",
    "breached": "red",
    "unverified": "gray",
}
_VALID_LIGHTS = frozenset({"green", "yellow", "red", "gray"})
_VALID_STATUSES = frozenset({"found", "not_found_in_snippets"})


def load_candidate_filing_fact_rules(
    config: AppConfig,
    *,
    as_of_date: str,
    tickers: list[str] | None = None,
    include_existing: bool = False,
    include_forecasts: bool = False,
    branch: str = DEFAULT_BRANCH,
    db_path: Path | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load open/under_review ticker filing_fact rules (excluding series_key rules).

    Returns (selected_rules, skipped_rules).
    """
    resolved = resolve_vcs_db_path(config, db_path)
    if not resolved.is_file():
        return [], []
    norm_branch = validate_branch(branch)
    filter_tickers = {t.strip().upper() for t in (tickers or []) if t.strip()} or None
    as_of_d = date.fromisoformat(as_of_date[:10])

    conn = get_vcs_connection(config, db_path=resolved, read_only=True)
    try:
        if not claims_tables_exist(conn) or not rules_table_exists(conn):
            return [], []
        rows = conn.execute(
            """
            SELECT r.*, c.scope, c.target_id, c.short_label, c.claim_text,
                   c.claim_type, c.horizon_precision, c.horizon_end_date, c.status AS claim_status
            FROM claim_rules r
            JOIN logic_claims c ON c.claim_id = r.claim_id
            WHERE r.is_active = 1
              AND r.rule_kind = 'filing_fact'
              AND c.branch = ?
              AND c.scope = 'ticker'
              AND c.status IN ('open', 'under_review')
              AND c.as_of_date <= ?
            ORDER BY c.target_id ASC, r.created_at ASC
            """,
            (norm_branch, as_of_date[:10]),
        ).fetchall()
    finally:
        conn.close()

    selected: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for row in rows:
        d = dict(row)
        spec = json.loads(d.pop("rule_spec_json", "{}"))
        d["rule_spec"] = spec
        ticker = str(d["target_id"]).upper()
        if filter_tickers is not None and ticker not in filter_tickers:
            continue
        if spec.get("series_key"):
            skipped.append({"rule_id": d["rule_id"], "ticker": ticker, "reason": "bound_to_macro_series"})
            continue

        lmode = classify_lifecycle_mode(str(d["claim_type"]), d.get("horizon_precision"))
        d["lifecycle_mode"] = lmode
        if lmode == "forecast" and not include_forecasts:
            skipped.append(
                {
                    "rule_id": d["rule_id"],
                    "ticker": ticker,
                    "label": d["label"],
                    "reason": "skipped_forecast",
                }
            )
            continue

        vault_dir = config.raw_vault_dir / ticker
        if not (vault_dir / "manifest.json").is_file():
            skipped.append(
                {
                    "rule_id": d["rule_id"],
                    "ticker": ticker,
                    "label": d["label"],
                    "reason": "no_raw_vault",
                }
            )
            continue

        obs_val = d.get("last_observed_value")
        obs_at = d.get("last_observed_at")
        cadence_days = int(spec.get("cadence_days") or 105)
        is_stale = False
        obs_in_future = False
        if obs_at:
            try:
                obs_d = date.fromisoformat(str(obs_at)[:10])
                if obs_d > as_of_d:
                    obs_in_future = True
                else:
                    is_stale = (as_of_d - obs_d).days > cadence_days
            except ValueError:
                is_stale = False

        if not include_existing and obs_val is not None and not is_stale and not obs_in_future:
            skipped.append(
                {
                    "rule_id": d["rule_id"],
                    "ticker": ticker,
                    "label": d["label"],
                    "reason": "already_has_fresh_observation",
                }
            )
            continue
        selected.append(d)

    return selected, skipped


def _select_pot_sec_artifacts(
    manifest: dict[str, Any],
    *,
    as_of_date: str,
    need_def14a: bool,
) -> list[dict[str, Any]]:
    """Select latest PoT-valid text SEC artifacts (10-Q/10-K/20-F/40-F/8-K/6-K/DEF 14A)."""
    ok_sec = [
        a
        for a in (manifest.get("artifacts") or [])
        if a.get("status") == "ok"
        and a.get("source") == "sec_edgar"
        and str(a.get("relative_path") or "").endswith(".txt")
        and a.get("filing_date")
        and str(a["filing_date"])[:10] <= as_of_date[:10]
    ]
    by_type: dict[str, list[dict[str, Any]]] = {}
    for art in ok_sec:
        dt = str(art.get("doc_type") or "")
        if dt in _DOC_TYPE_QUOTAS:
            by_type.setdefault(dt, []).append(art)

    chosen: list[dict[str, Any]] = []
    for dt in ("sec_10q", "sec_8k", "sec_10k", "sec_def14a"):
        if dt == "sec_def14a" and not need_def14a:
            continue
        items = by_type.get(dt) or []
        items.sort(
            key=lambda a: (
                str(a.get("filing_date") or ""),
                1 if "_ex99_1" in str(a.get("relative_path") or "") else 0,
                str(a.get("relative_path") or ""),
            ),
            reverse=True,
        )
        chosen.extend(items[: _DOC_TYPE_QUOTAS[dt]])
    chosen.sort(
        key=lambda a: (
            str(a.get("filing_date") or ""),
            1 if "_ex99_1" in str(a.get("relative_path") or "") else 0,
            str(a.get("relative_path") or ""),
        ),
        reverse=True,
    )
    return chosen


def _rule_search_terms(rule: dict[str, Any]) -> list[str]:
    spec = rule.get("rule_spec") or {}
    terms: list[str] = []
    for kw in spec.get("search_keywords") or []:
        clean = str(kw).strip()
        if clean and len(clean) >= 2:
            terms.append(clean)
    fact_name = str(spec.get("fact_name") or "").strip().replace("_", " ")
    if fact_name and len(fact_name) >= 4:
        terms.append(fact_name)
    seen: set[str] = set()
    uniq: list[str] = []
    for t in terms:
        low = t.lower()
        if low not in seen:
            seen.add(low)
            uniq.append(t)
    specific = [t for t in uniq if t.lower() not in {"6-k", "10-q", "10-k", "8-k", "gaap", "full year"}]
    result = specific or uniq
    # Search longer, more-specific phrases first
    result.sort(key=len, reverse=True)
    return result


def _extract_keyword_windows(
    text: str,
    terms: list[str],
    *,
    window_radius: int = 850,
    max_windows: int = 2,
    max_chars_total: int = 5000,
) -> list[str]:
    """Deterministically slice verbatim keyword-hit windows, skipping TOC lines."""
    if not text or not terms:
        return []
    spans: list[tuple[int, int]] = []
    for term in terms:
        if term.isascii() and len(term) <= 4:
            pat = re.compile(rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])", re.IGNORECASE)
        else:
            pat = re.compile(re.escape(term), re.IGNORECASE)
        hits_for_term = 0
        for m in pat.finditer(text):
            line_start = text.rfind("\n", 0, m.start()) + 1
            line_end = text.find("\n", m.end())
            if line_end == -1:
                line_end = len(text)
            line = text[line_start:line_end]
            if _TOC_DOTS_RE.search(line):
                continue
            spans.append((max(0, m.start() - window_radius), min(len(text), m.end() + window_radius)))
            hits_for_term += 1
            if hits_for_term >= 2:
                break
        if len(spans) >= max_windows * 2:
            break
    if not spans:
        return []

    spans.sort()
    merged: list[tuple[int, int]] = []
    for s, e in spans:
        if merged and s <= merged[-1][1] + 120:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))

    snippets: list[str] = []
    used = 0
    for s, e in merged[:max_windows]:
        chunk = text[s:e].strip()
        if not chunk:
            continue
        if used + len(chunk) > max_chars_total:
            remain = max_chars_total - used
            if remain < 300:
                break
            chunk = chunk[:remain]
        snippets.append(chunk)
        used += len(chunk)
    return snippets


def slice_vault_for_ticker_rules(
    config: AppConfig,
    ticker: str,
    rules: list[dict[str, Any]],
    *,
    as_of_date: str,
    max_total_chars: int = 22000,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    """Return (snippets_by_rule_id, artifact_index_by_rel_path) for one ticker."""
    manifest = load_manifest(config, ticker)
    if not manifest:
        return {}, {}
    need_def14a = any(
        _DEF14A_HINT_RE.search(" ".join(_rule_search_terms(r)) + " " + str(r.get("label") or ""))
        for r in rules
    )
    artifacts = _select_pot_sec_artifacts(manifest, as_of_date=as_of_date, need_def14a=need_def14a)
    ticker_vault = config.raw_vault_dir / ticker
    art_index: dict[str, dict[str, Any]] = {}
    loaded_texts: list[tuple[dict[str, Any], str]] = []
    for art in artifacts:
        rel = str(art["relative_path"]).replace("\\", "/")
        p = ticker_vault / rel
        if not p.is_file():
            continue
        art_index[rel] = art
        loaded_texts.append((art, p.read_text(encoding="utf-8", errors="replace")))

    snippets_by_rule: dict[str, list[dict[str, Any]]] = {}
    per_rule_budget = max(2800, min(6000, max_total_chars // max(1, len(rules))))
    for rule in rules:
        terms = _rule_search_terms(rule)
        rule_snips: list[dict[str, Any]] = []
        used = 0
        for art, raw_text in loaded_texts:
            if used >= per_rule_budget:
                break
            wins = _extract_keyword_windows(
                raw_text,
                terms,
                window_radius=850,
                max_windows=2,
                max_chars_total=per_rule_budget - used,
            )
            for w in wins:
                rule_snips.append(
                    {
                        "source_doc": str(art["relative_path"]).replace("\\", "/"),
                        "doc_type": str(art.get("doc_type") or ""),
                        "filing_date": str(art.get("filing_date") or ""),
                        "text": w,
                    }
                )
                used += len(w)
        snippets_by_rule[str(rule["rule_id"])] = rule_snips
    return snippets_by_rule, art_index


from .filing_gate import (  # noqa: E402,F401
    _build_extraction_prompts,
    _validate_extracted_item,
    _value_supported_by_quote,
)


def backfill_filing_facts(
    config: AppConfig,
    *,
    tickers: list[str] | None = None,
    include_existing: bool = False,
    include_forecasts: bool = False,
    client: LlmClient | None = None,
    out_dir: Path | None = None,
    clock: ClockProtocol | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Dry-run extract filing_fact values from local 01_raw_vault/ with strict gating."""
    clk = ensure_clock(clock)
    as_of_date = clk.as_of_date()
    selected, skipped = load_candidate_filing_fact_rules(
        config,
        as_of_date=as_of_date,
        tickers=tickers,
        include_existing=include_existing,
        include_forecasts=include_forecasts,
        db_path=db_path,
    )

    by_ticker: dict[str, list[dict[str, Any]]] = {}
    for r in selected:
        by_ticker.setdefault(str(r["target_id"]).upper(), []).append(r)

    llm = client or LlmClient(config)
    start_idx = len(llm.call_history)
    items: list[dict[str, Any]] = []

    for ticker in sorted(by_ticker.keys()):
        t_rules = by_ticker[ticker]
        snippets_by_rule, art_index = slice_vault_for_ticker_rules(
            config, ticker, t_rules, as_of_date=as_of_date
        )
        runnable: list[dict[str, Any]] = []
        for r in t_rules:
            if not snippets_by_rule.get(r["rule_id"]):
                items.append(
                    {
                        "rule_id": r["rule_id"],
                        "ticker": ticker,
                        "label": r["label"],
                        "extraction_status": "no_keyword_hits",
                        "gate_ok": False,
                        "reject_reasons": ["no_keyword_hits_in_sec_vault"],
                    }
                )
            else:
                runnable.append(r)
        if not runnable:
            continue

        ticker_vault = config.raw_vault_dir / ticker
        file_cache: dict[str, tuple[str, str]] = {}
        for i in range(0, len(runnable), 6):
            chunk = runnable[i : i + 6]
            rule_by_id = {str(r["rule_id"]): r for r in chunk}
            sys_p, user_p = _build_extraction_prompts(
                ticker, chunk, snippets_by_rule, as_of_date=as_of_date
            )
            payload, _ = llm.chat_json(
                "extractor", sys_p, user_p, max_tokens=4096, privacy_scope="private"
            )
            raw_results = payload.get("results") if isinstance(payload, dict) else None
            seen_rids: set[str] = set()
            if not isinstance(raw_results, list):
                for rid, r in rule_by_id.items():
                    items.append(
                        {
                            "rule_id": rid,
                            "ticker": ticker,
                            "label": r["label"],
                            "extraction_status": "invalid_llm_payload",
                            "gate_ok": False,
                            "reject_reasons": ["invalid_llm_payload"],
                        }
                    )
                continue
            for raw_it in raw_results:
                if not isinstance(raw_it, dict):
                    continue
                checked = _validate_extracted_item(
                    raw_it, rule_by_id, art_index, ticker_vault, file_cache
                )
                if checked is None:
                    continue
                if checked["rule_id"] in seen_rids:
                    checked["gate_ok"] = False
                    checked.setdefault("reject_reasons", []).append("duplicate_rule_id_in_llm_output")
                    items.append(checked)
                    continue
                seen_rids.add(checked["rule_id"])
                items.append(checked)
            for rid, r in rule_by_id.items():
                if rid not in seen_rids:
                    items.append(
                        {
                            "rule_id": rid,
                            "ticker": ticker,
                            "label": r["label"],
                            "extraction_status": "omitted_by_llm",
                            "gate_ok": False,
                            "reject_reasons": ["omitted_by_llm"],
                        }
                    )

    usage = summarize_llm_responses(llm.call_history[start_idx:])
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    target_dir = out_dir or (config.runs_dir / f"filing_backfill_{ts}")
    target_dir.mkdir(parents=True, exist_ok=True)
    report_path = target_dir / "report.json"

    passed = [it for it in items if it.get("gate_ok")]
    report = {
        "schema_version": "1.0.0",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "as_of": as_of_date,
        "include_existing": include_existing,
        "include_forecasts": include_forecasts,
        "report_path": str(report_path),
        "selected_rules": len(selected),
        "skipped_rules": len(skipped),
        "passed_items": len(passed),
        "rejected_or_missing_items": len(items) - len(passed),
        "usage": usage,
        "skipped": skipped,
        "items": items,
    }
    atomic_write_text(report_path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return report


def apply_filing_facts_report(
    config: AppConfig,
    report_path: Path,
    *,
    rule_ids: set[str] | None = None,
    clock: ClockProtocol | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """0-LLM-cost apply of gate_ok items from a filing_backfill report.json."""
    clk = ensure_clock(clock)
    as_of_d = date.fromisoformat(clk.as_of_date()[:10])
    payload = json.loads(Path(report_path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise ValueError(f"Invalid filing_backfill report JSON: {report_path}")

    resolved = resolve_vcs_db_path(config, db_path)
    existing_meta: dict[str, dict[str, Any]] = {}
    if resolved.is_file():
        conn = get_vcs_connection(config, db_path=resolved, read_only=True)
        try:
            if rules_table_exists(conn):
                for r in conn.execute(
                    "SELECT rule_id, rule_kind, is_active, last_observed_at FROM claim_rules"
                ).fetchall():
                    existing_meta[str(r["rule_id"])] = dict(r)
        finally:
            conn.close()

    updated: list[str] = []
    skipped_items: list[str] = []
    errors: list[dict[str, Any]] = []
    seen_applied: set[str] = set()

    for it in payload["items"]:
        if not isinstance(it, dict):
            continue
        rid = str(it.get("rule_id") or "").strip()
        if rule_ids is not None and rid not in rule_ids:
            continue
        if not it.get("gate_ok") or it.get("extraction_status") != "found":
            skipped_items.append(rid)
            continue
        if rid in seen_applied:
            errors.append({"rule_id": rid, "error": "duplicate_rule_id_in_report"})
            continue
        try:
            meta = existing_meta.get(rid)
            if meta is None or not meta.get("is_active") or meta.get("rule_kind") != "filing_fact":
                raise ValueError(f"rule_not_active_filing_fact:{rid}")
            raw_val = it.get("extracted_value")
            if raw_val is None or isinstance(raw_val, bool):
                raise ValueError(f"invalid_extracted_value:{raw_val!r}")
            val = float(raw_val)
            if not math.isfinite(val):
                raise ValueError(f"non_finite_extracted_value:{raw_val!r}")
            fdate = str(it.get("filing_date") or "").strip()[:10]
            if not fdate:
                raise ValueError("filing_date_missing")
            f_d = date.fromisoformat(fdate)
            if f_d > as_of_d:
                raise ValueError(f"future_filing_date:{fdate}>{as_of_d.isoformat()}")
            prev_at = str(meta.get("last_observed_at") or "").strip()[:10]
            if prev_at:
                try:
                    if date.fromisoformat(prev_at) > f_d:
                        raise ValueError(f"backward_overwrite_blocked:{fdate}<{prev_at}")
                except ValueError as exc:
                    if "backward_overwrite_blocked" in str(exc):
                        raise
            period_label = str(it.get("period_label") or "").strip()
            if not period_label or period_label.lower() == "none":
                raise ValueError("period_label_missing")
            if it.get("engine_light") != it.get("expected_light_now"):
                raise ValueError(
                    f"light_mismatch:{it.get('expected_light_now')}!={it.get('engine_light')}"
                )
            obs_at = f"{fdate}T00:00:00Z"
            quote = str(it.get("quote_snippet") or "").strip()
            summary = str(it.get("observed_summary") or "").strip()
            obs_text = f"{summary} [引文: {quote[:90]}]" if quote else summary
            obs_src = f"{it['source_doc']} (filed {fdate})"
            record_rule_observation(
                config,
                rule_id=rid,
                observed_value=val,
                observed_text=obs_text,
                observed_period=period_label,
                observed_source=obs_src,
                observed_at=obs_at,
                clock=clk,
                db_path=db_path,
            )
            seen_applied.add(rid)
            updated.append(rid)
        except Exception as exc:
            errors.append({"rule_id": rid, "error": str(exc)})

    return {
        "report_path": str(report_path),
        "updated_count": len(updated),
        "updated_rule_ids": updated,
        "skipped_count": len(skipped_items),
        "errors": errors,
    }
