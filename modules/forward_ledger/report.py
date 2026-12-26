"""Read-only scoring & integrity report builder for modules/forward_ledger (L2, zero LLM)."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from modules.core_store import AppConfig
from modules.logic_vcs.claims import list_claims
from modules.logic_vcs.clock import ClockProtocol, ensure_clock
from modules.logic_vcs.vocab import LogicVcsError, load_vocab, validate_vocab_value

from .models import ForwardLedgerError, SnapshotIntegrityError
from .snapshot import parse_forward_milestone, verify_snapshot

_RESOLVED_SCORED_STATUSES: frozenset[str] = frozenset(
    {"confirmed", "partially_confirmed", "falsified", "expired_unresolved"}
)


def _prob_bucket(prob: Any) -> str:
    if prob is None:
        return "unset"
    val = float(prob)
    if val < 0.40:
        return "<0.40"
    if val < 0.70:
        return "0.40-0.69"
    return ">=0.70"


def _find_fwd_anchor(claim: dict[str, Any]) -> tuple[str, str] | None:
    for ms in claim.get("milestones") or []:
        if not isinstance(ms, dict):
            continue
        parsed = parse_forward_milestone(str(ms.get("label") or ""))
        if parsed is not None:
            return parsed
    return None


def _compute_bucket_stats(rows: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        buckets[str(row.get(key) or "unknown")].append(row)
    out: list[dict[str, Any]] = []
    for name in sorted(buckets):
        items = buckets[name]
        confirmed = sum(1 for r in items if r["status"] == "confirmed")
        falsified = sum(1 for r in items if r["status"] == "falsified")
        partial = sum(1 for r in items if r["status"] == "partially_confirmed")
        expired = sum(1 for r in items if r["status"] == "expired_unresolved")
        resolved = confirmed + falsified + partial + expired
        hit_rate = round(confirmed / resolved, 4) if resolved > 0 else None
        out.append({
            "bucket": name,
            "total": len(items),
            "open": sum(1 for r in items if r["status"] in ("open", "under_review")),
            "resolved": resolved,
            "confirmed": confirmed,
            "partially_confirmed": partial,
            "falsified": falsified,
            "expired_unresolved": expired,
            "hit_rate": hit_rate,
        })
    return out


def build_forward_ledger_report(
    config: AppConfig,
    *,
    scope: str | None = None,
    target_id: str | None = None,
    status: str | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Scan logic_claims for `fwd:` anchors, verify snapshot hashes, and summarize hit rates."""
    clk = ensure_clock(clock)
    as_of = clk.as_of_date()
    due_soon_cutoff = (date.fromisoformat(as_of) + timedelta(days=14)).isoformat()

    vocab = load_vocab(config)
    try:
        norm_scope = validate_vocab_value("scope", scope, required=False, vocab=vocab) if scope else None
        norm_status = validate_vocab_value("claim_status", status, required=False, vocab=vocab) if status else None
    except LogicVcsError as exc:
        raise ForwardLedgerError(str(exc)) from exc

    raw_claims = list_claims(
        config,
        scope=norm_scope,
        target_id=target_id,
        status=norm_status,
        include_resolved=True,
        limit=500,
    )
    truncated = len(raw_claims) >= 500

    entries: list[dict[str, Any]] = []
    counts: dict[str, int] = defaultdict(int)
    integrity_ok = 0
    integrity_failed = 0
    due_soon = 0
    overdue = 0

    for c in raw_claims:
        anchor = _find_fwd_anchor(c)
        if anchor is None:
            continue
        snap_id, sha8 = anchor
        integrity_status = "ok"
        integrity_error = None
        code_git_sha = None
        source_kind = None
        try:
            ver = verify_snapshot(config, snap_id, expected_sha8=sha8)
            snap_doc = ver["snapshot"]
            if (str(snap_doc.get("scope") or ""), str(snap_doc.get("target_id") or "")) != (
                str(c.get("scope") or ""),
                str(c.get("target_id") or ""),
            ):
                raise SnapshotIntegrityError(
                    f"Snapshot {snap_id} belongs to {snap_doc.get('scope')}:{snap_doc.get('target_id')}, "
                    f"not {c.get('scope')}:{c.get('target_id')}"
                )
            integrity_ok += 1
            code_git_sha = snap_doc.get("code_git_sha")
            source_kind = snap_doc.get("source_kind")
        except SnapshotIntegrityError as exc:
            integrity_failed += 1
            integrity_status = "failed"
            integrity_error = str(exc)

        st = str(c.get("status") or "")
        counts[st] += 1
        due_ref = str(c.get("horizon_end_date") or c.get("review_date") or "")[:10]
        is_overdue = False
        is_due_soon = False
        if st in ("open", "under_review") and due_ref:
            if due_ref < as_of:
                overdue += 1
                is_overdue = True
            elif due_ref <= due_soon_cutoff:
                due_soon += 1
                is_due_soon = True

        entries.append({
            "claim_id": c.get("claim_id"),
            "scope": c.get("scope"),
            "target_id": c.get("target_id"),
            "short_label": c.get("short_label"),
            "claim_text": c.get("claim_text"),
            "claim_type": c.get("claim_type"),
            "status": st,
            "prob_estimate": c.get("prob_estimate"),
            "prob_bucket": _prob_bucket(c.get("prob_estimate")),
            "as_of_date": c.get("as_of_date"),
            "horizon_end_date": c.get("horizon_end_date"),
            "review_date": c.get("review_date"),
            "observable_metric": c.get("observable_metric"),
            "falsification_rule": c.get("falsification_rule"),
            "snapshot_id": snap_id,
            "snapshot_sha8": sha8,
            "source_kind": source_kind,
            "code_git_sha": code_git_sha,
            "integrity_status": integrity_status,
            "integrity_error": integrity_error,
            "is_overdue": is_overdue,
            "is_due_soon": is_due_soon,
        })

    resolved_scored = sum(counts[s] for s in _RESOLVED_SCORED_STATUSES)
    hit_rate = round(counts["confirmed"] / resolved_scored, 4) if resolved_scored > 0 else None

    return {
        "as_of_date": as_of,
        "summary": {
            "total": len(entries),
            "open": counts["open"] + counts["under_review"],
            "due_soon": due_soon,
            "overdue": overdue,
            "confirmed": counts["confirmed"],
            "partially_confirmed": counts["partially_confirmed"],
            "falsified": counts["falsified"],
            "expired_unresolved": counts["expired_unresolved"],
            "superseded": counts["superseded"],
            "resolved_scored": resolved_scored,
            "hit_rate": hit_rate,
            "integrity_ok": integrity_ok,
            "integrity_failed": integrity_failed,
            "truncated": truncated,
        },
        "breakdowns": {
            "by_scope": _compute_bucket_stats(entries, "scope"),
            "by_claim_type": _compute_bucket_stats(entries, "claim_type"),
            "by_prob_bucket": _compute_bucket_stats(entries, "prob_bucket"),
        },
        "claims": entries,
    }


