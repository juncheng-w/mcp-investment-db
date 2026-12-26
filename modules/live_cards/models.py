"""Single Source of Truth (SSOT) schema & validation for declarative Live Cards (RFC-015, L2)."""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote

from modules.core_store import AppConfig
from modules.macro_ingestor import load_catalog

from .expr_eval import ExprValidationError, validate_expression

CARD_SCHEMA_VERSION = "1.0.0"

CARD_KINDS: tuple[str, ...] = (
    "tactical_playbook",
    "domino_chain",
    "sector_attribution",
    "thesis_watchlist",
)
CARD_STATUSES: tuple[str, ...] = ("active", "paused", "archived")
WIDGET_TYPES: tuple[str, ...] = (
    "metric_strip",
    "signal_matrix",
    "catalyst_timeline",
    "domino_tracker",
    "live_markdown",
)
SIGNAL_TONES: tuple[str, ...] = ("neutral", "watch", "alert")
TRIGGER_MODES: tuple[str, ...] = ("all", "any", "at_least")
DOMINO_STATUSES: tuple[str, ...] = ("pending", "approaching", "confirmed", "invalidated")
METRIC_FORMATS: tuple[str, ...] = ("number", "pct", "price", "ratio", "bps")

TICKER_METRIC_FIELDS: tuple[str, ...] = (
    "price",
    "ret_1d",
    "ret_5d",
    "ret_10d",
    "ret_20d",
    "vol_ratio_5_20",
    "vs_ma20",
    "vs_52h",
    "ev_sales",
    "ev_sales_pctile",
    "ev_ebitda",
    "ev_ebitda_pctile",
    "fcf_yield_ex_sbc",
    "net_buyback_yield",
    "roic",
    "net_debt_to_ebitda",
)
MACRO_METRIC_FIELDS: tuple[str, ...] = (
    "latest",
    "ret_1d",
    "ret_5d",
    "ret_10d",
    "ret_20d",
    "chg_5d",
    "vol_ratio_5_20",
)

_CARD_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
_ALIAS_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{0,39}$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SAFE_REF_RE = re.compile(r"^(macro|ticker|spread):[A-Za-z0-9_.:/\-]+$")
_FORBIDDEN_CMD_RE = re.compile(
    r"(?:\b(?:buy\s+now|sell\s+now|strong\s+buy|strong\s+sell|target\s+price|"
    r"price\s+target|recommend\s+buying|recommend\s+selling|all[- ]in)\b|"
    r"立即买入|立即卖出|强烈推荐|目标价|抄底)",
    re.IGNORECASE,
)


class LiveCardError(ValueError):
    """Validation, permission, clock-isolation, or storage error in live_cards."""


class LiveCardNotFoundError(LiveCardError):
    """Raised when a requested card_id or proposal_id does not exist."""


def _req_date(val: Any, field: str) -> str:
    s = str(val or "").strip()
    if not _ISO_DATE_RE.fullmatch(s):
        raise LiveCardError(f"{field} must be YYYY-MM-DD, got {val!r}")
    try:
        date.fromisoformat(s)
    except ValueError as exc:
        raise LiveCardError(f"{field} is not a valid date: {val!r}") from exc
    return s


def _opt_date(val: Any, field: str) -> str | None:
    if val is None or str(val).strip() == "":
        return None
    return _req_date(val, field)


def _check_no_trading_cmd(text: str, field: str) -> str:
    if _FORBIDDEN_CMD_RE.search(text):
        raise LiveCardError(f"{field} contains forbidden trading-command language")
    return text


