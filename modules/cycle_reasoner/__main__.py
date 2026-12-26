"""CLI for running 8-checkpoint V3.3 dual-track cycle reasoning evaluations (RFC-010)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from modules.core_store import load_config

from .audit import run_pack_provenance_audit
from .blind_runner import run_cycle_dual_track_eval
from .packs import (
    audit_packs_across_checkpoints,
    load_default_business_units,
    load_default_causal_graph,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m modules.cycle_reasoner")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_audit = sub.add_parser("audit-packs", help="Validate causal graph & 12+3 PoT business unit packs")
    p_audit.add_argument("--with-ablation", action="store_true", help="Run 3-group deterministic ablation")
    p_audit.add_argument("--output-dir", default=None, help="Directory to write provenance_audit.json/.md")

    p_eval = sub.add_parser("eval-8cp", help="Run 8-checkpoint Named + Blind dual-track eval")
    p_eval.add_argument("--intel-db", default=None, help="Path to intel_hub_v33.sqlite")
    p_eval.add_argument("--with-ai", action="store_true", help="Enable L1 public LLM verdict synthesis")
    p_eval.add_argument(
        "--independent-blind",
        action="store_true",
        help="Strip deterministic baseline tier/posture/scores from LLM prompt (implies --with-ai)",
    )
    p_eval.add_argument(
        "--tier",
        default="auditor",
        choices=["auditor", "extractor", "triage"],
        help="LLM routing tier for synthesis (default: auditor)",
    )
    p_eval.add_argument("--lookback-days", type=int, default=90, help="PoT lookback window in days")

    args = parser.parse_args(argv)
    if args.cmd == "audit-packs":
        if not args.with_ablation:
            print(json.dumps(audit_packs_across_checkpoints(), ensure_ascii=False, indent=2))
            return 0
        app = load_config()
        lab_dir = app.data_dir / "_cycle_lab"
        g = load_default_causal_graph()
        u = load_default_business_units(g)
        macro_db = app.metrics_db_dir / "macro_series.sqlite"
        out_dir = Path(args.output_dir) if args.output_dir else (app.runs_dir / "pack_audit_latest")
        rep = run_pack_provenance_audit(
            g,
            u,
            intel_db_path=lab_dir / "intel_hub_v33.sqlite",
            metrics_db_path=lab_dir / "02_metrics_db" / "metrics.sqlite",
            macro_db_path=macro_db if macro_db.is_file() else None,
            with_ablation=True,
            output_dir=out_dir,
        )
        print(rep["markdown"])
        return 0

    if args.cmd == "eval-8cp":
        app = load_config()
        lab_dir = app.data_dir / "_cycle_lab"
        intel_db = Path(args.intel_db) if args.intel_db else (lab_dir / "intel_hub_v33.sqlite")
        metrics_db = lab_dir / "02_metrics_db" / "metrics.sqlite"
        macro_db = app.metrics_db_dir / "macro_series.sqlite"
        summary = run_cycle_dual_track_eval(
            app,
            intel_db_path=intel_db,
            metrics_db_path=metrics_db,
            macro_db_path=macro_db if macro_db.is_file() else None,
            with_ai=bool(args.with_ai or args.independent_blind),
            independent_blind=bool(args.independent_blind),
            llm_tier=str(args.tier),
            lookback_days=max(7, min(180, int(args.lookback_days))),
        )
        print(json.dumps({
            "run_id": summary["run_id"],
            "eval_mode": summary["eval_mode"],
            "baseline_anchored": summary["baseline_anchored"],
            "spearman_interpretation": summary["spearman_interpretation"],
            "llm_tier": summary["llm_tier"],
            "with_ai": summary["with_ai"],
            "prod_data_untouched": summary["prod_data_untouched"],
            "leak_count": summary["leak_count"],
            "restraint_passed": f"{summary['restraint_passed']}/{summary['restraint_total']}",
            "avg_top5_overlap": summary["avg_top5_overlap"],
            "avg_spearman": summary["avg_spearman"],
        }, ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
