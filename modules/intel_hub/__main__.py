"""CLI entrypoint for modules/intel_hub (V3.1.3 pluggable real-world intel hub & rater)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from modules.core_store import load_config
from modules.core_store.manifest import atomic_write_text

from .adapters import build_default_adapters, build_manual_item
from .blind_eval import run_blind_eval
from .extractor import apply_extraction_report, extract_window
from .rater import rate_window, render_rating_board_markdown
from .rolling import compute_rolling_series, render_rolling_series_markdown
from .schema import (
    add_emerging_alias,
    get_hub_status,
    list_emerging_registry,
    reset_lab_db,
    reset_lab_extractions,
    resolve_intel_db_path,
    set_emerging_status,
    upsert_raw_items,
)


def _add_common_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--mode", choices=("lab", "live"), default="lab")
    p.add_argument("--db-path", default=None, help="Optional explicit SQLite path override")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m modules.intel_hub",
        description="L1 blind pluggable intelligence hub (historical & live) + orthogonal two-layer rater",
    )
    parser.add_argument("--project-root", default=None)
    parser.add_argument("--env-file", default=None)
    sub = parser.add_subparsers(dest="command", required=True)

    p_fetch = sub.add_parser("fetch", help="Fetch real raw items over [start, end] from selected adapters")
    _add_common_args(p_fetch)
    p_fetch.add_argument("--start", required=True, help="YYYY-MM-DD")
    p_fetch.add_argument("--end", required=True, help="YYYY-MM-DD")
    p_fetch.add_argument("--sources", nargs="*", default=None, help="Optional subset of adapter names")
    p_fetch.add_argument("--max-per-source", type=int, default=35)
    p_fetch.add_argument("--reset-lab-db", action="store_true", help="Reset isolated lab DB before fetching (lab mode only)")

    p_ext = sub.add_parser("extract", help="Prefilter + extract atomic facts (defaults to --dry-run)")
    _add_common_args(p_ext)
    p_ext.add_argument("--start", required=True)
    p_ext.add_argument("--end", required=True)
    p_ext.add_argument("--batch-size", type=int, default=8)
    p_ext.add_argument("--tier", default="extractor")
    p_ext.add_argument("--sources", nargs="*", default=None)
    p_ext.add_argument("--dry-run", action="store_true", default=True)
    p_ext.add_argument("--apply", action="store_true", help="Write directly to SQLite after extraction")
    p_ext.add_argument(
        "--reset-lab-extractions",
        action="store_true",
        help="Preserve raw_intel_items and reset triage/facts/snapshots before extracting (lab mode only)",
    )

    p_app = sub.add_parser("apply", help="Commit a dry-run extraction report.json with 0 LLM calls")
    _add_common_args(p_app)
    p_app.add_argument("--report", required=True)

    p_rate = sub.add_parser("rate", help="Compute two-layer orthogonal rating board")
    _add_common_args(p_rate)
    p_rate.add_argument("--start", required=True)
    p_rate.add_argument("--end", required=True)
    p_rate.add_argument("--save", action="store_true")
    p_rate.add_argument("--out-md", default=None)
    p_rate.add_argument("--no-macro-bridge", action="store_true", help="Disable read-only L0 macro_series.sqlite injection")

    p_man = sub.add_parser("ingest-manual", help="Ingest a manual or external-AI-supplied article")
    _add_common_args(p_man)
    p_man.add_argument("--title", required=True)
    p_man.add_argument("--published-at", required=True)
    p_man.add_argument("--body-file", required=True)
    p_man.add_argument("--url", default="")
    p_man.add_argument("--grade", choices=("A", "B", "C"), default="B")

    p_stat = sub.add_parser("status", help="Show intel_hub DB summary")
    _add_common_args(p_stat)

    p_eal = sub.add_parser("emerging-alias", help="Attach a free-text emerging tag alias to a canonical tag")
    _add_common_args(p_eal)
    p_eal.add_argument("--canonical", required=True)
    p_eal.add_argument("--alias", required=True)
    p_eal.add_argument("--label", default=None)

    p_est = sub.add_parser("emerging-status", help="Set Owner status on an emerging_theme_registry entry")
    _add_common_args(p_est)
    p_est.add_argument("--canonical", required=True)
    p_est.add_argument("--status", choices=("candidate", "promoted", "dismissed"), required=True)
    p_est.add_argument("--promoted-track-slug", default=None)

    p_elist = sub.add_parser("emerging-list", help="List emerging_theme_registry entries")
    _add_common_args(p_elist)

    p_rser = sub.add_parser("rate-series", help="Compute causal multi-month EWMA rolling momentum")
    _add_common_args(p_rser)
    p_rser.add_argument("--start-month", required=True, help="YYYY-MM")
    p_rser.add_argument("--end-month", required=True, help="YYYY-MM")
    p_rser.add_argument("--alpha", type=float, default=0.65)
    p_rser.add_argument("--alpha-sparse", type=float, default=0.30)
    p_rser.add_argument("--gap-decay", type=float, default=0.45)
    p_rser.add_argument("--save", action="store_true")
    p_rser.add_argument("--out-md", default=None)
    p_rser.add_argument("--as-of-date", default=None, help="Optional YYYY-MM-DD cutoff for partial current month")
    p_rser.add_argument("--no-macro-bridge", action="store_true")

    p_be = sub.add_parser("blind-eval", help="Run unblinded vs entity+year anonymized dual-track consistency eval")
    _add_common_args(p_be)
    p_be.add_argument("--start", required=True, help="YYYY-MM-DD")
    p_be.add_argument("--end", required=True, help="YYYY-MM-DD")
    p_be.add_argument("--out-dir", default=None, help="Optional output directory inside runs/")
    p_be.add_argument("--batch-size", type=int, default=8)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(project_root=args.project_root, env_file=args.env_file)
    db_path = resolve_intel_db_path(cfg, mode=args.mode, db_path=Path(args.db_path) if args.db_path else None)

    if args.command == "fetch":
        if args.reset_lab_db:
            if args.mode != "lab":
                raise ValueError("--reset-lab-db is only allowed when --mode lab")
            reset_lab_db(db_path)
        adapters = build_default_adapters(sec_user_agent=cfg.sec_user_agent)
        selected = args.sources or list(adapters.keys())
        per_source: dict[str, dict[str, int | str]] = {}
        errors = 0
        for name in selected:
            if name not in adapters:
                raise ValueError(f"Unknown adapter {name!r}; available: {', '.join(adapters)}")
            adapter = adapters[name]
            cap = min(args.max_per_source, 20) if name in {"semiengineering_wp", "servethehome_wp", "federal_register", "sec_form_d", "openalex"} else args.max_per_source
            try:
                items = adapter.fetch_window(args.start, args.end, max_items=cap)
                up = upsert_raw_items(db_path, items)
                per_source[name] = {"status": "ok", "fetched": len(items), **up}
            except Exception as exc:
                errors += 1
                per_source[name] = {"status": "error", "error": str(exc)[:200]}
        print(json.dumps({"db_path": str(db_path), "window": f"{args.start}..{args.end}", "sources": per_source}, ensure_ascii=False, indent=2))
        return 0 if errors < len(selected) else 1

    if args.command == "extract":
        if args.reset_lab_extractions:
            if args.mode != "lab":
                raise ValueError("--reset-lab-extractions is only allowed when --mode lab")
            reset_lab_extractions(db_path)
        report = extract_window(
            cfg, db_path, args.start, args.end, batch_size=args.batch_size, tier=args.tier, dry_run=(not args.apply), sources=args.sources
        )
        print(json.dumps({"db_path": report["db_path"], "dry_run": report["dry_run"], "report_path": report["report_path"], "stats": report["stats"], "llm_usage": report["llm_usage"]}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "apply":
        res = apply_extraction_report(db_path, Path(args.report))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "rate":
        macro_db_path = None if args.no_macro_bridge else (cfg.metrics_db_dir / "macro_series.sqlite")
        res = rate_window(db_path, args.start, args.end, save=args.save, macro_db_path=macro_db_path)
        md = render_rating_board_markdown(res)
        if args.out_md:
            atomic_write_text(Path(args.out_md), md)
        print(
            json.dumps(
                {
                    "window": f"{res['window_start']}..{res['window_end']}",
                    "facts_considered": res["facts_considered"],
                    "macro_facts_injected": res["macro_facts_injected"],
                    "propagated_exogenous_links": res["propagated_exogenous_links"],
                    "emerging_count": res.get("emerging_count", 0),
                    "saved_snapshots": res["saved_snapshots"],
                    "out_md": args.out_md,
                    "top5_tracks": [
                        {"tier": c["rating_tier"], "flags": c["flags"], "net": c["net_index"], "tw": c["tailwind_score"], "hw": c["headwind_alert"], "slug": c["wind_slug"], "src": c["source_diversity"]}
                        for c in res["track_cards"][:5]
                    ],
                    "exogenous": [
                        {"tier": c["rating_tier"], "flags": c["flags"], "net": c["net_index"], "tw": c["tailwind_score"], "hw": c["headwind_alert"], "slug": c["wind_slug"], "src": c["source_diversity"]}
                        for c in res["exogenous_cards"]
                    ],
                    "emerging": [
                        {"tag": e["theme_tag"], "status": e["status"], "facts": e["fact_count"], "src": e["source_diversity"]}
                        for e in res.get("emerging_candidates", [])
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.command == "ingest-manual":
        body = Path(args.body_file).read_text(encoding="utf-8")
        item = build_manual_item(args.title, body, args.published_at, url=args.url, source_grade=args.grade)
        up = upsert_raw_items(db_path, [item])
        print(json.dumps({"item_id": item.item_id, "db_path": str(db_path), **up}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "status":
        print(json.dumps(get_hub_status(db_path), ensure_ascii=False, indent=2))
        return 0

    if args.command == "emerging-alias":
        res = add_emerging_alias(db_path, args.canonical, args.alias, display_label=args.label)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "emerging-status":
        res = set_emerging_status(
            db_path, args.canonical, args.status, promoted_track_slug=args.promoted_track_slug
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "emerging-list":
        print(json.dumps({"entries": list_emerging_registry(db_path)}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "rate-series":
        macro_db_path = None if args.no_macro_bridge else (cfg.metrics_db_dir / "macro_series.sqlite")
        res = compute_rolling_series(
            db_path,
            args.start_month,
            args.end_month,
            alpha=args.alpha,
            alpha_sparse=args.alpha_sparse,
            gap_decay=args.gap_decay,
            save=args.save,
            macro_db_path=macro_db_path,
            as_of_date=args.as_of_date,
        )
        if args.out_md:
            atomic_write_text(Path(args.out_md), render_rolling_series_markdown(res))
        print(
            json.dumps(
                {
                    "range": f"{res['start_month']}..{res['end_month']}",
                    "months": len(res["months"]),
                    "saved_rows": res["saved_rows"],
                    "out_md": args.out_md,
                    "stale_macro_series": res["stale_macro_series"],
                    "top_tracks": [
                        {
                            "slug": r["wind_slug"],
                            "tier": r["ewma_tier"],
                            "ewma_net": r["ewma_net"],
                            "delta": r["momentum_delta"],
                            "streak": r["streak_months"],
                            "src3m": r["rolling_sources_3m"],
                        }
                        for r in res["latest_tracks"][:6]
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.command == "blind-eval":
        res = run_blind_eval(
            cfg,
            db_path,
            args.start,
            args.end,
            out_dir=Path(args.out_dir) if args.out_dir else None,
            batch_size=args.batch_size,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