def render_forward_ledger_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    hit_txt = f"{s['hit_rate'] * 100:.1f}%" if s["hit_rate"] is not None else "—"
    lines = [
        f"# Forward Prediction Ledger Report (as_of: {report['as_of_date']})",
        "",
        f"- **Total**: `{s['total']}` | **Open**: `{s['open']}` (Overdue `{s['overdue']}`, Due ≤14d `{s['due_soon']}`)",
        f"- **Resolved**: `{s['resolved_scored']}` (Confirmed `{s['confirmed']}`, Partial `{s['partially_confirmed']}`, Falsified `{s['falsified']}`, Expired `{s['expired_unresolved']}`)",
        f"- **Simple Hit Rate**: `{hit_txt}` | **Snapshot Integrity**: OK `{s['integrity_ok']}` / Failed `{s['integrity_failed']}`",
        "",
    ]
    if s.get("truncated"):
        lines.extend([
            "> **Warning**: Underlying `logic_claims` scan reached the 500-row cap; older forward claims may be omitted.",
            "",
        ])
    if not report["claims"]:
        lines.append("_No forward-ledger claims recorded yet. Freeze a snapshot and confirm a claim to begin tracking._")
        return "\n".join(lines) + "\n"
    lines.extend([
        "| Target | Type | Label | Prob | Due | Status | Integrity |",
        "| :--- | :--- | :--- | :---: | :---: | :---: | :---: |",
    ])
    for item in report["claims"]:
        due = item.get("horizon_end_date") or item.get("review_date") or "—"
        prob = f"{float(item['prob_estimate']):.2f}" if item.get("prob_estimate") is not None else "—"
        lines.append(
            f"| `{item['scope']}:{item['target_id']}` | `{item['claim_type']}` | {item['short_label']} | "
            f"{prob} | `{due}` | `{item['status']}` | `{item['integrity_status']}` |"
        )
    return "\n".join(lines) + "\n"
