"""CLI entry point for modules.macro_ingestor (list / sync / doctor / show)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from modules.core_store import load_config
from modules.virtual_clock.clock import ResearchClock

from .registry import load_catalog
from .schema import query_series_history
from .sync import diagnose_sources, import_raw_payload, sync_series


def _print_list(as_json: bool) -> int:
    catalog = load_catalog()
    if as_json:
        payload = [
            {
                "canonical_id": d.canonical_id,
                "unit": d.unit,
                "frequency": d.frequency,
                "freshness_days": d.freshness_days,
                "is_derived": d.is_derived,
                "providers": d.preferred_providers,
                "title": d.title,
            }
            for d in catalog.values()
        ]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(f"Macro catalog: {len(catalog)} canonical series")
    for d in catalog.values():
        chain = " -> ".join(d.preferred_providers)
        tag = "[derived]" if d.is_derived else "[raw]    "
        print(f"  {tag} {d.canonical_id:<30s} {d.frequency:<9s} {d.unit:<9s} chain={chain}")
    return 0


def _print_sync(report: dict[str, Any], as_json: bool) -> int:
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["errors"] == 0 else 1
    print(
        f"Sync done (as_of={report['as_of_date']}): "
        f"ok={report['success']}/{report['total']}, errors={report['errors']}, fallbacks={report['fallbacks']}"
    )
    for r in report["results"]:
        fb = " [FALLBACK]" if r.get("fallback_used") else ""
        if r["status"] == "success":
            print(
                f"  [OK ] {r['canonical_id']:<30s} via={r['used_provider']:<15s}{fb} "
                f"val={r['latest_value']} {r.get('unit') or ''} @ {r['latest_obs_date']} (+{r['rows_inserted']} rows)"
            )
        else:
            print(f"  [ERR] {r['canonical_id']:<30s} err={r.get('error')}")
    return 0 if report["errors"] == 0 else 1


def _print_doctor(report: dict[str, Any], as_json: bool) -> int:
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    print(f"Macro Sources Doctor (as_of={report['as_of_date']})")
    print("Adapters:")
    for a in report["adapters"]:
        state = "READY" if a["available"] else "NO_KEY"
        req = "key-required" if a["requires_api_key"] else "keyless"
        print(f"  - {a['provider_id']:<16s} [{state:<6s}] ({req})")
    print("Series:")
    for s in report["series"]:
        if s["latest_obs_date"] is None:
            badge = "MISS "
        elif s["is_stale"]:
            badge = "STALE"
        else:
            badge = "OK   "
        fb = " [FB]" if s["fallback_used"] else ""
        age = f"{s['age_days']}d" if s["age_days"] is not None else "n/a"
        val = f"{s['latest_value']}" if s["latest_value"] is not None else "NULL"
        print(
            f"  [{badge}] {s['canonical_id']:<30s} val={val:<14s} {s['unit']:<9s} "
            f"obs={str(s['latest_obs_date']):<10s} age={age:<5s} src={str(s['active_provider'])}{fb}"
        )
        if s["last_error"] and s["last_run_status"] == "error":
            print(f"          last_error: {s['last_error']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pluggable zero-fee macro/market series ingestor.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="List canonical series and provider fallback chains.")
    p_list.add_argument("--json", action="store_true")

    p_sync = sub.add_parser("sync", help="Serially sync catalog series into macro_series.sqlite.")
    p_sync.add_argument("series_ids", nargs="*", help="Optional subset of canonical series IDs.")
    p_sync.add_argument("--start", default="2016-01-01", help="Start observation date YYYY-MM-DD.")
    p_sync.add_argument("--no-raw", action="store_true", help="Skip archiving raw payloads.")
    p_sync.add_argument("--json", action="store_true")

    p_doc = sub.add_parser("doctor", help="Inspect adapter availability, fallbacks, and freshness.")
    p_doc.add_argument("--json", action="store_true")

    p_show = sub.add_parser("show", help="Query strict PoT series history.")
    p_show.add_argument("series_id", help="Canonical series ID.")
    p_show.add_argument("--as-of", default=None, help="Point-in-time date YYYY-MM-DD.")
    p_show.add_argument("--limit", type=int, default=12)
    p_show.add_argument("--json", action="store_true")

    p_imp = sub.add_parser("import", help="Import externally fetched raw JSON (e.g. pushed via SSH).")
    p_imp.add_argument("series_id", help="Canonical series ID.")
    p_imp.add_argument("--provider", default="eia_v2", choices=["eia_v2", "manual_json"])
    src_grp = p_imp.add_mutually_exclusive_group(required=True)
    src_grp.add_argument("--file", type=Path, help="Path to raw JSON file.")
    src_grp.add_argument("--stdin", action="store_true", help="Read raw JSON payload from stdin.")
    p_imp.add_argument("--no-raw", action="store_true", help="Skip archiving raw payload.")
    p_imp.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    config = load_config()

    if args.command == "list":
        return _print_list(args.json)
    if args.command == "sync":
        report = sync_series(
            config,
            series_ids=args.series_ids or None,
            start_date=args.start,
            save_raw=not args.no_raw,
        )
        return _print_sync(report, args.json)
    if args.command == "doctor":
        return _print_doctor(diagnose_sources(config), args.json)
    if args.command == "show":
        as_of_str = args.as_of[:10] if args.as_of else ResearchClock.live().as_of_date()
        rows = query_series_history(
            config, args.series_id, as_of_date=as_of_str, limit=max(1, args.limit)
        )
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
            return 0
        print(f"{args.series_id} (as_of={as_of_str}, rows={len(rows)})")
        for r in rows:
            print(
                f"  obs={r['obs_date']} vintage={r['vintage_date']} ({r['vintage_precision']:<9s}) "
                f"val={r['value']} {r['unit']} src={r['source_provider']}"
            )
        return 0
    if args.command == "import":
        raw_bytes = sys.stdin.buffer.read() if args.stdin else args.file.read_bytes()
        rep = import_raw_payload(
            config,
            canonical_id=args.series_id,
            provider_id=args.provider,
            raw_bytes=raw_bytes,
            save_raw=not args.no_raw,
        )
        if args.json:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        else:
            print(
                f"[OK ] Imported {rep['canonical_id']} via {rep['provider']}: "
                f"val={rep['latest_value']} {rep['unit']} @ {rep['latest_obs_date']} "
                f"(+{rep['rows_inserted']}/{rep['fetched_rows']} rows)"
            )
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
