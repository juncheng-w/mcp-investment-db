"""Offline unit tests for modules/intel_hub V3.1.2 (0 network, mocked LlmClient)."""

from __future__ import annotations

import json
import sqlite3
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
    load_macro_regime_facts,
    prefilter_raw_item,
    rate_window,
    render_rating_board_markdown,
    reset_lab_extractions,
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
        self,
        tier: str,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 8192,
        privacy_scope: str | None = None,
    ) -> tuple[dict[str, Any], LlmResponse]:
        idx = len(self.calls)
        self.calls.append({"tier": tier, "privacy_scope": privacy_scope})
        data = self.payload[idx] if isinstance(self.payload, list) else self.payload
        return data, LlmResponse(
            tier=tier,
            provider="deepseek",
            model="deepseek-flash",
            content="{}",
            prompt_tokens=50,
            completion_tokens=40,
            cached_tokens=0,
        )


def _make_cfg(tmp: Path) -> AppConfig:
    env = tmp / ".env"
    env.write_text("", encoding="utf-8")
    return load_config(project_root=tmp, env_file=env)


def _fact(
    fid: str,
    item_id: str,
    prov: str,
    grade: str,
    pub: str,
    layer: str,
    dim: str,
    direction: str,
    mat: str,
    outcome: str,
    slug: str,
    *,
    affected: list[str] | None = None,
    entities: list[str] | None = None,
    novelty: str = "material_update",
    eng: float | None = None,
    impact_scope: str = "ecosystem_wide",
    event_key: str = "",
    text: str = "Concrete fact statement.",
) -> AtomicFact:
    return AtomicFact(
        fact_id=fid,
        item_id=item_id,
        source_provider=prov,
        source_grade=grade,
        published_at=pub,
        observed_at="2026-12-24",
        one_line_fact=text,
        entity_layer=layer,
        signal_dimension=dim,
        direction_for_wind=direction,
        materiality_tier=mat,
        event_outcome=outcome,
        wind_slug=slug,
        wind_label=slug,
        affected_tracks_json=json.dumps(affected or []),
        entities_json=json.dumps(entities or []),
        novelty_tier=novelty,
        engagement_score=eng,
        cluster_key=event_key or fid,
        impact_scope=impact_scope,
        event_key=event_key,
        url="https://example.com",
        model_tag="m",
    )


def _build_synthetic_macro_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute(
        """
        CREATE TABLE series_observations (
            canonical_id TEXT NOT NULL,
            obs_date TEXT NOT NULL,
            vintage_date TEXT NOT NULL,
            source_provider TEXT NOT NULL,
            value REAL NOT NULL,
            vintage_precision TEXT NOT NULL,
            source_ref TEXT NOT NULL,
            ingested_at TEXT NOT NULL,
            PRIMARY KEY (canonical_id, obs_date, vintage_date, source_provider)
        )
        """
    )
    rows = [
        # 2017-12 goldilocks
        ("rates.ust_10y", "2017-10-02", "2017-10-02", "fred", 0.0234, "exact", "r", "t"),
        ("rates.ust_10y", "2017-12-29", "2017-12-29", "fred", 0.0240, "exact", "r", "t"),
        ("rates.ust_real_10y", "2017-10-02", "2017-10-02", "fred", 0.0051, "exact", "r", "t"),
        ("rates.ust_real_10y", "2017-12-29", "2017-12-29", "fred", 0.0044, "exact", "r", "t"),
        ("macro.us_core_pce_yoy", "2017-11-01", "2017-11-30", "fred", 0.0148, "exact", "r", "t"),
        ("index.vix", "2017-12-29", "2017-12-29", "yahoo", 11.04, "exact", "r", "t"),
        ("index.ndx", "2017-10-02", "2017-10-02", "yahoo", 5981.9, "exact", "r", "t"),
        ("index.ndx", "2017-12-29", "2017-12-29", "yahoo", 6396.4, "exact", "r", "t"),
        # 2022-09 acute tightening (+95bps 10Y, +114bps real, PCE 4.91%, VIX 31.6)
        ("rates.ust_10y", "2022-07-01", "2022-07-01", "fred", 0.0288, "exact", "r", "t"),
        ("rates.ust_10y", "2022-09-30", "2022-09-30", "fred", 0.0383, "exact", "r", "t"),
        # Future-vintage revision that MUST be ignored at 2022-09-30 PoT!
        ("rates.ust_10y", "2022-09-30", "2023-01-15", "fred", 0.0999, "exact", "r", "t"),
        ("rates.ust_real_10y", "2022-07-01", "2022-07-01", "fred", 0.0054, "exact", "r", "t"),
        ("rates.ust_real_10y", "2022-09-30", "2022-09-30", "fred", 0.0168, "exact", "r", "t"),
        ("macro.us_core_pce_yoy", "2022-08-01", "2022-09-25", "fred", 0.0491, "exact", "r", "t"),
        ("index.vix", "2022-09-30", "2022-09-30", "yahoo", 31.62, "exact", "r", "t"),
        ("index.ndx", "2022-07-01", "2022-07-01", "yahoo", 11585.7, "exact", "r", "t"),
        ("index.ndx", "2022-09-30", "2022-09-30", "yahoo", 10971.2, "exact", "r", "t"),
        # 2023-03 easing relief (-40bps 10Y, -42bps real)
        ("rates.ust_10y", "2022-12-30", "2022-12-30", "fred", 0.0388, "exact", "r", "t"),
        ("rates.ust_10y", "2023-03-31", "2023-03-31", "fred", 0.0348, "exact", "r", "t"),
        ("rates.ust_real_10y", "2022-12-30", "2022-12-30", "fred", 0.0158, "exact", "r", "t"),
        ("rates.ust_real_10y", "2023-03-31", "2023-03-31", "fred", 0.0116, "exact", "r", "t"),
    ]
    conn.executemany(
        "INSERT INTO series_observations VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows
    )
    conn.commit()
    conn.close()


