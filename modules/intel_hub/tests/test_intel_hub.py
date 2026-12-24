"""Offline unit tests for modules/intel_hub (0 network, mocked LlmClient)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, load_config
from modules.intel_hub import (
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
    TechCrunchAdapter,
    build_manual_item,
    split_date_windows,
    strip_html_text,
)
from modules.qualitative_curator.llm_client import LlmResponse


class _MockLlmClient:
    def __init__(self, payload: dict[str, Any]) -> None:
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
        self.calls.append({"tier": tier, "privacy_scope": privacy_scope, "user_prompt": user_prompt})
        resp = LlmResponse(
            tier=tier,
            provider="deepseek",
            model="deepseek-flash",
            content=json.dumps(self.payload),
            prompt_tokens=100,
            completion_tokens=80,
            cached_tokens=0,
        )
        return self.payload, resp


def _make_cfg(tmp: Path) -> AppConfig:
    env = tmp / ".env"
    env.write_text("", encoding="utf-8")
    return load_config(project_root=tmp, env_file=env)


class TestIntelHub(unittest.TestCase):
    def test_adapters_normalize_html_windows_and_idempotent_upsert(self) -> None:
        self.assertEqual(
            strip_html_text("<p>Hello&#8217;s <script>bad()</script><b>World</b></p>"),
            "Hello’s World",
        )
        slices = split_date_windows("2023-03-01", "2023-03-31", slices=4)
        self.assertEqual(len(slices), 4)
        self.assertEqual(slices[0][0], "2023-03-01")
        self.assertEqual(slices[-1][1], "2023-03-31")

        hn = HnAlgoliaAdapter(
            http_get_fn=lambda url: {
                "nbPages": 1,
                "hits": [
                    {
                        "objectID": "12345",
                        "title": "Llama.cpp runs 30B on 6GB RAM",
                        "url": "https://example.com/llama",
                        "points": 1311,
                        "num_comments": 412,
                        "created_at": "2023-03-31T12:00:00Z",
                    }
                ],
            }
        )
        tc = TechCrunchAdapter(
            slices=1,
            http_get_fn=lambda url: [
                {
                    "id": 999,
                    "date_gmt": "2023-03-14T18:00:00",
                    "link": "https://tc.example/gpt4",
                    "title": {"rendered": "OpenAI releases GPT&#8211;4"},
                    "content": {"rendered": "<p>OpenAI launched GPT-4 with multimodal input and API access.</p>"},
                }
            ],
        )
        fr = FederalRegisterAdapter(
            terms=("semiconductor",),
            http_get_fn=lambda url: {
                "results": [
                    {
                        "document_number": "2022-21658",
                        "title": "Additional Export Controls: Certain Advanced Computing",
                        "abstract": "BIS adds new export licensing requirements for advanced AI chips and equipment.",
                        "publication_date": "2022-10-13",
                        "html_url": "https://fr.example/2022-21658",
                        "type": "Rule",
                        "agencies": [{"name": "BIS"}],
                    }
                ]
            },
        )
        manual = build_manual_item(
            "Major memory fab cuts CapEx",
            "Micron and SK Hynix both announced sharp 2023 wafer CapEx reductions to clear inventory.",
            "2023-03-28",
            url="https://manual.example/capex",
            source_grade="A",
        )
        items = hn.fetch_window("2023-03-01", "2023-03-31") + tc.fetch_window("2023-03-01", "2023-03-31") + fr.fetch_window("2022-10-01", "2022-10-31") + [manual]
        self.assertEqual(len(items), 4)

        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            first = upsert_raw_items(db, items)
            second = upsert_raw_items(db, items)
            self.assertEqual(first, {"inserted": 4, "skipped_existing": 0})
            self.assertEqual(second, {"inserted": 0, "skipped_existing": 4})

    def test_prefilter_drops_promo_keeps_real_news(self) -> None:
        ok1, r1 = prefilter_raw_item({"title": "Daily Crunch: 5 startups raised money", "body_text": "x" * 100, "source_provider": "techcrunch_wp"})
        self.assertFalse(ok1)
        self.assertIn("promo", r1)
        ok_keep, _ = prefilter_raw_item({"title": "Daily Crunch: Italy temporarily bans ChatGPT over privacy", "body_text": "x" * 100, "source_provider": "techcrunch_wp"})
        self.assertTrue(ok_keep)
        ok2, _ = prefilter_raw_item({"title": "Anthropic raises $450M Series C", "body_text": "Anthropic closed a $450M funding round led by Spark Capital.", "source_provider": "techcrunch_wp"})
        self.assertTrue(ok2)

    def test_batch_retry_supply_policy_headwind_and_neutral_dedup(self) -> None:
        class _RetryingMock:
            def __init__(self) -> None:
                self.calls: list[str] = []

            def chat_json(self, tier: str, system_prompt: str, user_prompt: str, *, max_tokens: int = 8192, privacy_scope: str | None = None):
                self.calls.append(tier)
                if len(self.calls) == 1:
                    # Simulate malformed/empty results on first try (triggers 1x repair retry)
                    return {}, LlmResponse(tier=tier, provider="deepseek", model="deepseek-flash", content="{}", prompt_tokens=10, completion_tokens=5, cached_tokens=0)
                return {
                    "results": [
                        {
                            "item_id": i_pol,
                            "is_hard_signal": True,
                            "one_line_fact": "BIS tightened semiconductor export controls targeting advanced AI accelerators.",
                            "signal_dimension": "supply_policy",
                            "direction_for_wind": "headwind",  # allowed for supply_policy!
                            "wind_slug": "semiconductor_export_controls",
                            "entities": ["BIS"],
                            "novelty_tier": "breakthrough",
                        },
                        {
                            "item_id": i_bad_slug,
                            "is_hard_signal": True,
                            "one_line_fact": "Firm raised venture fund.",
                            "signal_dimension": "vc_capital",
                            "direction_for_wind": "tailwind",
                            "wind_slug": "vc_capital",  # forbidden! matches signal_dimension
                            "entities": [],
                            "novelty_tier": "material_update",
                        },
                        {
                            "item_id": i_bad_enum,
                            "is_hard_signal": True,
                            "one_line_fact": "Something happened with an invalid dimension.",
                            "signal_dimension": "made_up_dim",
                            "direction_for_wind": "tailwind",
                            "wind_slug": "cloud_enterprise_it",
                            "entities": [],
                            "novelty_tier": "routine",
                        },
                    ]
                }, LlmResponse(tier=tier, provider="deepseek", model="deepseek-flash", content="{}", prompt_tokens=20, completion_tokens=20, cached_tokens=0)

        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            p_item = build_manual_item("BIS export rule", "BIS issued final export control rule on advanced chips.", "2023-03-14", source_grade="A")
            b_slug = build_manual_item("VC fund raised", "Venture capital firm announced a new fund.", "2023-03-15", source_grade="B")
            b_enum = build_manual_item("Other tech news", "Company released a minor update this week.", "2023-03-16", source_grade="B")
            i_pol, i_bad_slug, i_bad_enum = p_item.item_id, b_slug.item_id, b_enum.item_id
            upsert_raw_items(db, [p_item, b_slug, b_enum])

            mock = _RetryingMock()
            report = extract_window(cfg, db, "2023-03-01", "2023-03-31", dry_run=True, llm_client=mock)  # type: ignore[arg-type]
            self.assertEqual(mock.calls, ["triage", "repair"])
            self.assertEqual(report["stats"]["extracted"], 1)
            self.assertEqual(report["stats"]["rejected_invalid_wind_slug"], 1)
            self.assertEqual(report["stats"]["rejected_invalid_enum"], 1)
            self.assertEqual(report["stats"]["missing_from_llm"], 0)
            self.assertEqual(len(report["rejected_entries"]), 2)
            self.assertEqual(report["facts"][0]["direction_for_wind"], "headwind")

            # Verify neutral facts add 0 momentum and duplicate cluster_key collapses in top_facts
            from modules.intel_hub.models import AtomicFact
            from modules.intel_hub.schema import apply_extraction_results

            n_item = build_manual_item("Exec obituary", "Industry pioneer passed away at age 94.", "2023-03-25", source_grade="B", source_label="hn_algolia")
            d1 = build_manual_item("Twitter algo A", "Twitter open-sourced recommendation algorithm.", "2023-03-31", source_grade="B", source_label="hn_algolia")
            d2 = build_manual_item("Twitter algo B", "Twitter published recommendation algorithm repo.", "2023-03-31", source_grade="B", source_label="techcrunch_wp")
            upsert_raw_items(db, [n_item, d1, d2])
            apply_extraction_results(
                db,
                facts=[
                    AtomicFact("fn", n_item.item_id, "hn_algolia", "B", "2023-03-25", "2026-12-24", "Pioneer passed away.", "tech_spark", "neutral", "ai_silicon_hardware", "AI Silicon", "[]", "breakthrough", 2500.0, "cn", "", "m"),
                    AtomicFact("fd1", d1.item_id, "hn_algolia", "B", "2023-03-31", "2026-12-24", "Twitter open-sourced algo.", "incumbent_pivot", "tailwind", "consumer_internet", "Consumer", "[]", "material_update", 1700.0, "same_ck", "", "m"),
                    AtomicFact("fd2", d2.item_id, "techcrunch_wp", "B", "2023-03-31", "2026-12-24", "Twitter published algo repo.", "incumbent_pivot", "tailwind", "consumer_internet", "Consumer", "[]", "material_update", None, "same_ck", "", "m"),
                ],
                status_updates=[],
            )
            res = rate_window(db, "2023-03-01", "2023-03-31")
            by_slug = {c["wind_slug"]: c for c in res["cards"]}
            self.assertEqual(by_slug["ai_silicon_hardware"]["composite_score"], 0.0)
            self.assertEqual(len(by_slug["consumer_internet"]["top_facts"]), 1)
            self.assertEqual(by_slug["consumer_internet"]["top_facts"][0]["corroboration_count"], 2)

    def test_hn_and_fedreg_use_multi_slice_coverage(self) -> None:
        hn_urls: list[str] = []
        hn = HnAlgoliaAdapter(
            slices=4,
            max_pages=1,
            http_get_fn=lambda url: (hn_urls.append(url), {"nbPages": 1, "hits": []})[1],
        )
        hn.fetch_window("2023-03-01", "2023-03-31", max_items=32)
        self.assertEqual(len(hn_urls), 4)

        fr_urls: list[str] = []
        fr = FederalRegisterAdapter(
            terms=("semiconductor",),
            slices=2,
            http_get_fn=lambda url: (
                fr_urls.append(url),
                {
                    "results": [
                        {
                            "document_number": f"doc_{len(fr_urls)}",
                            "title": "Routine notice",
                            "type": "Notice",
                            "publication_date": "2023-03-10",
                            "abstract": "Routine meeting notice.",
                        }
                    ]
                },
            )[1],
        )
        items = fr.fetch_window("2023-03-01", "2023-03-31", max_items=10)
        self.assertEqual(len(fr_urls), 2)
        self.assertEqual(items[0].source_grade, "C")  # Notice downgraded from A -> C

    def test_extract_dry_run_gate_polarity_and_zero_llm_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            raw_items = [
                build_manual_item("GPT-4 released", "OpenAI launched GPT-4 with API access and strong benchmark scores.", "2023-03-14", url="https://real.example/gpt4", source_grade="A"),
                build_manual_item("Crypto exchange collapses", "Exchange halted withdrawals and filed for bankruptcy amid liquidity crunch.", "2023-03-15", url="https://real.example/crypto", source_grade="B"),
                build_manual_item("VC raises AI fund", "Top venture firm raised $500M focused on enterprise AI infrastructure startups.", "2023-03-16", url="https://real.example/vc", source_grade="B"),
            ]
            upsert_raw_items(db, raw_items)
            i0, i1, i2 = raw_items[0].item_id, raw_items[1].item_id, raw_items[2].item_id

            mock = _MockLlmClient(
                {
                    "results": [
                        {
                            "item_id": i0,
                            "is_hard_signal": True,
                            "one_line_fact": "OpenAI released GPT-4 with multimodal input and developer API access.",
                            "signal_dimension": "tech_spark",
                            "direction_for_wind": "tailwind",
                            "wind_slug": "generative_ai_models",
                            "wind_label": "Generative AI & Foundation Models",
                            "entities": ["OpenAI", "GPT-4"],
                            "novelty_tier": "breakthrough",
                            # Attempted spoof metadata — must be ignored by system override!
                            "published_at": "1999-01-01",
                            "url": "https://evil.example",
                        },
                        {
                            "item_id": i1,
                            "is_hard_signal": True,
                            "one_line_fact": "Major crypto exchange halted withdrawals.",
                            "signal_dimension": "headwind_fade",
                            "direction_for_wind": "tailwind",  # Polarity contradiction! Must reject
                            "wind_slug": "crypto_blockchain",
                            "wind_label": "Crypto",
                            "entities": [],
                            "novelty_tier": "material_update",
                        },
                        {
                            "item_id": i2,
                            "is_hard_signal": True,
                            "one_line_fact": "Venture firm raised fund.",
                            "signal_dimension": "vc_capital",
                            "direction_for_wind": "headwind",  # Polarity contradiction! Must reject
                            "wind_slug": "generative_ai_models",
                            "wind_label": "GenAI",
                            "entities": [],
                            "novelty_tier": "material_update",
                        },
                        {
                            "item_id": "hallucinated_999",
                            "is_hard_signal": True,
                            "one_line_fact": "Should be dropped.",
                            "signal_dimension": "tech_spark",
                            "direction_for_wind": "tailwind",
                            "wind_slug": "fake",
                            "novelty_tier": "routine",
                        },
                    ]
                }
            )
            report = extract_window(cfg, db, "2023-03-01", "2023-03-31", dry_run=True, llm_client=mock)  # type: ignore[arg-type]
            self.assertEqual(mock.calls[0]["privacy_scope"], "public")
            self.assertEqual(report["stats"]["extracted"], 1)
            self.assertEqual(report["stats"]["rejected_polarity_mismatch"], 2)
            self.assertEqual(report["stats"]["rejected_hallucinated_id"], 1)
            # System metadata overrides spoofed LLM metadata
            self.assertEqual(report["facts"][0]["published_at"], "2023-03-14")
            self.assertEqual(report["facts"][0]["url"], "https://real.example/gpt4")
            # Dry-run MUST not mutate DB
            self.assertEqual(get_hub_status(db)["facts_total"], 0)

            applied = apply_extraction_report(db, Path(report["report_path"]))
            self.assertEqual(applied["inserted_facts"], 1)
            self.assertEqual(applied["updated_items"], 3)
            self.assertEqual(get_hub_status(db)["facts_total"], 1)

    def test_rater_multi_dim_outranks_headwind_and_enforces_pot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_cfg(Path(tmp))
            db = resolve_intel_db_path(cfg, mode="lab")
            a1 = build_manual_item("GPT-4 launch", "OpenAI launched GPT-4 model with broad API availability.", "2023-03-14", source_grade="A", source_label="src_a")
            a2 = build_manual_item("Startup raises AI round", "Series C funding round closes for enterprise AI startup.", "2023-03-18", source_grade="B", source_label="src_b")
            a3 = build_manual_item("Dev adoption surges", "Open-source inference engine hits top trend with 1300 points.", "2023-03-22", source_grade="B", source_label="hn_algolia")
            c1 = build_manual_item("Crypto lender bankruptcy", "Major crypto lender files bankruptcy amid outflows.", "2023-03-10", source_grade="B", source_label="src_b")
            fut = build_manual_item("Future April launch", "Future item that must not leak into March window.", "2023-04-05", source_grade="A", source_label="src_a")
            upsert_raw_items(db, [a1, a2, a3, c1, fut])

            from modules.intel_hub.models import AtomicFact
            from modules.intel_hub.schema import apply_extraction_results

            apply_extraction_results(
                db,
                facts=[
                    AtomicFact("f1", a1.item_id, "src_a", "A", "2023-03-14", "2026-12-24", "GPT-4 released", "tech_spark", "tailwind", "generative_ai_models", "Generative AI", "[]", "breakthrough", None, "c1", "", "m"),
                    AtomicFact("f2", a2.item_id, "src_b", "B", "2023-03-18", "2026-12-24", "AI startup raises $450M", "vc_capital", "tailwind", "generative_ai_models", "Generative AI", "[]", "material_update", None, "c2", "", "m"),
                    AtomicFact("f3", a3.item_id, "hn_algolia", "B", "2023-03-22", "2026-12-24", "Llama.cpp runs locally", "organic_pmf", "tailwind", "generative_ai_models", "Generative AI", "[]", "breakthrough", 1300.0, "c3", "", "m"),
                    AtomicFact("f4", c1.item_id, "src_b", "B", "2023-03-10", "2026-12-24", "Crypto lender collapses", "headwind_fade", "headwind", "crypto_blockchain", "Crypto", "[]", "material_update", None, "c4", "", "m"),
                    AtomicFact("f5", fut.item_id, "src_a", "A", "2023-04-05", "2026-12-24", "Future item leak test", "incumbent_pivot", "tailwind", "future_only", "Future", "[]", "breakthrough", None, "c5", "", "m"),
                ],
                status_updates=[],
            )
            res = rate_window(db, "2023-03-01", "2023-03-31", save=True)
            self.assertEqual(res["facts_considered"], 4)  # future 2023-04-05 excluded!
            self.assertEqual(res["cards"][0]["wind_slug"], "generative_ai_models")
            self.assertGreater(res["cards"][0]["composite_score"], res["cards"][1]["composite_score"])
            self.assertEqual(res["cards"][1]["headwind_count"], 1)
            self.assertGreater(res["cards"][1]["headwind_penalty"], 0)
            md = render_rating_board_markdown(res)
            self.assertIn("Reference Only", md)
            self.assertNotIn("future_only", md)


if __name__ == "__main__":
    unittest.main()
