"""Atomic, locked, versioned storage for Live Cards under 04_owner_notes/_live_cards/ (L2).

Enforces:
  - File permissions: directories 0o750, JSON files 0o600.
  - Exclusive file_lock + atomic_write_text on all mutations.
  - Immutable history snapshots before every overwrite; one-click rollback.
  - Strict VIRTUAL clock write guard (never pollutes live cards during simulations).
  - Two-stage proposal lifecycle for external AI mutations (propose -> Owner confirm -> commit).
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import timezone
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, atomic_write_text, file_lock
from modules.logic_vcs import ClockProtocol, ensure_clock, format_utc_iso

from .models import LiveCardError, LiveCardNotFoundError, validate_card_spec

_SAFE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,80}$")
_SNAP_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}_\d{8}_\d{6}_[a-z0-9_-]+\.json$")


def cards_root_dir(config: AppConfig) -> Path:
    return config.owner_notes_dir / "_live_cards"


def _dirs(config: AppConfig) -> dict[str, Path]:
    root = cards_root_dir(config)
    return {
        "root": root,
        "cards": root / "cards",
        "history": root / "history",
        "proposals": root / "_proposals",
        "runtime": root / "_runtime",
        "lock": root / ".cards.lock",
    }


def _ensure_dirs(config: AppConfig) -> dict[str, Path]:
    d = _dirs(config)
    for key in ("root", "cards", "history", "proposals", "runtime"):
        d[key].mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(d[key], 0o750)
        except OSError:
            pass
    return d


def _assert_live_clock(clock: ClockProtocol | None) -> ClockProtocol:
    clk = ensure_clock(clock)
    mode = str(getattr(clk, "mode", "live")).strip().lower()
    if mode != "live" or bool(getattr(clk, "is_virtual", False)):
        raise LiveCardError(
            f"Refusing to mutate production _live_cards/ under non-live clock mode={mode!r}"
        )
    return clk


def _write_json_600(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LiveCardError(f"Failed reading {path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise LiveCardError(f"Expected JSON object in {path.name}")
    return data


def _safe_card_path(cards_dir: Path, card_id: str) -> Path:
    cid = str(card_id or "").strip()
    if not _SAFE_ID_RE.fullmatch(cid) or ".." in cid:
        raise LiveCardError(f"Invalid card_id: {card_id!r}")
    return cards_dir / f"{cid}.json"


def _ts_compact(clk: ClockProtocol) -> str:
    return clk.wall_now_utc().astimezone(timezone.utc).strftime("%Y%m%d_%H%M%S")


def _snapshot_existing(history_dir: Path, card_path: Path, card_id: str, clk: ClockProtocol, source: str) -> str | None:
    if not card_path.is_file():
        return None
    safe_src = re.sub(r"[^a-z0-9_-]", "", source.lower())[:16] or "edit"
    snap_name = f"{card_id}_{_ts_compact(clk)}_{safe_src}.json"
    snap_path = history_dir / snap_name
    counter = 1
    while snap_path.exists():
        snap_name = f"{card_id}_{_ts_compact(clk)}_{safe_src}_{counter}.json"
        snap_path = history_dir / snap_name
        counter += 1
    _write_json_600(snap_path, _read_json(card_path))
    return snap_name


def list_cards(
    config: AppConfig,
    *,
    status: str | None = None,
    card_kind: str | None = None,
) -> list[dict[str, Any]]:
    d = _dirs(config)
    if not d["cards"].is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(d["cards"].glob("*.json")):
        if p.is_symlink():
            continue
        card = _read_json(p)
        if status and str(card.get("status") or "").lower() != status.strip().lower():
            continue
        if card_kind and str(card.get("card_kind") or "").lower() != card_kind.strip().lower():
            continue
        out.append(card)
    out.sort(key=lambda c: str(c.get("updated_at") or ""), reverse=True)
    return out


def get_card(config: AppConfig, card_id: str) -> dict[str, Any]:
    d = _dirs(config)
    path = _safe_card_path(d["cards"], card_id)
    if path.is_symlink() or not path.is_file():
        raise LiveCardNotFoundError(f"Card not found: {card_id}")
    return _read_json(path)


def save_card_direct(
    config: AppConfig,
    spec_raw: dict[str, Any],
    *,
    updated_by: str = "owner_webui",
    expected_revision: int | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Direct save for human Owner web UI / CLI (implicit confirm + snapshot backup)."""
    clk = _assert_live_clock(clock)
    spec = validate_card_spec(spec_raw)
    cid = spec["card_id"]
    now_iso = format_utc_iso(clk.wall_now_utc())
    d = _ensure_dirs(config)
    with file_lock(d["lock"]):
        cpath = _safe_card_path(d["cards"], cid)
        existing = _read_json(cpath) if cpath.is_file() else None
        if existing is not None:
            cur_rev = int(existing.get("revision") or 0)
            if expected_revision is not None and int(expected_revision) != cur_rev:
                raise LiveCardError(
                    f"Revision conflict for {cid}: expected {expected_revision}, current {cur_rev}"
                )
            _snapshot_existing(d["history"], cpath, cid, clk, updated_by)
            spec["revision"] = cur_rev + 1
            spec["created_at"] = str(existing.get("created_at") or now_iso)
        else:
            spec["revision"] = 1
            spec["created_at"] = now_iso
        spec["updated_at"] = now_iso
        spec["updated_by"] = updated_by
        _write_json_600(cpath, spec)
    return spec


