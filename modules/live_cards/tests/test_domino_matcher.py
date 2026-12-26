"""Unit tests for RFC-015 Slice 2: domino matcher gates, anti-leak, privacy & pipeline."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.intel_hub.schema import init_intel_db
from modules.live_cards import evaluate_card, save_card_direct
from modules.live_cards.domino_matcher import (
    DOMINO_MATCH_SYSTEM_PROMPT,
    build_price_narrative_attribution,
    match_card_dominoes,
)
from modules.live_cards.pipeline_task import (
    apply_live_cards_refresh_report,
    run_live_cards_refresh_pipeline,
)
from modules.qualitative_curator.llm_client import LlmResponse
from modules.virtual_clock.clock import ResearchClock


def _make_cfg(root: Path):
    base = load_config(project_root=Path(__file__).resolve().parents[3])
    return base.__class__(
        **{
            **base.__dict__,
            "project_root": root,
            "data_dir": root / "data",
            "raw_vault_dir": root / "data/01_raw_vault",
            "metrics_db_dir": root / "data/02_metrics_db",
            "metrics_db_path": root / "data/02_metrics_db/metrics.sqlite",
            "metrics_exports_dir": root / "data/02_metrics_db/exports",
            "curated_kb_dir": root / "data/03_curated_kb",
            "owner_notes_dir": root / "data/04_owner_notes",
            "mandates_dir": root / "data/04_owner_notes/mandates",
            "runs_dir": root / "runs",
        }
    )


class _FakeLlm:
    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.calls: list[dict] = []

    def chat_json(self, tier, system_prompt, user_prompt, *, max_tokens=4096, privacy_scope=None):
        self.calls.append({"tier": tier, "privacy_scope": privacy_scope, "user": user_prompt})
        return self.payload, LlmResponse(tier=tier, provider="mock", model="mock-1", content="{}", prompt_tokens=100, completion_tokens=40)


def _domino_card(manual_override: bool = False) -> dict:
    return {
        "card_id": "test_chain",
        "title": "Synthetic Chain",
        "card_kind": "domino_chain",
        "status": "active",
        "linked_entities": {"tickers": ["AAA"], "themes": [], "series": []},
        "widgets": [
            {
                "type": "domino_tracker",
                "title": "Dominoes",
                "origin_event": {"date": "2026-12-01", "title": "Origin X", "mechanism": "Mechanism"},
                "dominoes": [
                    {
                        "domino_id": "d1",
                        "order": 1,
                        "title": "Domain tool shipped",
                        "expected_evidence": "Vendor ships formal verification suite",
                        "match_hints": {"tracks": ["track_a"], "tickers": ["AAA"], "keywords": ["verification", "suite"]},
                        "status": "pending",
                        "manual_override": manual_override,
                    }
                ],
            },
            {"type": "live_markdown", "auto_log_enabled": True},
        ],
    }


class DominoMatcherTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = _make_cfg(Path(self.tmp.name))
        init_workspace(self.cfg)
        self.clk = ResearchClock(real_now_override=datetime.fromisoformat("2026-12-26T08:00:00+00:00"))
        db_path = self.cfg.curated_kb_dir / "intel_hub.sqlite"
        init_intel_db(db_path)
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                "INSERT INTO raw_intel_items (item_id, source_provider, source_grade, published_at, fetched_at, url, title, body_text) "
                "VALUES ('i1','primary_src','B','2026-12-20','2026-12-20','http://x','t','b'), "
                "('i2','yahoo_rss','C','2026-12-21','2026-12-21','http://y','t2','b2')"
            )
            conn.execute(
                "INSERT INTO atomic_facts (fact_id, item_id, source_provider, source_grade, published_at, observed_at, one_line_fact, "
                "entity_layer, signal_dimension, direction_for_wind, materiality_tier, event_outcome, wind_slug, wind_label, "
                "affected_tracks_json, entities_json, novelty_tier, cluster_key, url, model_tag) VALUES "
                "('f_good','i1','primary_src','B','2026-12-20','2026-12-20','Vendor Alpha shipped automated verification suite.','track','tech_spark','tailwind','industry_moving','positive_expansion','track_a','Track A','[]','[\"AAA\"]','breakthrough','ck1','http://x','m'),"
                "('f_rss','i2','yahoo_rss','C','2026-12-21','2026-12-21','Rumor about verification suite launch.','track','tech_spark','tailwind','company_material','positive_expansion','track_a','Track A','[]','[\"AAA\"]','material_update','ck2','http://y','m')"
            )
            conn.commit()
        finally:
            conn.close()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_prompt_has_no_real_case_leakage(self) -> None:
        low = DOMINO_MATCH_SYSTEM_PROMPT.lower()
        for forbidden in ("riemann", "黎曼", "coinbase", "ftnt", "panw", "rbrk", "anthropic", "openai", "gpt-6"):
            self.assertNotIn(forbidden, low)

    def test_matching_gates_privacy_and_manual_override(self) -> None:
        card = _domino_card(manual_override=False)
        fake = _FakeLlm({
            "matches": [
                {"fact_id": "f_good", "match_verdict": "strongly_confirms", "expected_light": "green", "rationale": "Direct launch"},
                {"fact_id": "f_rss", "match_verdict": "strongly_confirms", "expected_light": "red", "rationale": "Mismatch"},
                {"fact_id": "f_hallucinated", "match_verdict": "strongly_confirms", "expected_light": "green", "rationale": "Fake"},
            ]
        })
        rep = match_card_dominoes(self.cfg, card, with_ai=True, llm_client=fake, clock=self.clk)
        self.assertEqual(fake.calls[0]["privacy_scope"], "private")
        self.assertEqual(rep["stats"]["accepted"], 1)
        self.assertEqual(rep["stats"]["rejected_polarity_mismatch"], 1)
        self.assertEqual(rep["stats"]["rejected_hallucinated_id"], 1)
        self.assertEqual(rep["domino_updates"][0]["proposed_status"], "confirmed")

        # Secondary media alone caps status at approaching
        fake_rss = _FakeLlm({
            "matches": [
                {"fact_id": "f_rss", "match_verdict": "strongly_confirms", "expected_light": "green", "rationale": "Secondary rumor"},
            ]
        })
        rep_rss = match_card_dominoes(self.cfg, card, with_ai=True, llm_client=fake_rss, clock=self.clk)
        self.assertEqual(rep_rss["stats"]["secondary_capped"], 1)
        self.assertEqual(rep_rss["domino_updates"][0]["proposed_status"], "approaching")

        # Manual override protects status
        ov_card = _domino_card(manual_override=True)
        rep_ov = match_card_dominoes(self.cfg, ov_card, with_ai=True, llm_client=fake, clock=self.clk)
        self.assertEqual(rep_ov["domino_updates"][0]["proposed_status"], "pending")

    def test_pipeline_dry_run_and_apply(self) -> None:
        save_card_direct(self.cfg, _domino_card(), clock=self.clk)
        res = run_live_cards_refresh_pipeline(self.cfg, {"with_ai": False}, clock=self.clk)
        self.assertEqual(res["status"], "ok")
        rpath = self.cfg.runs_dir / res["report_id"] / "report.json"
        self.assertTrue(rpath.is_file())
        applied = apply_live_cards_refresh_report(self.cfg, rpath, clock=self.clk)
        self.assertIn("hits_applied", applied)
        # selected_ids filtering ignores cards not in allowlist
        applied_none = apply_live_cards_refresh_report(self.cfg, rpath, selected_ids=["other_card"], clock=self.clk)
        self.assertEqual(applied_none["applied_cards"], [])
        st = evaluate_card(self.cfg, "test_chain", clock=self.clk)
        attr = build_price_narrative_attribution(self.cfg, _domino_card(), st)
        self.assertIn("财报核验", attr)

    def test_unrelated_fact_cached_in_checked_fact_ids(self) -> None:
        card = _domino_card()
        save_card_direct(self.cfg, card, clock=self.clk)
        fake = _FakeLlm({
            "matches": [
                {"fact_id": "f_good", "match_verdict": "unrelated", "expected_light": "gray", "rationale": "Noise"},
            ]
        })
        rep = match_card_dominoes(self.cfg, card, with_ai=True, llm_client=fake, clock=self.clk)
        self.assertIn("f_good", rep["domino_updates"][0]["newly_checked_fact_ids"])
        prev = {"dominoes_eval": [{"domino_id": "d1", "effective_status": "pending", "matched_facts": [], "checked_fact_ids": ["f_good"]}]}
        rep2 = match_card_dominoes(self.cfg, card, prev_state=prev, with_ai=False, clock=self.clk)
        self.assertEqual(rep2["domino_updates"][0]["candidate_count"], 1)


if __name__ == "__main__":
    unittest.main()
