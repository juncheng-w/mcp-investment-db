"""Immutable read-only forward snapshot storage & SHA-256 verification (L2, zero LLM)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig
from modules.core_store.manifest import atomic_write_text, file_lock
from modules.logic_vcs.clock import ClockProtocol, ensure_clock, format_utc_iso

from .models import (
    FORWARD_MILESTONE_MAX_CHARS,
    FORWARD_MILESTONE_PREFIX,
    SNAPSHOT_SCHEMA_VERSION,
    ForwardLedgerError,
    SnapshotIntegrityError,
)
from .sources import SNAPSHOT_SOURCES

_SNAPSHOT_ID_RE = re.compile(r"^fwd_[0-9]{8}_[a-z]+_(?!.*\.\.)[A-Za-z0-9._\-]+_[0-9a-f]{8}$")
_SHA8_RE = re.compile(r"^[0-9a-f]{8}$")
_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9._\-]+")
_FWD_MILESTONE_RE = re.compile(r"^fwd:([A-Za-z0-9._\-]+)@([0-9a-f]{8})$")


def resolve_snapshots_dir(config: AppConfig) -> Path:
    """Snapshots reside inside 04_owner_notes/_vcs/ to inherit ADR-011 L1 blind isolation."""
    return config.owner_notes_dir / "_vcs" / "forward_snapshots"


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _current_git_sha(project_root: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short=12", "HEAD"],
            cwd=str(project_root),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        out = proc.stdout.strip()
        return out if proc.returncode == 0 and out else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _safe_target_slug(target_id: str) -> str:
    bare = target_id.replace("Theme:", "")
    cleaned = _SAFE_SLUG_RE.sub("_", bare).strip("_") or "target"
    # Keep total milestone label ("fwd:" + snapshot_id + "@" + sha8) <= 80 chars.
    # Overhead: len("fwd:") [4] + len("fwd_YYYYMMDD_") [13] + len("ticker_") [7] + len("_12345678") [9] + len("@12345678") [9] = 42.
    return cleaned[:32]


def format_snapshot_milestone(as_of_date: str, snapshot_id: str, payload_sha256: str) -> dict[str, str]:
    """Build a valid logic_claims milestone entry linking a claim to an immutable snapshot."""
    label = f"{FORWARD_MILESTONE_PREFIX}{snapshot_id}@{payload_sha256[:8]}"
    if len(label) > FORWARD_MILESTONE_MAX_CHARS:
        raise ForwardLedgerError(
            f"Forward milestone label exceeds {FORWARD_MILESTONE_MAX_CHARS} chars: {len(label)}"
        )
    return {"date": as_of_date[:10], "label": label}


def parse_forward_milestone(label: str) -> tuple[str, str] | None:
    """Return (snapshot_id, sha8_prefix) if label matches `fwd:<snapshot_id>@<sha8>`, else None."""
    m = _FWD_MILESTONE_RE.fullmatch(str(label or "").strip())
    if m is None:
        return None
    return m.group(1), m.group(2)


def _compute_payload_hash(doc: dict[str, Any]) -> str:
    hashed_view = {k: v for k, v in doc.items() if k != "payload_sha256"}
    return _sha256_text(_canonical_json(hashed_view))


def _snapshot_path(snap_dir: Path, snapshot_id: str) -> Path:
    sid = str(snapshot_id or "").strip()
    if not _SNAPSHOT_ID_RE.fullmatch(sid):
        raise SnapshotIntegrityError(f"Invalid snapshot_id format: {sid!r}")
    return snap_dir / f"{sid}.json"


def create_prod_snapshot(
    config: AppConfig,
    scope: str,
    target_id: str,
    *,
    source_kind: str = "prod_state_v1",
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Capture and freeze an immutable read-only baseline snapshot under _vcs/forward_snapshots/."""
    clk = ensure_clock(clock)
    source = SNAPSHOT_SOURCES.get(source_kind)
    if source is None:
        raise ForwardLedgerError(
            f"Unknown snapshot source_kind={source_kind!r}; expected {sorted(SNAPSHOT_SOURCES)}"
        )
    snap_dir = resolve_snapshots_dir(config)
    # Hard guard: VIRTUAL clock may NEVER write snapshots into production data_dir.
    clk.assert_write_target_allowed(snap_dir, config.data_dir)

    captured = source.capture(config, scope, target_id, clk)
    norm_scope = str(captured["scope"])
    norm_target = str(captured["target_id"])
    as_of = str(captured["as_of_date"])[:10]
    state_payload = captured["state_payload"]
    input_sha256 = _sha256_text(_canonical_json(state_payload))
    short8 = input_sha256[:8]
    as_of_compact = as_of.replace("-", "")
    slug = _safe_target_slug(norm_target)
    snapshot_id = f"fwd_{as_of_compact}_{norm_scope}_{slug}_{short8}"

    doc: dict[str, Any] = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "snapshot_id": snapshot_id,
        "source_kind": source_kind,
        "scope": norm_scope,
        "target_id": norm_target,
        "as_of_date": as_of,
        "recorded_at": format_utc_iso(clk.wall_now_utc()),
        "code_git_sha": _current_git_sha(config.project_root),
        "input_sha256": input_sha256,
        "state_payload": state_payload,
    }
    payload_sha256 = _compute_payload_hash(doc)
    doc["payload_sha256"] = payload_sha256

    snap_dir.mkdir(parents=True, exist_ok=True)
    if snap_dir.is_symlink():
        raise SnapshotIntegrityError("Snapshot directory must not be a symlink")
    os.chmod(snap_dir, 0o750)
    snap_path = _snapshot_path(snap_dir, snapshot_id)
    if snap_path.resolve().parent != snap_dir.resolve():
        raise SnapshotIntegrityError(f"Snapshot path escapes directory: {snapshot_id}")
    lock_path = snap_dir / ".forward_snapshots.lock"
    with file_lock(lock_path):
        if snap_path.exists():
            # Same-day identical-state snapshot is idempotent; verify existing integrity first.
            existing = verify_snapshot(config, snapshot_id)
            if existing["input_sha256"] == input_sha256:
                return existing["snapshot"]
            raise SnapshotIntegrityError(f"Snapshot collision with different content: {snapshot_id}")
        atomic_write_text(snap_path, json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        os.chmod(snap_path, stat.S_IRUSR | stat.S_IRGRP)

        index_path = snap_dir / "index.jsonl"
        if index_path.is_symlink():
            raise SnapshotIntegrityError("Snapshot index.jsonl must not be a symlink")
        index_entry = {
            "snapshot_id": snapshot_id,
            "payload_sha256": payload_sha256,
            "input_sha256": input_sha256,
            "source_kind": source_kind,
            "scope": norm_scope,
            "target_id": norm_target,
            "as_of_date": as_of,
            "recorded_at": doc["recorded_at"],
            "code_git_sha": doc["code_git_sha"],
        }
        with index_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(index_entry, ensure_ascii=False, sort_keys=True) + "\n")
        os.chmod(index_path, 0o640)
    return doc


