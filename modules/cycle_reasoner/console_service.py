"""Read-only console service for browsing runs/cycle_eval_* dual-track reports (RFC-010, L1).

Strict guarantees:
  - Pure read-only (never modifies SQLite or runs/).
  - Validates run_id against `^cycle_eval_[0-9_]+$` and rejects symlinks / traversal.
  - Recursively strips server absolute paths and never exposes mapping.json contents.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig

_CYCLE_RUN_RE = re.compile(r"^cycle_eval_[0-9_]+$")
_ABS_PATH_RE = re.compile(r"(?:/[A-Za-z0-9_.\-]+){2,}")
_PATH_KEYS: frozenset[str] = frozenset({"run_dir", "output_dir", "intel_db", "metrics_db", "mapping_path"})


def _sanitize(obj: Any) -> Any:
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            key = str(k)
            if key in _PATH_KEYS:
                continue
            out[key] = _sanitize(v)
        return out
    if isinstance(obj, list):
        return [_sanitize(x) for x in obj]
    if isinstance(obj, str):
        if obj.startswith("/") and len(Path(obj).parts) >= 3:
            return Path(obj).name
        return _ABS_PATH_RE.sub("<path>", obj)
    return obj


def list_cycle_eval_runs(config: AppConfig) -> list[dict[str, Any]]:
    """List validated cycle_eval_* directories under config.runs_dir (zero absolute paths)."""
    runs_dir = config.runs_dir.resolve()
    if not runs_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for entry in sorted(runs_dir.iterdir(), reverse=True):
        if entry.is_symlink() or not entry.is_dir() or not _CYCLE_RUN_RE.fullmatch(entry.name):
            continue
        sum_path = entry / "summary.json"
        if not sum_path.is_file() or sum_path.is_symlink():
            continue
        try:
            raw = json.loads(sum_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(raw, dict):
            continue
        with_ai = bool(raw.get("with_ai", False))
        eval_mode = str(raw.get("eval_mode") or ("llm_refinement" if with_ai else "plumbing_check_0llm"))
        baseline_anchored = bool(raw.get("baseline_anchored", eval_mode != "llm_independent_blind"))
        spearman_interp = str(
            raw.get("spearman_interpretation") or "deterministic_composite_score_identity"
        )
        agrees = [
            float(cp["verdict_tier_agreement"])
            for cp in (raw.get("checkpoints") or [])
            if isinstance(cp, dict) and cp.get("verdict_tier_agreement") is not None
        ]
        avg_tier_agree = (
            raw.get("avg_tier_agreement")
            if raw.get("avg_tier_agreement") is not None
            else (round(sum(agrees) / len(agrees), 4) if agrees else None)
        )
        out.append({
            "run_id": entry.name,
            "generated_at": raw.get("generated_at"),
            "with_ai": with_ai,
            "eval_mode": eval_mode,
            "baseline_anchored": baseline_anchored,
            "spearman_interpretation": spearman_interp,
            "avg_tier_agreement": avg_tier_agree,
            "prod_data_untouched": bool(raw.get("prod_data_untouched", False)),
            "leak_count": int(raw.get("leak_count") or 0),
            "restraint_passed": raw.get("restraint_passed"),
            "restraint_total": raw.get("restraint_total"),
            "avg_top5_overlap": raw.get("avg_top5_overlap"),
            "avg_spearman": raw.get("avg_spearman"),
            "checkpoint_count": len(raw.get("checkpoints") or []),
            "has_markdown": (entry / "report.md").is_file() and not (entry / "report.md").is_symlink(),
        })
    return out


def get_cycle_eval_detail(config: AppConfig, run_id: str) -> dict[str, Any]:
    """Return sanitized summary.json + report.md for a validated cycle_eval_* run_id."""
    rid = str(run_id or "").strip()
    if not _CYCLE_RUN_RE.fullmatch(rid):
        raise ValueError("Invalid cycle_eval run_id")
    runs_dir = config.runs_dir.resolve()
    entry = runs_dir / rid
    if entry.is_symlink() or not entry.is_dir() or entry.resolve().parent != runs_dir:
        raise FileNotFoundError(f"cycle_eval run not found: {rid}")
    sum_path = entry / "summary.json"
    if not sum_path.is_file() or sum_path.is_symlink():
        raise FileNotFoundError(f"summary.json missing for {rid}")
    raw = json.loads(sum_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"summary.json must be a JSON object for {rid}")
    md_path = entry / "report.md"
    md_text = ""
    if md_path.is_file() and not md_path.is_symlink():
        md_text = _ABS_PATH_RE.sub("<path>", md_path.read_text(encoding="utf-8"))
    return {
        "run_id": rid,
        "summary": _sanitize(raw),
        "markdown": md_text,
    }
