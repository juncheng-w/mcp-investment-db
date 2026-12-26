"""Pipeline integration for live_cards_refresh (dry-run report + 0-LLM apply, RFC-015)."""

from __future__ import annotations

import json
from datetime import timezone
from pathlib import Path
from typing import Any, Callable

from modules.core_store import AppConfig, atomic_write_text
from modules.logic_vcs import ClockProtocol, ensure_clock, format_utc_iso

from .domino_matcher import VERDICT_EXPECTED_LIGHT, build_price_narrative_attribution, match_card_dominoes
from .evaluator import evaluate_card
from .market_pulse import PulseContext
from .store import get_card, list_cards, load_runtime_state, save_runtime_state

ProgressCallback = Callable[[str, str], None]


def _emit(cb: ProgressCallback | None, stage: str, msg: str) -> None:
    if cb is not None:
        cb(stage, msg)


def _unique_dir(runs_dir: Path, prefix: str, clk: ClockProtocol) -> Path:
    runs_dir.mkdir(parents=True, exist_ok=True)
    stamp = clk.wall_now_utc().astimezone(timezone.utc).strftime("%Y%m%d_%H%M%S")
    cand = runs_dir / f"{prefix}{stamp}"
    if not cand.exists():
        cand.mkdir(parents=True, exist_ok=False)
        return cand
    for idx in range(1, 100):
        alt = runs_dir / f"{prefix}{stamp}_{idx}"
        if not alt.exists():
            alt.mkdir(parents=True, exist_ok=False)
            return alt
    raise RuntimeError(f"Cannot allocate unique report dir for {prefix}")


