"""Read-only CockpitOverlayProvider projecting active Live Cards onto K-line charts (RFC-015).

Strictly enforces:
  - Lab mode hard isolation: when mode != "live", returns empty immediately without reading disk.
  - Epistemic domain locked to "mixed", derivation_stage to "derived".
  - Passes all items through cycle_cockpit.overlays.validate_and_filter_overlays (PoT + advice guard).
  - Note: cycle_cockpit overlay contract v1.0 carries price_levels/price_zones/custom_series only;
    project_catalysts/project_dominoes flags are retained in schema for future date-marker expansion.
"""

from __future__ import annotations

from typing import Any

from modules.core_store import AppConfig
from modules.cycle_cockpit.overlays import validate_and_filter_overlays

from .store import list_cards


class LiveCardsOverlayProvider:
    """Projects chart_projection levels/zones from active Live Cards in Live mode only."""

    name = "live_cards"

    def fetch(
        self,
        config: AppConfig,
        *,
        mode: str,
        instrument_type: str,
        symbol: str,
        as_of: str,
    ) -> tuple[dict[str, list[dict[str, Any]]], list[str]]:
        del instrument_type
        empty: dict[str, list[dict[str, Any]]] = {"price_levels": [], "price_zones": [], "custom_series": []}
        # Hard Lab isolation: NEVER touch live _live_cards/ in Lab mode
        if str(mode or "").strip().lower() != "live":
            return empty, []
        target_sym = str(symbol or "").strip().upper()
        if not target_sym:
            return empty, []

        merged_raw: dict[str, list[dict[str, Any]]] = {"price_levels": [], "price_zones": [], "custom_series": []}
        for card in list_cards(config, status="active"):
            cp = card.get("chart_projection")
            if not isinstance(cp, dict):
                continue
            symbols = {str(s).strip().upper() for s in (cp.get("symbols") or [])}
            if target_sym not in symbols:
                continue
            cid = str(card["card_id"])
            known_at = str(card.get("updated_at") or as_of)[:10] or as_of[:10]
            src_sys = f"live_cards:{cid}"
            for idx, lvl in enumerate(cp.get("price_levels") or []):
                if not isinstance(lvl, dict):
                    continue
                lvl_sym = str(lvl.get("symbol") or target_sym).strip().upper()
                if lvl_sym != target_sym:
                    continue
                merged_raw["price_levels"].append({
                    **lvl,
                    "overlay_id": str(lvl.get("overlay_id") or f"lc_{cid}_lvl_{idx}"),
                    "source_system": src_sys,
                    "epistemic_domain": "mixed",
                    "derivation_stage": "derived",
                    "known_at": str(lvl.get("known_at") or known_at)[:10],
                })
            for idx, zn in enumerate(cp.get("price_zones") or []):
                if not isinstance(zn, dict):
                    continue
                zn_sym = str(zn.get("symbol") or target_sym).strip().upper()
                if zn_sym != target_sym:
                    continue
                merged_raw["price_zones"].append({
                    **zn,
                    "overlay_id": str(zn.get("overlay_id") or f"lc_{cid}_zone_{idx}"),
                    "source_system": src_sys,
                    "epistemic_domain": "mixed",
                    "derivation_stage": "derived",
                    "known_at": str(zn.get("known_at") or known_at)[:10],
                })

        if not merged_raw["price_levels"] and not merged_raw["price_zones"]:
            return empty, []
        return validate_and_filter_overlays(merged_raw, as_of=as_of, source_hint="live_cards")
