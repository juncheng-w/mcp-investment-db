"""Append-only integrity verification for Logic VCS SQLite databases."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig

from .schema import (
    CLAIMS_TABLES,
    CLAIMS_TRIGGERS,
    EXPECTED_TABLES,
    EXPECTED_TRIGGERS,
    get_vcs_connection,
)
from .store import build_unified_diff, compute_commit_id


def _detect_cycle(commit_id: str, commits_by_id: dict[str, sqlite3.Row]) -> bool:
    seen: set[str] = set()
    cur: str | None = commit_id
    while cur is not None:
        if cur in seen:
            return True
        seen.add(cur)
        row = commits_by_id.get(cur)
        if row is None:
            return False
        cur = str(row["parent_commit_id"]) if row["parent_commit_id"] is not None else None
    return False


def verify_chain(config: AppConfig, *, db_path: Path | None = None) -> dict[str, Any]:
    """Verify SQLite integrity, triggers, blobs, commits, diffs, snapshots, DAG, refs, and tags."""
    conn = get_vcs_connection(config, db_path=db_path, read_only=True)
    errors: list[str] = []
    checked_blobs = 0
    checked_commits = 0
    checked_refs = 0
    checked_snapshots = 0
    checked_upstreams = 0
    checked_tags = 0
    try:
        ic_row = conn.execute("PRAGMA integrity_check;").fetchone()
        if not ic_row or str(ic_row[0]).lower() != "ok":
            errors.append(f"SQLite integrity_check failed: {ic_row[0] if ic_row else 'empty'}")

        for fk in conn.execute("PRAGMA foreign_key_check;").fetchall():
            errors.append(f"Foreign key violation: {tuple(fk)}")

        tables = {
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        missing_tables = EXPECTED_TABLES - tables
        if missing_tables:
            errors.append(f"Missing required tables: {', '.join(sorted(missing_tables))}")

        triggers = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()
        }
        missing_triggers = EXPECTED_TRIGGERS - triggers
        if missing_triggers:
            errors.append(
                f"Missing append-only immutability triggers: {', '.join(sorted(missing_triggers))}"
            )

        if tables & CLAIMS_TABLES:
            missing_claims_tables = CLAIMS_TABLES - tables
            if missing_claims_tables:
                errors.append(
                    f"Missing RFC-002 claims tables: {', '.join(sorted(missing_claims_tables))}"
                )
            missing_claims_triggers = CLAIMS_TRIGGERS - triggers
            if missing_claims_triggers:
                errors.append(
                    f"Missing RFC-002 claims immutability triggers: {', '.join(sorted(missing_claims_triggers))}"
                )

        blobs_by_hash: dict[str, str] = {}
        for row in conn.execute("SELECT blob_hash, content, byte_size FROM logic_blobs").fetchall():
            checked_blobs += 1
            content = str(row["content"])
            raw_bytes = content.encode("utf-8")
            actual_hash = hashlib.sha256(raw_bytes).hexdigest()
            if actual_hash != row["blob_hash"]:
                errors.append(f"Blob hash mismatch: stored={row['blob_hash']} actual={actual_hash}")
            if len(raw_bytes) != row["byte_size"]:
                errors.append(
                    f"Blob byte_size mismatch for {row['blob_hash']}: "
                    f"stored={row['byte_size']} actual={len(raw_bytes)}"
                )
            blobs_by_hash[str(row["blob_hash"])] = content

        commits_by_id: dict[str, sqlite3.Row] = {}
        for row in conn.execute("SELECT * FROM logic_commits").fetchall():
            checked_commits += 1
            cid = str(row["commit_id"])
            commits_by_id[cid] = row
            recomputed = compute_commit_id(dict(row))
            if recomputed != cid:
                errors.append(f"Commit hash tampered: stored={cid} recomputed={recomputed}")
            if row["reverted_commit_id"] is not None and row["action_type"] != "revert":
                errors.append(f"Commit {cid} has reverted_commit_id with action_type={row['action_type']}")

        for cid, row in commits_by_id.items():
            pid = row["parent_commit_id"]
            parent_content: str | None = None
            if pid is not None:
                parent = commits_by_id.get(str(pid))
                if parent is None:
                    errors.append(f"Commit {cid} references missing parent {pid}")
                else:
                    if (
                        parent["scope"] != row["scope"]
                        or parent["target_id"] != row["target_id"]
                        or parent["branch"] != row["branch"]
                    ):
                        errors.append(
                            f"Commit {cid} parent {pid} scope/target/branch mismatch"
                        )
                    parent_content = blobs_by_hash.get(str(parent["blob_hash"]))
            if _detect_cycle(cid, commits_by_id):
                errors.append(f"Cycle detected in parent_commit_id chain at {cid}")

            cur_content = blobs_by_hash.get(str(row["blob_hash"]))
            if cur_content is not None and (pid is None or parent_content is not None):
                expected_diff = build_unified_diff(parent_content, cur_content, str(row["target_id"]))
                if str(row["diff_from_parent"] or "") != expected_diff:
                    errors.append(f"Commit {cid} diff_from_parent tampered")

        snap_ids: set[str] = set()
        for s_row in conn.execute("SELECT commit_id FROM commit_context_snapshots").fetchall():
            checked_snapshots += 1
            scid = str(s_row["commit_id"])
            snap_ids.add(scid)
            if scid not in commits_by_id:
                errors.append(f"Orphan context snapshot for missing commit {scid}")
        missing_snaps = set(commits_by_id.keys()) - snap_ids
        for mcid in sorted(missing_snaps):
            errors.append(f"Missing 1:1 commit_context_snapshots row for commit {mcid}")

        for up in conn.execute(
            "SELECT commit_id, upstream_scope, upstream_target_id, upstream_commit_id "
            "FROM commit_upstream_refs"
        ).fetchall():
            checked_upstreams += 1
            child = commits_by_id.get(str(up["commit_id"]))
            if child is None:
                errors.append(f"Upstream ref references missing child commit {up['commit_id']}")
                continue
            up_cid = up["upstream_commit_id"]
            if up_cid is not None:
                up_row = commits_by_id.get(str(up_cid))
                if up_row is None:
                    errors.append(f"Upstream ref on {up['commit_id']} points to missing commit {up_cid}")
                elif (
                    up_row["scope"] != up["upstream_scope"]
                    or up_row["target_id"] != up["upstream_target_id"]
                    or up_row["branch"] != child["branch"]
                ):
                    errors.append(
                        f"Upstream ref mismatch on {up['commit_id']}: "
                        f"{up_cid} is {up_row['scope']}:{up_row['target_id']}@{up_row['branch']}"
                    )

        for ref in conn.execute(
            "SELECT scope, target_id, branch, head_commit_id FROM logic_refs"
        ).fetchall():
            checked_refs += 1
            head = commits_by_id.get(str(ref["head_commit_id"]))
            if head is None:
                errors.append(
                    f"Ref {ref['scope']}:{ref['target_id']}@{ref['branch']} points to missing commit"
                )
            elif (
                head["scope"] != ref["scope"]
                or head["target_id"] != ref["target_id"]
                or head["branch"] != ref["branch"]
            ):
                errors.append(
                    f"Ref {ref['scope']}:{ref['target_id']}@{ref['branch']} "
                    f"points to mismatched commit {ref['head_commit_id']}"
                )

        for tag in conn.execute(
            "SELECT tag_name, scope, target_id, commit_id FROM logic_tags"
        ).fetchall():
            checked_tags += 1
            if tag["scope"] is not None:
                tcid = tag["commit_id"]
                t_row = commits_by_id.get(str(tcid)) if tcid else None
                if t_row is None:
                    errors.append(f"Tag {tag['tag_name']} references missing commit {tcid}")
                elif t_row["scope"] != tag["scope"] or t_row["target_id"] != tag["target_id"]:
                    errors.append(
                        f"Tag {tag['tag_name']} scope/target mismatch against commit {tcid}"
                    )
    finally:
        conn.close()

    return {
        "ok": not errors,
        "checked_blobs": checked_blobs,
        "checked_commits": checked_commits,
        "checked_snapshots": checked_snapshots,
        "checked_upstreams": checked_upstreams,
        "checked_refs": checked_refs,
        "checked_tags": checked_tags,
        "errors": errors,
    }
