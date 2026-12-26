"""CLI entry point for modules.live_cards (RFC-015, L2)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from modules.core_store import load_config

from .evaluator import evaluate_all_active_cards, evaluate_card, render_card_brief_markdown
from .market_pulse import build_market_pulse
from .models import LiveCardError
from .pipeline_task import apply_live_cards_refresh_report, run_live_cards_refresh_pipeline
from .store import commit_proposal, get_card, list_cards, load_runtime_state, propose_card


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m modules.live_cards")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_pulse = sub.add_parser("pulse", help="Print cross-asset market pulse & fragility snapshot")
    p_pulse.add_argument("--json", action="store_true")

    sub.add_parser("list", help="List all Live Cards")

    p_show = sub.add_parser("show", help="Show a card and its runtime state")
    p_show.add_argument("card_id")
    p_show.add_argument("--brief", action="store_true")

    p_ref = sub.add_parser("refresh", help="Evaluate active Live Cards")
    p_ref.add_argument("--card", dest="card_id", default=None)
    p_ref.add_argument("--with-ai", action="store_true")
    p_ref.add_argument("--dry-run", action="store_true")

    p_app = sub.add_parser("apply-match", help="Apply a live_cards_refresh dry-run report (0-LLM)")
    p_app.add_argument("report_id")

    p_prop = sub.add_parser("propose", help="Stage a Live Card proposal from a JSON file")
    p_prop.add_argument("file", type=Path)
    p_prop.add_argument("--reason", default="")

    p_com = sub.add_parser("commit", help="Commit a pending proposal (requires --confirm)")
    p_com.add_argument("proposal_id")
    p_com.add_argument("--confirm", action="store_true")

    args = parser.parse_args(argv)
    config = load_config()
    try:
        if args.cmd == "pulse":
            pulse = build_market_pulse(config)
            if args.json:
                _print_json(pulse)
            else:
                print(f"=== Market Pulse ({pulse['as_of_date']}) ===")
                print(f"Breadth SPY-RSP: 5D={pulse['breadth']['spy_minus_rsp_5d']} | 20D={pulse['breadth']['spy_minus_rsp_20d']}")
                print(f"Breadth QQQ-QQQE: 5D={pulse['breadth']['qqq_minus_qqqe_5d']} | 20D={pulse['breadth']['qqq_minus_qqqe_20d']}")
                print(f"Volume regime: {pulse['volume_regime']}")
                print("Cross assets:")
                for c in pulse["cross_assets"]:
                    print(f"  {c['canonical_id']:22s} {c['obs_date']} val={c['latest']} 5d={c['ret_5d']} 20d={c['ret_20d']} vr={c['vol_ratio_5_20']}")
                print("Sector rotation (sorted by 5D):")
                for s in pulse["sector_rotation"]:
                    print(f"  {s['canonical_id']:12s} {s['obs_date']} 5d={s['ret_5d']} relSPY5d={s['rel_spy_5d']} 20d={s['ret_20d']} vr={s['vol_ratio_5_20']}")
        elif args.cmd == "list":
            cards = list_cards(config)
            _print_json([{"card_id": c["card_id"], "title": c["title"], "status": c["status"], "rev": c["revision"]} for c in cards])
        elif args.cmd == "show":
            card = get_card(config, args.card_id)
            state = load_runtime_state(config, args.card_id)
            if args.brief:
                print(render_card_brief_markdown(card, state))
            else:
                _print_json({"card": card, "state": state})
        elif args.cmd == "refresh":
            if args.with_ai or args.dry_run:
                res = run_live_cards_refresh_pipeline(
                    config,
                    {"with_ai": bool(args.with_ai), "card_id": args.card_id},
                )
                _print_json(res)
            elif args.card_id:
                st = evaluate_card(config, args.card_id)
                _print_json({"card_id": st["card_id"], "alert_level": st["alert_level"], "as_of_date": st["as_of_date"]})
            else:
                res = evaluate_all_active_cards(config)
                _print_json([{"card_id": r["card_id"], "alert_level": r["alert_level"]} for r in res])
        elif args.cmd == "apply-match":
            rid = str(args.report_id or "").strip()
            root = config.runs_dir.resolve()
            rdir = (root / rid).resolve()
            if not rid or ".." in rid or "/" in rid or rdir.parent != root or not (rdir / "report.json").is_file():
                raise LiveCardError(f"Invalid or missing report_id: {rid!r}")
            _print_json(apply_live_cards_refresh_report(config, rdir / "report.json"))
        elif args.cmd == "propose":
            raw = json.loads(args.file.read_text(encoding="utf-8"))
            prop = propose_card(config, raw, reason_summary=args.reason, source_channel="cli")
            _print_json({"proposal_id": prop["proposal_id"], "card_id": prop["card_id"], "action": prop["action"]})
        elif args.cmd == "commit":
            spec = commit_proposal(config, args.proposal_id, owner_confirmed=bool(args.confirm))
            st = evaluate_card(config, spec["card_id"])
            _print_json({"card_id": spec["card_id"], "revision": spec["revision"], "alert_level": st["alert_level"]})
    except LiveCardError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
