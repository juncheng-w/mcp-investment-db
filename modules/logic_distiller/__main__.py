"""CLI entrypoint for modules.logic_distiller."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from modules.core_store import load_config
from modules.core_store.manifest import atomic_write_text
from modules.qualitative_curator.pricing import calculate_usage_cost

from .drift_review import align_drifted_entities, align_from_drift_report, check_drifted_edges
from .event_bridge import apply_event_bridge_report, scan_event_bridge_candidates
from .filing_extractor import apply_filing_facts_report, backfill_filing_facts
from .runner import apply_distilled_batch, distill_document, distill_owner_notes_batch


def _parse_target_spec(raw: str) -> tuple[str, str]:
    s = raw.strip()
    if s.startswith("macro:"):
        return ("macro", s.split(":", 1)[1])
    if s.startswith("theme:"):
        return ("theme", s.split(":", 1)[1])
    if s.startswith("Theme:"):
        return ("theme", s)
    if s.startswith("ticker:"):
        return ("ticker", s.split(":", 1)[1].upper())
    return ("ticker", s.upper())


def _fmt_cost(cfg, usage: dict) -> str:
    if not usage or not usage.get("total_calls"):
        return "n/a"
    try:
        cost_info = calculate_usage_cost(usage, state_dir=cfg.data_dir / "_mcp_state")
        usd = cost_info.get("cost_usd")
        cny = cost_info.get("cost_cny")
        if isinstance(usd, (int, float)) and isinstance(cny, (int, float)):
            return f"${usd:.5f} (¥{cny:.4f})"
        if isinstance(cny, (int, float)):
            return f"¥{cny:.4f}"
        if isinstance(usd, (int, float)):
            return f"${usd:.5f}"
    except Exception:
        pass
    return "n/a"


def _print_item_summary(cfg, item: dict) -> None:
    gate = item["gate"]
    tid = f"{item['scope']}:{item['target_id']}"
    status = "PASS" if gate["ok"] else "FAIL"
    evals = gate.get("rule_evaluations") or []
    verdicts: dict[str, int] = {}
    for ev in evals:
        verdicts[ev["verdict"]] = verdicts.get(ev["verdict"], 0) + 1
    cost_str = _fmt_cost(cfg, item.get("usage") or {})
    print(
        f"[{status}] {tid:12s} | claims={len((gate.get('normalized') or {}).get('claims') or [])} "
        f"rules={len(evals)} repairs={item.get('repairs_used', 0)} cost={cost_str} verdicts={verdicts}"
    )
    for err in gate.get("hard_errors") or []:
        print(f"   ERR : {err}")
    for warn in gate.get("warnings") or []:
        print(f"   WARN: {warn}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m modules.logic_distiller")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_notes = sub.add_parser("owner-notes", help="Dry-run distill owner notes into runs/")
    p_notes.add_argument("tickers", nargs="+", help="Tickers to distill (e.g. PANW FTNT)")
    p_notes.add_argument("--apply", action="store_true", help="Immediately apply passing items")
    p_notes.add_argument("--max-repairs", type=int, default=1)

    p_apply = sub.add_parser("apply", help="Apply a validated dry-run batch.json (0 LLM cost)")
    p_apply.add_argument("batch_path", help="Path to runs/distill_*/batch.json")
    p_apply.add_argument("--tickers", nargs="*", help="Optional subset of tickers")

    p_art = sub.add_parser("article", help="Distill external article/news into runs/ (never writes 04_owner_notes)")
    p_art.add_argument("--file", required=True, help="Path to plain-text/markdown article")
    p_art.add_argument("--ticker", default="GENERAL", help="Target ticker (default GENERAL)")
    p_art.add_argument("--scope", choices=("ticker", "theme", "macro"), default="ticker")
    p_art.add_argument("--title", default="")
    p_art.add_argument("--source", default="")
    p_art.add_argument("--published-at", default="")

    p_dc = sub.add_parser("drift-check", help="Check upstream drifted edges (0-token filter + optional cheap triage)")
    p_dc.add_argument("--no-ai", action="store_true", help="Deterministic 0-LLM check only")

    p_da = sub.add_parser("drift-align", help="Align safe NO_IMPACT drifted entities via confirm_review")
    p_da.add_argument("--from-report", help="Align only safe_to_align targets from a drift_check report.json")
    p_da.add_argument("--targets", nargs="*", help="Explicit targets (e.g. Theme:Hyperscaler_AI_CapEx GOOGL)")
    p_da.add_argument("--reason", default="上游结构瘦身/无实质观点变更，确认对齐引用指针")

    p_le = sub.add_parser(
        "link-events",
        help="Bridge L1 event_inbox.jsonl CHALLENGES/REINFORCES -> claim_event_impacts (dry-run by default)",
    )
    p_le.add_argument("--tickers", nargs="*", help="Optional ticker subset (default: all inboxes)")
    p_le.add_argument("--no-ai", action="store_true", help="Strict 0-LLM keyword-only matching")
    p_le.add_argument("--apply", action="store_true", help="Immediately apply matches to claim_event_impacts")

    p_ae = sub.add_parser("apply-events", help="Apply a reviewed event_bridge report.json (0 LLM cost)")
    p_ae.add_argument("report_path", help="Path to runs/event_bridge_*/report.json")

    p_bf = sub.add_parser(
        "backfill-facts",
        help="Extract filing_fact values from local 01_raw_vault/ SEC filings (dry-run by default)",
    )
    p_bf.add_argument("--tickers", nargs="*", help="Optional ticker subset")
    p_bf.add_argument("--all", action="store_true", help="Include rules that already have fresh observations")
    p_bf.add_argument("--include-forecasts", action="store_true", help="Also scan forecast rules")
    p_bf.add_argument("--apply", action="store_true", help="Immediately apply gate_ok extractions")

    p_af = sub.add_parser("apply-facts", help="Apply gate_ok items from filing_backfill report.json (0 LLM)")
    p_af.add_argument("report_path", help="Path to runs/filing_backfill_*/report.json")
    p_af.add_argument("--rule-ids", nargs="*", help="Optional subset of rule_ids to apply")

    args = parser.parse_args(argv)
    cfg = load_config(Path.cwd())

    if args.cmd == "owner-notes":
        targets = [("ticker", t.upper()) for t in args.tickers]
        summary = distill_owner_notes_batch(cfg, targets, max_repairs=args.max_repairs)
        print(
            f"=== logic_distiller owner-notes dry-run === "
            f"({summary['passed_items']}/{summary['total_items']} passed) -> {summary['batch_path']}"
        )
        for it in summary["items"]:
            _print_item_summary(cfg, it)
        tot = summary.get("total_usage") or {}
        print(f"Total cost: {_fmt_cost(cfg, tot)} | usage: {json.dumps(tot, ensure_ascii=False)}")
        if args.apply:
            if summary["passed_items"] != summary["total_items"]:
                print("Aborting --apply: not all items passed gate.")
                return 2
            applied = apply_distilled_batch(cfg, Path(summary["batch_path"]))
            print("Applied:", json.dumps(applied, ensure_ascii=False, indent=2))
        return 0 if summary["passed_items"] == summary["total_items"] else 1

    if args.cmd == "apply":
        subset = {t.upper() for t in args.tickers} if args.tickers else None
        applied = apply_distilled_batch(cfg, Path(args.batch_path), tickers=subset)
        print(json.dumps(applied, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "article":
        text = Path(args.file).read_text(encoding="utf-8")
        meta = {
            "title": args.title or Path(args.file).stem,
            "source": args.source or "manual",
            "published_at": args.published_at or None,
        }
        res = distill_document(
            cfg,
            source_mode="external_article",
            scope=args.scope,
            target_id=args.ticker.upper() if args.scope == "ticker" else args.ticker,
            source_text=text,
            source_meta=meta,
        )
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        out_path = cfg.runs_dir / f"distill_article_{ts}" / "result.json"
        atomic_write_text(out_path, json.dumps(res, ensure_ascii=False, indent=2) + "\n")
        _print_item_summary(cfg, res)
        print(f"Saved external candidate (NOT written to 04_owner_notes): {out_path}")
        return 0 if res["gate"]["ok"] else 1

    if args.cmd == "drift-check":
        rep = check_drifted_edges(cfg, use_ai=not args.no_ai)
        print(
            f"=== drift-check === targets={rep['total_targets']} edges={rep['total_edges']} "
            f"(NO_IMPACT={rep['no_impact_edges']}, IMPACTED={rep['impacted_edges']}, "
            f"NEEDS_REVIEW={rep['needs_review_edges']}) cost={_fmt_cost(cfg, rep.get('usage') or {})} "
            f"-> {rep['report_path']}"
        )
        for t in rep["targets"]:
            tag = "ALIGN_OK" if t["safe_to_align"] else "REVIEW"
            print(f"[{tag}] {t['scope']}:{t['target_id']} ({t['drifted_count']} edge(s))")
            for e in t["edges"]:
                print(
                    f"   - {e['verdict']:12s} ({e['source']}) <- {e['upstream_scope']}:{e['upstream_target_id']}: {e['reason']}"
                )
        return 0

    if args.cmd == "drift-align":
        if args.from_report:
            aligned = align_from_drift_report(cfg, Path(args.from_report))
        elif args.targets:
            parsed = [_parse_target_spec(x) for x in args.targets]
            aligned = align_drifted_entities(cfg, parsed, reason_note=args.reason)
        else:
            parser.error("Provide --from-report or --targets")
            return 2
        print(json.dumps(aligned, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "link-events":
        rep = scan_event_bridge_candidates(
            cfg,
            tickers=args.tickers or None,
            use_ai=not args.no_ai,
        )
        rej = rep.get("rejected_polarity_mismatch") or []
        print(
            f"=== link-events === scanned={rep['tickers_scanned']} rules={rep['active_event_watch_rules']} "
            f"candidates={rep['candidate_events']} matched={rep['matched_links']} "
            f"rejected={len(rej)} cost={_fmt_cost(cfg, rep.get('usage') or {})} -> {rep['report_path']}"
        )
        for rj in rej:
            print(f"  [REJECTED] {rj['event_id']} x {rj['rule_id']}: {rj['reason']}")
        for m in rep["matches"]:
            cap_note = f" (capped from {m['direction_capped_from']})" if m.get("direction_capped_from") else ""
            print(
                f"  [{m['impact_direction']}/{m['impact_weight']}{cap_note}] "
                f"{m['scope']}:{m['target_id']} | {m['rule_label']} <- {m['event_id']} ({m['event_published_at'][:10]}): {m['summary']}"
            )
        if args.apply and rep["matched_links"] > 0:
            applied = apply_event_bridge_report(cfg, Path(rep["report_path"]))
            print("Applied:", json.dumps(applied, ensure_ascii=False, indent=2))
            return 0 if not applied["errors"] else 1
        return 0

    if args.cmd == "apply-events":
        applied = apply_event_bridge_report(cfg, Path(args.report_path))
        print(json.dumps(applied, ensure_ascii=False, indent=2))
        return 0 if not applied["errors"] else 1

    if args.cmd == "backfill-facts":
        rep = backfill_filing_facts(
            cfg,
            tickers=args.tickers or None,
            include_existing=args.all,
            include_forecasts=args.include_forecasts,
        )
        print(
            f"=== backfill-facts === selected={rep['selected_rules']} skipped={rep['skipped_rules']} "
            f"PASS={rep['passed_items']} MISS/REJECT={rep['rejected_or_missing_items']} "
            f"cost={_fmt_cost(cfg, rep.get('usage') or {})} -> {rep['report_path']}"
        )
        for it in rep["items"]:
            badge = "PASS" if it.get("gate_ok") else "SKIP"
            if it.get("gate_ok"):
                print(
                    f"  [{badge}] {it['ticker']:5s} {it['rule_id']} | {it['label']} -> "
                    f"{it['extracted_value']} {it.get('unit') or ''} ({it['period_label']}, {it['engine_verdict']}/{it['engine_light']}) "
                    f"src={it['source_doc']}"
                )
            else:
                print(
                    f"  [{badge}] {it['ticker']:5s} {it['rule_id']} | {it['label']} -> {it.get('reject_reasons')}"
                )
        if args.apply and rep["passed_items"] > 0:
            applied = apply_filing_facts_report(cfg, Path(rep["report_path"]))
            print("Applied:", json.dumps(applied, ensure_ascii=False, indent=2))
            return 0 if not applied["errors"] else 1
        return 0

    if args.cmd == "apply-facts":
        subset = {r.strip() for r in args.rule_ids if r.strip()} if args.rule_ids else None
        applied = apply_filing_facts_report(cfg, Path(args.report_path), rule_ids=subset)
        print(json.dumps(applied, ensure_ascii=False, indent=2))
        return 0 if not applied["errors"] else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
