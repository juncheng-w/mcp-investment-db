"""Live Cards API handlers for modules/web_console (RFC-015, ADR-030).

Delegates strictly to modules.live_cards shared L2 service.
Zero direct SQL, zero absolute paths in responses.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote

from modules.live_cards import (
    LiveCardError,
    LiveCardNotFoundError,
    archive_card,
    build_market_pulse,
    commit_proposal,
    discard_proposal,
    evaluate_all_active_cards,
    evaluate_card,
    get_card,
    get_live_card_schema_doc,
    list_card_history,
    list_cards,
    list_proposals,
    load_runtime_state,
    render_card_brief_markdown,
    rollback_card,
    save_card_direct,
)
from modules.live_cards.pipeline_task import run_live_cards_refresh_pipeline
from modules.mcp_server.config import McpServerConfig

from .api import WebUiError, WebUiNotFoundError

_ABS_PATH_RE = re.compile(r"(?:/[A-Za-z0-9_.\- ]+){2,}")


def _sanitize(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _sanitize(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize(x) for x in obj]
    if isinstance(obj, str):
        return _ABS_PATH_RE.sub("<path>", obj)
    return obj


def _card_summary(card: dict[str, Any], state: dict[str, Any] | None) -> dict[str, Any]:
    doms = (state or {}).get("dominoes_eval") or []
    return {
        "card_id": card["card_id"],
        "title": card["title"],
        "card_kind": card["card_kind"],
        "status": card["status"],
        "revision": card.get("revision", 0),
        "updated_at": card.get("updated_at"),
        "horizon_window": card.get("horizon_window") or {},
        "linked_entities": card.get("linked_entities") or {},
        "alert_level": (state or {}).get("alert_level", "normal"),
        "as_of_date": (state or {}).get("as_of_date"),
        "domino_confirmed": sum(1 for d in doms if d.get("effective_status") == "confirmed"),
        "domino_total": len(doms),
    }


_ALERT_RANK = {"alert": 3, "watch": 2, "normal": 1}


def dispatch_cards_get(path: str, qs: dict[str, str], config: McpServerConfig) -> dict[str, Any] | None:
    if not path.startswith("/api/ui/cards"):
        return None
    try:
        if path == "/api/ui/cards":
            status_f = str(qs.get("status") or "").strip().lower() or None
            cards = list_cards(config.app, status=status_f)
            summaries = [_card_summary(c, load_runtime_state(config.app, c["card_id"])) for c in cards]
            summaries.sort(
                key=lambda s: (
                    1 if s["status"] == "active" else 0,
                    _ALERT_RANK.get(str(s["alert_level"]), 0),
                    str(s.get("updated_at") or ""),
                ),
                reverse=True,
            )
            return _sanitize({
                "cards": summaries,
                "pending_proposals": list_proposals(config.app, status="pending"),
                "market_pulse": build_market_pulse(config.app),
            })
        if path == "/api/ui/cards/schema":
            return _sanitize(get_live_card_schema_doc(config.app))
        if path.startswith("/api/ui/cards/"):
            cid = unquote(path[len("/api/ui/cards/"):]).strip()
            if not cid or "/" in cid:
                raise WebUiError("非法的 card_id")
            card = get_card(config.app, cid)
            state = load_runtime_state(config.app, cid)
            return _sanitize({
                "card": card,
                "state": state,
                "history": list_card_history(config.app, cid),
                "brief_markdown": render_card_brief_markdown(card, state),
            })
    except LiveCardNotFoundError as exc:
        raise WebUiNotFoundError(_ABS_PATH_RE.sub("<path>", str(exc))[:240]) from exc
    except (LiveCardError, ValueError) as exc:
        raise WebUiError(_ABS_PATH_RE.sub("<path>", str(exc))[:240]) from exc
    return None


def dispatch_cards_post(path: str, body: dict[str, Any], config: McpServerConfig) -> dict[str, Any] | None:
    if not path.startswith("/api/ui/cards"):
        return None
    try:
        if path == "/api/ui/cards/save":
            spec = body.get("spec")
            if not isinstance(spec, dict):
                raise WebUiError("spec 必须是 JSON 对象")
            exp_rev = body.get("expected_revision")
            saved = save_card_direct(
                config.app,
                spec,
                updated_by="owner_webui",
                expected_revision=int(exp_rev) if exp_rev is not None else None,
            )
            state = evaluate_card(config.app, saved["card_id"], persist=True)
            return _sanitize({
                "card": saved,
                "state": state,
                "history": list_card_history(config.app, saved["card_id"]),
                "brief_markdown": render_card_brief_markdown(saved, state),
            })
        if path == "/api/ui/cards/refresh":
            cid = str(body.get("card_id") or "").strip() or None
            with_ai = bool(body.get("with_ai", False))
            if with_ai:
                res = run_live_cards_refresh_pipeline(config.app, {"card_id": cid, "with_ai": True})
                return _sanitize({"mode": "pipeline_dry_run", "result": res})
            if cid:
                st = evaluate_card(config.app, cid, persist=True)
                card = get_card(config.app, cid)
                return _sanitize({"card": card, "state": st, "brief_markdown": render_card_brief_markdown(card, st)})
            states = evaluate_all_active_cards(config.app)
            return _sanitize({"refreshed": len(states), "cards": [{"card_id": s["card_id"], "alert_level": s["alert_level"]} for s in states]})
        if path == "/api/ui/cards/proposal/commit":
            pid = str(body.get("proposal_id") or "").strip()
            spec = commit_proposal(config.app, pid, owner_confirmed=True)
            st = evaluate_card(config.app, spec["card_id"], persist=True)
            return _sanitize({"card": spec, "state": st, "brief_markdown": render_card_brief_markdown(spec, st)})
        if path == "/api/ui/cards/proposal/discard":
            pid = str(body.get("proposal_id") or "").strip()
            prop = discard_proposal(config.app, pid)
            return _sanitize({"proposal_id": prop["proposal_id"], "status": prop["status"]})
        if path == "/api/ui/cards/rollback":
            cid = str(body.get("card_id") or "").strip()
            sname = str(body.get("snapshot_name") or "").strip()
            spec = rollback_card(config.app, cid, sname)
            st = evaluate_card(config.app, spec["card_id"], persist=True)
            return _sanitize({"card": spec, "state": st, "history": list_card_history(config.app, cid)})
        if path == "/api/ui/cards/archive":
            cid = str(body.get("card_id") or "").strip()
            spec = archive_card(config.app, cid, updated_by="owner_webui")
            return _sanitize({"card": spec})
    except LiveCardNotFoundError as exc:
        raise WebUiNotFoundError(_ABS_PATH_RE.sub("<path>", str(exc))[:240]) from exc
    except (LiveCardError, ValueError) as exc:
        raise WebUiError(_ABS_PATH_RE.sub("<path>", str(exc))[:240]) from exc
    raise WebUiNotFoundError(f"Unknown cards endpoint: {path}")