def _validate_metric_strip(w: dict[str, Any]) -> dict[str, Any]:
    raw_items = w.get("items")
    if not isinstance(raw_items, list) or not raw_items or len(raw_items) > 20:
        raise LiveCardError("metric_strip requires 1..20 items")
    items: list[dict[str, Any]] = []
    aliases: set[str] = set()
    for idx, it in enumerate(raw_items):
        if not isinstance(it, dict):
            raise LiveCardError(f"metric_strip.items[{idx}] must be an object")
        alias = str(it.get("alias") or "").strip()
        if not _ALIAS_RE.fullmatch(alias):
            raise LiveCardError(f"Invalid metric alias {alias!r}")
        if alias in aliases:
            raise LiveCardError(f"Duplicate metric alias {alias!r} in metric_strip")
        aliases.add(alias)
        ref = str(it.get("ref") or "").strip()
        if not _SAFE_REF_RE.fullmatch(ref):
            raise LiveCardError(f"Invalid metric ref {ref!r}")
        label = _check_no_trading_cmd(str(it.get("label") or alias).strip()[:48], f"metric_strip[{alias}].label")
        fmt = str(it.get("format") or "number").strip().lower()
        if fmt not in METRIC_FORMATS:
            raise LiveCardError(f"Invalid metric format {fmt!r}")
        windows = [str(x).strip().lower() for x in (it.get("windows") or []) if str(x).strip()]
        hl = str(it.get("highlight_expr") or "").strip() or None
        if hl:
            try:
                validate_expression(hl)
            except ExprValidationError as exc:
                raise LiveCardError(f"metric_strip[{alias}].highlight_expr invalid: {exc}") from exc
        items.append({"alias": alias, "ref": ref, "label": label, "format": fmt, "windows": windows[:4], "highlight_expr": hl})
    return {"type": "metric_strip", "title": str(w.get("title") or "核心指标").strip()[:60], "items": items}


def _validate_signal_matrix(w: dict[str, Any]) -> dict[str, Any]:
    raw_sigs = w.get("signals")
    if not isinstance(raw_sigs, list) or not raw_sigs or len(raw_sigs) > 12:
        raise LiveCardError("signal_matrix requires 1..12 signals")
    sigs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, sg in enumerate(raw_sigs):
        if not isinstance(sg, dict):
            raise LiveCardError(f"signal_matrix.signals[{idx}] must be an object")
        sid = str(sg.get("signal_id") or f"sig_{idx+1}").strip()[:40]
        if sid in seen:
            raise LiveCardError(f"Duplicate signal_id {sid!r}")
        seen.add(sid)
        label = _check_no_trading_cmd(str(sg.get("label") or sid).strip()[:64], f"signal[{sid}].label")
        tone = str(sg.get("tone") or "neutral").strip().lower()
        if tone not in SIGNAL_TONES:
            raise LiveCardError(f"Invalid signal tone {tone!r}")
        mode = str(sg.get("trigger_mode") or "all").strip().lower()
        if mode not in TRIGGER_MODES:
            raise LiveCardError(f"Invalid trigger_mode {mode!r}")
        raw_conds = sg.get("conditions")
        if not isinstance(raw_conds, list) or not raw_conds or len(raw_conds) > 10:
            raise LiveCardError(f"signal[{sid}] requires 1..10 conditions")
        conds: list[dict[str, str]] = []
        for c_idx, cd in enumerate(raw_conds):
            if not isinstance(cd, dict):
                raise LiveCardError(f"signal[{sid}].conditions[{c_idx}] must be an object")
            expr = str(cd.get("expr") or "").strip()
            try:
                validate_expression(expr)
            except ExprValidationError as exc:
                raise LiveCardError(f"signal[{sid}].conditions[{c_idx}] invalid expr: {exc}") from exc
            conds.append({"label": str(cd.get("label") or expr).strip()[:80], "expr": expr})
        min_hits = int(sg.get("min_hits") or (len(conds) if mode == "all" else 1))
        min_hits = max(1, min(min_hits, len(conds)))
        sigs.append({
            "signal_id": sid,
            "label": label,
            "tone": tone,
            "description": _check_no_trading_cmd(str(sg.get("description") or "").strip()[:240], f"signal[{sid}].description"),
            "trigger_mode": mode,
            "min_hits": min_hits,
            "conditions": conds,
        })
    return {"type": "signal_matrix", "title": str(w.get("title") or "反应函数信号灯").strip()[:60], "signals": sigs}


