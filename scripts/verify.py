#!/usr/bin/env python3
"""V2.0 Automated Engineering Governance Gate CLI & compatibility facade.

Delegates all checks to focused submodules under scripts/gates/:
  1. architecture_isolation — L0/L1/clock/L2 dual-track AST isolation
  2. contract_sync          — archetypes, tracking tiers, and logic_vcs/claims SSOT sync
  3. locked_zones           — locked-zone guard requiring Approved/In Progress RFC + path binding
  4. file_bloat             — anti-bloat guard (.py & .js; new >800L hard-fails by default)
  5. governance_docs        — required docs, byte ceilings, BOARD placeholders, lock-list sync
  6. unit_tests             — auto-discovered modules/*/tests, scripts/tests, and root tests/
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.gates import (  # noqa: E402,F401
    BOARD_MAX_BYTES,
    DECISIONS_MAX_BYTES,
    DEFAULT_MAX_GROWTH,
    DEFAULT_MAX_LINES,
    INTENT_MAX_BYTES,
    LOCKED_PREFIXES,
    REQUIRED_GOVERNANCE_FILES,
    CheckResult,
    _validate_rfc_approval,
    check_architecture_isolation,
    check_contract_sync,
    check_file_bloat,
    check_governance_docs,
    check_l2_dual_track_isolation,
    check_locked_zones,
    parse_architecture_locked_modules,
    run_unit_tests,
)


def run_all_checks(
    root: Path,
    *,
    fast: bool = False,
    allow_locked_rfc: str | None = None,
    base_ref: str | None = None,
    strict_size: bool = False,
) -> list[CheckResult]:
    results = [
        check_architecture_isolation(root),
        check_contract_sync(root),
        check_locked_zones(root, allow_locked_rfc=allow_locked_rfc, base_ref=base_ref),
        check_file_bloat(root, base_ref=base_ref, strict=strict_size),
        check_governance_docs(root),
    ]
    if not fast:
        results.append(run_unit_tests(root))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run V2.0 automated engineering governance gates.")
    parser.add_argument(
        "--root", type=Path, default=_REPO_ROOT, help="Repository root path."
    )
    parser.add_argument("--fast", action="store_true", help="Run static gates only (skip unit tests).")
    parser.add_argument(
        "--allow-locked-rfc",
        default=None,
        help="Approved/In Progress RFC ID authorizing locked-zone edits (e.g. RFC-006).",
    )
    parser.add_argument("--base", default=None, help="Optional git base ref for diff checks (e.g. main).")
    parser.add_argument(
        "--strict-size",
        action="store_true",
        help="Fail on >30L net growth in existing legacy >800L files (new >800L always fails).",
    )
    parser.add_argument("--json", action="store_true", help="Emit structured JSON report.")
    args = parser.parse_args(argv)

    root = args.root.resolve()
    results = run_all_checks(
        root,
        fast=args.fast,
        allow_locked_rfc=args.allow_locked_rfc,
        base_ref=args.base,
        strict_size=args.strict_size,
    )
    overall_ok = all(r.passed for r in results)

    if args.json:
        payload = {
            "passed": overall_ok,
            "checks": [
                {
                    "name": r.name,
                    "passed": r.passed,
                    "summary": r.summary,
                    "errors": r.errors,
                    "warnings": r.warnings,
                    "details": r.details,
                }
                for r in results
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print("=== V2.0 Engineering Governance Gate (scripts/verify.py) ===")
        for r in results:
            badge = "OK  " if r.passed else "FAIL"
            print(f"[{badge}] {r.name}: {r.summary}")
            for w in r.warnings:
                print(f"       WARN: {w}")
            for e in r.errors:
                for line in e.splitlines():
                    print(f"       ERR : {line}")
        print(f"=== Overall: {'PASS' if overall_ok else 'FAIL'} ===")

    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
