"""Focused Slice 1 unit tests: boundary enums, clustering invariants, macro guards & registry."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, load_config
from modules.intel_hub import (
    EMERGING_TRACK_SLUG,
    AtomicFact,
    add_emerging_alias,
    extract_window,
    list_emerging_registry,
    load_macro_regime_facts_with_meta,
    rate_window,
    resolve_intel_db_path,
    set_emerging_status,
    upsert_raw_items,
)
from modules.intel_hub.adapters import build_manual_item
from modules.intel_hub.clustering import cluster_directional_facts, extract_deal_amounts_millions
from modules.intel_hub.schema import apply_extraction_results
from modules.qualitative_curator.llm_client import LlmResponse


class _MockLlm:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    def chat_json(
        self, tier: str, system_prompt: str, user_prompt: str, *, max_tokens: int = 8192, privacy_scope: str | None = None
    ) -> tuple[dict[str, Any], LlmResponse]:
        return self.payload, LlmResponse(tier=tier, provider="deepseek", model="deepseek-flash", content="{}", prompt_tokens=10, completion_tokens=10, cached_tokens=0)


def _cfg(tmp: Path) -> AppConfig:
    env = tmp / ".env"
    env.write_text("", encoding="utf-8")
    return load_config(project_root=tmp, env_file=env)


def _fact(
    fid: str,
    item_id: str,
    prov: str,
    pub: str,
    layer: str,
    dim: str,
    direction: str,
    outcome: str,
    slug: str,
    *,
    affected: list[str] | None = None,
    entities: list[str] | None = None,
    event_key: str = "",
    emerging_theme_tag: str = "",
    text: str = "Concrete fact statement.",
) -> AtomicFact:
    return AtomicFact(
        fact_id=fid,
        item_id=item_id,
        source_provider=prov,
        source_grade="B",
        published_at=pub,
        observed_at="2026-12-25",
        one_line_fact=text,
        entity_layer=layer,
        signal_dimension=dim,
        direction_for_wind=direction,
        materiality_tier="industry_moving",
        event_outcome=outcome,
        wind_slug=slug,
        wind_label=slug,
        affected_tracks_json=json.dumps(affected or []),
        entities_json=json.dumps(entities or []),
        novelty_tier="material_update",
        engagement_score=None,
        cluster_key=event_key or fid,
        impact_scope="ecosystem_wide",
        event_key=event_key,
        emerging_theme_tag=emerging_theme_tag,
        url="https://example.com",
        model_tag="m",
    )


class TestIntelHubSlice1(unittest.TestCase):
    def test_adverse_headwind_boundary_translation_and_rejects_raw_internal_enum(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            items = [
                build_manual_item("Guidance cut", "Enterprise vendor sharply lowered full-year revenue guidance after demand slowdown.", "2024-02-10"),
                build_manual_item("Raw internal enum", "Another vendor reported steep margin contraction across its flagship segment.", "2024-02-11"),
            ]
            upsert_raw_items(db, items)
            mock = _MockLlm(
                {
                    "results": [
                        {
                            "item_id": items[0].item_id, "is_hard_signal": True,
                            "one_line_fact": "Vendor sharply lowered full-year revenue guidance on demand slowdown.",
                            "entity_layer": "track", "wind_slug": "software_ai_analytics", "affected_tracks": [],
                            "signal_dimension": "adverse_headwind", "event_outcome": "negative_setback",
                            "direction_for_wind": "headwind", "materiality_tier": "company_material",
                            "impact_scope": "localized_or_isolated", "novelty_tier": "material_update",
                            "event_key": "2024-02_vendor_cut", "entities": ["Vendor Alpha"],
                        },
                        {
                            "item_id": items[1].item_id, "is_hard_signal": True,
                            "one_line_fact": "Second vendor saw margin contraction across flagship segment.",
                            "entity_layer": "track", "wind_slug": "software_ai_analytics", "affected_tracks": [],
                            "signal_dimension": "headwind_fade", "event_outcome": "negative_setback",
                            "direction_for_wind": "headwind", "materiality_tier": "company_material",
                            "impact_scope": "localized_or_isolated", "novelty_tier": "material_update",
                            "event_key": "2024-02_vendor_b_margin", "entities": ["Vendor Beta"],
                        },
                    ]
                }
            )
            rep = extract_window(cfg, db, "2024-02-01", "2024-02-28", dry_run=True, llm_client=mock)  # type: ignore[arg-type]
            self.assertEqual(rep["stats"]["extracted"], 1)
            self.assertEqual(rep["stats"]["rejected_invalid_enum"], 1)
            self.assertEqual(rep["facts"][0]["signal_dimension"], "headwind_fade")

    def test_macro_bridge_panic_combined_staleness_and_self_compare_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            macro_db = Path(tmp) / "macro_series.sqlite"
            conn = sqlite3.connect(str(macro_db))
            conn.execute(
                """
                CREATE TABLE series_observations (
                    canonical_id TEXT NOT NULL, obs_date TEXT NOT NULL, vintage_date TEXT NOT NULL,
                    source_provider TEXT NOT NULL, value REAL NOT NULL, vintage_precision TEXT NOT NULL,
                    source_ref TEXT NOT NULL, ingested_at TEXT NOT NULL,
                    PRIMARY KEY (canonical_id, obs_date, vintage_date, source_provider)
                )
                """
            )
            rows = [
                ("macro.us_core_pce_yoy", "2019-02-01", "2019-02-28", "fred", 0.018, "exact", "r", "t"),
                ("index.vix", "2019-03-31", "2019-03-31", "yahoo", 48.0, "exact", "r", "t"),
                ("index.ndx", "2018-12-31", "2018-12-31", "yahoo", 10000.0, "exact", "r", "t"),
                ("index.ndx", "2019-03-31", "2019-03-31", "yahoo", 8800.0, "exact", "r", "t"),
                ("macro.us_core_pce_yoy", "2022-05-01", "2022-05-30", "fred", 0.048, "exact", "r", "t"),
                ("index.vix", "2022-06-30", "2022-06-30", "yahoo", 34.0, "exact", "r", "t"),
                ("index.ndx", "2022-03-31", "2022-03-31", "yahoo", 14500.0, "exact", "r", "t"),
                ("index.ndx", "2022-06-30", "2022-06-30", "yahoo", 11500.0, "exact", "r", "t"),
                # 100 days old -> passes 120d freshness, MUST NOT self-compare to produce 0bps!
                ("rates.ust_10y", "2023-09-22", "2023-09-22", "fred", 0.044, "exact", "r", "t"),
                ("rates.ust_real_10y", "2023-06-01", "2023-06-01", "fred", 0.015, "exact", "r", "t"),
            ]
            conn.executemany("INSERT INTO series_observations VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
            conn.commit()
            conn.close()

            panic_facts, panic_meta = load_macro_regime_facts_with_meta(macro_db, "2019-03-01", "2019-03-31")
            p_world = [f for f in panic_facts if f["origin_epistemic_domain"] == "world"]
            p_market = [f for f in panic_facts if f["origin_epistemic_domain"] == "market"]
            self.assertEqual(len(p_world), 1)
            self.assertEqual(p_world[0]["source_provider"], "macro_l0_world_inflation")
            self.assertEqual(p_world[0]["direction_for_wind"], "tailwind")
            self.assertEqual(len(p_market), 1)
            self.assertEqual(p_market[0]["source_provider"], "macro_l0_market_risk")
            self.assertIn("market-selloff", p_market[0]["one_line_fact"].lower())
            self.assertNotIn("inflation", p_market[0]["one_line_fact"].lower())
            self.assertEqual(panic_meta["epistemic_breakdown"], {"world": 1, "market": 1})

            # Combined 2022-06 period emits SEPARATE pure-world inflation & pure-market risk facts
            comb_facts, comb_meta = load_macro_regime_facts_with_meta(macro_db, "2022-06-01", "2022-06-30")
            c_world = [f for f in comb_facts if f["origin_epistemic_domain"] == "world"]
            c_market = [f for f in comb_facts if f["origin_epistemic_domain"] == "market"]
            self.assertEqual(len(c_world), 1)
            self.assertEqual(c_world[0]["direction_for_wind"], "headwind")
            self.assertEqual(c_world[0]["origin_series_ids"], ["macro.us_core_pce_yoy"])
            self.assertEqual(len(c_market), 1)
            self.assertEqual(c_market[0]["direction_for_wind"], "headwind")
            self.assertIn("market-selloff", c_market[0]["one_line_fact"].lower())
            self.assertNotIn("pce", c_market[0]["one_line_fact"].lower())
            self.assertEqual(comb_meta["epistemic_breakdown"], {"world": 1, "market": 1})

            # world_only filter strictly drops all market-domain bridge facts and market stale markers
            wo_facts, wo_meta = load_macro_regime_facts_with_meta(
                macro_db, "2022-06-01", "2022-06-30", epistemic_filter="world_only"
            )
            self.assertEqual(len(wo_facts), 1)
            self.assertEqual(wo_facts[0]["origin_epistemic_domain"], "world")
            self.assertEqual(wo_meta["epistemic_breakdown"], {"world": 1, "market": 0})

            with self.assertRaises(ValueError):
                load_macro_regime_facts_with_meta(macro_db, "2022-06-01", "2022-06-30", epistemic_filter="invalid")

            stale_facts, meta = load_macro_regime_facts_with_meta(macro_db, "2023-12-01", "2023-12-31")
            self.assertIn("rates.ust_real_10y:2023-06-01", meta["stale_series"])
            self.assertEqual(len(stale_facts), 1)
            self.assertNotIn("bps", stale_facts[0]["one_line_fact"])

            with self.assertRaises(ValueError):
                load_macro_regime_facts_with_meta(macro_db, "2023-12-01", "2023-12-31", max_stale_days=0)

    def test_deal_amount_dedup_excludes_valuations_vcs_and_multi_cluster_violations(self) -> None:
        self.assertEqual(extract_deal_amounts_millions("Raised $201M at $3B valuation"), [201.0])
        self.assertEqual(extract_deal_amounts_millions("Bought target for $0.7B"), [700.0])

        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            raws = [build_manual_item(f"D{k}", "Body text for deal " + str(k) * 20, "2024-04-10") for k in range(8)]
            upsert_raw_items(db, raws)
            ids = [r.item_id for r in raws]
            apply_extraction_results(
                db,
                facts=[
                    # $700M vs $0.7B (tests actual B->M scaling) + 'bought' verb
                    _fact("d1", ids[0], "techcrunch_wp", "2024-04-10", "track", "vc_capital", "tailwind", "positive_expansion", "enterprise_cybersecurity", event_key="e1", entities=["BuyerCo", "SecTarget"], text="BuyerCo acquired SecTarget for $700M."),
                    _fact("d2", ids[1], "siliconangle_wp", "2024-04-11", "track", "organic_pmf", "tailwind", "positive_expansion", "enterprise_cybersecurity", event_key="e2", entities=["SecTarget", "BuyerCo"], text="BuyerCo bought SecTarget for $0.7B."),
                    # $201M vs $205M (±5%)
                    _fact("p1", ids[2], "techcrunch_wp", "2024-04-12", "track", "vc_capital", "tailwind", "positive_expansion", "software_ai_analytics", event_key="e3", entities=["AlphaApp"], text="AlphaApp raised $201M pre-IPO round at $3B valuation."),
                    _fact("p2", ids[3], "siliconangle_wp", "2024-04-13", "track", "vc_capital", "tailwind", "positive_expansion", "software_ai_analytics", event_key="e4", entities=["AlphaApp", "Acme Capital"], text="AlphaApp closed $205 million Series D led by Acme Capital."),
                    # Different startups with investor first in entities_json -> MUST NOT merge!
                    _fact("n1", ids[4], "techcrunch_wp", "2024-04-14", "track", "vc_capital", "tailwind", "positive_expansion", "fintech_financial_infra", event_key="e5", entities=["MegaVC", "PayOne"], text="PayOne raised $100M Series B led by MegaVC."),
                    _fact("n2", ids[5], "siliconangle_wp", "2024-04-15", "track", "vc_capital", "tailwind", "positive_expansion", "fintech_financial_infra", event_key="e6", entities=["MegaVC", "PayTwo"], text="PayTwo raised $100M Series C led by MegaVC."),
                    # Different round sizes ($50M vs $120M) sharing same $1B valuation -> MUST NOT merge!
                    _fact("v1", ids[6], "techcrunch_wp", "2024-04-16", "track", "vc_capital", "tailwind", "positive_expansion", "cloud_network_infra", event_key="e7", entities=["CloudX"], text="CloudX raised $50M Series A at a $1B valuation."),
                    _fact("v2", ids[7], "siliconangle_wp", "2024-04-17", "track", "vc_capital", "tailwind", "positive_expansion", "cloud_network_infra", event_key="e8", entities=["CloudX"], text="CloudX raised $120M extension at $1B valuation."),
                ],
                status_updates=[],
            )
            res = rate_window(db, "2024-04-01", "2024-04-30")
            tracks = {c["wind_slug"]: c for c in res["track_cards"]}
            self.assertEqual(tracks["enterprise_cybersecurity"]["tailwind_count"], 1)
            self.assertEqual(tracks["software_ai_analytics"]["tailwind_count"], 1)
            self.assertEqual(tracks["fintech_financial_infra"]["tailwind_count"], 2)
            self.assertEqual(tracks["cloud_network_infra"]["tailwind_count"], 2)

        # Whole-cluster source disjointness and 7-day span guard across 3 clusters
        c_anchor = {"fact_id": "1", "source_provider": "tc", "published_at": "2024-05-10", "direction_for_wind": "tailwind", "event_key": "k1", "entities_json": '["Foo"]', "one_line_fact": "Foo launched new cloud engine version alpha."}
        c_mid = {"fact_id": "2", "source_provider": "hn", "published_at": "2024-05-04", "direction_for_wind": "tailwind", "event_key": "k2", "entities_json": '["Foo"]', "one_line_fact": "Foo launched new cloud engine version alpha release."}
        c_far = {"fact_id": "3", "source_provider": "sa", "published_at": "2024-05-16", "direction_for_wind": "tailwind", "event_key": "k3", "entities_json": '["Foo"]', "one_line_fact": "Foo launched new cloud engine version alpha today."}
        c_dup_hn = {"fact_id": "4", "source_provider": "hn", "published_at": "2024-05-10", "direction_for_wind": "tailwind", "event_key": "k4", "entities_json": '["Foo"]', "one_line_fact": "Foo launched new cloud engine version alpha update."}
        clusters = cluster_directional_facts([c_anchor, c_mid, c_far, c_dup_hn])
        self.assertGreaterEqual(len(clusters), 2)
        from datetime import date as _date
        for grp in clusters:
            provs = [m["source_provider"] for m in grp]
            self.assertEqual(len(provs), len(set(provs)), f"Duplicate provider in cluster: {provs}")
            days = [_date.fromisoformat(m["published_at"]) for m in grp]
            self.assertLessEqual((max(days) - min(days)).days, 7, f"Cluster span > 7d: {days}")

    def test_antitrust_spillover_and_emerging_registry_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            raws = [build_manual_item(f"Ev {k}", "Body text for event " + str(k) * 20, "2024-05-10") for k in range(3)]
            upsert_raw_items(db, raws)
            ids = [r.item_id for r in raws]
            apply_extraction_results(
                db,
                facts=[
                    _fact("at1", ids[0], "siliconangle_wp", "2024-05-10", "exogenous", "supply_policy", "headwind", "negative_setback", "antitrust_platform_regulation", affected=["compute_logic_silicon"], event_key="2024-05_chip_probe", text="Regulator opened antitrust probe into dominant accelerator vendor."),
                    _fact("em1", ids[1], "hn_algolia", "2024-05-11", "emerging", "tech_spark", "neutral", "neutral_factual", EMERGING_TRACK_SLUG, emerging_theme_tag="pandemic_lockdown", text="Region extended nationwide emergency lockdown order."),
                    _fact("em2", ids[2], "techcrunch_wp", "2024-05-12", "emerging", "tech_spark", "neutral", "neutral_factual", EMERGING_TRACK_SLUG, emerging_theme_tag="global_health_shock", text="Health agency declared international public health emergency."),
                ],
                status_updates=[],
            )
            add_emerging_alias(db, "public_health_shock", "pandemic_lockdown", display_label="Public Health Shock")
            add_emerging_alias(db, "public_health_shock", "global_health_shock")
            # Alias collision guard
            with self.assertRaises(ValueError):
                add_emerging_alias(db, "other_theme", "pandemic_lockdown")

            res = rate_window(db, "2024-05-01", "2024-05-31", save=True)
            tracks = {c["wind_slug"]: c for c in res["track_cards"]}
            self.assertEqual(tracks["compute_logic_silicon"]["headwind_count"], 1)
            self.assertEqual(res["emerging_count"], 1)

            # Re-rating the same month twice must keep windows_seen == 1 and last_seen_month == '2024-05'
            rate_window(db, "2024-05-01", "2024-05-31", save=True)
            reg = list_emerging_registry(db)
            self.assertEqual(reg[0]["first_seen_month"], "2024-05")
            self.assertEqual(reg[0]["last_seen_month"], "2024-05")
            self.assertEqual(reg[0]["windows_seen"], 1)

            with self.assertRaises(ValueError):
                set_emerging_status(db, "public_health_shock", "promoted", promoted_track_slug="nonexistent_track")

            set_emerging_status(db, "public_health_shock", "dismissed")
            res2 = rate_window(db, "2024-05-01", "2024-05-31", save=True)
            self.assertEqual(res2["emerging_count"], 0)
            self.assertEqual(res2["emerging_dismissed_count"], 2)


if __name__ == "__main__":
    unittest.main()