def list_card_history(config: AppConfig, card_id: str) -> list[dict[str, Any]]:
    d = _dirs(config)
    cid = str(card_id or "").strip()
    if not _SAFE_ID_RE.fullmatch(cid) or not d["history"].is_dir():
        return []
    prefix = f"{cid}_"
    items: list[dict[str, Any]] = []
    for p in sorted(d["history"].glob(f"{prefix}*.json"), reverse=True):
        if not p.name.startswith(prefix):
            continue
        # Guard against prefix collision (e.g. card 'foo' vs 'foo_bar')
        rest = p.name[len(prefix):]
        if not re.match(r"^\d{8}_\d{6}_", rest):
            continue
        snap = _read_json(p)
        items.append({
            "snapshot_name": p.name,
            "revision": snap.get("revision"),
            "updated_at": snap.get("updated_at"),
            "updated_by": snap.get("updated_by"),
            "status": snap.get("status"),
        })
    return items


def rollback_card(
    config: AppConfig,
    card_id: str,
    snapshot_name: str,
    *,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    clk = _assert_live_clock(clock)
    cid = str(card_id or "").strip()
    sname = str(snapshot_name or "").strip()
    if not _SAFE_ID_RE.fullmatch(cid) or not _SNAP_NAME_RE.fullmatch(sname):
        raise LiveCardError("Invalid card_id or snapshot_name")
    prefix = f"{cid}_"
    if not sname.startswith(prefix) or not re.match(r"^\d{8}_\d{6}_", sname[len(prefix):]):
        raise LiveCardError("Snapshot does not belong to requested card_id")
    d = _ensure_dirs(config)
    spath = d["history"] / sname
    if spath.is_symlink() or not spath.is_file():
        raise LiveCardNotFoundError(f"Snapshot not found: {sname}")
    snap_spec = validate_card_spec(_read_json(spath))
    if snap_spec["card_id"] != cid:
        raise LiveCardError("Snapshot card_id mismatch; refusing cross-card overwrite")
    return save_card_direct(config, snap_spec, updated_by="rollback", clock=clk)


def archive_card(
    config: AppConfig,
    card_id: str,
    *,
    updated_by: str = "owner_webui",
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    clk = _assert_live_clock(clock)
    cur = get_card(config, card_id)
    cur["status"] = "archived"
    return save_card_direct(config, cur, updated_by=updated_by, clock=clk)


def propose_card(
    config: AppConfig,
    spec_raw: dict[str, Any],
    *,
    reason_summary: str = "",
    source_channel: str = "mcp_propose",
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Stage a validated Live Card proposal (never touches active cards/)."""
    clk = _assert_live_clock(clock)
    spec = validate_card_spec(spec_raw)
    cid = spec["card_id"]
    now_iso = format_utc_iso(clk.wall_now_utc())
    d = _ensure_dirs(config)
    with file_lock(d["lock"]):
        cpath = _safe_card_path(d["cards"], cid)
        is_update = cpath.is_file()
        existing = _read_json(cpath) if is_update else None
        pid = f"lc_{_ts_compact(clk)}_{uuid.uuid4().hex[:6]}"
        proposal = {
            "proposal_id": pid,
            "card_id": cid,
            "action": "update" if is_update else "create",
            "base_revision": int(existing.get("revision") or 0) if existing else 0,
            "reason_summary": str(reason_summary or "").strip()[:320],
            "source_channel": source_channel,
            "created_at": now_iso,
            "status": "pending",
            "spec": spec,
        }
        _write_json_600(d["proposals"] / f"{pid}.json", proposal)
    return proposal


def list_proposals(config: AppConfig, *, status: str | None = "pending") -> list[dict[str, Any]]:
    d = _dirs(config)
    if not d["proposals"].is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(d["proposals"].glob("*.json"), reverse=True):
        if p.is_symlink():
            continue
        item = _read_json(p)
        if status and str(item.get("status") or "").lower() != status.strip().lower():
            continue
        out.append(item)
    return out


def get_proposal(config: AppConfig, proposal_id: str) -> dict[str, Any]:
    pid = str(proposal_id or "").strip()
    if not _SAFE_ID_RE.fullmatch(pid):
        raise LiveCardError(f"Invalid proposal_id: {proposal_id!r}")
    path = _dirs(config)["proposals"] / f"{pid}.json"
    if path.is_symlink() or not path.is_file():
        raise LiveCardNotFoundError(f"Proposal not found: {proposal_id}")
    return _read_json(path)


def discard_proposal(
    config: AppConfig,
    proposal_id: str,
    *,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    clk = _assert_live_clock(clock)
    d = _ensure_dirs(config)
    with file_lock(d["lock"]):
        prop = get_proposal(config, proposal_id)
        if prop.get("status") != "pending":
            raise LiveCardError(f"Proposal {proposal_id} is not pending (status={prop.get('status')})")
        prop["status"] = "discarded"
        prop["resolved_at"] = format_utc_iso(clk.wall_now_utc())
        _write_json_600(d["proposals"] / f"{proposal_id}.json", prop)
    return prop


def commit_proposal(
    config: AppConfig,
    proposal_id: str,
    *,
    owner_confirmed: bool = False,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Commit a pending external proposal ONLY when owner_confirmed=True."""
    if not owner_confirmed:
        raise LiveCardError("owner_confirmed=True is required to commit a Live Card proposal")
    clk = _assert_live_clock(clock)
    d = _ensure_dirs(config)
    with file_lock(d["lock"]):
        prop = get_proposal(config, proposal_id)
        if prop.get("status") != "pending":
            raise LiveCardError(f"Proposal {proposal_id} is not pending (status={prop.get('status')})")
        spec = validate_card_spec(prop["spec"])
        cid = spec["card_id"]
        cpath = _safe_card_path(d["cards"], cid)
        existing = _read_json(cpath) if cpath.is_file() else None
        cur_rev = int(existing.get("revision") or 0) if existing is not None else 0
        base_rev = int(prop.get("base_revision") or 0)
        if base_rev != cur_rev:
            raise LiveCardError(
                f"Stale proposal {proposal_id} for {cid}: base_revision={base_rev}, current={cur_rev}"
            )
        now_iso = format_utc_iso(clk.wall_now_utc())
        if existing is not None:
            _snapshot_existing(d["history"], cpath, cid, clk, "mcp_commit")
            spec["revision"] = cur_rev + 1
            spec["created_at"] = str(existing.get("created_at") or now_iso)
        else:
            spec["revision"] = 1
            spec["created_at"] = now_iso
        spec["updated_at"] = now_iso
        spec["updated_by"] = "mcp_commit"
        _write_json_600(cpath, spec)
        prop["status"] = "committed"
        prop["resolved_at"] = now_iso
        prop["committed_revision"] = spec["revision"]
        _write_json_600(d["proposals"] / f"{proposal_id}.json", prop)
    return spec


def load_runtime_state(config: AppConfig, card_id: str) -> dict[str, Any] | None:
    d = _dirs(config)
    path = _safe_card_path(d["runtime"], f"{card_id}_state")
    if path.is_symlink() or not path.is_file():
        return None
    return _read_json(path)


def save_runtime_state(
    config: AppConfig,
    card_id: str,
    state: dict[str, Any],
    *,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    _assert_live_clock(clock)
    d = _ensure_dirs(config)
    with file_lock(d["lock"]):
        path = _safe_card_path(d["runtime"], f"{card_id}_state")
        _write_json_600(path, state)
    return state
