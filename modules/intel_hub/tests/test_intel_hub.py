"""Offline unit tests for modules/intel_hub V3.1.3 (anti-leakage, era-neutral, emerging hatch)."""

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
    EXOGENOUS_SPILLOVER_RULES,
    INVESTABLE_TRACKS,
    AtomicFact,
    add_emerging_alias,
    apply_extraction_report,
    extract_window,
    get_hub_status,
    list_emerging_registry,
    load_macro_regime_facts,
    load_macro_regime_facts_with_meta,
    prefilter_raw_item,
    rate_window,
    render_rating_board_markdown,
    reset_lab_extractions,
    resolve_intel_db_path,
    set_emerging_status,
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
from modules.intel_hub.extractor import _HIGH_SIGNAL_KEEP_RE, _build_system_prompt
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
    emerging_theme_tag: str = "",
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
        emerging_theme_tag=emerging_theme_tag,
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
        ("rates.ust_10y", "2017-10-02", "2017-10-02", "fred", 0.0234, "exact", "r", "t"),
        ("rates.ust_10y", "2017-12-29", "2017-12-29", "fred", 0.0240, "exact", "r", "t"),
        ("rates.ust_real_10y", "2017-10-02", "2017-10-02", "fred", 0.0051, "exact", "r", "t"),
        ("rates.ust_real_10y", "2017-12-29", "2017-12-29", "fred", 0.0044, "exact", "r", "t"),
        ("macro.us_core_pce_yoy", "2017-11-01", "2017-11-30", "fred", 0.0148, "exact", "r", "t"),
        ("index.vix", "2017-12-29", "2017-12-29", "yahoo", 11.04, "exact", "r", "t"),
        ("index.ndx", "2017-10-02", "2017-10-02", "yahoo", 5981.9, "exact", "r", "t"),
        ("index.ndx", "2017-12-29", "2017-12-29", "yahoo", 6396.4, "exact", "r", "t"),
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