def _validate_catalyst_timeline(w: dict[str, Any]) -> dict[str, Any]:
    raw_evs = w.get("events")
    if not isinstance(raw_evs, list) or not raw_evs or len(raw_evs) > 24:
        raise LiveCardError("catalyst_timeline requires 1..24 events")
    events: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, ev in enumerate(raw_evs):
        if not isinstance(ev, dict):
            raise LiveCardError(f"catalyst_timeline.events[{idx}] must be an object")
        eid = str(ev.get("event_id") or f"ev_{idx+1}").strip()[:40]
        if eid in seen:
            raise LiveCardError(f"Duplicate event_id {eid!r}")
        seen.add(eid)
        sdate = _req_date(ev.get("start_date"), f"events[{eid}].start_date")
        edate = _opt_date(ev.get("end_date"), f"events[{eid}].end_date")
        if edate and edate < sdate:
            raise LiveCardError(f"events[{eid}].end_date cannot precede start_date")
        events.append({
            "event_id": eid,
            "start_date": sdate,
            "end_date": edate,
            "title": _check_no_trading_cmd(str(ev.get("title") or eid).strip()[:80], f"events[{eid}].title"),
            "bull_case": _check_no_trading_cmd(str(ev.get("bull_case") or "").strip()[:160], f"events[{eid}].bull_case"),
            "falsification_trigger": _check_no_trading_cmd(str(ev.get("falsification_trigger") or "").strip()[:200], f"events[{eid}].falsification_trigger"),
            "linked_symbols": [str(s).strip().upper() for s in (ev.get("linked_symbols") or []) if str(s).strip()][:10],
        })
    return {"type": "catalyst_timeline", "title": str(w.get("title") or "关键证伪日历").strip()[:60], "events": events}


def _validate_domino_tracker(w: dict[str, Any]) -> dict[str, Any]:
    origin = w.get("origin_event") or {}
    if not isinstance(origin, dict):
        raise LiveCardError("domino_tracker.origin_event must be an object")
    origin_out = {
        "date": _opt_date(origin.get("date"), "origin_event.date"),
        "title": str(origin.get("title") or "").strip()[:120],
        "mechanism": str(origin.get("mechanism") or "").strip()[:320],
    }
    raw_doms = w.get("dominoes")
    if not isinstance(raw_doms, list) or not raw_doms or len(raw_doms) > 12:
        raise LiveCardError("domino_tracker requires 1..12 dominoes")
    dominoes: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, dm in enumerate(raw_doms):
        if not isinstance(dm, dict):
            raise LiveCardError(f"domino_tracker.dominoes[{idx}] must be an object")
        did = str(dm.get("domino_id") or f"d{idx+1}").strip()[:40]
        if did in seen:
            raise LiveCardError(f"Duplicate domino_id {did!r}")
        seen.add(did)
        st = str(dm.get("status") or "pending").strip().lower()
        if st not in DOMINO_STATUSES:
            raise LiveCardError(f"Invalid domino status {st!r}")
        hints = dm.get("match_hints") or {}
        if not isinstance(hints, dict):
            raise LiveCardError(f"domino[{did}].match_hints must be an object")
        dominoes.append({
            "domino_id": did,
            "order": int(dm.get("order") or (idx + 1)),
            "title": _check_no_trading_cmd(str(dm.get("title") or did).strip()[:100], f"domino[{did}].title"),
            "expected_evidence": _check_no_trading_cmd(str(dm.get("expected_evidence") or "").strip()[:240], f"domino[{did}].expected_evidence"),
            "match_hints": {
                "tracks": [str(x).strip() for x in (hints.get("tracks") or []) if str(x).strip()][:8],
                "tickers": [str(x).strip().upper() for x in (hints.get("tickers") or []) if str(x).strip()][:12],
                "keywords": [str(x).strip().lower() for x in (hints.get("keywords") or []) if str(x).strip()][:16],
            },
            "status": st,
            "manual_override": bool(dm.get("manual_override", False)),
        })
    return {
        "type": "domino_tracker",
        "title": str(w.get("title") or "骨牌 / 事件链追踪").strip()[:60],
        "origin_event": origin_out,
        "dominoes": dominoes,
    }


