"""CLI for modules/forward_ledger: snapshot, verify, propose (dry-run), and report."""

from __future__ import annotations

import argparse
import json

from modules.core_store import load_config

from .propose import validate_and_build_claim_op
from .report import build_forward_ledger_report, render_forward_ledger_markdown
from .snapshot import create_prod_snapshot, verify_snapshot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m modules.forward_ledger")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_snap = sub.add_parser("snapshot", help="Freeze an immutable PoT production snapshot")
    p_snap.add_argument("--scope", required=True, choices=["macro", "theme", "ticker"])
    p_snap.add_argument("--target", required=True, help="Ticker, Theme:<Slug>, or MARKET")
    p_snap.add_argument("--source-kind", default="prod_state_v1")

    p_ver = sub.add_parser("verify", help="Verify SHA-256 integrity of a snapshot")
    p_ver.add_argument("snapshot_id")

    p_prop = sub.add_parser("propose-dry-run", help="Validate a forward claim draft (never writes DB)")
    p_prop.add_argument("--snapshot-id", required=True)
    p_prop.add_argument("--short-label", required=True)
    p_prop.add_argument("--claim-text", required=True)
    p_prop.add_argument("--claim-type", required=True)
    p_prop.add_argument("--prob", required=True, type=float)
    p_prop.add_argument("--observable-metric", required=True)
    p_prop.add_argument("--falsification-rule", required=True)
    p_prop.add_argument("--horizon-end-date", default=None)
    p_prop.add_argument("--review-date", default=None)

    p_rep = sub.add_parser("report", help="Render read-only forward prediction ledger report")
    p_rep.add_argument("--scope", default=None, choices=["macro", "theme", "ticker"])
    p_rep.add_argument("--target", default=None)
    p_rep.add_argument("--status", default=None)
    p_rep.add_argument("--format", default="json", choices=["json", "md"])

    args = parser.parse_args(argv)
    config = load_config()

    if args.cmd == "snapshot":
        doc = create_prod_snapshot(config, args.scope, args.target, source_kind=args.source_kind)
        print(json.dumps({
            "snapshot_id": doc["snapshot_id"],
            "scope": doc["scope"],
            "target_id": doc["target_id"],
            "as_of_date": doc["as_of_date"],
            "input_sha256": doc["input_sha256"],
            "payload_sha256": doc["payload_sha256"],
            "code_git_sha": doc["code_git_sha"],
            "universe_manifest": doc["state_payload"]["universe_manifest"],
            "intel_window_days_covered": doc["state_payload"]["intel_world"]["intel_window_days_covered"],
        }, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "verify":
        ver = verify_snapshot(config, args.snapshot_id)
        print(json.dumps({
            "ok": ver["ok"],
            "snapshot_id": ver["snapshot_id"],
            "payload_sha256": ver["payload_sha256"],
            "input_sha256": ver["input_sha256"],
        }, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "propose-dry-run":
        ver = verify_snapshot(config, args.snapshot_id)
        op = validate_and_build_claim_op(
            config,
            snapshot_meta=ver["snapshot"],
            short_label=args.short_label,
            claim_text=args.claim_text,
            claim_type=args.claim_type,
            prob_estimate=args.prob,
            observable_metric=args.observable_metric,
            falsification_rule=args.falsification_rule,
            horizon_end_date=args.horizon_end_date,
            review_date=args.review_date,
        )
        print(json.dumps({"claims_ops": [op]}, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "report":
        rep = build_forward_ledger_report(
            config, scope=args.scope, target_id=args.target, status=args.status
        )
        if args.format == "md":
            print(render_forward_ledger_markdown(rep))
        else:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
