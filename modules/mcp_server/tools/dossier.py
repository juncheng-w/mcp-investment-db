"""Read-only dossier aggregation, company listing, and archived briefing retrieval."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from modules.briefing_engine import (
    build_confidence_audit,
    build_theme_hub_catalog,
    extract_theme_mentions,
    gather_ticker_dossier_inputs,
    load_evidence_links,
    load_layered_owner_notes,
    normalize_theme_id,
    query_links_for_ticker,
)
from modules.core_store import AppConfig, get_db_connection, init_workspace, validate_ticker
from modules.delta_monitor import get_ticker_policy, load_tracking_policy
from modules.qualitative_curator import infer_deterministic_risk_traits

from ..owner_notes import _extract_existing_risk_traits
from .common import ToolExecutionError

_COMPACT_QUARTER_FIELDS = (
    "fiscal_year",
    "fiscal_period",
    "period_end_date",
    "filing_date",
    "revenue",
    "gross_margin",
    "operating_margin",
    "ebitda",
    "ocf",
    "capex",
    "fcf_ex_sbc",
    "capex_to_dep",
    "dio",
    "net_debt_to_ebitda",
    "interest_coverage",
    "roic",
    "rpo_backlog",
)

_COMPACT_ANNUAL_FIELDS = _COMPACT_QUARTER_FIELDS + (
    "fcf_standard",
    "sbc_to_revenue",
    "net_debt",
    "diluted_shares",
    "source",
)


def _compact_period_row(row: dict[str, Any] | None, fields: tuple[str, ...]) -> dict[str, Any] | None:
    if row is None:
        return None
    return {k: row.get(k) for k in fields if k in row}


def _deduplicate_ticker_links(
    links: dict[str, list[dict[str, Any]]],
    ticker: str,
) -> list[dict[str, Any]]:
    norm_t = ticker.upper()
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for bucket in ("outgoing", "incoming", "cross_company"):
        for item in links.get(bucket) or []:
            lid = str(item.get("link_id") or "")
            key = lid or f"{item.get('source_id')}->{item.get('relation')}->{item.get('target_id')}"
            if key in seen:
                continue
            seen.add(key)
            src_t = str(item.get("source_ticker") or "").upper()
            dst_t = str(item.get("target_ticker") or "").upper()
            if src_t == norm_t and dst_t == norm_t:
                direction, scope = "self", "intra_company"
            elif src_t == norm_t:
                direction, scope = "outgoing", "cross_company"
            else:
                direction, scope = "incoming", "cross_company"
            enriched = dict(item)
            enriched["direction"] = direction
            enriched["scope"] = scope
            out.append(enriched)
    return out


def _aggregate_insider_trades(trades: list[dict[str, Any]]) -> dict[str, Any]:
    """按 同日+同人+同交易类型+10b5-1 聚合公开市场买卖（P/S），并折叠 M-Exercise / F-TaxWithhold 等非市场噪音。"""
    non_market_counts: dict[str, int] = {}
    buckets: dict[tuple[Any, ...], dict[str, Any]] = {}

    for tr in trades:
        ttype = str(tr.get("transaction_type") or "UNKNOWN")
        if not ttype.startswith(("P", "S")):
            non_market_counts[ttype] = non_market_counts.get(ttype, 0) + 1
            continue
        tdate = tr.get("transaction_date") or tr.get("filing_date") or "UNKNOWN"
        name = tr.get("insider_name") or "UNKNOWN"
        title = tr.get("insider_title")
        plan = tr.get("is_10b5_1")
        key = (tdate, name, ttype, plan)
        shares = float(tr.get("shares") or 0.0)
        val = float(tr.get("total_value") or 0.0)
        if key not in buckets:
            buckets[key] = {
                "transaction_date": tdate,
                "insider_name": name,
                "insider_title": title,
                "transaction_type": ttype,
                "is_10b5_1": plan,
                "fill_count": 1,
                "total_shares": shares,
                "total_value": val,
            }
        else:
            b = buckets[key]
            b["fill_count"] += 1
            b["total_shares"] += shares
            b["total_value"] += val

    market_trades: list[dict[str, Any]] = []
    for b in sorted(buckets.values(), key=lambda x: str(x["transaction_date"]), reverse=True):
        sh = b["total_shares"]
        tv = b["total_value"]
        b["total_shares"] = round(sh, 2)
        b["total_value"] = round(tv, 2)
        b["weighted_avg_price"] = round(tv / sh, 4) if sh > 0 and tv > 0 else None
        market_trades.append(b)

    return {
        "market_trades_aggregated": market_trades[:15],
        "non_market_folded_counts": non_market_counts,
    }


def _compact_knowledge(kb: dict[str, Any] | None) -> dict[str, Any] | None:
    if kb is None:
        return None
    return {
        "archetype": kb.get("archetype"),
        "updated_at": kb.get("updated_at"),
        "profile": kb.get("profile"),
        "cycle_timeline": kb.get("cycle_timeline"),
        "promise_tracker": kb.get("promise_tracker"),
        "red_team": kb.get("red_team"),
    }


def _read_decision_dossier(
    config: AppConfig,
    tickers: list[str],
    *,
    detail_level: str = "compact",
) -> dict[str, Any]:
    level = detail_level.strip().lower()
    if level not in ("compact", "standard", "full"):
        raise ToolExecutionError(
            f"detail_level must be 'compact', 'standard', or 'full'; got: {detail_level!r}"
        )

    links_doc = load_evidence_links(config)
    layered_notes = load_layered_owner_notes(
        config, tickers=tickers, evidence_links_doc=links_doc
    )
    dossiers: list[dict[str, Any]] = []
    for t in tickers:
        try:
            bundle = gather_ticker_dossier_inputs(config, t)
        except ValueError as exc:
            note_path = config.owner_notes_dir / f"{t}.md"
            if note_path.is_file():
                note_txt = note_path.read_text(encoding="utf-8")
                t_themes = sorted(
                    set(layered_notes["linked_themes_by_ticker"].get(t, []))
                    | set(extract_theme_mentions(note_txt))
                )
                for tid in t_themes:
                    if tid in layered_notes["relevant_theme_notes"]:
                        continue
                    try:
                        _, slug = normalize_theme_id(tid)
                    except ValueError:
                        continue
                    t_path = config.owner_notes_dir / "_themes" / f"{slug}.md"
                    if t_path.is_file():
                        layered_notes["relevant_theme_notes"][tid] = t_path.read_text(
                            encoding="utf-8"
                        )
                dossiers.append(
                    {
                        "ticker": t,
                        "in_database": False,
                        "note_only": True,
                        "linked_themes": t_themes,
                        "risk_traits": _extract_existing_risk_traits(note_txt),
                        "owner_notes_L2": note_txt,
                        "note": (
                            "Owner research note only (not yet ingested into SQLite); "
                            "request user approval before running dispatch_ingest_and_metrics."
                        ),
                    }
                )
                continue
            raise ToolExecutionError(str(exc)) from exc
        conf = build_confidence_audit(bundle)
        links = query_links_for_ticker(links_doc, t)
        trades = bundle.get("insider_trades") or []
        t_themes = layered_notes["linked_themes_by_ticker"].get(t, [])
        t_traits = sorted(
            set(infer_deterministic_risk_traits(bundle))
            | set(_extract_existing_risk_traits(bundle.get("owner_note") or ""))
        )

        if level in ("compact", "standard"):
            latest_ann = _compact_period_row((bundle.get("annuals") or [None])[0], _COMPACT_ANNUAL_FIELDS)
            recent_q = [
                _compact_period_row(q, _COMPACT_QUARTER_FIELDS)
                for q in (bundle.get("quarterlies") or [])[:4]
            ]
            entry: dict[str, Any] = {
                "ticker": t,
                "company": bundle["company"],
                "period_alignment": bundle["period_alignment"],
                "latest_annual": latest_ann,
                "recent_quarterlies": recent_q,
                "valuation_snapshot": bundle.get("valuation_snapshot"),
                "latest_rpo": bundle.get("latest_rpo"),
                "confidence_audit": conf,
                "curated_knowledge_L1": _compact_knowledge(bundle.get("knowledge")),
                "linked_themes": t_themes,
                "risk_traits": t_traits,
                "owner_notes_L2": bundle.get("owner_note"),
                "evidence_links": _deduplicate_ticker_links(links, t),
            }
            if level == "standard":
                entry["insider_trades_aggregated"] = _aggregate_insider_trades(trades)
            dossiers.append(entry)
        else:
            dossiers.append(
                {
                    "ticker": t,
                    "company": bundle["company"],
                    "period_alignment": bundle["period_alignment"],
                    "latest_annual": (bundle.get("annuals") or [None])[0],
                    "recent_quarterlies": (bundle.get("quarterlies") or [])[:4],
                    "valuation_snapshot": bundle.get("valuation_snapshot"),
                    "latest_rpo": bundle.get("latest_rpo"),
                    "confidence_audit": conf,
                    "insider_trades_aggregated": _aggregate_insider_trades(trades),
                    "recent_insider_trades_raw": trades[:12],
                    "curated_knowledge_L1": bundle.get("knowledge"),
                    "linked_themes": t_themes,
                    "risk_traits": t_traits,
                    "owner_notes_L2": bundle.get("owner_note"),
                    "evidence_links": _deduplicate_ticker_links(links, t),
                }
            )
    return {
        "detail_level": level,
        "note": (
            "Aggregated deterministically from local storage (0 LLM tokens): includes objective TTM/FY/Latest-Q "
            "financials, through-cycle valuation percentiles, source coverage audit, citation-verified "
            "qualitative records, layered research notes (macro, theme, ticker), and deduplicated "
            "evidence links. Use these facts alongside external research to form independent conclusions "
            "and open-universe proposals, keeping verified database facts distinct from external assumptions."
        ),
        "owner_macro_context_L2": layered_notes["market_macro"],
        "owner_theme_notes_L2": layered_notes["relevant_theme_notes"],
        "theme_hub_catalog": build_theme_hub_catalog(config),
        "dossiers": dossiers,
    }


def _list_companies(config: AppConfig) -> dict[str, Any]:
    init_workspace(config)
    conn = get_db_connection(config)
    try:
        rows = conn.execute(
            "SELECT ticker, company_name, archetype, archetype_confirmed_by_owner, updated_at "
            "FROM companies ORDER BY ticker"
        ).fetchall()
    finally:
        conn.close()

    policy_doc = load_tracking_policy(config)
    tier_counts: dict[str, int] = {
        "core": 0,
        "strike_zone": 0,
        "watchlist": 0,
        "archived": 0,
        "excluded": 0,
    }
    items: list[dict[str, Any]] = []
    for r in rows:
        t = r["ticker"]
        bundle = gather_ticker_dossier_inputs(config, t)
        conf = build_confidence_audit(bundle)
        snap = bundle.get("valuation_snapshot") or {}
        pa = bundle.get("period_alignment") or {}
        pol = get_ticker_policy(policy_doc, t)
        tier_val = str(pol.get("tier") or "watchlist")
        tier_counts[tier_val] = tier_counts.get(tier_val, 0) + 1
        items.append(
            {
                "ticker": t,
                "company_name": r["company_name"],
                "archetype": r["archetype"],
                "archetype_confirmed_by_owner": bool(r["archetype_confirmed_by_owner"]),
                "tracking_tier": tier_val,
                "patrol_enabled": bool(pol.get("patrol_enabled", True)),
                "rss_enabled": bool(pol.get("rss_enabled", True)),
                "strike_zone_val_pctile": pol.get("strike_zone_val_pctile"),
                "auto_escalate": bool(pol.get("auto_escalate", False)),
                "tracking_notes": pol.get("notes") or "",
                "price": snap.get("price"),
                "snapshot_date": snap.get("snapshot_date"),
                "market_cap_usd": snap.get("market_cap"),
                "pb": snap.get("pb"),
                "pb_hist_percentile": snap.get("pb_hist_percentile"),
                "ev_ebitda": snap.get("ev_ebitda"),
                "ev_ebitda_hist_percentile": snap.get("ev_ebitda_hist_percentile"),
                "fcf_yield_ex_sbc": snap.get("fcf_yield_ex_sbc"),
                "ttm_basis": pa.get("ttm_basis_label"),
                "overall_coverage": conf["overall_coverage"],
                "history_years_used": conf["history_years_used"],
                "verified_citations_count": conf["verified_citations_count"],
                "upcoming_catalysts": conf["upcoming_catalysts"],
                "gaps": conf["gaps"],
                "has_owner_note": bundle.get("owner_note") is not None,
            }
        )
    layered_notes = load_layered_owner_notes(config)
    db_tickers = {r["ticker"] for r in rows}
    note_only_tickers: list[str] = []
    if config.owner_notes_dir.is_dir():
        for md_path in sorted(config.owner_notes_dir.glob("*.md")):
            if md_path.name.startswith(("_", ".")):
                continue
            try:
                t_sym = validate_ticker(md_path.stem)
            except ValueError:
                continue
            if t_sym not in db_tickers:
                note_only_tickers.append(t_sym)
    return {
        "count": len(items),
        "tracking_tier_counts": tier_counts,
        "owner_context_summary": {
            "has_market_macro": layered_notes["has_market_macro"],
            "theme_notes_available": layered_notes["all_theme_ids_with_notes"],
            "note_only_tickers": note_only_tickers,
        },
        "companies": items,
    }


def _get_latest_briefing(
    config: AppConfig,
    *,
    report_name: str | None = None,
    max_chars: int = 40000,
) -> dict[str, Any]:
    bdir = config.data_dir / "05_briefings"
    if not bdir.is_dir():
        return {"available_reports": [], "selected_report": None}

    files = sorted(bdir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    available = [{"name": p.name, "size_bytes": p.stat().st_size} for p in files]
    if not files:
        return {"available_reports": [], "selected_report": None}

    if report_name:
        safe_name = Path(report_name).name
        if not safe_name.endswith(".md"):
            safe_name += ".md"
        target = bdir / safe_name
        if not target.is_file():
            raise ToolExecutionError(f"Briefing file not found: {report_name}")
    else:
        target = files[0]

    content = target.read_text(encoding="utf-8")
    truncated = len(content) > max_chars
    return {
        "available_reports": available,
        "selected_report": {
            "name": target.name,
            "truncated": truncated,
            "content": content[:max_chars],
        },
    }