def run_live_cards_refresh_pipeline(
    config: AppConfig,
    params: dict[str, Any] | None = None,
    progress_cb: ProgressCallback | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Refresh all active Live Cards and optionally run private domino-chain matching."""
    clk = ensure_clock(clock)
    p = dict(params or {})
    with_ai = bool(p.get("with_ai", False))
    card_filter = str(p.get("card_id") or "").strip() or None
    cards = [get_card(config, card_filter)] if card_filter else list_cards(config, status="active")
    ctx = PulseContext(config, as_of_date=clk.as_of_date()[:10])

    _emit(progress_cb, "live_cards", f"Evaluating {len(cards)} active card(s) (with_ai={with_ai})")
    card_reports: list[dict[str, Any]] = []
    total_candidates = 0
    total_accepted = 0
    total_rejected = 0

    for card in cards:
        cid = card["card_id"]
        st = evaluate_card(config, cid, clock=clk, persist=True, ctx=ctx)
        attr = build_price_narrative_attribution(config, card, st, ctx=ctx)
        if attr:
            st["price_narrative_attribution"] = attr
            save_runtime_state(config, cid, st, clock=clk)
        match_rep = match_card_dominoes(config, card, prev_state=st, with_ai=with_ai, clock=clk)
        ms = match_rep["stats"]
        total_candidates += int(ms.get("candidates") or 0)
        total_accepted += int(ms.get("accepted") or 0)
        total_rejected += (
            int(ms.get("rejected_hallucinated_id") or 0)
            + int(ms.get("rejected_polarity_mismatch") or 0)
            + int(ms.get("rejected_invalid_verdict") or 0)
        )
        card_reports.append({
            "card_id": cid,
            "title": card["title"],
            "alert_level": st["alert_level"],
            "attribution": attr,
            "match": match_rep,
        })

    run_dir = _unique_dir(config.runs_dir, "live_cards_refresh_", clk)
    report_payload = {
        "pipeline_id": "live_cards_refresh",
        "report_id": run_dir.name,
        "as_of_date": clk.as_of_date()[:10],
        "generated_at": format_utc_iso(clk.wall_now_utc()),
        "with_ai": with_ai,
        "cards": card_reports,
        "counts": {
            "cards": len(card_reports),
            "candidates": total_candidates,
            "accepted_hits": total_accepted,
            "rejected_hits": total_rejected,
        },
    }
    atomic_write_text(run_dir / "report.json", json.dumps(report_payload, ensure_ascii=False, indent=2) + "\n")
    md_lines = [
        f"# Live Cards Refresh ({report_payload['as_of_date']})",
        f"- Cards: `{len(card_reports)}` | Candidates: `{total_candidates}` | Hits: `{total_accepted}` | Rejected: `{total_rejected}`",
    ]
    for cr in card_reports:
        md_lines.append(f"\n## {cr['title']} (`{cr['card_id']}`) — `{cr['alert_level']}`")
        if cr["attribution"]:
            md_lines.append(f"- Attribution: {cr['attribution']}")
        for du in cr["match"]["domino_updates"]:
            hits = du.get("new_matched_facts") or []
            md_lines.append(f"- Domino #{du['order']} {du['title']}: cands={du['candidate_count']} new_hits={len(hits)} -> `{du['proposed_status']}`")
    atomic_write_text(run_dir / "summary.md", "\n".join(md_lines) + "\n")

    return {
        "pipeline_id": "live_cards_refresh",
        "report_id": run_dir.name,
        "status": "ok",
        "summary_line": f"cards={len(card_reports)} | cands={total_candidates} | hits={total_accepted} | rejected={total_rejected}",
        "counts": report_payload["counts"],
        "errors": [],
    }


def apply_live_cards_refresh_report(
    config: AppConfig,
    report_path: Path,
    *,
    selected_ids: list[str] | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """0-LLM apply of validated domino match hits from a dry-run report into _runtime/."""
    clk = ensure_clock(clock)
    payload = json.loads(Path(report_path).read_text(encoding="utf-8"))
    allow_set = {str(x).strip() for x in selected_ids if str(x).strip()} if selected_ids is not None else None
    applied_cards: list[str] = []
    hits_applied = 0
    errors: list[str] = []
    for cr in payload.get("cards") or []:
        cid = str(cr.get("card_id") or "").strip()
        if not cid or (allow_set is not None and cid not in allow_set):
            continue
        card = get_card(config, cid)
        st = load_runtime_state(config, cid) or evaluate_card(config, cid, clock=clk, persist=False)
        dom_map = {str(d.get("domino_id")): d for d in (st.get("dominoes_eval") or []) if isinstance(d, dict)}
        spec_dom_map = {
            str(dm.get("domino_id")): dm
            for w in (card.get("widgets") or [])
            if w.get("type") == "domino_tracker"
            for dm in (w.get("dominoes") or [])
        }
        changed = False
        for du in (cr.get("match") or {}).get("domino_updates") or []:
            did = str(du.get("domino_id") or "")
            entry = dom_map.get(did)
            spec_dm = spec_dom_map.get(did) or {}
            if entry is None:
                continue
            existing_ids = {str(f.get("fact_id")) for f in (entry.get("matched_facts") or [])}
            added = []
            for h in (du.get("new_matched_facts") or []):
                if not isinstance(h, dict):
                    continue
                fid = str(h.get("fact_id") or "").strip()
                verdict = str(h.get("match_verdict") or "").strip().lower()
                light = str(h.get("expected_light") or "").strip().lower()
                if not fid or VERDICT_EXPECTED_LIGHT.get(verdict) != light:
                    errors.append(f"{cid}:{did}: invalid hit {fid or '<empty>'}")
                    continue
                if fid not in existing_ids:
                    added.append(h)
                    existing_ids.add(fid)
            if added:
                entry.setdefault("matched_facts", []).extend(added)
                hits_applied += len(added)
                changed = True
            new_checked = [str(x) for x in (du.get("newly_checked_fact_ids") or []) if str(x).strip()]
            if new_checked:
                cur_chk = list(entry.get("checked_fact_ids") or [])
                cur_chk_set = set(cur_chk)
                for x in new_checked:
                    if x not in cur_chk_set:
                        cur_chk.append(x)
                        cur_chk_set.add(x)
                        changed = True
                entry["checked_fact_ids"] = cur_chk[-500:]
            if not spec_dm.get("manual_override") and du.get("proposed_status") in ("pending", "approaching", "confirmed", "invalidated"):
                if entry.get("effective_status") != du["proposed_status"]:
                    entry["effective_status"] = du["proposed_status"]
                    changed = True
        if changed:
            st["dominoes_eval"] = list(dom_map.values())
            for w_eval in st.get("widgets_eval") or []:
                if w_eval.get("type") == "domino_tracker":
                    w_eval["dominoes"] = [dom_map.get(str(d.get("domino_id")), d) for d in (w_eval.get("dominoes") or [])]
            save_runtime_state(config, cid, st, clock=clk)
            applied_cards.append(cid)
    return {"applied_cards": applied_cards, "hits_applied": hits_applied, "errors": errors}