class TestIntelHubV312(unittest.TestCase):
    def test_adapters_search_endpoint_categories_and_siliconangle(self) -> None:
        self.assertEqual(
            strip_html_text("<p>Hello&#8217;s <script>x()</script><b>AI</b></p>"), "Hello’s AI"
        )
        self.assertEqual(len(split_date_windows("2023-03-01", "2023-03-31", slices=4)), 4)

        hn_urls: list[str] = []
        hn = HnAlgoliaAdapter(
            slices=4,
            max_pages=1,
            http_get_fn=lambda u: (
                hn_urls.append(u),
                {"nbPages": 1, "hits": [{"objectID": "1", "title": "GPT-4", "points": 4091, "created_at": "2023-03-14T17:00:00Z"}]},
            )[1],
        )
        hn_items = hn.fetch_window("2023-03-01", "2023-03-31", max_items=20)
        self.assertTrue(all("/api/v1/search?" in u for u in hn_urls))
        self.assertEqual(hn_items[0].title, "GPT-4")

        tc_urls: list[str] = []
        tc = TechCrunchAdapter(
            slices=1,
            http_get_fn=lambda u: (
                tc_urls.append(u),
                [{"id": 7, "date_gmt": "2023-03-15", "link": "https://tc/7", "title": {"rendered": "Adept raises $350M"}, "content": {"rendered": "<p>Series B round for foundation models.</p>"}}],
            )[1],
        )
        self.assertEqual(len(tc.fetch_window("2023-03-01", "2023-03-31")), 1)
        self.assertIn("categories=", tc_urls[0])

        sa = SiliconAngleAdapter(
            slices=1,
            http_get_fn=lambda u: [{"id": 9, "date_gmt": "2023-03-31", "link": "https://sa/9", "title": {"rendered": "Italy bans ChatGPT"}, "content": {"rendered": "<p>Regulators blocked ChatGPT pending privacy review.</p>"}}],
        )
        self.assertEqual(sa.fetch_window("2023-03-01", "2023-03-31")[0].source_provider, "siliconangle_wp")

        fr = FederalRegisterAdapter(
            terms=("semiconductor",),
            slices=1,
            http_get_fn=lambda u: {"results": [{"document_number": "n1", "type": "Notice", "title": "Meeting notice", "publication_date": "2023-03-10", "abstract": "Routine."}]},
        )
        self.assertEqual(fr.fetch_window("2023-03-01", "2023-03-31")[0].source_grade, "C")

    def test_prefilter_drops_podcast_urls_and_fluff(self) -> None:
        self.assertFalse(
            prefilter_raw_item({"title": "Coinbase Wells Notice", "url": "https://techcrunch.com/podcast/coinbase/", "body_text": "x" * 100, "source_provider": "techcrunch_wp"})[0]
        )
        self.assertFalse(
            prefilter_raw_item({"title": "Keynote replay", "url": "https://example.com/video/123", "body_text": "x" * 100, "source_provider": "siliconangle_wp"})[0]
        )
        self.assertFalse(
            prefilter_raw_item({"title": "Synology FlashStation FS1018 desktop NAS", "body_text": "x" * 80, "source_provider": "servethehome_wp"})[0]
        )
        self.assertTrue(
            prefilter_raw_item({"title": "GPT-4", "body_text": "HN discussion (4091 points).", "source_provider": "hn_algolia"})[0]
        )
        self.assertTrue(
            prefilter_raw_item({"title": "Daily Crunch: Italy temporarily bans ChatGPT", "url": "https://techcrunch.com/2023/03/31/daily-crunch/", "body_text": "x" * 80, "source_provider": "techcrunch_wp"})[0]
        )

    def test_gate_impact_scope_spillover_whitelist_and_reset_lab_extractions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            items = [
                build_manual_item("Platform privacy bill", "California minors social media privacy bill enacted impacting ad platforms.", "2023-03-14", url="https://real/ab", source_grade="A"),
                build_manual_item("Invalid scope item", "This test item has enough body text to pass prefilter and fail invalid impact_scope enum.", "2023-03-15"),
                build_manual_item("Seed fluff", "Tiny marketing startup raised $1.2M seed round with minimal enterprise impact.", "2023-03-16"),
            ]
            upsert_raw_items(db, items)
            i0, i1, i2 = [it.item_id for it in items]
            mock = _MockLlmClient(
                {
                    "results": [
                        {
                            "item_id": i0,
                            "is_hard_signal": True,
                            "one_line_fact": "California enacted minors privacy restrictions limiting ad targeting.",
                            "entity_layer": "exogenous",
                            "wind_slug": "antitrust_platform_regulation",
                            # cybersecurity MUST be stripped by EXOGENOUS_SPILLOVER_RULES!
                            "affected_tracks": ["consumer_internet", "cybersecurity", "cloud_enterprise_it", "fintech_payments"],
                            "signal_dimension": "supply_policy",
                            "event_outcome": "negative_setback",
                            "direction_for_wind": "headwind",
                            "materiality_tier": "industry_moving",
                            "impact_scope": "localized_or_isolated",
                            "novelty_tier": "material_update",
                            "event_key": "2023-03_ca_minors_privacy",
                            "entities": ["California", "AB 2273"],
                        },
                        {
                            "item_id": i1,
                            "is_hard_signal": True,
                            "one_line_fact": "Bad impact_scope enum value.",
                            "entity_layer": "track",
                            "wind_slug": "generative_ai_models",
                            "affected_tracks": [],
                            "signal_dimension": "tech_spark",
                            "event_outcome": "positive_expansion",
                            "direction_for_wind": "tailwind",
                            "materiality_tier": "company_material",
                            "impact_scope": "global_mega",
                            "novelty_tier": "routine",
                            "event_key": "2023-03_bad_scope",
                            "entities": [],
                        },
                        {
                            "item_id": i2,
                            "is_hard_signal": True,
                            "one_line_fact": "Startup raised $1.2M seed round.",
                            "entity_layer": "track",
                            "wind_slug": "fintech_payments",
                            "affected_tracks": [],
                            "signal_dimension": "vc_capital",
                            "event_outcome": "positive_expansion",
                            "direction_for_wind": "tailwind",
                            "materiality_tier": "micro_noise",
                            "impact_scope": "localized_or_isolated",
                            "novelty_tier": "routine",
                            "event_key": "2023-03_seed_fluff",
                            "entities": [],
                        },
                    ]
                }
            )
            report = extract_window(cfg, db, "2023-03-01", "2023-03-31", dry_run=True, llm_client=mock)  # type: ignore[arg-type]
            self.assertTrue(all(c["privacy_scope"] == "public" for c in mock.calls))
            self.assertEqual(report["stats"]["extracted"], 1)
            self.assertEqual(report["stats"]["rejected_invalid_enum"], 1)
            self.assertEqual(report["stats"]["discarded_micro_noise"], 1)
            aff = json.loads(report["facts"][0]["affected_tracks_json"])
            self.assertEqual(aff, ["consumer_internet", "cloud_enterprise_it"])
            self.assertNotIn("cybersecurity", aff)
            self.assertEqual(report["facts"][0]["impact_scope"], "localized_or_isolated")

            apply_extraction_report(db, Path(report["report_path"]))
            self.assertEqual(get_hub_status(db)["facts_total"], 1)
            reset_info = reset_lab_extractions(db)
            self.assertEqual(reset_info["reset_raw_items"], 3)
            st = get_hub_status(db)
            self.assertEqual(st["raw_total"], 3)
            self.assertEqual(st["facts_total"], 0)
            self.assertEqual(st["raw_by_status"]["pending"], 3)

    def test_event_dedup_capped_bonus_and_scope_weighting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            raws = [build_manual_item(f"Item {k}", "Body text for item " + str(k) * 20, "2023-03-14") for k in range(8)]
            upsert_raw_items(db, raws)
            ids = [r.item_id for r in raws]
            apply_extraction_results(
                db,
                facts=[
                    # 4 outlets covering the SAME localized Italy ban with slightly different event_keys -> MUST merge to 1 cluster (1.20x cap!)
                    _fact("a1", ids[0], "siliconangle_wp", "B", "2023-03-31", "track", "headwind_fade", "headwind", "industry_moving", "negative_setback", "generative_ai_models", impact_scope="localized_or_isolated", event_key="2023-03_italy_chatgpt_ban", entities=["Italy", "OpenAI"], text="Italy data regulator temporarily blocked ChatGPT over privacy concerns."),
                    _fact("a2", ids[1], "techcrunch_wp", "B", "2023-03-31", "track", "headwind_fade", "headwind", "industry_moving", "negative_setback", "generative_ai_models", impact_scope="localized_or_isolated", event_key="2023-03_garante_openai_block", entities=["OpenAI", "Italy"], text="Italy privacy watchdog temporarily blocked ChatGPT over data concerns."),
                    _fact("a3", ids[2], "hn_algolia", "B", "2023-03-31", "track", "headwind_fade", "headwind", "industry_moving", "negative_setback", "generative_ai_models", impact_scope="localized_or_isolated", event_key="2023-03_italy_chatgpt_ban", entities=["Italy", "ChatGPT"], text="Italy temporarily blocked ChatGPT pending privacy compliance."),
                    _fact("a4", ids[3], "semiengineering_wp", "B", "2023-04-01", "track", "headwind_fade", "headwind", "industry_moving", "negative_setback", "generative_ai_models", impact_scope="localized_or_isolated", event_key="2023-03_italy_chatgpt_ban", entities=["Italy", "ChatGPT"], text="Italy regulator blocked ChatGPT over privacy compliance."),
                    # Strong GPT-4 + API tailwinds (ecosystem_wide)
                    _fact("t1", ids[4], "hn_algolia", "B", "2023-03-14", "track", "tech_spark", "tailwind", "industry_moving", "positive_expansion", "generative_ai_models", novelty="breakthrough", eng=4000.0, event_key="2023-03_openai_gpt4", text="OpenAI released GPT-4 multimodal foundation model with reasoning benchmarks."),
                    _fact("t2", ids[5], "techcrunch_wp", "B", "2023-03-15", "track", "organic_pmf", "tailwind", "industry_moving", "positive_expansion", "generative_ai_models", novelty="material_update", event_key="2023-03_chatgpt_api", text="Enterprise developers adopted ChatGPT Whisper APIs at rapid scale across SaaS."),
                    # Ecosystem-wide BIS export control on ai_silicon_hardware (1 vs localized above)
                    _fact("w1", ids[6], "federal_register", "A", "2023-03-17", "track", "supply_policy", "headwind", "industry_moving", "negative_setback", "ai_silicon_hardware", impact_scope="ecosystem_wide", event_key="2023-03_bis_rule", text="US BIS issued broad final export rule restricting AI accelerator chips."),
                    _fact("w2", ids[7], "siliconangle_wp", "B", "2023-03-20", "track", "supply_policy", "headwind", "industry_moving", "negative_setback", "ai_silicon_hardware", impact_scope="ecosystem_wide", event_key="2023-03_bis_expansion", text="US expanded semiconductor equipment curbs hitting foundry shipments."),
                ],
                status_updates=[],
            )
            res = rate_window(db, "2023-03-01", "2023-04-02")
            tracks = {c["wind_slug"]: c for c in res["track_cards"]}
            gen = tracks["generative_ai_models"]
            ai_hw = tracks["ai_silicon_hardware"]
            # 4 outlets merged into exactly 1 unique headwind cluster!
            self.assertEqual(gen["headwind_count"], 1)
            self.assertEqual(gen["unique_directional_events"], 3)
            # Localized 4-source single event stays modest (~18-22) vs wide BIS pair (>45)
            self.assertLess(gen["headwind_alert"], 25.0)
            self.assertGreater(ai_hw["headwind_alert"], gen["headwind_alert"] * 2.0)
            self.assertEqual(ai_hw["rating_tier"], "Risk-Alert")
            # Corroboration count capped cleanly at 4 sources on the merged card
            hw_card = [f for f in gen["top_facts"] if f["direction_for_wind"] == "headwind"][0]
            self.assertEqual(hw_card["corroboration_count"], 4)

    def test_tiered_gating_single_source_cap_contested_and_spillover_blocking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            raws = [build_manual_item(f"Item {k}", "Body text for item " + str(k) * 20, "2023-03-14") for k in range(8)]
            upsert_raw_items(db, raws)
            ids = [r.item_id for r in raws]
            apply_extraction_results(
                db,
                facts=[
                    # Single-source strong fintech -> MUST cap at C with [1-src]
                    _fact("f1", ids[0], "techcrunch_wp", "B", "2023-03-05", "track", "vc_capital", "tailwind", "industry_moving", "positive_expansion", "fintech_payments", event_key="e1", text="Stripe closed secondary tender valuing payments leader near fifty billion dollars."),
                    _fact("f2", ids[1], "techcrunch_wp", "B", "2023-03-10", "track", "organic_pmf", "tailwind", "industry_moving", "positive_expansion", "fintech_payments", event_key="e2", text="Adyen merchant settlement volume accelerated sharply across European retail chains."),
                    _fact("f3", ids[2], "techcrunch_wp", "B", "2023-03-15", "track", "tech_spark", "tailwind", "industry_moving", "positive_expansion", "fintech_payments", event_key="e3", text="FedNow instant clearing rail completed core bank integration testing phase."),
                    # Contested strong track: high TW + moderate/high HW (NOT Risk-Alert!)
                    _fact("c1", ids[3], "hn_algolia", "A", "2023-03-02", "track", "tech_spark", "tailwind", "industry_moving", "positive_expansion", "cloud_enterprise_it", novelty="breakthrough", eng=1500.0, event_key="c1", text="Snowflake introduced native container runtime for enterprise SQL workloads."),
                    _fact("c2", ids[4], "techcrunch_wp", "B", "2023-03-08", "track", "organic_pmf", "tailwind", "industry_moving", "positive_expansion", "cloud_enterprise_it", novelty="breakthrough", event_key="c2", text="Databricks annual recurring revenue crossed one billion dollars on lakehouse demand."),
                    _fact("c3", ids[5], "siliconangle_wp", "B", "2023-03-12", "track", "incumbent_pivot", "tailwind", "industry_moving", "positive_expansion", "cloud_enterprise_it", novelty="breakthrough", event_key="c3", text="Microsoft Azure committed multi-billion capital expansion for hyperscale clusters."),
                    _fact("c4", ids[6], "federal_register", "A", "2023-03-20", "track", "supply_policy", "headwind", "industry_moving", "negative_setback", "cloud_enterprise_it", event_key="c4", text="Federal agency proposed stricter sovereign residency audits for cloud vendors."),
                    # Exogenous antitrust trying to illegally spill into cybersecurity
                    _fact("x1", ids[7], "federal_register", "A", "2023-03-22", "exogenous", "supply_policy", "headwind", "industry_moving", "negative_setback", "antitrust_platform_regulation", affected=["cybersecurity", "consumer_internet"], event_key="x1", text="FTC opened sweeping antitrust investigation into dominant digital advertising exchanges."),
                ],
                status_updates=[],
            )
            res = rate_window(db, "2023-03-01", "2023-03-31")
            tracks = {c["wind_slug"]: c for c in res["track_cards"]}
            self.assertEqual(tracks["fintech_payments"]["rating_tier"], "C")
            self.assertIn("1-src", tracks["fintech_payments"]["flags"])
            self.assertNotEqual(tracks["cloud_enterprise_it"]["rating_tier"], "Risk-Alert")
            self.assertIn("Contested", tracks["cloud_enterprise_it"]["flags"])
            self.assertNotIn("cybersecurity", tracks)
            self.assertIn("consumer_internet", tracks)
            md = render_rating_board_markdown(res)
            self.assertIn("[1-src]", md)
            self.assertIn("[Contested]", md)

    def test_gate_polarity_mismatch_and_hallucinated_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            item = build_manual_item(
                "Down round financing",
                "Payments vendor completed a steep down-round financing with heavy valuation markdown.",
                "2023-03-15",
            )
            upsert_raw_items(db, [item])
            mock = _MockLlmClient(
                {
                    "results": [
                        {
                            "item_id": "hallucinated_999",
                            "is_hard_signal": True,
                            "one_line_fact": "Invented article that never existed in batch.",
                            "entity_layer": "track",
                            "wind_slug": "fintech_payments",
                            "affected_tracks": [],
                            "signal_dimension": "vc_capital",
                            "event_outcome": "positive_expansion",
                            "direction_for_wind": "tailwind",
                            "materiality_tier": "company_material",
                            "impact_scope": "localized_or_isolated",
                            "novelty_tier": "routine",
                            "event_key": "2023-03_fake",
                            "entities": [],
                        },
                        {
                            "item_id": item.item_id,
                            "is_hard_signal": True,
                            "one_line_fact": "Vendor raised capital at steep valuation markdown.",
                            "entity_layer": "track",
                            "wind_slug": "fintech_payments",
                            "affected_tracks": [],
                            "signal_dimension": "vc_capital",
                            "event_outcome": "negative_setback",
                            "direction_for_wind": "tailwind",
                            "materiality_tier": "industry_moving",
                            "impact_scope": "ecosystem_wide",
                            "novelty_tier": "material_update",
                            "event_key": "2023-03_down_round",
                            "entities": [],
                        },
                    ]
                }
            )
            report = extract_window(cfg, db, "2023-03-01", "2023-03-31", dry_run=True, llm_client=mock)  # type: ignore[arg-type]
            self.assertTrue(all(c["privacy_scope"] == "public" for c in mock.calls))
            self.assertEqual(report["stats"]["rejected_hallucinated_id"], 1)
            self.assertEqual(report["stats"]["rejected_polarity_mismatch"], 1)
            self.assertEqual(report["stats"]["extracted"], 0)

    def test_negative_dedup_same_source_entity_self_trigger_and_snowball(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            raws = [build_manual_item(f"Neg {k}", "Distinct body text for item " + str(k) * 20, "2023-03-14") for k in range(7)]
            upsert_raw_items(db, raws)
            ids = [r.item_id for r in raws]
            apply_extraction_results(
                db,
                facts=[
                    # Same-source distinct NVIDIA launches -> MUST NOT merge!
                    _fact("n1", ids[0], "servethehome_wp", "B", "2023-03-21", "track", "tech_spark", "tailwind", "company_material", "positive_expansion", "ai_silicon_hardware", event_key="2023-03_nvidia_l4", entities=["NVIDIA", "L4"], text="NVIDIA launched the L4 GPU accelerator replacing T4 for video inference."),
                    _fact("n2", ids[1], "servethehome_wp", "B", "2023-03-22", "track", "tech_spark", "tailwind", "industry_moving", "positive_expansion", "ai_silicon_hardware", event_key="2023-03_nvidia_h100_nvl", entities=["NVIDIA", "H100 NVL"], text="NVIDIA unveiled H100 NVL dual-GPU card with 188GB HBM3 memory."),
                    # Shared 2-word entity "Synergy Research" across two distinct articles -> MUST NOT merge!
                    _fact("s1", ids[2], "techcrunch_wp", "B", "2017-12-28", "track", "organic_pmf", "tailwind", "industry_moving", "positive_expansion", "cloud_enterprise_it", event_key="2017-12_aws_share", entities=["Synergy Research", "AWS"], text="AWS maintained roughly 35% public cloud market share in Q4."),
                    _fact("s2", ids[3], "techcrunch_wp", "B", "2017-12-30", "track", "organic_pmf", "tailwind", "industry_moving", "positive_expansion", "cloud_enterprise_it", event_key="2017-12_hyperscale_dc", entities=["Synergy Research"], text="Global hyperscale data centers surpassed 390 sites worldwide."),
                    # Potential A->B->C transitive snowballing (GPT-4 -> LinkedIn -> Adept 9d span) -> MUST stay separate!
                    _fact("g1", ids[4], "hn_algolia", "B", "2023-03-14", "track", "tech_spark", "tailwind", "industry_moving", "positive_expansion", "generative_ai_models", event_key="2023-03_gpt4", entities=["OpenAI", "GPT-4"], text="OpenAI released GPT-4 flagship multimodal model."),
                    _fact("g2", ids[5], "techcrunch_wp", "B", "2023-03-15", "track", "vc_capital", "tailwind", "industry_moving", "positive_expansion", "generative_ai_models", event_key="2023-03_adept_series_b", entities=["Adept", "Microsoft"], text="Adept raised $350M Series B for enterprise action models."),
                    _fact("g3", ids[6], "siliconangle_wp", "B", "2023-03-23", "track", "organic_pmf", "tailwind", "industry_moving", "positive_expansion", "generative_ai_models", event_key="2023-03_chatgpt_plugins", entities=["OpenAI", "ChatGPT"], text="OpenAI launched ChatGPT plugins connecting external APIs."),
                ],
                status_updates=[],
            )
            res_2023 = rate_window(db, "2023-03-01", "2023-03-31")
            t23 = {c["wind_slug"]: c for c in res_2023["track_cards"]}
            self.assertEqual(t23["ai_silicon_hardware"]["tailwind_count"], 2)
            self.assertEqual(t23["generative_ai_models"]["tailwind_count"], 3)
            res_2017 = rate_window(db, "2017-12-01", "2017-12-31")
            t17 = {c["wind_slug"]: c for c in res_2017["track_cards"]}
            self.assertEqual(t17["cloud_enterprise_it"]["tailwind_count"], 2)

    def test_single_grade_b_source_cannot_trigger_risk_alert_and_truncation_notice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            raws = [build_manual_item(f"Risk {k}", "Long body text for risk item " + str(k) * 20, "2023-03-14") for k in range(10)]
            upsert_raw_items(db, raws)
            ids = [r.item_id for r in raws]
            apply_extraction_results(
                db,
                facts=[
                    # Single Grade-B source with 2 ecosystem_wide breakthrough headwinds -> MUST NOT be Risk-Alert!
                    _fact("h1", ids[0], "techcrunch_wp", "B", "2023-03-05", "track", "headwind_fade", "headwind", "industry_moving", "negative_setback", "crypto_blockchain", novelty="breakthrough", event_key="h1", text="Major exchange froze customer withdrawals pending solvency audit."),
                    _fact("h2", ids[1], "techcrunch_wp", "B", "2023-03-12", "track", "supply_policy", "headwind", "industry_moving", "negative_setback", "crypto_blockchain", novelty="breakthrough", event_key="h2", text="National securities regulator banned retail staking yields outright."),
                    # 7 tailwinds + 1 small headwind -> markdown MUST guarantee the HW bullet & disclose omission!
                    _fact("m1", ids[2], "hn_algolia", "B", "2023-03-01", "track", "tech_spark", "tailwind", "industry_moving", "positive_expansion", "cloud_enterprise_it", novelty="breakthrough", event_key="m1", text="Alpha database launched serverless distributed storage engine."),
                    _fact("m2", ids[3], "techcrunch_wp", "B", "2023-03-04", "track", "organic_pmf", "tailwind", "industry_moving", "positive_expansion", "cloud_enterprise_it", novelty="breakthrough", event_key="m2", text="Beta observability doubled enterprise annual recurring revenue."),
                    _fact("m3", ids[4], "siliconangle_wp", "B", "2023-03-07", "track", "incumbent_pivot", "tailwind", "industry_moving", "positive_expansion", "cloud_enterprise_it", novelty="breakthrough", event_key="m3", text="Gamma hyperscaler announced multi-gigawatt European cluster expansion."),
                    _fact("m4", ids[5], "hn_algolia", "B", "2023-03-10", "track", "vc_capital", "tailwind", "industry_moving", "positive_expansion", "cloud_enterprise_it", novelty="breakthrough", event_key="m4", text="Delta security mesh secured huge Series D institutional funding."),
                    _fact("m5", ids[6], "techcrunch_wp", "B", "2023-03-13", "track", "tech_spark", "tailwind", "industry_moving", "positive_expansion", "cloud_enterprise_it", novelty="breakthrough", event_key="m5", text="Epsilon compiler cut container cold-start latency dramatically."),
                    _fact("m6", ids[7], "siliconangle_wp", "B", "2023-03-16", "track", "organic_pmf", "tailwind", "industry_moving", "positive_expansion", "cloud_enterprise_it", novelty="breakthrough", event_key="m6", text="Zeta warehouse signed multi-year global banking modernization contract."),
                    _fact("m7", ids[8], "hn_algolia", "B", "2023-03-19", "track", "supply_policy", "tailwind", "industry_moving", "positive_expansion", "cloud_enterprise_it", novelty="breakthrough", event_key="m7", text="Federal cloud procurement modernized FedRAMP authorization pipeline."),
                    _fact("m8", ids[9], "servethehome_wp", "B", "2023-03-22", "track", "headwind_fade", "headwind", "company_material", "negative_setback", "cloud_enterprise_it", novelty="routine", impact_scope="localized_or_isolated", event_key="m8", text="Minor SaaS vendor cut guidance after regional sales miss."),
                ],
                status_updates=[],
            )
            res = rate_window(db, "2023-03-01", "2023-03-31")
            tracks = {c["wind_slug"]: c for c in res["track_cards"]}
            self.assertEqual(tracks["crypto_blockchain"]["rating_tier"], "Watch")
            self.assertIn("1-src", tracks["crypto_blockchain"]["flags"])
            cloud = tracks["cloud_enterprise_it"]
            self.assertEqual(len(cloud["top_facts"]), 6)
            self.assertTrue(any(f["direction_for_wind"] == "headwind" for f in cloud["top_facts"]))
            md = render_rating_board_markdown(res)
            self.assertIn("(+2 more scored event cluster(s) omitted: 2 TW / 0 HW)", md)

    def test_macro_bridge_strict_pot_and_regimes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            macro_db = Path(tmp) / "macro_series.sqlite"
            _build_synthetic_macro_db(macro_db)

            f_2022 = load_macro_regime_facts(macro_db, "2022-09-01", "2022-09-30")
            self.assertEqual(len(f_2022), 2)
            # Must ignore future-vintage 9.99% row and report real 3.83% / +95bps
            self.assertIn("3.83%", f_2022[0]["one_line_fact"])
            self.assertIn("+95bps", f_2022[0]["one_line_fact"])
            self.assertEqual(f_2022[0]["direction_for_wind"], "headwind")
            self.assertEqual(f_2022[1]["direction_for_wind"], "headwind")

            f_2023 = load_macro_regime_facts(macro_db, "2023-03-01", "2023-03-31")
            self.assertEqual(f_2023[0]["direction_for_wind"], "tailwind")
            self.assertIn("-40bps", f_2023[0]["one_line_fact"])

            f_2017 = load_macro_regime_facts(macro_db, "2017-12-01", "2017-12-31")
            self.assertEqual(f_2017[0]["direction_for_wind"], "neutral")
            self.assertEqual(f_2017[1]["direction_for_wind"], "tailwind")

            # Verify rate_window turns 2022-09 monetary_banking_macro into Risk-Alert automatically
            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            res = rate_window(db, "2022-09-01", "2022-09-30", macro_db_path=macro_db)
            exogs = {c["wind_slug"]: c for c in res["exogenous_cards"]}
            self.assertEqual(res["macro_facts_injected"], 2)
            self.assertEqual(exogs["monetary_banking_macro"]["rating_tier"], "Risk-Alert")
            self.assertEqual(exogs["monetary_banking_macro"]["source_diversity"], 2)


if __name__ == "__main__":
    unittest.main()