class TestIntelHubV313(unittest.TestCase):
    def test_prompt_and_prefilter_have_zero_test_set_leakage(self) -> None:
        prompt_low = _build_system_prompt().lower()
        regex_low = _HIGH_SIGNAL_KEEP_RE.pattern.lower()
        forbidden_tokens = (
            "svb",
            "silicon valley bank",
            "ihg",
            "mgm",
            "chatgpt",
            "gpt-4",
            "openai",
            "anthropic",
            "nvidia",
            "tsmc",
            "micron",
            "ab 2273",
            "utah",
            "asana",
            "boardgame",
            "openssh",
            "coinbase",
            "meta ",
            "year of efficiency",
            "docker",
            "internet archive",
            "iran",
            "whatsapp",
            "italy",
            "uk sme",
            "bitcoin",
            "btc ",
            "click-to-cancel",
            "marshals",
            "podium",
            "xm cyber",
            "tempus",
            "enervenue",
            "ferc 1920",
            "gilead",
            "2017-12",
            "2020-03",
            "2021-11",
            "2022-09",
            "2023-03",
            "2024-06",
        )
        for tok in forbidden_tokens:
            self.assertNotIn(tok, prompt_low, f"Test-set leakage in system prompt: {tok!r}")
            self.assertNotIn(tok.strip(), regex_low, f"Test-set leakage in prefilter regex: {tok!r}")
        self.assertIn("adverse_headwind", prompt_low)
        self.assertNotIn("headwind_fade", prompt_low)
        self.assertEqual(
            EXOGENOUS_SPILLOVER_RULES["antitrust_platform_regulation"].get("compute_logic_silicon"),
            0.30,
        )
        for hindsight_slug in (
            "generative_ai_models",
            "ai_silicon_hardware",
            "data_center_power",
            "metaverse_vr",
        ):
            self.assertNotIn(hindsight_slug, INVESTABLE_TRACKS)

    def test_adapters_search_endpoint_categories_and_siliconangle(self) -> None:
        self.assertEqual(
            strip_html_text("<p>Hello&#8217;s <script>x()</script><b>AI</b></p>"), "Hello’s AI"
        )
        self.assertEqual(len(split_date_windows("2020-03-01", "2020-03-31", slices=4)), 4)

        hn_urls: list[str] = []
        hn = HnAlgoliaAdapter(
            slices=4,
            max_pages=1,
            http_get_fn=lambda u: (
                hn_urls.append(u),
                {"nbPages": 1, "hits": [{"objectID": "1", "title": "Flagship Model", "points": 3200, "created_at": "2020-03-14T17:00:00Z"}]},
            )[1],
        )
        hn_items = hn.fetch_window("2020-03-01", "2020-03-31", max_items=20)
        self.assertTrue(all("/api/v1/search?" in u for u in hn_urls))
        self.assertEqual(hn_items[0].title, "Flagship Model")

        tc_urls: list[str] = []
        tc = TechCrunchAdapter(
            slices=1,
            http_get_fn=lambda u: (
                tc_urls.append(u),
                [{"id": 7, "date_gmt": "2020-03-15", "link": "https://tc/7", "title": {"rendered": "Vendor raises $350M"}, "content": {"rendered": "<p>Series B round for enterprise platform.</p>"}}],
            )[1],
        )
        self.assertEqual(len(tc.fetch_window("2020-03-01", "2020-03-31")), 1)
        self.assertIn("categories=", tc_urls[0])

        sa = SiliconAngleAdapter(
            slices=1,
            http_get_fn=lambda u: [{"id": 9, "date_gmt": "2020-03-31", "link": "https://sa/9", "title": {"rendered": "Regulator order"}, "content": {"rendered": "<p>Regulators issued temporary review order.</p>"}}],
        )
        self.assertEqual(sa.fetch_window("2020-03-01", "2020-03-31")[0].source_provider, "siliconangle_wp")

        fr = FederalRegisterAdapter(
            terms=("semiconductor",),
            slices=1,
            http_get_fn=lambda u: {"results": [{"document_number": "n1", "type": "Notice", "title": "Meeting notice", "publication_date": "2020-03-10", "abstract": "Routine."}]},
        )
        self.assertEqual(fr.fetch_window("2020-03-01", "2020-03-31")[0].source_grade, "C")

    def test_prefilter_drops_podcast_urls_and_fluff(self) -> None:
        self.assertFalse(
            prefilter_raw_item({"title": "Enforcement Notice", "url": "https://techcrunch.com/podcast/show/", "body_text": "x" * 100, "source_provider": "techcrunch_wp"})[0]
        )
        self.assertFalse(
            prefilter_raw_item({"title": "Keynote replay", "url": "https://example.com/video/123", "body_text": "x" * 100, "source_provider": "siliconangle_wp"})[0]
        )
        self.assertFalse(
            prefilter_raw_item({"title": "Compact desktop NAS hardware review", "body_text": "x" * 80, "source_provider": "servethehome_wp"})[0]
        )
        self.assertTrue(
            prefilter_raw_item({"title": "Daily Crunch: Central bank launches emergency rate cut", "url": "https://techcrunch.com/2020/03/15/daily-crunch/", "body_text": "x" * 80, "source_provider": "techcrunch_wp"})[0]
        )

    def test_gate_impact_scope_spillover_whitelist_and_reset_lab_extractions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            items = [
                build_manual_item("Platform privacy bill", "Regional minors social media privacy bill enacted impacting ad platforms.", "2020-03-14", url="https://real/ab", source_grade="A"),
                build_manual_item("Invalid scope item", "This test item has enough body text to pass prefilter and fail invalid impact_scope enum.", "2020-03-15"),
                build_manual_item("Seed fluff", "Tiny marketing startup raised $1.2M seed round with minimal enterprise impact.", "2020-03-16"),
            ]
            upsert_raw_items(db, items)
            i0, i1, i2 = [it.item_id for it in items]
            mock = _MockLlmClient(
                {
                    "results": [
                        {
                            "item_id": i0,
                            "is_hard_signal": True,
                            "one_line_fact": "Regional jurisdiction enacted privacy restrictions limiting ad targeting.",
                            "entity_layer": "exogenous",
                            "wind_slug": "antitrust_platform_regulation",
                            # enterprise_cybersecurity MUST be stripped by EXOGENOUS_SPILLOVER_RULES!
                            "affected_tracks": ["consumer_internet_media", "enterprise_cybersecurity", "cloud_network_infra", "fintech_financial_infra"],
                            "signal_dimension": "supply_policy",
                            "event_outcome": "negative_setback",
                            "direction_for_wind": "headwind",
                            "materiality_tier": "industry_moving",
                            "impact_scope": "localized_or_isolated",
                            "novelty_tier": "material_update",
                            "event_key": "2020-03_statey_minors_privacy",
                            "entities": ["State Y"],
                        },
                        {
                            "item_id": i1,
                            "is_hard_signal": True,
                            "one_line_fact": "Bad impact_scope enum value.",
                            "entity_layer": "track",
                            "wind_slug": "software_ai_analytics",
                            "affected_tracks": [],
                            "signal_dimension": "tech_spark",
                            "event_outcome": "positive_expansion",
                            "direction_for_wind": "tailwind",
                            "materiality_tier": "company_material",
                            "impact_scope": "global_mega",
                            "novelty_tier": "routine",
                            "event_key": "2020-03_bad_scope",
                            "entities": [],
                        },
                        {
                            "item_id": i2,
                            "is_hard_signal": True,
                            "one_line_fact": "Startup raised $1.2M seed round.",
                            "entity_layer": "track",
                            "wind_slug": "fintech_financial_infra",
                            "affected_tracks": [],
                            "signal_dimension": "vc_capital",
                            "event_outcome": "positive_expansion",
                            "direction_for_wind": "tailwind",
                            "materiality_tier": "micro_noise",
                            "impact_scope": "localized_or_isolated",
                            "novelty_tier": "routine",
                            "event_key": "2020-03_seed_fluff",
                            "entities": [],
                        },
                    ]
                }
            )
            report = extract_window(cfg, db, "2020-03-01", "2020-03-31", dry_run=True, llm_client=mock)  # type: ignore[arg-type]
            self.assertTrue(all(c["privacy_scope"] == "public" for c in mock.calls))
            self.assertEqual(report["stats"]["extracted"], 1)
            self.assertEqual(report["stats"]["rejected_invalid_enum"], 1)
            self.assertEqual(report["stats"]["discarded_micro_noise"], 1)
            aff = json.loads(report["facts"][0]["affected_tracks_json"])
            self.assertEqual(aff, ["consumer_internet_media", "cloud_network_infra"])
            self.assertNotIn("enterprise_cybersecurity", aff)

            apply_extraction_report(db, Path(report["report_path"]))
            self.assertEqual(get_hub_status(db)["facts_total"], 1)
            reset_info = reset_lab_extractions(db)
            self.assertEqual(reset_info["reset_raw_items"], 3)
            st = get_hub_status(db)
            self.assertEqual(st["raw_total"], 3)
            self.assertEqual(st["facts_total"], 0)
            self.assertEqual(st["raw_by_status"]["pending"], 3)

    def test_emerging_escape_hatch_extraction_and_surfacing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            items = [
                build_manual_item("Quantum lab A", "Research consortium demonstrated 100-qubit error-corrected quantum processor milestone.", "2024-06-05", source_label="hn_algolia"),
                build_manual_item("Quantum lab B", "Cloud lab opened commercial access to neutral-atom quantum processor clusters.", "2024-06-12", source_label="siliconangle_wp"),
                build_manual_item("New bio-material", "Startup raised $60M to manufacture engineered spider-silk industrial textiles.", "2024-06-18", source_label="techcrunch_wp"),
            ]
            upsert_raw_items(db, items)
            i0, i1, i2 = [it.item_id for it in items]
            mock = _MockLlmClient(
                {
                    "results": [
                        {
                            "item_id": i0,
                            "is_hard_signal": True,
                            "one_line_fact": "Consortium demonstrated 100-qubit error-corrected quantum processor.",
                            "entity_layer": "emerging",
                            "wind_slug": EMERGING_TRACK_SLUG,
                            "emerging_theme_tag": "quantum_computing",
                            "affected_tracks": [],
                            "signal_dimension": "tech_spark",
                            "event_outcome": "positive_expansion",
                            "direction_for_wind": "tailwind",
                            "materiality_tier": "industry_moving",
                            "impact_scope": "ecosystem_wide",
                            "novelty_tier": "breakthrough",
                            "event_key": "2024-06_quantum_100q",
                            "entities": ["Consortium A"],
                        },
                        {
                            "item_id": i1,
                            "is_hard_signal": True,
                            "one_line_fact": "Lab opened commercial neutral-atom quantum computing clusters.",
                            "entity_layer": "emerging",
                            "wind_slug": "custom_slug_ignored",
                            "emerging_theme_tag": "quantum_computing",
                            "affected_tracks": [],
                            "signal_dimension": "organic_pmf",
                            "event_outcome": "positive_expansion",
                            "direction_for_wind": "tailwind",
                            "materiality_tier": "company_material",
                            "impact_scope": "ecosystem_wide",
                            "novelty_tier": "material_update",
                            "event_key": "2024-06_quantum_cloud",
                            "entities": ["Lab B"],
                        },
                        {
                            "item_id": i2,
                            "is_hard_signal": True,
                            "one_line_fact": "Startup raised $60M for engineered bio-polymer textiles.",
                            "entity_layer": "emerging",
                            "wind_slug": EMERGING_TRACK_SLUG,
                            "emerging_theme_tag": "synthetic_biomaterials",
                            "affected_tracks": [],
                            "signal_dimension": "vc_capital",
                            "event_outcome": "positive_expansion",
                            "direction_for_wind": "tailwind",
                            "materiality_tier": "industry_moving",
                            "impact_scope": "localized_or_isolated",
                            "novelty_tier": "material_update",
                            "event_key": "2024-06_biomaterial_round",
                            "entities": ["BioText"],
                        },
                    ]
                }
            )
            report = extract_window(cfg, db, "2024-06-01", "2024-06-30", dry_run=False, llm_client=mock)  # type: ignore[arg-type]
            self.assertEqual(report["stats"]["extracted"], 3)
            self.assertEqual(report["stats"]["rejected_invalid_wind_slug"], 0)
            res = rate_window(db, "2024-06-01", "2024-06-30")
            self.assertEqual(res["tracks_rated"], 0)
            self.assertEqual(res["emerging_count"], 2)
            em = {c["theme_tag"]: c for c in res["emerging_candidates"]}
            self.assertEqual(em["quantum_computing"]["status"], "Candidate")
            self.assertEqual(em["quantum_computing"]["source_diversity"], 2)
            self.assertEqual(em["synthetic_biomaterials"]["status"], "Early")
            md = render_rating_board_markdown(res)
            self.assertIn("Unmapped Emerging Signals", md)
            self.assertIn("`quantum_computing`", md)
            self.assertIn("**Candidate**", md)

    def test_gate_polarity_mismatch_and_hallucinated_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            item = build_manual_item(
                "Down round financing",
                "Payments vendor completed a steep down-round financing with heavy valuation markdown.",
                "2021-11-15",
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
                            "wind_slug": "fintech_financial_infra",
                            "affected_tracks": [],
                            "signal_dimension": "vc_capital",
                            "event_outcome": "positive_expansion",
                            "direction_for_wind": "tailwind",
                            "materiality_tier": "company_material",
                            "impact_scope": "localized_or_isolated",
                            "novelty_tier": "routine",
                            "event_key": "2021-11_fake",
                            "entities": [],
                        },
                        {
                            "item_id": item.item_id,
                            "is_hard_signal": True,
                            "one_line_fact": "Vendor raised capital at steep valuation markdown.",
                            "entity_layer": "track",
                            "wind_slug": "fintech_financial_infra",
                            "affected_tracks": [],
                            "signal_dimension": "vc_capital",
                            "event_outcome": "negative_setback",
                            "direction_for_wind": "tailwind",
                            "materiality_tier": "industry_moving",
                            "impact_scope": "ecosystem_wide",
                            "novelty_tier": "material_update",
                            "event_key": "2021-11_down_round",
                            "entities": [],
                        },
                    ]
                }
            )
            report = extract_window(cfg, db, "2021-11-01", "2021-11-30", dry_run=True, llm_client=mock)  # type: ignore[arg-type]
            self.assertTrue(all(c["privacy_scope"] == "public" for c in mock.calls))
            self.assertEqual(report["stats"]["rejected_hallucinated_id"], 1)
            self.assertEqual(report["stats"]["rejected_polarity_mismatch"], 1)
            self.assertEqual(report["stats"]["extracted"], 0)

    def test_event_dedup_capped_bonus_and_negative_dedup_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            raws = [build_manual_item(f"Item {k}", "Body text for item " + str(k) * 20, "2021-11-14") for k in range(15)]
            upsert_raw_items(db, raws)
            ids = [r.item_id for r in raws]
            apply_extraction_results(
                db,
                facts=[
                    # 4 outlets covering SAME localized Country Z order -> 1 cluster (1.20x cap!)
                    _fact("a1", ids[0], "siliconangle_wp", "B", "2021-11-28", "track", "headwind_fade", "headwind", "industry_moving", "negative_setback", "software_ai_analytics", impact_scope="localized_or_isolated", event_key="2021-11_countryz_ban", entities=["Country Z", "Vendor X"], text="Country Z privacy watchdog temporarily blocked Vendor X assistant over compliance."),
                    _fact("a2", ids[1], "techcrunch_wp", "B", "2021-11-28", "track", "headwind_fade", "headwind", "industry_moving", "negative_setback", "software_ai_analytics", impact_scope="localized_or_isolated", event_key="2021-11_watchdog_vendorx", entities=["Vendor X", "Country Z"], text="Country Z regulator temporarily blocked Vendor X assistant pending privacy compliance."),
                    _fact("a3", ids[2], "hn_algolia", "B", "2021-11-28", "track", "headwind_fade", "headwind", "industry_moving", "negative_setback", "software_ai_analytics", impact_scope="localized_or_isolated", event_key="2021-11_countryz_ban", entities=["Country Z", "Vendor X"], text="Country Z blocked Vendor X assistant over privacy concerns."),
                    _fact("a4", ids[3], "semiengineering_wp", "B", "2021-11-29", "track", "headwind_fade", "headwind", "industry_moving", "negative_setback", "software_ai_analytics", impact_scope="localized_or_isolated", event_key="2021-11_countryz_ban", entities=["Country Z", "Vendor X"], text="Country Z regulator temporarily suspended Vendor X assistant pending review."),
                    _fact("t1", ids[4], "hn_algolia", "B", "2021-11-14", "track", "tech_spark", "tailwind", "industry_moving", "positive_expansion", "software_ai_analytics", novelty="breakthrough", eng=4000.0, event_key="2021-11_vendorx_v4", text="Vendor X released flagship reasoning software suite across enterprises."),
                    _fact("t2", ids[5], "techcrunch_wp", "B", "2021-11-15", "track", "vc_capital", "tailwind", "industry_moving", "positive_expansion", "software_ai_analytics", novelty="material_update", event_key="2021-11_acme_series_b", entities=["Acme", "MegaCorp"], text="Acme raised $350M Series B for enterprise workflow automation."),
                    _fact("t3", ids[6], "siliconangle_wp", "B", "2021-11-23", "track", "organic_pmf", "tailwind", "industry_moving", "positive_expansion", "software_ai_analytics", novelty="material_update", event_key="2021-11_vendorx_plugins", entities=["Vendor X"], text="Vendor X launched plugin marketplace connecting external databases."),
                    # Same-source distinct hardware launches -> MUST NOT merge!
                    _fact("n1", ids[7], "servethehome_wp", "B", "2021-11-21", "track", "tech_spark", "tailwind", "company_material", "positive_expansion", "compute_logic_silicon", event_key="2021-11_chipx_edge", entities=["ChipCorp", "X4"], text="ChipCorp launched the X4 low-profile edge inference processor."),
                    _fact("n2", ids[8], "servethehome_wp", "B", "2021-11-22", "track", "tech_spark", "tailwind", "industry_moving", "positive_expansion", "compute_logic_silicon", event_key="2021-11_chipx_dc", entities=["ChipCorp", "X100"], text="ChipCorp unveiled X100 dual-socket data-center server processor."),
                    _fact("w1", ids[9], "federal_register", "A", "2021-11-17", "track", "supply_policy", "headwind", "industry_moving", "negative_setback", "compute_logic_silicon", impact_scope="ecosystem_wide", event_key="2021-11_export_a", text="Commerce agency issued final export rule restricting advanced processors."),
                    _fact("w2", ids[10], "siliconangle_wp", "B", "2021-11-20", "track", "supply_policy", "headwind", "industry_moving", "negative_setback", "compute_logic_silicon", impact_scope="ecosystem_wide", event_key="2021-11_export_b", text="Agency expanded manufacturing equipment curbs hitting wafer shipments."),
                    # Shared 2-word entity across two distinct articles -> MUST NOT merge!
                    _fact("s1", ids[11], "techcrunch_wp", "B", "2021-11-10", "track", "organic_pmf", "tailwind", "industry_moving", "positive_expansion", "cloud_network_infra", event_key="2021-11_share", entities=["Research Firm", "AlphaCloud"], text="AlphaCloud maintained 35% public infrastructure market share in Q3."),
                    _fact("s2", ids[12], "techcrunch_wp", "B", "2021-11-12", "track", "organic_pmf", "tailwind", "industry_moving", "positive_expansion", "cloud_network_infra", event_key="2021-11_sites", entities=["Research Firm"], text="Global hyperscale facility count surpassed 500 operational campuses."),
                    _fact("u1", ids[13], "federal_register", "A", "2021-11-19", "exogenous", "supply_policy", "headwind", "industry_moving", "negative_setback", "antitrust_platform_regulation", affected=["enterprise_cybersecurity", "consumer_internet_media"], event_key="2021-11_privacy", text="Regulator opened sweeping probe into digital advertising exchanges."),
                    _fact("u2", ids[14], "techcrunch_wp", "B", "2021-11-25", "track", "headwind_fade", "headwind", "industry_moving", "negative_setback", "digital_assets_ledgers", novelty="breakthrough", event_key="2021-11_exchange_freeze", text="Digital exchange froze customer withdrawals pending solvency review."),
                ],
                status_updates=[],
            )
            res = rate_window(db, "2021-11-01", "2021-11-30")
            tracks = {c["wind_slug"]: c for c in res["track_cards"]}
            sw = tracks["software_ai_analytics"]
            self.assertEqual(sw["headwind_count"], 1)
            self.assertEqual(sw["tailwind_count"], 3)
            self.assertLess(sw["headwind_alert"], 25.0)
            hw_card = [f for f in sw["top_facts"] if f["direction_for_wind"] == "headwind"][0]
            self.assertEqual(hw_card["corroboration_count"], 4)
            self.assertEqual(tracks["compute_logic_silicon"]["tailwind_count"], 2)
            self.assertGreater(tracks["compute_logic_silicon"]["headwind_alert"], sw["headwind_alert"] * 2.0)
            self.assertEqual(tracks["cloud_network_infra"]["tailwind_count"], 2)
            self.assertNotIn("enterprise_cybersecurity", tracks)
            self.assertIn("consumer_internet_media", tracks)

    def test_single_grade_b_source_cannot_trigger_risk_alert_and_truncation_notice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            raws = [build_manual_item(f"Risk {k}", "Long body text for risk item " + str(k) * 20, "2024-06-14") for k in range(10)]
            upsert_raw_items(db, raws)
            ids = [r.item_id for r in raws]
            apply_extraction_results(
                db,
                facts=[
                    _fact("h1", ids[0], "techcrunch_wp", "B", "2024-06-05", "track", "headwind_fade", "headwind", "industry_moving", "negative_setback", "digital_assets_ledgers", novelty="breakthrough", event_key="h1", text="Major exchange froze customer withdrawals pending solvency audit."),
                    _fact("h2", ids[1], "techcrunch_wp", "B", "2024-06-12", "track", "supply_policy", "headwind", "industry_moving", "negative_setback", "digital_assets_ledgers", novelty="breakthrough", event_key="h2", text="National securities regulator banned retail staking yields outright."),
                    _fact("m1", ids[2], "hn_algolia", "B", "2024-06-01", "track", "tech_spark", "tailwind", "industry_moving", "positive_expansion", "cloud_network_infra", novelty="breakthrough", event_key="m1", text="Alpha database launched serverless distributed storage engine."),
                    _fact("m2", ids[3], "techcrunch_wp", "B", "2024-06-04", "track", "organic_pmf", "tailwind", "industry_moving", "positive_expansion", "cloud_network_infra", novelty="breakthrough", event_key="m2", text="Beta observability doubled enterprise annual recurring revenue."),
                    _fact("m3", ids[4], "siliconangle_wp", "B", "2024-06-07", "track", "incumbent_pivot", "tailwind", "industry_moving", "positive_expansion", "cloud_network_infra", novelty="breakthrough", event_key="m3", text="Gamma operator announced multi-gigawatt European cluster expansion."),
                    _fact("m4", ids[5], "hn_algolia", "B", "2024-06-10", "track", "vc_capital", "tailwind", "industry_moving", "positive_expansion", "cloud_network_infra", novelty="breakthrough", event_key="m4", text="Delta networking mesh secured huge Series D institutional funding."),
                    _fact("m5", ids[6], "techcrunch_wp", "B", "2024-06-13", "track", "tech_spark", "tailwind", "industry_moving", "positive_expansion", "cloud_network_infra", novelty="breakthrough", event_key="m5", text="Epsilon compiler cut container cold-start latency dramatically."),
                    _fact("m6", ids[7], "siliconangle_wp", "B", "2024-06-16", "track", "organic_pmf", "tailwind", "industry_moving", "positive_expansion", "cloud_network_infra", novelty="breakthrough", event_key="m6", text="Zeta warehouse signed multi-year global banking modernization contract."),
                    _fact("m7", ids[8], "hn_algolia", "B", "2024-06-19", "track", "supply_policy", "tailwind", "industry_moving", "positive_expansion", "cloud_network_infra", novelty="breakthrough", event_key="m7", text="Federal procurement agency streamlined cloud authorization pipeline."),
                    _fact("m8", ids[9], "servethehome_wp", "B", "2024-06-22", "track", "headwind_fade", "headwind", "company_material", "negative_setback", "cloud_network_infra", novelty="routine", impact_scope="localized_or_isolated", event_key="m8", text="Minor vendor cut guidance after regional sales miss."),
                ],
                status_updates=[],
            )
            res = rate_window(db, "2024-06-01", "2024-06-30")
            tracks = {c["wind_slug"]: c for c in res["track_cards"]}
            self.assertEqual(tracks["digital_assets_ledgers"]["rating_tier"], "Watch")
            self.assertIn("1-src", tracks["digital_assets_ledgers"]["flags"])
            cloud = tracks["cloud_network_infra"]
            self.assertEqual(len(cloud["top_facts"]), 6)
            self.assertTrue(any(f["direction_for_wind"] == "headwind" for f in cloud["top_facts"]))
            md = render_rating_board_markdown(res)
            self.assertIn("(+2 more scored event cluster(s) omitted: 2 TW / 0 HW)", md)

    def test_macro_bridge_strict_pot_and_regimes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            macro_db = Path(tmp) / "macro_series.sqlite"
            _build_synthetic_macro_db(macro_db)

            f_2022 = {f["source_provider"]: f for f in load_macro_regime_facts(macro_db, "2022-09-01", "2022-09-30")}
            self.assertEqual(set(f_2022.keys()), {"macro_l0_world_inflation", "macro_l0_rates", "macro_l0_market_risk"})
            self.assertIn("3.83%", f_2022["macro_l0_rates"]["one_line_fact"])
            self.assertIn("+95bps", f_2022["macro_l0_rates"]["one_line_fact"])
            self.assertEqual(f_2022["macro_l0_rates"]["direction_for_wind"], "headwind")
            self.assertEqual(f_2022["macro_l0_rates"]["origin_epistemic_domain"], "market")
            self.assertEqual(f_2022["macro_l0_world_inflation"]["origin_epistemic_domain"], "world")
            self.assertEqual(f_2022["macro_l0_world_inflation"]["direction_for_wind"], "headwind")
            self.assertEqual(f_2022["macro_l0_market_risk"]["origin_epistemic_domain"], "market")
            self.assertEqual(f_2022["macro_l0_market_risk"]["direction_for_wind"], "headwind")

            f_2023 = {f["source_provider"]: f for f in load_macro_regime_facts(macro_db, "2023-03-01", "2023-03-31")}
            self.assertEqual(f_2023["macro_l0_rates"]["direction_for_wind"], "tailwind")
            self.assertIn("-40bps", f_2023["macro_l0_rates"]["one_line_fact"])

            f_2017 = {f["source_provider"]: f for f in load_macro_regime_facts(macro_db, "2017-12-01", "2017-12-31")}
            self.assertEqual(f_2017["macro_l0_rates"]["direction_for_wind"], "neutral")
            self.assertEqual(f_2017["macro_l0_world_inflation"]["direction_for_wind"], "tailwind")
            self.assertEqual(f_2017["macro_l0_market_risk"]["direction_for_wind"], "tailwind")

            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            res = rate_window(db, "2022-09-01", "2022-09-30", macro_db_path=macro_db)
            exogs = {c["wind_slug"]: c for c in res["exogenous_cards"]}
            self.assertEqual(res["macro_facts_injected"], 3)
            self.assertEqual(res["macro_epistemic_breakdown"], {"world": 1, "market": 2})
            self.assertEqual(exogs["monetary_banking_macro"]["rating_tier"], "Risk-Alert")
            self.assertEqual(exogs["monetary_banking_macro"]["source_diversity"], 3)

            res_wo = rate_window(
                db, "2022-09-01", "2022-09-30", macro_db_path=macro_db, epistemic_filter="world_only"
            )
            self.assertEqual(res_wo["macro_facts_injected"], 1)
            self.assertEqual(res_wo["macro_epistemic_breakdown"], {"world": 1, "market": 0})
            with self.assertRaises(ValueError):
                rate_window(db, "2022-09-01", "2022-09-30", save=True, macro_db_path=macro_db, epistemic_filter="world_only")

            from modules.intel_hub.rolling import compute_rolling_series
            roll_wo = compute_rolling_series(
                db, "2022-09", "2022-09", save=False, macro_db_path=macro_db, epistemic_filter=" WORLD_ONLY "
            )
            self.assertEqual(roll_wo["epistemic_filter"], "world_only")
            with self.assertRaises(ValueError):
                compute_rolling_series(
                    db, "2022-09", "2022-09", save=True, macro_db_path=macro_db, epistemic_filter="world_only"
                )


if __name__ == "__main__":
    unittest.main()
