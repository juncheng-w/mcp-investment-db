"""CLI entrypoint for the isolated 2017-2026 AI Cycle Lab (V3.0-S1)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from modules.core_store import load_config

from .config import CHECKPOINTS, NEW_LAB_TICKERS
from .stepper import run_checkpoint_audit
from .workspace import bootstrap_lab_workspace, get_lab_status, ingest_new_lab_tickers


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m modules.cycle_lab",
        description="Isolated L0 workspace, ingestion, and PoT checkpoint auditor for the AI Cycle Lab",
    )
    parser.add_argument("--project-root", default=None, help="Optional repository root override")
    parser.add_argument("--env-file", default=None, help="Optional .env override")
    parser.add_argument("--lab-root", default=None, help="Optional isolated lab directory override")

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="Bootstrap data/_cycle_lab/ and seed 7 existing prod tickers read-only")

    p_fetch = sub.add_parser("fetch", help="Ingest new contrast tickers strictly into data/_cycle_lab/")
    p_fetch.add_argument("--tickers", nargs="*", default=list(NEW_LAB_TICKERS))
    p_fetch.add_argument("--min-year", type=int, default=2014)
    p_fetch.add_argument("--force-sec", action="store_true")

    p_audit = sub.add_parser("audit", help="Run monotonic 8-checkpoint PoT audit across all 12 tickers")
    p_audit.add_argument("--checkpoints", nargs="*", default=None, help="Optional subset of checkpoint IDs")
    p_audit.add_argument("--keep-sandbox", action="store_true")

    sub.add_parser("status", help="Show isolated lab DB and raw-vault readiness")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    prod_cfg = load_config(project_root=args.project_root, env_file=args.env_file)
    lab_root = Path(args.lab_root) if args.lab_root else None

    if args.command == "init":
        out = bootstrap_lab_workspace(prod_cfg, lab_root=lab_root)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if out["prod_data_untouched"] else 1

    if args.command == "fetch":
        out = ingest_new_lab_tickers(
            prod_cfg,
            tickers=args.tickers,
            lab_root=lab_root,
            min_year=args.min_year,
            force_sec=args.force_sec,
        )
        summary = {
            k: out[k]
            for k in (
                "status",
                "lab_root",
                "tickers",
                "prod_data_untouched",
                "sec_status",
                "market_status",
                "metrics_status",
            )
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if (out["status"] == "success" and out["prod_data_untouched"]) else 1

    if args.command == "audit":
        cps = CHECKPOINTS
        if args.checkpoints:
            wanted = set(args.checkpoints)
            cps = tuple(cp for cp in CHECKPOINTS if cp.checkpoint_id in wanted)
            missing = sorted(wanted - {cp.checkpoint_id for cp in cps})
            if missing:
                raise ValueError(f"Unknown checkpoint ID(s): {', '.join(missing)}")
        out = run_checkpoint_audit(
            prod_cfg,
            checkpoints=cps,
            lab_root=lab_root,
            keep_sandbox=args.keep_sandbox,
        )
        summary = {
            "status": out["status"],
            "lab_root": out["lab_root"],
            "network_gate_verified": out["network_gate_verified"],
            "prod_data_untouched": out["prod_data_untouched"],
            "first_filed_indexed_rows": out["first_filed_indexed_rows"],
            "lagged_raw_filing_rows_detected": out["lagged_raw_filing_rows_detected"],
            "leak_violations": out["leak_violations"],
            "tickers_count": len(out["tickers"]),
            "checkpoints_count": len(out["checkpoints"]),
            "audit_markdown": str(Path(out["lab_root"]) / "audits" / "s1_pot_audit.md"),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if out["status"] == "ok" else 1

    if args.command == "status":
        out = get_lab_status(prod_cfg, lab_root=lab_root)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
