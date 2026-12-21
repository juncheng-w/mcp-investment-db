"""Workspace discovery, manual-edit status/sync, and idempotent genesis import."""

from __future__ import annotations

import difflib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, validate_ticker

from .clock import ClockProtocol, ensure_clock, format_utc_iso, parse_iso_utc
from .context_capture import capture_context_snapshot, extract_note_metadata
from .queries import get_head_commit, scope_order_map
from .schema import get_vcs_connection, init_vcs_db, resolve_vcs_db_path
from .store import compute_blob_hash, normalize_markdown, record_commit
from .vocab import (
    DEFAULT_BRANCH,
    MACRO_TARGET_ID,
    LogicVcsError,
    load_vocab,
    normalize_scope_target,
    validate_branch,
)

_MACRO_HIST_RE = re.compile(r"^MACRO_MARKET_(\d{8}_\d{6})_([a-f0-9]+|pre_rollback)\.md$")
_THEME_HIST_RE = re.compile(r"^THEME_([A-Za-z0-9_-]+)_(\d{8}_\d{6})_([a-f0-9]+|pre_rollback)\.md$")
_TICKER_HIST_RE = re.compile(r"^([A-Z0-9][A-Z0-9.\-]{0,15})_(\d{8}_\d{6})_([a-f0-9]+|pre_rollback)\.md$")
_EMBEDDED_DATE_RE = re.compile(r"\*\*`(\d{4}-\d{2}-\d{2})`")


def discover_workspace_notes(config: AppConfig) -> list[dict[str, Any]]:
    """Discover active Markdown notes across macro, theme, and ticker layers."""
    notes: list[dict[str, Any]] = []
    root = config.owner_notes_dir
    if not root.is_dir():
        return notes

    macro_path = root / "_macro" / "MARKET.md"
    if macro_path.is_file():
        notes.append({"scope": "macro", "target_id": MACRO_TARGET_ID, "path": macro_path})

    themes_dir = root / "_themes"
    if themes_dir.is_dir():
        for p in sorted(themes_dir.glob("*.md")):
            if p.name.startswith(("_", ".")):
                continue
            try:
                ns, nt = normalize_scope_target("theme", p.stem)
            except LogicVcsError:
                continue
            notes.append({"scope": ns, "target_id": nt, "path": p})

    for p in sorted(root.glob("*.md")):
        if p.name.startswith(("_", ".")):
            continue
        try:
            nt = validate_ticker(p.stem)
        except ValueError:
            continue
        notes.append({"scope": "ticker", "target_id": nt, "path": p})

    s_order = scope_order_map(load_vocab(config))
    notes.sort(key=lambda item: (s_order.get(item["scope"], 9), item["target_id"]))
    return notes


