"""Shared L2 entity directory, workspace payload, and human direct-write services (ADR-030).

All mutations execute atomically with _history/ backup and immutable logic_vcs commits
(`source_channel='manual_sync'`, `author='owner'`). Zero LLM calls; zero mcp_server imports.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import quote

from modules.briefing_engine import normalize_theme_id
from modules.core_store import AppConfig, validate_ticker
from modules.core_store.manifest import atomic_write_text, file_lock

from .claims import apply_claims_ops_in_commit, preflight_claims_ops, validate_claims_ops
from .clock import ClockProtocol, ensure_clock, format_utc_iso
from .context_capture import capture_context_snapshot, extract_note_metadata
from .entity_view import build_entity_view, strip_redundant_history_section
from .queries import get_commit_detail, scope_order_map
from .rule_evaluator import evaluate_entity_rules
from .rules import (
    ALLOWED_RULE_KINDS,
    FINANCIAL_PERIOD_METRICS,
    VALUATION_SNAPSHOT_METRICS,
    create_claim_rule,
    validate_rule_spec,
)
from .schema import get_vcs_connection, init_vcs_db, resolve_vcs_db_path
from .store import record_commit
from .tick import run_logic_health_tick
from .vocab import (
    DEFAULT_BRANCH,
    MACRO_TARGET_ID,
    LogicVcsError,
    load_vocab,
    normalize_scope_target,
    validate_branch,
    validate_iso_date,
    validate_vocab_value,
)


def _resolve_entity_paths(config: AppConfig, scope: str, target_id: str) -> tuple[Path, str]:
    """Return (note_path, history_prefix) for a normalized (scope, target_id)."""
    if scope == "macro":
        return config.owner_notes_dir / "_macro" / f"{MACRO_TARGET_ID}.md", f"MACRO_{MACRO_TARGET_ID}_"
    if scope == "theme":
        _, slug = normalize_theme_id(target_id)
        return config.owner_notes_dir / "_themes" / f"{slug}.md", f"THEME_{slug}_"
    norm_t = validate_ticker(target_id)
    return config.owner_notes_dir / f"{norm_t}.md", f"{norm_t}_"


def _open_metrics_ro(path: Path) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    uri = f"file:{quote(str(path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn


def _read_companies_map(config: AppConfig) -> dict[str, dict[str, Any]]:
    conn = _open_metrics_ro(config.metrics_db_path)
    if conn is None:
        return {}
    try:
        rows = conn.execute("SELECT ticker, company_name, archetype FROM companies").fetchall()
        return {
            str(r["ticker"]): {
                "company_name": r["company_name"],
                "archetype": r["archetype"],
            }
            for r in rows
        }
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def _read_ticker_metrics_card(
    config: AppConfig, ticker: str, *, as_of: str
) -> dict[str, Any] | None:
    conn = _open_metrics_ro(config.metrics_db_path)
    if conn is None:
        return None
    try:
        comp = conn.execute(
            "SELECT ticker, company_name, archetype FROM companies WHERE ticker = ?", (ticker,)
        ).fetchone()
        val = conn.execute(
            "SELECT snapshot_date, price, market_cap, pe_ttm, pb, pb_hist_percentile, "
            "ev_ebitda, ev_ebitda_hist_percentile, fcf_yield_ex_sbc, net_buyback_yield "
            "FROM valuation_snapshots WHERE ticker = ? AND snapshot_date <= ? "
            "ORDER BY snapshot_date DESC LIMIT 1",
            (ticker, as_of),
        ).fetchone()
        per = conn.execute(
            "SELECT fiscal_year, fiscal_period, period_end_date, filing_date, "
            "revenue, operating_margin, roic, fcf_ex_sbc, capex_to_dep "
            "FROM financial_periods WHERE ticker = ? AND period_type = 'quarterly' "
            "AND filing_date IS NOT NULL AND filing_date <= ? "
            "ORDER BY period_end_date DESC LIMIT 1",
            (ticker, as_of),
        ).fetchone()
        if not comp and not val and not per:
            return None
        return {
            "ticker": ticker,
            "company_name": comp["company_name"] if comp else None,
            "archetype": comp["archetype"] if comp else None,
            "snapshot_date": val["snapshot_date"] if val else None,
            "price": val["price"] if val else None,
            "market_cap": val["market_cap"] if val else None,
            "pe_ttm": val["pe_ttm"] if val else None,
            "pb": val["pb"] if val else None,
            "pb_hist_percentile": val["pb_hist_percentile"] if val else None,
            "ev_ebitda": val["ev_ebitda"] if val else None,
            "ev_ebitda_hist_percentile": val["ev_ebitda_hist_percentile"] if val else None,
            "fcf_yield_ex_sbc": val["fcf_yield_ex_sbc"] if val else None,
            "net_buyback_yield": val["net_buyback_yield"] if val else None,
            "latest_period_label": f"FY{per['fiscal_year']}{per['fiscal_period']}" if per else None,
            "latest_filing_date": per["filing_date"] if per else None,
            "revenue": per["revenue"] if per else None,
            "operating_margin": per["operating_margin"] if per else None,
            "roic": per["roic"] if per else None,
            "fcf_ex_sbc": per["fcf_ex_sbc"] if per else None,
            "capex_to_dep": per["capex_to_dep"] if per else None,
        }
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _discover_entity_keys(config: AppConfig, companies: dict[str, dict[str, Any]], tick_targets: list[dict[str, Any]]) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = {(str(t["scope"]), str(t["target_id"])) for t in tick_targets}
    for ticker in companies:
        keys.add(("ticker", ticker))
    notes_dir = config.owner_notes_dir
    if notes_dir.is_dir():
        if (notes_dir / "_macro" / f"{MACRO_TARGET_ID}.md").is_file():
            keys.add(("macro", MACRO_TARGET_ID))
        themes_dir = notes_dir / "_themes"
        if themes_dir.is_dir():
            for p in themes_dir.glob("*.md"):
                try:
                    tid, _ = normalize_theme_id(p.stem)
                    keys.add(("theme", tid))
                except ValueError:
                    continue
        for p in notes_dir.glob("*.md"):
            if p.name.startswith(("_", ".")):
                continue
            try:
                keys.add(("ticker", validate_ticker(p.stem)))
            except ValueError:
                continue
    return keys


def list_entities_directory(
    config: AppConfig,
    *,
    branch: str = DEFAULT_BRANCH,
    clock: ClockProtocol | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """List all known macro/theme/ticker entities with alert & rule badges (read-only)."""
    clk = ensure_clock(clock)
    as_of = clk.as_of_date()
    norm_branch = validate_branch(branch)
    s_order = scope_order_map(load_vocab(config))
    companies = _read_companies_map(config)
    tick_res = run_logic_health_tick(config, clock=clk, branch=norm_branch, db_path=db_path)

    targets_map = {
        (str(t["scope"]), str(t["target_id"])): t for t in tick_res.get("targets_health", [])
    }
    claims_by_entity: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for ch in tick_res.get("claims_health", []):
        claims_by_entity.setdefault((str(ch["scope"]), str(ch["target_id"])), []).append(ch)

    keys = _discover_entity_keys(config, companies, tick_res.get("targets_health", []))
    entities: list[dict[str, Any]] = []
    for scope, tid in sorted(keys, key=lambda kv: (s_order.get(kv[0], 9), kv[1])):
        t_info = targets_map.get((scope, tid))
        ent_claims = claims_by_entity.get((scope, tid), [])
        breached = 0
        approaching = 0
        if ent_claims:
            r_eval = evaluate_entity_rules(
                config, scope=scope, target_id=tid, branch=norm_branch, clock=clk, db_path=db_path
            )
            sc = r_eval.get("summary_counts", {})
            breached = int(sc.get("breached", 0))
            approaching = int(sc.get("approaching", 0))
        alerts_cnt = sum(
            1
            for c in ent_claims
            if c.get("health_status") in ("due_for_review", "horizon_expired", "upstream_drifted")
        )
        disp = (
            companies.get(tid, {}).get("company_name")
            if scope == "ticker"
            else ("全市场宏观" if scope == "macro" else tid.removeprefix("Theme:"))
        )
        entities.append(
            {
                "scope": scope,
                "target_id": tid,
                "display_name": disp,
                "has_vcs_history": t_info is not None,
                "is_drifted": bool(t_info and t_info.get("is_drifted")),
                "open_claims_count": len(ent_claims),
                "alerts_count": alerts_cnt,
                "rules_breached": breached,
                "rules_approaching": approaching,
            }
        )
    return {
        "as_of": as_of,
        "clock_mode": clk.mode,
        "branch": norm_branch,
        "count": len(entities),
        "entities": entities,
    }


def get_entity_workspace(
    config: AppConfig,
    *,
    scope: str,
    target_id: str | None = None,
    branch: str = DEFAULT_BRANCH,
    include_resolved: bool = True,
    clock: ClockProtocol | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Build complete Entity Detail Workbench payload (read-only, 0 LLM)."""
    clk = ensure_clock(clock)
    as_of = clk.as_of_date()
    norm_scope, norm_target = normalize_scope_target(scope, target_id)
    ev = build_entity_view(
        config,
        scope=norm_scope,
        target_id=norm_target,
        branch=branch,
        include_resolved=include_resolved,
        recent_commits_limit=12,
        clock=clk,
        db_path=db_path,
    )

    raw_md = ""
    head = ev.get("head_commit")
    if head and head.get("commit_id"):
        det = get_commit_detail(config, str(head["commit_id"]), db_path=db_path)
        if det and det.get("content") is not None:
            raw_md = str(det["content"])
    if not raw_md and clk.mode == "live":
        try:
            note_path, _ = _resolve_entity_paths(config, norm_scope, norm_target)
            if note_path.is_file():
                raw_md = note_path.read_text(encoding="utf-8")
        except (ValueError, OSError):
            raw_md = ""

    metrics_card = (
        _read_ticker_metrics_card(config, norm_target, as_of=as_of)
        if norm_scope == "ticker"
        else None
    )
    vocab_raw = load_vocab(config)
    return {
        "entity_view": ev,
        "thesis_markdown": strip_redundant_history_section(raw_md),
        "raw_markdown": raw_md,
        "metrics_card": metrics_card,
        "vocab": {
            "stances": list(vocab_raw["stances"]),
            "confidence_levels": list(vocab_raw["confidence_levels"]),
            "holding_horizons": list(vocab_raw["holding_horizons"]),
            "claim_types": list(vocab_raw["claim_types"]),
            "impact_directions": list(vocab_raw["impact_directions"]),
            "impact_weights": list(vocab_raw["impact_weights"]),
            "rule_kinds": list(ALLOWED_RULE_KINDS),
            "financial_metrics": sorted(FINANCIAL_PERIOD_METRICS),
            "valuation_metrics": sorted(VALUATION_SNAPSHOT_METRICS),
        },
    }


