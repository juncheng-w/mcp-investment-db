"""CLI entrypoint for modules.logic_vcs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from modules.core_store import load_config

from .export import export_backtest_dataset
from .genesis import get_workspace_status, import_genesis, sync_manual_edits
from .queries import diff_commits, get_commit_log, time_travel
from .store import create_tag, verify_chain
from .vocab import DEFAULT_BRANCH, LogicVcsError


def _emit(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Git-like Logic Version Control CLI (RFC-001).")
    parser.add_argument("--db-path", type=Path, default=None, help="Optional override path for logic_vcs.sqlite.")
    parser.add_argument("--branch", default=DEFAULT_BRANCH, help="Target branch (default: main).")
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Show untracked/modified manual edits in 04_owner_notes/.")
    p_status.add_argument("--scope", default=None)
    p_status.add_argument("--target-id", default=None)

    p_sync = sub.add_parser("sync", help="Preview (default) or commit manual edits.")
    p_sync.add_argument("--apply", action="store_true", help="Commit detected edits instead of dry-run.")
    p_sync.add_argument("--scope", default=None)
    p_sync.add_argument("--target-id", default=None)
    p_sync.add_argument("-m", "--message", default=None)

    p_log = sub.add_parser("log", help="List commit history.")
    p_log.add_argument("--scope", default=None)
    p_log.add_argument("--target-id", default=None)
    p_log.add_argument("--limit", type=int, default=20)
    p_log.add_argument("--exclude-backfilled", action="store_true")

    p_diff = sub.add_parser("diff", help="Diff two commits.")
    p_diff.add_argument("commit_a")
    p_diff.add_argument("commit_b")

    p_tt = sub.add_parser("time-travel", help="Reconstruct Point-in-Time logic state as of date.")
    p_tt.add_argument("--as-of", required=True, help="YYYY-MM-DD")
    p_tt.add_argument("--scope", default=None)
    p_tt.add_argument("--target-id", default=None)
    p_tt.add_argument("--include-content", action="store_true")

    p_tag = sub.add_parser("tag", help="Create a single-target or global milestone snapshot tag.")
    p_tag.add_argument("tag_name")
    p_tag.add_argument("--scope", default=None)
    p_tag.add_argument("--target-id", default=None)
    p_tag.add_argument("--commit-id", default=None)
    p_tag.add_argument("--note", default=None)

    sub.add_parser("verify", help="Verify SQLite integrity, blob hashes, and commit DAG.")
    sub.add_parser("import-genesis", help="Idempotently import _history/ snapshots and live notes.")

    p_exp = sub.add_parser("export-backtest", help="Export deterministic backtest wide table.")
    p_exp.add_argument("--format", dest="fmt", choices=("jsonl", "csv"), default="jsonl")
    p_exp.add_argument("--out", required=True, type=Path)
    p_exp.add_argument("--exclude-backfilled", action="store_true")

    args = parser.parse_args(argv)
    config = load_config()
    try:
        if args.command == "status":
            _emit(get_workspace_status(config, scope=args.scope, target_id=args.target_id, branch=args.branch, db_path=args.db_path))
        elif args.command == "sync":
            _emit(sync_manual_edits(config, dry_run=not args.apply, commit_message=args.message, scope=args.scope, target_id=args.target_id, branch=args.branch, db_path=args.db_path))
        elif args.command == "log":
            _emit(get_commit_log(config, scope=args.scope, target_id=args.target_id, branch=args.branch, limit=args.limit, include_backfilled=not args.exclude_backfilled, db_path=args.db_path))
        elif args.command == "diff":
            _emit(diff_commits(config, args.commit_a, args.commit_b, db_path=args.db_path))
        elif args.command == "time-travel":
            _emit(time_travel(config, as_of=args.as_of, scope=args.scope, target_id=args.target_id, branch=args.branch, include_content=args.include_content, db_path=args.db_path))
        elif args.command == "tag":
            _emit(create_tag(config, tag_name=args.tag_name, scope=args.scope, target_id=args.target_id, commit_id=args.commit_id, note=args.note, branch=args.branch, db_path=args.db_path))
        elif args.command == "verify":
            report = verify_chain(config, db_path=args.db_path)
            _emit(report)
            return 0 if report["ok"] else 1
        elif args.command == "import-genesis":
            _emit(import_genesis(config, branch=args.branch, db_path=args.db_path))
        elif args.command == "export-backtest":
            _emit(export_backtest_dataset(config, output_path=args.out, fmt=args.fmt, include_backfilled=not args.exclude_backfilled, branch=args.branch, db_path=args.db_path))
    except LogicVcsError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