def _validate_live_markdown(w: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "live_markdown",
        "title": str(w.get("title") or "自动观察日志").strip()[:60],
        "auto_log_enabled": bool(w.get("auto_log_enabled", True)),
    }


_WIDGET_VALIDATORS = {
    "metric_strip": _validate_metric_strip,
    "signal_matrix": _validate_signal_matrix,
    "catalyst_timeline": _validate_catalyst_timeline,
    "domino_tracker": _validate_domino_tracker,
    "live_markdown": _validate_live_markdown,
}


def validate_card_spec(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a declarative Live Card spec against schema 1.0.0."""
    if not isinstance(raw, dict):
        raise LiveCardError("Card spec must be a JSON object")
    cid = str(raw.get("card_id") or "").strip()
    if not _CARD_ID_RE.fullmatch(cid):
        raise LiveCardError(f"Invalid card_id {cid!r}; expected lowercase slug (2..64 chars)")
    title = _check_no_trading_cmd(str(raw.get("title") or "").strip(), "title")
    if not title or len(title) > 80:
        raise LiveCardError("title must be 1..80 chars")
    kind = str(raw.get("card_kind") or "tactical_playbook").strip().lower()
    if kind not in CARD_KINDS:
        raise LiveCardError(f"Invalid card_kind {kind!r}; expected {CARD_KINDS}")
    status = str(raw.get("status") or "active").strip().lower()
    if status not in CARD_STATUSES:
        raise LiveCardError(f"Invalid status {status!r}; expected {CARD_STATUSES}")

    hw = raw.get("horizon_window") or {}
    if not isinstance(hw, dict):
        raise LiveCardError("horizon_window must be an object")
    h_start = _opt_date(hw.get("start_date"), "horizon_window.start_date")
    h_end = _opt_date(hw.get("end_date"), "horizon_window.end_date")
    if h_start and h_end and h_end < h_start:
        raise LiveCardError("horizon_window.end_date cannot precede start_date")

    le = raw.get("linked_entities") or {}
    if not isinstance(le, dict):
        raise LiveCardError("linked_entities must be an object")
    linked = {
        "tickers": sorted({str(x).strip().upper() for x in (le.get("tickers") or []) if str(x).strip()}),
        "themes": sorted({str(x).strip() for x in (le.get("themes") or []) if str(x).strip()}),
        "series": sorted({str(x).strip().lower() for x in (le.get("series") or []) if str(x).strip()}),
    }

    raw_widgets = raw.get("widgets")
    if not isinstance(raw_widgets, list) or not raw_widgets or len(raw_widgets) > 12:
        raise LiveCardError("widgets must be a non-empty list of 1..12 items")
    widgets: list[dict[str, Any]] = []
    for idx, w in enumerate(raw_widgets):
        if not isinstance(w, dict):
            raise LiveCardError(f"widgets[{idx}] must be an object")
        wt = str(w.get("type") or "").strip().lower()
        validator = _WIDGET_VALIDATORS.get(wt)
        if validator is None:
            raise LiveCardError(f"Invalid widget type {wt!r}; expected {WIDGET_TYPES}")
        widgets.append(validator(w))

    cp = raw.get("chart_projection")
    cp_out: dict[str, Any] | None = None
    if cp is not None:
        if not isinstance(cp, dict):
            raise LiveCardError("chart_projection must be an object or null")
        levels_out: list[dict[str, Any]] = []
        for idx, lv in enumerate(list(cp.get("price_levels") or [])[:12]):
            if not isinstance(lv, dict):
                raise LiveCardError(f"chart_projection.price_levels[{idx}] must be an object")
            _check_no_trading_cmd(str(lv.get("label") or ""), f"price_levels[{idx}].label")
            _check_no_trading_cmd(str(lv.get("note") or ""), f"price_levels[{idx}].note")
            levels_out.append(lv)
        zones_out: list[dict[str, Any]] = []
        for idx, zn in enumerate(list(cp.get("price_zones") or [])[:8]):
            if not isinstance(zn, dict):
                raise LiveCardError(f"chart_projection.price_zones[{idx}] must be an object")
            _check_no_trading_cmd(str(zn.get("label") or ""), f"price_zones[{idx}].label")
            _check_no_trading_cmd(str(zn.get("note") or ""), f"price_zones[{idx}].note")
            zones_out.append(zn)
        cp_out = {
            "symbols": [str(x).strip().upper() for x in (cp.get("symbols") or []) if str(x).strip()][:12],
            "price_levels": levels_out,
            "price_zones": zones_out,
            "project_catalysts": bool(cp.get("project_catalysts", True)),
            "project_dominoes": bool(cp.get("project_dominoes", True)),
        }

    return {
        "schema_version": CARD_SCHEMA_VERSION,
        "card_id": cid,
        "title": title,
        "card_kind": kind,
        "status": status,
        "horizon_window": {
            "start_date": h_start,
            "end_date": h_end,
            "label": str(hw.get("label") or "").strip()[:60],
        },
        "linked_entities": linked,
        "widgets": widgets,
        "chart_projection": cp_out,
        "markdown_body": str(raw.get("markdown_body") or ""),
        "revision": int(raw.get("revision") or 0),
        "created_at": str(raw.get("created_at") or ""),
        "updated_at": str(raw.get("updated_at") or ""),
        "updated_by": str(raw.get("updated_by") or "owner_webui"),
    }


def _open_ro_sqlite(path: Path) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    uri = f"file:{quote(str(path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def get_live_card_schema_doc(config: AppConfig) -> dict[str, Any]:
    """Export dynamic SSOT schema metadata and available metric/ticker/track menus."""
    macro_ids = sorted(load_catalog().keys())
    tickers: list[str] = []
    conn = _open_ro_sqlite(config.metrics_db_path)
    if conn is not None:
        try:
            tickers = [str(r["ticker"]) for r in conn.execute("SELECT ticker FROM companies ORDER BY ticker")]
        except sqlite3.Error:
            tickers = []
        finally:
            conn.close()
    tracks: list[str] = []
    ic = _open_ro_sqlite(config.curated_kb_dir / "intel_hub.sqlite")
    if ic is not None:
        try:
            tracks = [
                str(r["wind_slug"])
                for r in ic.execute(
                    "SELECT DISTINCT wind_slug FROM atomic_facts WHERE wind_slug IS NOT NULL ORDER BY wind_slug"
                )
            ]
        except sqlite3.Error:
            tracks = []
        finally:
            ic.close()
    return {
        "schema_version": CARD_SCHEMA_VERSION,
        "card_kinds": list(CARD_KINDS),
        "card_statuses": list(CARD_STATUSES),
        "widget_types": list(WIDGET_TYPES),
        "signal_tones": list(SIGNAL_TONES),
        "trigger_modes": list(TRIGGER_MODES),
        "domino_statuses": list(DOMINO_STATUSES),
        "metric_ref_examples": [
            "macro:index.vix",
            "macro:index.ndx:ret_5d",
            "macro:rates.ust_10y",
            "ticker:FTNT:ret_10d",
            "ticker:PANW:ev_sales_pctile",
            "spread:macro:etf.qqq:ret_5d-macro:etf.qqqe:ret_5d",
            "spread:macro:etf.spy:ret_5d-macro:etf.rsp:ret_5d",
        ],
        "macro_metric_fields": list(MACRO_METRIC_FIELDS),
        "ticker_metric_fields": list(TICKER_METRIC_FIELDS),
        "available_macro_series": macro_ids,
        "available_tickers": tickers,
        "available_intel_tracks": tracks,
        "expression_syntax": (
            "Safe AST subset: variable aliases from metric_strip, numeric/bool constants, "
            "+ - * / unary(+/-/not), and/or, comparisons (< <= > >= == !=). "
            "No calls, attributes, indexing, or imports."
        ),
    }