def _backup_note_if_exists(config: AppConfig, note_path: Path, hist_prefix: str, clk: ClockProtocol) -> str | None:
    if not note_path.is_file():
        return None
    hist_dir = config.owner_notes_dir / "_history"
    hist_dir.mkdir(parents=True, exist_ok=True)
    ts = clk.wall_now_utc().strftime("%Y%m%d_%H%M%S")
    backup_path = hist_dir / f"{hist_prefix}{ts}_webui.md"
    atomic_write_text(backup_path, note_path.read_text(encoding="utf-8"))
    return str(backup_path)


def human_save_entity_note(
    config: AppConfig,
    *,
    scope: str,
    target_id: str | None,
    content: str,
    commit_message: str,
    action_type: str = "revise",
    stance: str | None = None,
    confidence: str | None = None,
    holding_horizon: str | None = None,
    next_review_date: str | None = None,
    display_title: str | None = None,
    driver_category: str | None = None,
    branch: str = DEFAULT_BRANCH,
    clock: ClockProtocol | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Human implicit-confirmation direct write of entity note + immutable VCS commit (ADR-030)."""
    clk = ensure_clock(clock)
    norm_scope, norm_target = normalize_scope_target(scope, target_id)
    vocab = load_vocab(config)
    norm_action = validate_vocab_value("action_type", action_type, required=True, vocab=vocab)
    norm_stance = validate_vocab_value("stance", stance, required=False, vocab=vocab)
    norm_conf = validate_vocab_value("confidence", confidence, required=False, vocab=vocab)
    norm_hor = validate_vocab_value("holding_horizon", holding_horizon, required=False, vocab=vocab)
    norm_drv = validate_vocab_value("driver_category", driver_category, required=False, vocab=vocab)
    norm_next = validate_iso_date(next_review_date, "next_review_date")
    msg = str(commit_message or "").strip() or "Web console direct edit"
    body_text = str(content or "")
    if not body_text.strip():
        raise LogicVcsError("Note content must not be empty")

    note_path, hist_prefix = _resolve_entity_paths(config, norm_scope, norm_target)
    clk.assert_write_target_allowed(note_path, config.data_dir)
    resolved_db = resolve_vcs_db_path(config, db_path)
    init_vcs_db(config, db_path=resolved_db, clock=clk)

    lock_file = config.owner_notes_dir / f".{hist_prefix}lock"
    with file_lock(lock_file):
        prev_md = note_path.read_text(encoding="utf-8") if note_path.is_file() else None
        backup_path = _backup_note_if_exists(config, note_path, hist_prefix, clk)
        atomic_write_text(note_path, body_text)
        try:
            meta = extract_note_metadata(norm_scope, body_text)
            snap = capture_context_snapshot(
                config,
                scope=norm_scope,
                target_id=norm_target,
                effective_date=clk.as_of_date(),
                is_backfilled=False,
                clock=clk,
            )
            commit = record_commit(
                config,
                scope=norm_scope,
                target_id=norm_target,
                content=body_text,
                action_type=norm_action or "revise",
                commit_message=msg,
                source_channel="manual_sync",
                author="owner",
                branch=branch,
                display_title=display_title,
                driver_category=norm_drv,
                stance=norm_stance,
                confidence=norm_conf,
                holding_horizon=norm_hor,
                next_review_date=norm_next,
                archetype=meta["archetype"],
                risk_traits=meta["risk_traits"],
                linked_themes=meta["linked_themes"],
                is_backfilled=False,
                context_snapshot=snap,
                clock=clk,
                db_path=resolved_db,
            )
        except Exception:
            if prev_md is None:
                note_path.unlink(missing_ok=True)
            else:
                atomic_write_text(note_path, prev_md)
            raise
    return {
        "status": "saved",
        "scope": norm_scope,
        "target_id": norm_target,
        "logic_commit_id": commit["commit_id"],
        "backup_snapshot": backup_path,
        "saved_at": format_utc_iso(clk.wall_now_utc()),
    }


def human_apply_claim_op(
    config: AppConfig,
    *,
    scope: str,
    target_id: str | None,
    claim_op: dict[str, Any],
    commit_message: str | None = None,
    initial_rule: dict[str, Any] | None = None,
    branch: str = DEFAULT_BRANCH,
    clock: ClockProtocol | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Human direct-write to create/supersede/resolve a claim without rewriting disk Markdown."""
    clk = ensure_clock(clock)
    norm_scope, norm_target = normalize_scope_target(scope, target_id)
    validated_ops = validate_claims_ops(config, [claim_op])
    op_dict = validated_ops[0]

    validated_rule: dict[str, Any] | None = None
    if initial_rule is not None:
        if op_dict["op"] not in ("create", "supersede"):
            raise LogicVcsError("initial_rule is only allowed for create/supersede operations")
        if not isinstance(initial_rule, dict):
            raise LogicVcsError("initial_rule must be an object")
        rk = str(initial_rule.get("rule_kind") or "").strip().lower()
        r_spec = validate_rule_spec(rk, initial_rule.get("rule_spec"))
        r_label = str(initial_rule.get("label") or "").strip()
        if not r_label:
            raise LogicVcsError("initial_rule.label is required")
        validated_rule = {
            "rule_kind": rk,
            "label": r_label,
            "severity": str(initial_rule.get("severity") or "kill").strip().lower(),
            "rule_spec": r_spec,
            "last_observed_value": initial_rule.get("observed_value"),
            "last_observed_period": initial_rule.get("observed_period"),
            "last_observed_source": initial_rule.get("observed_source"),
        }

    resolved_db = resolve_vcs_db_path(config, db_path)
    clk.assert_write_target_allowed(resolved_db, config.data_dir)
    init_vcs_db(config, db_path=resolved_db, clock=clk)
    preflight_claims_ops(
        config,
        scope=norm_scope,
        target_id=norm_target,
        claims_ops=validated_ops,
        branch=branch,
        clock=clk,
        db_path=resolved_db,
    )

    note_path, hist_prefix = _resolve_entity_paths(config, norm_scope, norm_target)
    current_md = (
        note_path.read_text(encoding="utf-8")
        if note_path.is_file()
        else f"# Entity: {norm_scope}:{norm_target}\n"
    )
    conn = get_vcs_connection(config, db_path=resolved_db, read_only=True)
    try:
        head_row = conn.execute(
            "SELECT stance, confidence, holding_horizon, next_review_date "
            "FROM logic_refs r JOIN logic_commits c ON c.commit_id = r.head_commit_id "
            "WHERE r.scope = ? AND r.target_id = ? AND r.branch = ?",
            (norm_scope, norm_target, validate_branch(branch)),
        ).fetchone()
    finally:
        conn.close()

    meta = extract_note_metadata(norm_scope, current_md)
    snap = capture_context_snapshot(
        config,
        scope=norm_scope,
        target_id=norm_target,
        effective_date=clk.as_of_date(),
        is_backfilled=False,
        clock=clk,
    )
    op_label = op_dict["op"]
    msg = (
        str(commit_message or "").strip()
        or f"UI claim {op_label}: {op_dict.get('short_label') or op_dict.get('claim_id') or ''}"
    )
    lock_file = config.owner_notes_dir / f".{hist_prefix}lock"
    with file_lock(lock_file):
        commit = record_commit(
            config,
            scope=norm_scope,
            target_id=norm_target,
            content=current_md,
            action_type="revise" if head_row else "create",
            commit_message=msg,
            source_channel="manual_sync",
            author="owner",
            branch=branch,
            stance=head_row["stance"] if head_row else None,
            confidence=head_row["confidence"] if head_row else None,
            holding_horizon=head_row["holding_horizon"] if head_row else None,
            next_review_date=head_row["next_review_date"] if head_row else None,
            archetype=meta["archetype"],
            risk_traits=meta["risk_traits"],
            linked_themes=meta["linked_themes"],
            is_backfilled=False,
            context_snapshot=snap,
            clock=clk,
            db_path=resolved_db,
        )
        claims_res = apply_claims_ops_in_commit(
            config,
            commit_id=commit["commit_id"],
            scope=norm_scope,
            target_id=norm_target,
            claims_ops=validated_ops,
            branch=branch,
            clock=clk,
            db_path=resolved_db,
        )
        created_rule: dict[str, Any] | None = None
        if validated_rule and claims_res.get("created"):
            new_cid = claims_res["created"][0]["claim_id"]
            created_rule = create_claim_rule(
                config,
                claim_id=new_cid,
                clock=clk,
                db_path=resolved_db,
                **validated_rule,
            )

    return {
        "status": "applied",
        "logic_commit_id": commit["commit_id"],
        "claims_result": claims_res,
        "created_rule": created_rule,
    }
