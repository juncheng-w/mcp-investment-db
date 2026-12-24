"""Monotonic virtual-clock PoT auditor across the 2017-2026 AI cycle checkpoints."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, validate_ticker
from modules.core_store.manifest import atomic_write_text
from modules.virtual_clock.network_gate import VirtualClockNetworkBlockedError
from modules.virtual_clock.pit_reader import (
    _open_ro_sqlite,
    read_financial_periods_pit,
    read_insider_trades_pit,
    read_latest_price_pit,
)
from modules.virtual_clock.sandbox import create_virtual_session

from .config import (
    ALL_LAB_TICKERS,
    CHECKPOINTS,
    CheckpointSpec,
    build_lab_config,
    resolve_lab_root,
)
from .first_filed import load_first_filed_map, refresh_lab_first_filed_table
from .workspace import compute_prod_fingerprint


def _validate_checkpoints_monotonic(checkpoints: tuple[CheckpointSpec, ...] | list[CheckpointSpec]) -> list[CheckpointSpec]:
    items = list(checkpoints)
    if not items:
        raise ValueError("checkpoints must be non-empty")
    prev: str | None = None
    for cp in items:
        if len(cp.as_of) < 10:
            raise ValueError(f"Invalid checkpoint as_of: {cp.as_of!r}")
        if prev is not None and cp.as_of < prev:
            raise ValueError(
                f"Checkpoints must be monotonically non-decreasing: {cp.checkpoint_id} ({cp.as_of}) < {prev}"
            )
        prev = cp.as_of
    return items


def _fmt_pct(val: Any) -> str:
    if val is None:
        return "—"
    return f"{float(val) * 100:.1f}%"


def _fmt_num(val: Any, digits: int = 2) -> str:
    if val is None:
        return "—"
    return f"{float(val):.{digits}f}"


def _render_audit_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# AI Cycle Lab (2017–2026) — Slice 3.0-S1 PoT Audit",
        "",
        f"- **Status**: `{report['status']}`",
        f"- **Sandbox ID**: `{report['sandbox_id']}`",
        f"- **Tickers Checked**: `{len(report['tickers'])}`",
        f"- **Checkpoints Checked**: `{len(report['checkpoints'])}`",
        f"- **Network Gate Verified**: `{report['network_gate_verified']}`",
        f"- **Prod Data Untouched**: `{report['prod_data_untouched']}`",
        f"- **First-Filed Dates Indexed**: `{report['first_filed_indexed_rows']}` (comparative-lagged rows corrected vs raw `metrics_engine.filing_date`: `{report['lagged_raw_filing_rows_detected']}`)",
        f"- **Future-Leak Violations**: `{len(report['leak_violations'])}`",
        "",
    ]
    for cp in report["checkpoints"]:
        lines.append(f"## {cp['checkpoint_id']} (`as_of={cp['as_of']}` · `{cp['phase']}` · `{cp['polarity']}`)")
        lines.append("")
        lines.append("| Ticker | Periods (excl fut) | Latest Filing | Period End | GM | OM | DIO | CapEx/Dep | ROIC | Price (`<=as_of`) | Price Date |")
        lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
        for row in cp["rows"]:
            lines.append(
                f"| `{row['ticker']}` | {row['visible_periods']} ({row['excluded_future_filed']}) "
                f"| {row['latest_filing_date'] or '—'} | {row['latest_period_end_date'] or '—'} "
                f"| {_fmt_pct(row['gross_margin'])} | {_fmt_pct(row['operating_margin'])} "
                f"| {_fmt_num(row['dio'], 1)} | {_fmt_num(row['capex_to_dep'], 2)} "
                f"| {_fmt_pct(row['roic'])} | {_fmt_num(row['latest_price'], 2)} "
                f"| {row['latest_price_date'] or '—'} |"
            )
        lines.append("")
    if report["leak_violations"]:
        lines.append("## Future-Leak Violations")
        for v in report["leak_violations"]:
            lines.append(f"- {v}")
    return "\n".join(lines).rstrip() + "\n"


def run_checkpoint_audit(
    prod_config: AppConfig,
    *,
    tickers: list[str] | tuple[str, ...] = ALL_LAB_TICKERS,
    checkpoints: list[CheckpointSpec] | tuple[CheckpointSpec, ...] = CHECKPOINTS,
    lab_root: Path | None = None,
    keep_sandbox: bool = False,
    write_report: bool = True,
) -> dict[str, Any]:
    """Step a virtual clock monotonically across checkpoints and assert strict PoT integrity."""
    norm_tickers = [validate_ticker(t) for t in tickers]
    ordered_cps = _validate_checkpoints_monotonic(checkpoints)
    root = resolve_lab_root(prod_config, lab_root)
    lab_cfg = build_lab_config(prod_config, lab_root=lab_root)
    if not lab_cfg.metrics_db_path.is_file():
        raise FileNotFoundError(
            f"Lab metrics DB not initialized: {lab_cfg.metrics_db_path} (run `python3 -m modules.cycle_lab init`)"
        )

    before_fp = compute_prod_fingerprint(prod_config.data_dir)
    first_filed_counts = refresh_lab_first_filed_table(lab_cfg, norm_tickers)
    first_filed_maps = {t: load_first_filed_map(lab_cfg.metrics_db_path, t) for t in norm_tickers}
    lagged_filing_rows = 0
    all_fin_by_ticker: dict[str, list[dict[str, Any]]] = {}
    ro_conn = _open_ro_sqlite(lab_cfg.metrics_db_path)
    if ro_conn is not None:
        try:
            for t in norm_tickers:
                t_rows = ro_conn.execute(
                    "SELECT * FROM financial_periods WHERE ticker = ? ORDER BY period_end_date DESC",
                    (t,),
                ).fetchall()
                all_fin_by_ticker[t] = [dict(r) for r in t_rows]
                fmap = first_filed_maps[t]
                for r in all_fin_by_ticker[t]:
                    ff = fmap.get((str(r.get("period_type") or ""), str(r.get("period_end_date") or "")))
                    rf = str(r.get("filing_date") or "")
                    if ff and rf and rf > ff:
                        lagged_filing_rows += 1
        finally:
            ro_conn.close()

    session = create_virtual_session(
        lab_cfg,
        ordered_cps[0].as_of,
        session_id="ai_cycle_lab_s1",
        tickers=norm_tickers,
    )
    sb_cfg = session.build_sandbox_config()
    network_gate_verified = False
    leak_violations: list[str] = []
    checkpoint_results: list[dict[str, Any]] = []

    try:
        try:
            session.clock.assert_live_network_allowed("cycle_lab_pot_probe")
        except VirtualClockNetworkBlockedError:
            network_gate_verified = True

        for idx, cp in enumerate(ordered_cps):
            if idx > 0:
                session.advance_to(cp.as_of, note=f"{cp.checkpoint_id}:{cp.phase}")
            as_of = session.clock.as_of_date()
            rows: list[dict[str, Any]] = []
            for t in norm_tickers:
                # Raw virtual_clock view (uses metrics_engine.filing_date, may lag 1-2y due to comparative copies)
                fin_raw = read_financial_periods_pit(sb_cfg, t, clock=session.clock, limit=None)
                fmap = first_filed_maps[t]
                # Corrected lab PoT view using earliest primary-form filed date from companyfacts.json
                visible_ff: list[dict[str, Any]] = []
                excluded_ff_future = 0
                for r in all_fin_by_ticker.get(t, []):
                    key = (str(r.get("period_type") or ""), str(r.get("period_end_date") or ""))
                    ff = fmap.get(key) or (str(r.get("filing_date")) if r.get("filing_date") else None)
                    if not ff or ff > as_of:
                        excluded_ff_future += 1
                        continue
                    item = dict(r)
                    item["effective_first_filing_date"] = ff
                    visible_ff.append(item)
                q_rows = [r for r in visible_ff if r.get("period_type") == "quarterly"]
                latest_q = (
                    max(q_rows, key=lambda r: (str(r.get("period_end_date") or ""), str(r.get("effective_first_filing_date") or "")))
                    if q_rows
                    else (visible_ff[0] if visible_ff else None)
                )

                for r in visible_ff:
                    f_date = str(r.get("effective_first_filing_date") or "")
                    if not f_date or f_date > as_of:
                        leak_violations.append(
                            f"[{cp.checkpoint_id}] {t} financial_period first_filing_date={f_date!r} > as_of={as_of}"
                        )

                for r in fin_raw["rows"]:
                    rf = str(r.get("filing_date") or "")
                    if not rf or rf > as_of:
                        leak_violations.append(
                            f"[{cp.checkpoint_id}] {t} raw_pit_reader filing_date={rf!r} > as_of={as_of}"
                        )

                ins = read_insider_trades_pit(sb_cfg, t, clock=session.clock, limit=5)
                for ir in ins["rows"]:
                    if_date = str(ir.get("filing_date") or "")
                    if not if_date or if_date > as_of:
                        leak_violations.append(
                            f"[{cp.checkpoint_id}] {t} insider_trade filing_date={if_date!r} > as_of={as_of}"
                        )

                price, price_date = read_latest_price_pit(sb_cfg, t, clock=session.clock)
                if price_date is not None and price_date > as_of:
                    leak_violations.append(
                        f"[{cp.checkpoint_id}] {t} price_date={price_date!r} > as_of={as_of}"
                    )

                rows.append(
                    {
                        "ticker": t,
                        "visible_periods": len(visible_ff),
                        "excluded_future_filed": excluded_ff_future,
                        "raw_visible_periods": len(fin_raw["rows"]),
                        "excluded_missing_filing_date": fin_raw["excluded_missing_filing_date"],
                        "latest_filing_date": latest_q.get("effective_first_filing_date") if latest_q else None,
                        "raw_latest_filing_date": latest_q.get("filing_date") if latest_q else None,
                        "latest_period_end_date": latest_q.get("period_end_date") if latest_q else None,
                        "revenue": latest_q.get("revenue") if latest_q else None,
                        "gross_margin": latest_q.get("gross_margin") if latest_q else None,
                        "operating_margin": latest_q.get("operating_margin") if latest_q else None,
                        "dio": latest_q.get("dio") if latest_q else None,
                        "capex_to_dep": latest_q.get("capex_to_dep") if latest_q else None,
                        "fcf_standard": latest_q.get("fcf_standard") if latest_q else None,
                        "roic": latest_q.get("roic") if latest_q else None,
                        "visible_insider_trades_sample": len(ins["rows"]),
                        "latest_price": price,
                        "latest_price_date": price_date,
                    }
                )

            checkpoint_results.append(
                {
                    "checkpoint_id": cp.checkpoint_id,
                    "as_of": as_of,
                    "phase": cp.phase,
                    "polarity": cp.polarity,
                    "description": cp.description,
                    "rows": rows,
                }
            )
    finally:
        if not keep_sandbox:
            session.cleanup()

    after_fp = compute_prod_fingerprint(prod_config.data_dir)
    prod_untouched = before_fp == after_fp
    status = "ok" if (network_gate_verified and prod_untouched and not leak_violations) else "failed"

    report: dict[str, Any] = {
        "status": status,
        "lab_root": str(root),
        "sandbox_id": session.session_id,
        "cleaned_up": not keep_sandbox,
        "network_gate_verified": network_gate_verified,
        "prod_data_untouched": prod_untouched,
        "first_filed_indexed_rows": sum(first_filed_counts.values()),
        "lagged_raw_filing_rows_detected": lagged_filing_rows,
        "leak_violations": leak_violations,
        "tickers": norm_tickers,
        "checkpoints": checkpoint_results,
    }
    if write_report:
        audit_dir = root / "audits"
        atomic_write_text(
            audit_dir / "s1_pot_audit.json",
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        )
        atomic_write_text(
            audit_dir / "s1_pot_audit.md",
            _render_audit_markdown(report),
        )
    return report