def _parse_history_filename(name: str) -> tuple[str, str, datetime, str] | None:
    """Return (scope, target_id, file_utc_dt, suffix) or None if unrecognized."""
    m = _MACRO_HIST_RE.fullmatch(name)
    if m:
        dt = datetime.strptime(m.group(1), "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc)
        return "macro", MACRO_TARGET_ID, dt, m.group(2)

    m = _THEME_HIST_RE.fullmatch(name)
    if m:
        dt = datetime.strptime(m.group(2), "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc)
        _, nt = normalize_scope_target("theme", m.group(1))
        return "theme", nt, dt, m.group(3)

    m = _TICKER_HIST_RE.fullmatch(name)
    if m:
        dt = datetime.strptime(m.group(2), "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc)
        _, nt = normalize_scope_target("ticker", m.group(1))
        return "ticker", nt, dt, m.group(3)

    return None


def get_workspace_status(
    config: AppConfig,
    *,
    scope: str | None = None,
    target_id: str | None = None,
    branch: str = DEFAULT_BRANCH,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Compare active workspace Markdown files against HEAD in logic_vcs.sqlite."""
    norm_branch = validate_branch(branch)
    s_order = scope_order_map(load_vocab(config))
    notes = discover_workspace_notes(config)
    if scope:
        if target_id:
            fs, ft = normalize_scope_target(scope, target_id)
            notes = [n for n in notes if n["scope"] == fs and n["target_id"] == ft]
        else:
            fs = scope.strip().lower()
            if fs not in s_order:
                raise LogicVcsError(f"Invalid scope filter: {scope!r}")
            notes = [n for n in notes if n["scope"] == fs]

    untracked: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []
    clean_count = 0

    for item in notes:
        raw_content = item["path"].read_text(encoding="utf-8")
        norm_content = normalize_markdown(raw_content)
        disk_hash = compute_blob_hash(norm_content)
        head = get_head_commit(
            config,
            scope=item["scope"],
            target_id=item["target_id"],
            branch=norm_branch,
            include_content=True,
            db_path=db_path,
        )
        if head is None:
            untracked.append(
                {
                    "scope": item["scope"],
                    "target_id": item["target_id"],
                    "path": str(item["path"]),
                    "blob_hash": disk_hash,
                    "byte_size": len(norm_content.encode("utf-8")),
                }
            )
        elif head["blob_hash"] != disk_hash:
            diff = "\n".join(
                difflib.unified_diff(
                    str(head.get("content") or "").splitlines(),
                    norm_content.splitlines(),
                    fromfile=f"a/{item['target_id'].replace(':', '_')}.md",
                    tofile=f"b/{item['target_id'].replace(':', '_')}.md",
                    lineterm="",
                    n=2,
                )
            )
            modified.append(
                {
                    "scope": item["scope"],
                    "target_id": item["target_id"],
                    "path": str(item["path"]),
                    "head_commit_id": head["commit_id"],
                    "head_blob_hash": head["blob_hash"],
                    "disk_blob_hash": disk_hash,
                    "diff_preview": diff,
                }
            )
        else:
            clean_count += 1

    return {
        "branch": norm_branch,
        "clean": not untracked and not modified,
        "clean_count": clean_count,
        "untracked_count": len(untracked),
        "modified_count": len(modified),
        "untracked": untracked,
        "modified": modified,
    }


def sync_manual_edits(
    config: AppConfig,
    *,
    dry_run: bool = True,
    commit_message: str | None = None,
    scope: str | None = None,
    target_id: str | None = None,
    branch: str = DEFAULT_BRANCH,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Detect and optionally commit manual (e.g. Obsidian) edits to 04_owner_notes/."""
    clk = ensure_clock(clock)
    status = get_workspace_status(
        config, scope=scope, target_id=target_id, branch=branch, db_path=db_path
    )
    if dry_run:
        return {"dry_run": True, "committed": [], **status}

    committed: list[dict[str, Any]] = []
    pending: list[tuple[str, dict[str, Any]]] = [
        ("create", item) for item in status["untracked"]
    ] + [("revise", item) for item in status["modified"]]
    s_order = scope_order_map(load_vocab(config))
    pending.sort(key=lambda pair: (s_order.get(pair[1]["scope"], 9), pair[1]["target_id"]))

    eff_date = clk.as_of_date()
    for action_type, item in pending:
        content = Path(item["path"]).read_text(encoding="utf-8")
        meta = extract_note_metadata(item["scope"], content)
        snap = capture_context_snapshot(
            config,
            scope=item["scope"],
            target_id=item["target_id"],
            effective_date=eff_date,
            is_backfilled=False,
            clock=clk,
        )
        msg = (
            commit_message.strip()
            if commit_message and commit_message.strip()
            else f"Manual workspace sync ({action_type}) for {item['target_id']}"
        )
        rec = record_commit(
            config,
            scope=item["scope"],
            target_id=item["target_id"],
            content=content,
            action_type=action_type,
            commit_message=msg,
            source_channel="manual_sync",
            branch=branch,
            archetype=meta["archetype"],
            risk_traits=meta["risk_traits"],
            linked_themes=meta["linked_themes"],
            is_backfilled=False,
            context_snapshot=snap,
            skip_if_unchanged=True,
            db_path=db_path,
            clock=clk,
        )
        committed.append(
            {
                "scope": item["scope"],
                "target_id": item["target_id"],
                "action_type": action_type,
                "commit_id": rec["commit_id"],
                "skipped": rec.get("skipped", False),
            }
        )

    return {"dry_run": False, "committed_count": len(committed), "committed": committed, **status}


def _existing_genesis_sources(config: AppConfig, *, branch: str, db_path: Path | None) -> set[str]:
    resolved = resolve_vcs_db_path(config, db_path)
    if not resolved.is_file():
        return set()
    conn = get_vcs_connection(config, db_path=resolved, read_only=True)
    try:
        rows = conn.execute(
            "SELECT ext_json FROM logic_commits WHERE branch = ? AND source_channel = 'genesis_import'",
            (branch,),
        ).fetchall()
    finally:
        conn.close()
    sources: set[str] = set()
    for r in rows:
        if not r["ext_json"]:
            continue
        try:
            ext = json.loads(r["ext_json"])
        except json.JSONDecodeError:
            continue
        src = ext.get("genesis_source") if isinstance(ext, dict) else None
        if isinstance(src, str) and src:
            sources.add(src)
    return sources


def import_genesis(
    config: AppConfig,
    *,
    branch: str = DEFAULT_BRANCH,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Idempotently import existing _history/ snapshots and active notes as genesis commits.

    - All imported commits carry `source_channel='genesis_import'`, `action_type='genesis_import'`,
      and `is_backfilled=1`.
    - Events are globally ordered by `(committed_at, scope_order, target_id)` so cross-layer
      `commit_upstream_refs` reflect Point-in-Time upstream state without lookahead leakage.
    - Context snapshots strictly exclude current valuation percentiles / tracking tier / KB hashes.
    """
    clk = ensure_clock(clock)
    norm_branch = validate_branch(branch)
    resolved_db = resolve_vcs_db_path(config, db_path)
    init_vcs_db(config, db_path=resolved_db, clock=clk)

    existing_sources = _existing_genesis_sources(config, branch=norm_branch, db_path=resolved_db)

    hist_dir = config.owner_notes_dir / "_history"
    events_by_target: dict[tuple[str, str], list[dict[str, Any]]] = {}
    unparsed_files: list[str] = []

    if hist_dir.is_dir():
        for p in sorted(hist_dir.glob("*.md")):
            parsed = _parse_history_filename(p.name)
            if parsed is None:
                unparsed_files.append(p.name)
                continue
            sc, tid, file_dt, _suffix = parsed
            content = p.read_text(encoding="utf-8")
            meta = extract_note_metadata(sc, content)
            chosen_dt = file_dt
            if meta["last_updated"]:
                try:
                    emb_dt = parse_iso_utc(meta["last_updated"])
                    if emb_dt <= file_dt:
                        chosen_dt = emb_dt
                except ValueError:
                    pass
            events_by_target.setdefault((sc, tid), []).append(
                {"scope": sc, "target_id": tid, "content": content, "meta": meta, "dt": chosen_dt, "is_live": False, "genesis_source": f"_history/{p.name}"}
            )

    for note in discover_workspace_notes(config):
        sc, tid, path = note["scope"], note["target_id"], note["path"]
        content = path.read_text(encoding="utf-8")
        meta = extract_note_metadata(sc, content)
        chosen_dt: datetime | None = None
        if meta["last_updated"]:
            try:
                chosen_dt = parse_iso_utc(meta["last_updated"])
            except ValueError:
                chosen_dt = None
        if chosen_dt is None:
            hist_dates = _EMBEDDED_DATE_RE.findall(content)
            if hist_dates:
                chosen_dt = parse_iso_utc(f"{max(hist_dates)}T00:00:00Z")
        if chosen_dt is None:
            prior = [e["dt"] for e in events_by_target.get((sc, tid), [])]
            chosen_dt = (max(prior) + timedelta(seconds=1)) if prior else clk.now_utc().replace(microsecond=0)
        rel_name = path.relative_to(config.owner_notes_dir).as_posix()
        events_by_target.setdefault((sc, tid), []).append(
            {"scope": sc, "target_id": tid, "content": content, "meta": meta, "dt": chosen_dt, "is_live": True, "genesis_source": rel_name}
        )

    # Deduplicate consecutive identical blobs & enforce per-target monotonic timestamps
    timeline_events: list[dict[str, Any]] = []
    deduped_count = 0
    for (_sc, _tid), evs in events_by_target.items():
        # Live workspace file is always newer than pre-overwrite _history/ backups
        # (even when propose's embedded timestamp precedes commit's backup filename by seconds).
        evs.sort(key=lambda e: (1 if e["is_live"] else 0, e["dt"], e["genesis_source"]))
        prev_hash: str | None = None
        prev_dt: datetime | None = None
        for ev in evs:
            bhash = compute_blob_hash(ev["content"])
            if bhash == prev_hash:
                deduped_count += 1
                continue
            dt = ev["dt"]
            if prev_dt is not None and dt <= prev_dt:
                dt = prev_dt + timedelta(seconds=1)
            ev["dt"] = dt
            ev["blob_hash"] = bhash
            prev_hash = bhash
            prev_dt = dt
            timeline_events.append(ev)

    s_order = scope_order_map(load_vocab(config))
    # Global chronological sort: macro -> theme -> ticker at same timestamp
    timeline_events.sort(
        key=lambda e: (
            e["dt"],
            s_order.get(e["scope"], 9),
            e["target_id"],
            1 if e["is_live"] else 0,
            e["genesis_source"],
        )
    )

    imported_count = 0
    skipped_count = 0
    for ev in timeline_events:
        if ev["genesis_source"] in existing_sources:
            skipped_count += 1
            continue
        if ev["is_live"]:
            cur_head = get_head_commit(
                config, scope=ev["scope"], target_id=ev["target_id"], branch=norm_branch, db_path=resolved_db
            )
            if cur_head is not None and cur_head["blob_hash"] == ev["blob_hash"]:
                skipped_count += 1
                continue
        ts_iso = format_utc_iso(ev["dt"])
        eff_date = ts_iso[:10]
        snap = capture_context_snapshot(
            config,
            scope=ev["scope"],
            target_id=ev["target_id"],
            effective_date=eff_date,
            is_backfilled=True,
            clock=clk,
        )
        kind_label = "live baseline" if ev["is_live"] else "history snapshot"
        res = record_commit(
            config,
            scope=ev["scope"],
            target_id=ev["target_id"],
            content=ev["content"],
            action_type="genesis_import",
            commit_message=f"Genesis import ({kind_label}): {ev['genesis_source']}",
            source_channel="genesis_import",
            branch=norm_branch,
            archetype=ev["meta"]["archetype"],
            risk_traits=ev["meta"]["risk_traits"],
            linked_themes=ev["meta"]["linked_themes"],
            is_backfilled=True,
            ext={"genesis_source": ev["genesis_source"], "is_live_file": ev["is_live"]},
            committed_at=ts_iso,
            effective_date=eff_date,
            context_snapshot=snap,
            idempotent_by_commit_id=True,
            db_path=resolved_db,
            clock=clk,
        )
        if res.get("skipped"):
            skipped_count += 1
        else:
            imported_count += 1

    return {
        "branch": norm_branch,
        "db_path": str(resolved_db),
        "targets_discovered": len(events_by_target),
        "imported_count": imported_count,
        "skipped_count": skipped_count,
        "deduped_count": deduped_count,
        "unparsed_history_files": unparsed_files,
    }