def load_snapshot(config: AppConfig, snapshot_id: str) -> dict[str, Any]:
    snap_dir = resolve_snapshots_dir(config)
    if snap_dir.is_symlink():
        raise SnapshotIntegrityError("Snapshot directory must not be a symlink")
    snap_path = _snapshot_path(snap_dir, snapshot_id)
    if snap_path.is_symlink() or not snap_path.is_file() or snap_path.resolve().parent != snap_dir.resolve():
        raise SnapshotIntegrityError(f"Snapshot not found: {snapshot_id}")
    try:
        doc = json.loads(snap_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SnapshotIntegrityError(f"Corrupt snapshot JSON {snapshot_id}: {exc}") from exc
    if not isinstance(doc, dict):
        raise SnapshotIntegrityError(f"Snapshot root must be a JSON object: {snapshot_id}")
    return doc


def verify_snapshot(
    config: AppConfig,
    snapshot_id: str,
    *,
    expected_sha8: str | None = None,
) -> dict[str, Any]:
    """Verify snapshot existence, internal payload_sha256, and optional milestone sha8 prefix."""
    doc = load_snapshot(config, snapshot_id)
    if str(doc.get("snapshot_id") or "") != snapshot_id:
        raise SnapshotIntegrityError(
            f"Snapshot ID mismatch: file={snapshot_id!r} body={doc.get('snapshot_id')!r}"
        )
    stored_sha = str(doc.get("payload_sha256") or "")
    computed_sha = _compute_payload_hash(doc)
    if not stored_sha or stored_sha != computed_sha:
        raise SnapshotIntegrityError(
            f"Snapshot {snapshot_id} tampered: stored={stored_sha[:12]} computed={computed_sha[:12]}"
        )
    if expected_sha8 is not None:
        exp = str(expected_sha8)
        if not _SHA8_RE.fullmatch(exp) or not stored_sha.startswith(exp):
            raise SnapshotIntegrityError(
                f"Snapshot {snapshot_id} hash prefix mismatch: expected={exp!r} got={stored_sha[:8]}"
            )
    return {
        "ok": True,
        "snapshot_id": snapshot_id,
        "payload_sha256": stored_sha,
        "input_sha256": str(doc.get("input_sha256") or ""),
        "snapshot": doc,
    }
