"""Offline unit tests for modules/intel_hub V3.1.1 (0 network, mocked LlmClient)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, load_config
from modules.intel_hub import (
    AtomicFact,
    apply_extraction_report,
    extract_window,
    get_hub_status,
    prefilter_raw_item,
    rate_window,
    render_rating_board_markdown,
    resolve_intel_db_path,
    upsert_raw_items,
)
from modules.intel_hub.adapters import (
    FederalRegisterAdapter,
    HnAlgoliaAdapter,
    SiliconAngleAdapter,
    TechCrunchAdapter,
    build_manual_item,
    split_date_windows,
    strip_html_text,
)
from modules.intel_hub.schema import apply_extraction_results
from modules.qualitative_curator.llm_client import LlmResponse


class _MockLlmClient:
    def __init__(self, payload: dict[str, Any] | list[dict[str, Any]]) -> None:
        self.payload = payload
        self.calls: list[dict[str, Any]] = []

    def chat_json(
        self, tier: str, system_prompt: str, user_prompt: str, *, max_tokens: int = 8192, privacy_scope: str | None = None
    ) -> tuple[dict[str, Any], LlmResponse]:
        idx = len(self.calls)
        self.calls.append({"tier": tier, "privacy_scope": privacy_scope})
        data = self.payload[idx] if isinstance(self.payload, list) else self.payload
        return data, LlmResponse(tier=tier, provider="deepseek", model="deepseek-flash", content="{}", prompt_tokens=50, completion_tokens=40, cached_tokens=0)


def _make_cfg(tmp: Path) -> AppConfig:
    env = tmp / ".env"
    env.write_text("", encoding="utf-8")
    return load_config(project_root=tmp, env_file=env)


def _fact(
    fid: str, item_id: str, prov: str, grade: str, pub: str, layer: str, dim: str,
    direction: str, mat: str, outcome: str, slug: str, *, affected: list[str] | None = None,
    novelty: str = "material_update", eng: float | None = None, ck: str | None = None, text: str = "Concrete fact statement.",
) -> AtomicFact:
    return AtomicFact(
        fact_id=fid, item_id=item_id, source_provider=prov, source_grade=grade,
        published_at=pub, observed_at="2026-12-24", one_line_fact=text,
        entity_layer=layer, signal_dimension=dim, direction_for_wind=direction,
        materiality_tier=mat, event_outcome=outcome, wind_slug=slug, wind_label=slug,
        affected_tracks_json=json.dumps(affected or []), entities_json="[]",
        novelty_tier=novelty, engagement_score=eng, cluster_key=ck or fid, url="https://example.com", model_tag="m",
    )


class TestIntelHubV311(unittest.TestCase):
    def test_adapters_search_endpoint_categories_and_siliconangle(self) -> None:
        self.assertEqual(strip_html_text("<p>Hello&#8217;s <script>x()</script><b>AI</b></p>"), "Hello’s AI")
        self.assertEqual(len(split_date_windows("2023-03-01", "2023-03-31", slices=4)), 4)

        hn_urls: list[str] = []
        hn = HnAlgoliaAdapter(slices=4, max_pages=1, http_get_fn=lambda u: (hn_urls.append(u), {"nbPages": 1, "hits": [{"objectID": "1", "title": "GPT-4", "points": 4091, "created_at": "2023-03-14T17:00:00Z"}]})[1])
        hn_items = hn.fetch_window("2023-03-01", "2023-03-31", max_items=20)
        self.assertTrue(all("/api/v1/search?" in u for u in hn_urls))
        self.assertEqual(hn_items[0].title, "GPT-4")

        tc_urls: list[str] = []
        tc = TechCrunchAdapter(slices=1, http_get_fn=lambda u: (tc_urls.append(u), [{"id": 7, "date_gmt": "2023-03-15", "link": "https://tc/7", "title": {"rendered": "Adept raises $350M"}, "content": {"rendered": "<p>Series B round for foundation models.</p>"}}])[1])
        self.assertEqual(len(tc.fetch_window("2023-03-01", "2023-03-31")), 1)
        self.assertIn("categories=", tc_urls[0])

        sa = SiliconAngleAdapter(slices=1, http_get_fn=lambda u: [{"id": 9, "date_gmt": "2023-03-31", "link": "https://sa/9", "title": {"rendered": "Italy bans ChatGPT"}, "content": {"rendered": "<p>Regulators blocked ChatGPT pending privacy review.</p>"}}])
        self.assertEqual(sa.fetch_window("2023-03-01", "2023-03-31")[0].source_provider, "siliconangle_wp")

        fr = FederalRegisterAdapter(terms=("semiconductor",), slices=1, http_get_fn=lambda u: {"results": [{"document_number": "n1", "type": "Notice", "title": "Meeting notice", "publication_date": "2023-03-10", "abstract": "Routine."}]})
        self.assertEqual(fr.fetch_window("2023-03-01", "2023-03-31")[0].source_grade, "C")

    def test_prefilter_drops_geek_fluff_keeps_high_signal_roundups(self) -> None:
        self.assertFalse(prefilter_raw_item({"title": "Synology FlashStation FS1018 desktop NAS", "body_text": "x" * 80, "source_provider": "servethehome_wp"})[0])
        self.assertFalse(prefilter_raw_item({"title": "Gordon Moore has died", "body_text": "x" * 80, "source_provider": "hn_algolia"})[0])
        self.assertTrue(prefilter_raw_item({"title": "Daily Crunch: Italy temporarily bans ChatGPT", "body_text": "x" * 80, "source_provider": "techcrunch_wp"})[0])
        self.assertTrue(prefilter_raw_item({"title": "GPT-4", "body_text": "HN discussion (4091 points).", "source_provider": "hn_algolia"})[0])
        self.assertFalse(prefilter_raw_item({"title": "Daily Crunch: 5 tiny seed deals", "body_text": "x" * 80, "source_provider": "techcrunch_wp"})[0])

    def test_gate_micro_noise_triple_polarity_taxonomy_and_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            items = [
                build_manual_item("GPT-4 launched", "OpenAI launched GPT-4 with API access and multimodal input.", "2023-03-14", url="https://real/gpt4", source_grade="A"),
                build_manual_item("PhoneWagon seed", "Marketing tracker startup raised $1.2M seed round.", "2023-03-15"),
                build_manual_item("Downsized IPO", "Company priced IPO below range with downsized proceeds.", "2023-03-16"),
                build_manual_item("BIS export rule", "BIS issued final export control rule targeting AI accelerators.", "2023-03-17", source_grade="A"),
                build_manual_item("Bad taxonomy slug", "Item using an exogenous slug inside track layer.", "2023-03-18"),
            ]
            upsert_raw_items(db, items)
            i0, i1, i2, i3, i4 = [it.item_id for it in items]
            mock = _MockLlmClient([
                {"results": [
                    {"item_id": i0, "is_hard_signal": True, "one_line_fact": "OpenAI launched GPT-4 with developer API access.", "entity_layer": "track", "wind_slug": "generative_ai_models", "affected_tracks": [], "signal_dimension": "tech_spark", "event_outcome": "positive_expansion", "direction_for_wind": "tailwind", "materiality_tier": "industry_moving", "novelty_tier": "breakthrough", "entities": ["OpenAI", "GPT-4"], "published_at": "1999-01-01"},
                    {"item_id": i1, "is_hard_signal": True, "one_line_fact": "PhoneWagon raised $1.2M seed round.", "entity_layer": "track", "wind_slug": "fintech_payments", "affected_tracks": [], "signal_dimension": "vc_capital", "event_outcome": "positive_expansion", "direction_for_wind": "tailwind", "materiality_tier": "micro_noise", "novelty_tier": "routine", "entities": ["PhoneWagon"]},
                    {"item_id": i2, "is_hard_signal": True, "one_line_fact": "Company priced downsized IPO below range.", "entity_layer": "track", "wind_slug": "cloud_enterprise_it", "affected_tracks": [], "signal_dimension": "vc_capital", "event_outcome": "negative_setback", "direction_for_wind": "tailwind", "materiality_tier": "company_material", "novelty_tier": "material_update", "entities": ["Casa"]},
                    {"item_id": i3, "is_hard_signal": True, "one_line_fact": "BIS issued final export control rule targeting AI accelerators.", "entity_layer": "exogenous", "wind_slug": "export_controls_geopolitics", "affected_tracks": ["ai_silicon_hardware", "fake_slug"], "signal_dimension": "supply_policy", "event_outcome": "negative_setback", "direction_for_wind": "headwind", "materiality_tier": "industry_moving", "novelty_tier": "breakthrough", "entities": ["BIS"]},
                ]},
                # Retry batch for missing i4
                {"results": [
                    {"item_id": i4, "is_hard_signal": True, "one_line_fact": "Policy event misclassified as track.", "entity_layer": "track", "wind_slug": "export_controls_geopolitics", "affected_tracks": [], "signal_dimension": "supply_policy", "event_outcome": "negative_setback", "direction_for_wind": "headwind", "materiality_tier": "company_material", "novelty_tier": "routine", "entities": []},
                ]},
            ])
            report = extract_window(cfg, db, "2023-03-01", "2023-03-31", dry_run=True, llm_client=mock)  # type: ignore[arg-type]
            self.assertEqual([c["tier"] for c in mock.calls], ["extractor", "repair"])
            self.assertTrue(all(c["privacy_scope"] == "public" for c in mock.calls))
            self.assertEqual(report["stats"]["extracted"], 2)
            self.assertEqual(report["stats"]["discarded_micro_noise"], 1)
            self.assertEqual(report["stats"]["rejected_polarity_mismatch"], 1)
            self.assertEqual(report["stats"]["rejected_invalid_wind_slug"], 1)
            self.assertEqual(report["stats"]["missing_from_llm"], 0)
            self.assertEqual(report["facts"][0]["published_at"], "2023-03-14")
            self.assertEqual(json.loads(report["facts"][1]["affected_tracks_json"]), ["ai_silicon_hardware"])
            self.assertEqual(get_hub_status(db)["facts_total"], 0)

            apply_extraction_report(db, Path(report["report_path"]))
            self.assertEqual(get_hub_status(db)["facts_total"], 2)

    def test_orthogonal_rater_depth_exogenous_propagation_and_unrated_vs_risk_alert(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            raws = [build_manual_item(f"Item {k}", "Detailed body content for test item number " + str(k), "2023-03-14", source_label="hn_algolia") for k in range(7)]
            upsert_raw_items(db, raws)
            ids = [r.item_id for r in raws]
            apply_extraction_results(
                db,
                facts=[
                    # Strong single-dimension track (2 industry_moving tech_spark facts)
                    _fact("f1", ids[0], "hn_algolia", "B", "2023-03-14", "track", "tech_spark", "tailwind", "industry_moving", "positive_expansion", "generative_ai_models", novelty="breakthrough", eng=4000.0),
                    _fact("f2", ids[1], "techcrunch_wp", "B", "2023-03-20", "track", "tech_spark", "tailwind", "industry_moving", "positive_expansion", "generative_ai_models", novelty="material_update"),
                    # Weak 2-tag track (2 company_material routine facts)
                    _fact("f3", ids[2], "techcrunch_wp", "B", "2023-03-10", "track", "vc_capital", "tailwind", "company_material", "positive_expansion", "fintech_payments", novelty="routine"),
                    _fact("f4", ids[3], "techcrunch_wp", "B", "2023-03-11", "track", "incumbent_pivot", "tailwind", "company_material", "positive_expansion", "fintech_payments", novelty="routine"),
                    # Exogenous policy headwinds propagating into ai_silicon_hardware
                    _fact("f5", ids[4], "federal_register", "A", "2023-03-15", "exogenous", "supply_policy", "headwind", "industry_moving", "negative_setback", "export_controls_geopolitics", affected=["ai_silicon_hardware"], novelty="breakthrough"),
                    _fact("f6", ids[5], "siliconangle_wp", "B", "2023-03-18", "exogenous", "supply_policy", "headwind", "industry_moving", "negative_setback", "export_controls_geopolitics", affected=["ai_silicon_hardware"], novelty="material_update"),
                    # Coverage-gap track (only 1 neutral fact -> MUST be Unrated, NOT 0.0 Watch!)
                    _fact("f7", ids[6], "semiengineering_wp", "B", "2023-03-22", "track", "tech_spark", "neutral", "company_material", "neutral_factual", "memory_semiconductors"),
                ],
                status_updates=[],
            )
            res = rate_window(db, "2023-03-01", "2023-03-31", save=True)
            tracks = {c["wind_slug"]: c for c in res["track_cards"]}
            exogs = {c["wind_slug"]: c for c in res["exogenous_cards"]}

            # Dominant depth clearly beats weak 2-tag padding
            self.assertGreater(tracks["generative_ai_models"]["tailwind_score"], tracks["fintech_payments"]["tailwind_score"] + 15.0)
            # Exogenous headwinds propagated into ai_silicon_hardware -> Risk-Alert!
            self.assertEqual(tracks["ai_silicon_hardware"]["rating_tier"], "Risk-Alert")
            self.assertGreater(tracks["ai_silicon_hardware"]["headwind_alert"], 50.0)
            self.assertEqual(tracks["ai_silicon_hardware"]["source_diversity"], 2)
            # Single neutral fact -> Unrated (NOT mixed into top_facts!)
            self.assertEqual(tracks["memory_semiconductors"]["rating_tier"], "Unrated")
            self.assertEqual(tracks["memory_semiconductors"]["source_diversity"], 0)
            self.assertEqual(tracks["memory_semiconductors"]["top_facts"], [])
            # Exogenous table separated from investable tracks
            self.assertIn("export_controls_geopolitics", exogs)
            self.assertNotIn("export_controls_geopolitics", tracks)
            md = render_rating_board_markdown(res)
            self.assertIn("Investable Industry Tracks", md)
            self.assertIn("Exogenous Drivers Radar", md)
            self.assertIn("via `export_controls_geopolitics`", md)


if __name__ == "__main__":
    unittest.main()
