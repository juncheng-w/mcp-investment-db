"""Pure hashing, canonical JSON, diffing, and display-title helpers for Logic VCS."""

from __future__ import annotations

import difflib
import hashlib
import json
from typing import Any

from modules.briefing_engine import normalize_theme_id

from .vocab import LogicVcsError

DISPLAY_TITLE_MAX_CHARS = 40

COMMIT_HASH_FIELDS: tuple[str, ...] = (
    "parent_commit_id",
    "merge_parent_id",
    "branch",
    "scope",
    "target_id",
    "blob_hash",
    "committed_at",
    "effective_date",
    "source_channel",
    "proposal_id",
    "reverted_commit_id",
    "author",
    "action_type",
    "commit_message",
    "display_title",
    "driver_category",
    "stance",
    "confidence",
    "holding_horizon",
    "next_review_date",
    "archetype",
    "risk_traits_json",
    "linked_themes_json",
    "is_backfilled",
    "ext_json",
)


def normalize_markdown(content: str) -> str:
    """Normalize CRLF/CR line endings to LF and ensure trailing newline for stable hashing."""
    text = (content or "").replace("\r\n", "\n").replace("\r", "\n")
    if text and not text.endswith("\n"):
        text += "\n"
    return text


def compute_blob_hash(content: str) -> str:
    return hashlib.sha256(normalize_markdown(content).encode("utf-8")).hexdigest()


def compute_commit_id(payload: dict[str, Any]) -> str:
    """Deterministic SHA-256 over immutable commit fields (excludes wall-clock recorded_at)."""
    canonical_obj = {k: payload.get(k) for k in COMMIT_HASH_FIELDS}
    canonical = json.dumps(canonical_obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_unified_diff(parent_content: str | None, new_content: str, target_id: str) -> str:
    safe_name = target_id.replace(":", "_")
    return "\n".join(
        difflib.unified_diff(
            (parent_content or "").splitlines(),
            new_content.splitlines(),
            fromfile=f"a/{safe_name}.md",
            tofile=f"b/{safe_name}.md",
            lineterm="",
            n=2,
        )
    )


def canonical_json_or_none(value: Any) -> str | None:
    if value is None:
        return None
    parsed = json.loads(value) if isinstance(value, str) else value
    return json.dumps(parsed, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def canonical_str_list_json(items: list[str] | None) -> str | None:
    if items is None:
        return None
    return json.dumps(sorted({str(x).strip() for x in items if str(x).strip()}), ensure_ascii=False, separators=(",", ":"))


def canonicalize_linked_themes(linked_themes: list[str] | None) -> list[str]:
    out: set[str] = set()
    for raw in linked_themes or []:
        s = str(raw or "").strip()
        if not s:
            continue
        try:
            canonical_tid, _ = normalize_theme_id(s)
        except ValueError as exc:
            raise LogicVcsError(str(exc)) from exc
        out.add(canonical_tid)
    return sorted(out)


def validate_display_title(display_title: str | None) -> str | None:
    if display_title is None or not str(display_title).strip():
        return None
    clean = str(display_title).strip()
    if len(clean) > DISPLAY_TITLE_MAX_CHARS:
        raise LogicVcsError(
            f"display_title must be <= {DISPLAY_TITLE_MAX_CHARS} characters (got {len(clean)})"
        )
    return clean
