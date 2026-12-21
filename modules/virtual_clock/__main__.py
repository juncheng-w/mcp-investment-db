"""CLI entrypoint for isolated virtual-clock sandbox simulations (RFC-002).

Example:
  python3 -m modules.virtual_clock simulate --as-of 2026-01-15 --tickers V MU --cleanup
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from modules.core_store import load_config, validate_ticker

from .network_gate import VirtualClockNetworkBlockedError
from .pit_reader import (
    _open_ro_sqlite,
    read_events_pit,
    read_financial_periods_pit,
    read_insider_trades_pit,
    read_latest_price_pit,
)
from .sandbox import cleanup_old_sandboxes, create_virtual_session


def _fingerprint_prod_data(data_dir: Path) -> dict[str, tuple[int, int]]:
    """Capture lightweight (size, mtime_ns) snapshot to assert zero prod mutation.

    Excludes ephemeral SQLite read-mark sidecars (*.sqlite-shm and 0-byte *.sqlite-wal)
    created by SQLite when opening WAL-mode databases read-only via mode=ro.
    """
    snap: dict[str, tuple[int, int]] = {}
    if not data_dir.is_dir():
        return snap
    for path in sorted(data_dir.rglob("*")):
        if not path.is_file():
            continue
        if path.name.endswith(".sqlite-shm"):
            continue
        try:
            st = path.stat()
            if path.name.endswith(".sqlite-wal") and st.st_size == 0:
                continue
            snap[str(path.relative_to(data_dir))] = (st.st_size, st.st_mtime_ns)
        except OSError:
            continue
    return snap


def _digest_fingerprint(fp: dict[str, tuple[int, int]]) -> str:
    payload = json.dumps(fp, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def run_simulation_cli(args: argparse.Namespace) -> dict[str, Any]:
    cfg = load_config(project_root=Path(args.project_root) if args.project_root else None)
    tickers = [validate_ticker(t) for t in (args.tickers or [])]
    if not tickers and cfg.metrics_db_path.is_file():
        conn = _open_ro_sqlite(cfg.metrics_db_path)
        if conn is not None:
            try:
                tickers = [str(r[0]) for r in conn.execute("SELECT ticker FROM companies ORDER BY ticker LIMIT 5").fetchall()]
            finally:
                conn.close()

    before_sha = _digest_fingerprint(_fingerprint_prod_data(cfg.data_dir))
    session = create_virtual_session(
        cfg,
        args.as_of,
        session_id=args.session_id,
        tickers=tickers or None,
    )
    sb_cfg = session.build_sandbox_config()
    network_gate_verified = False
    try:
        try:
            session.clock.assert_live_network_allowed("simulation_probe")
        except VirtualClockNetworkBlockedError:
            network_gate_verified = True

        ticker_reports: list[dict[str, Any]] = []
        for t in tickers:
            if args.inject_title:
                session.inject_synthetic_event(
                    t,
                    title=args.inject_title,
                    summary=args.inject_summary or "CLI synthetic simulation event",
                )
            fin = read_financial_periods_pit(sb_cfg, t, clock=session.clock, limit=3)
            ins = read_insider_trades_pit(sb_cfg, t, clock=session.clock, limit=3)
            price, price_date = read_latest_price_pit(sb_cfg, t, clock=session.clock)
            ev = read_events_pit(sb_cfg, t, clock=session.clock)
            ticker_reports.append(
                {
                    "ticker": t,
                    "visible_financial_periods": len(fin["rows"]),
                    "excluded_future_filed": fin["excluded_future_filed"],
                    "excluded_missing_filing_date": fin["excluded_missing_filing_date"],
                    "latest_visible_filing_date": fin["rows"][0]["filing_date"] if fin["rows"] else None,
                    "visible_insider_trades": len(ins["rows"]),
                    "latest_price": price,
                    "latest_price_date": price_date,
                    "visible_events": len(ev["events"]),
                    "excluded_future_events": ev["excluded_future_events"],
                }
            )

        if args.keep_latest is not None:
            cleanup_old_sandboxes(cfg, keep_latest=args.keep_latest)

        after_sha = _digest_fingerprint(_fingerprint_prod_data(cfg.data_dir))
        result: dict[str, Any] = {
            "status": "ok",
            "mode": session.clock.mode,
            "sandbox_id": session.session_id,
            "as_of": session.clock.as_of_date(),
            "network_gate_verified": network_gate_verified,
            "prod_data_untouched": before_sha == after_sha,
            "cleaned_up": bool(args.cleanup),
            "sandbox_dir": None if args.cleanup else str(session.sandbox_dir),
            "tickers": ticker_reports,
        }
    finally:
        if args.cleanup:
            session.cleanup()
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m modules.virtual_clock",
        description="L0 virtual-clock sandbox simulation CLI (RFC-002)",
    )
    parser.add_argument("--project-root", default=None, help="Optional repository root override")
    sub = parser.add_subparsers(dest="command", required=True)
    sim = sub.add_parser("simulate", help="Run an isolated PoT simulation (past or future)")
    sim.add_argument("--as-of", required=True, help="Virtual date YYYY-MM-DD or ISO-8601 UTC")
    sim.add_argument("--tickers", nargs="*", default=[], help="Tickers to inspect")
    sim.add_argument("--session-id", default=None, help="Optional sandbox session ID")
    sim.add_argument("--inject-title", default=None, help="Optional synthetic_sim event title")
    sim.add_argument("--inject-summary", default=None, help="Optional synthetic_sim event summary")
    sim.add_argument("--cleanup", action="store_true", help="Remove sandbox directory after run")
    sim.add_argument("--keep-latest", type=int, default=None, help="Prune older sandboxes keeping N")
    parsed = parser.parse_args(argv)
    if parsed.command == "simulate":
        out = run_simulation_cli(parsed)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if (out["network_gate_verified"] and out["prod_data_untouched"]) else 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
