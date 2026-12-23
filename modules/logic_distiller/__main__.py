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

from .runner import apply_distilled_batch, distill_document, distill_owner_notes_batch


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

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
