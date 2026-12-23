"""Offline tests for cheap upstream drift triage and one-click confirm_review alignment."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from modules.core_store import init_workspace, load_config
from modules.logic_distiller import (
    align_drifted_entities,
    align_from_drift_report,
    check_drifted_edges,
)
from modules.logic_vcs import FixedClock, build_entity_view, get_head_commit, init_vcs_db, record_commit
from modules.qualitative_curator.llm_client import LlmResponse


def _make_cfg(tmp: Path):
    repo_root = Path(__file__).resolve().parents[3]
    cfg = load_config(repo_root)
    data = tmp / "data"
    return cfg.__class__(
        **{
            **cfg.__dict__,
            "data_dir": data,
            "raw_vault_dir": data / "01_raw_vault",
            "metrics_db_dir": data / "02_metrics_db",
            "metrics_db_path": data / "02_metrics_db" / "metrics.sqlite",
            "metrics_exports_dir": data / "02_metrics_db" / "exports",
            "curated_kb_dir": data / "03_curated_kb",
            "owner_notes_dir": data / "04_owner_notes",
            "mandates_dir": data / "04_owner_notes" / "mandates",
            "runs_dir": tmp / "runs",
        }
    )


class _FakeTriageClient:
    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, str | None]] = []
        self.call_history: list[LlmResponse] = []

    def chat_json(
        self,
        tier: str,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 8192,
        privacy_scope: str | None = None,
    ) -> tuple[dict[str, Any], LlmResponse]:
        self.calls.append((tier, privacy_scope))
        payload = self._responses.pop(0)
        resp = LlmResponse(
            tier=tier,
            provider="deepseek",
            model="deepseek-flash",
            content=json.dumps(payload, ensure_ascii=False),
            prompt_tokens=80,
            completion_tokens=30,
            cached_tokens=0,
            created_at="2026-12-23T00:00:00Z",
        )
        self.call_history.append(resp)
        return payload, resp


class TestDriftReview(unittest.TestCase):
    def test_structural_filter_triage_and_safe_align_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            init_workspace(cfg)
            t0 = FixedClock("2026-12-20T00:00:00Z")
            t1 = FixedClock("2026-12-21T00:00:00Z")
            init_vcs_db(cfg, clock=t0)

            macro_dir = cfg.owner_notes_dir / "_macro"
            macro_dir.mkdir(parents=True, exist_ok=True)
            macro_md_v1 = "# Market\n- **最后确认更新时间**：`2026-12-20T00:00:00Z`\n\nRates at 4.25%.\n"
            (macro_dir / "MARKET.md").write_text(macro_md_v1, encoding="utf-8")
            record_commit(
                cfg,
                scope="macro",
                target_id="MARKET",
                content=macro_md_v1,
                action_type="create",
                commit_message="Macro v1",
                source_channel="manual_sync",
                stance="cautious",
                clock=t0,
            )

            theme_dir = cfg.owner_notes_dir / "_themes"
            theme_dir.mkdir(parents=True, exist_ok=True)
            t_md = "# Theme:T1\nTheme thesis.\n"
            (theme_dir / "T1.md").write_text(t_md, encoding="utf-8")
            record_commit(
                cfg,
                scope="theme",
                target_id="Theme:T1",
                content=t_md,
                action_type="create",
                commit_message="Theme v1",
                source_channel="manual_sync",
                stance="constructive",
                clock=t0,
            )

            acme_md = "# ACME\n- **挂载的行业/宏观主题（Themes）**：`Theme:T1`\n\nACME thesis.\n"
            (cfg.owner_notes_dir / "ACME.md").write_text(acme_md, encoding="utf-8")
            record_commit(
                cfg,
                scope="ticker",
                target_id="ACME",
                content=acme_md,
                action_type="create",
                commit_message="ACME v1",
                source_channel="manual_sync",
                stance="neutral_watch",
                confidence="medium",
                holding_horizon="long",
                next_review_date="2027-03-01",
                linked_themes=["Theme:T1"],
                clock=t0,
            )

            # Macro changes with structural-only title -> 0-token NO_IMPACT!
            macro_md_v2 = "# Market\n- **最后确认更新时间**：`2026-12-21T00:00:00Z`\n\nRates at 4.25% slim.\n"
            (macro_dir / "MARKET.md").write_text(macro_md_v2, encoding="utf-8")
            record_commit(
                cfg,
                scope="macro",
                target_id="MARKET",
                content=macro_md_v2,
                action_type="revise",
                commit_message="宏观瘦身：拆入三态生命周期",
                display_title="宏观瘦身：拆入三态生命周期",
                source_channel="manual_sync",
                stance="cautious",
                clock=t1,
            )
            # Theme changes materially -> calls triage LLM -> IMPACTED for ACME
            t_md_v2 = "# Theme:T1\nDemand collapsed sharply.\n"
            (theme_dir / "T1.md").write_text(t_md_v2, encoding="utf-8")
            record_commit(
                cfg,
                scope="theme",
                target_id="Theme:T1",
                content=t_md_v2,
                action_type="revise",
                commit_message="Theme demand downgrade",
                source_channel="manual_sync",
                stance="cautious",
                clock=t1,
            )

            fake = _FakeTriageClient(
                [{"verdict": "IMPACTED", "reason": "Demand collapsed", "affected_claims": []}]
            )
            rep = check_drifted_edges(cfg, use_ai=True, client=fake, clock=t1)
            # Only ACME<-Theme:T1 should hit LLM (MARKET<-structural skipped with 0 tokens!)
            # Note: Theme:T1 v2 already auto-pinned to MARKET v2, so only ACME has drifted edges.
            self.assertEqual(fake.calls, [("triage", "private")])
            self.assertEqual(rep["no_impact_edges"], 1)  # ACME<-MARKET (structural 0-token)
            self.assertEqual(rep["impacted_edges"], 1)   # ACME<-T1 (triage LLM)

            # align_from_drift_report must NOT align ACME because one of its edges is IMPACTED!
            aligned = align_from_drift_report(cfg, Path(rep["report_path"]), clock=t1)
            self.assertEqual(aligned, [])
            self.assertEqual(
                build_entity_view(cfg, scope="ticker", target_id="ACME", clock=t1)["counts"]["drifted_upstreams"],
                2,
            )

            # Explicit align on ACME clears drift while preserving head metadata & body verbatim.
            explicit = align_drifted_entities(cfg, [("ticker", "ACME")], clock=t1)
            self.assertEqual(explicit[0]["remaining_drifted"], 0)
            head = get_head_commit(cfg, scope="ticker", target_id="ACME")
            self.assertEqual(head["stance"], "neutral_watch")
            self.assertEqual(head["confidence"], "medium")
            self.assertEqual(head["next_review_date"], "2027-03-01")
            self.assertEqual((cfg.owner_notes_dir / "ACME.md").read_text(encoding="utf-8"), acme_md)

            # Upstream confirm_review (pointer-only) must also be 0-token NO_IMPACT.
            from modules.logic_distiller.drift_review import _is_trivial_diff
            is_triv, reason = _is_trivial_diff("some stale text diff", {"action_type": "confirm_review"})
            self.assertTrue(is_triv)
            self.assertEqual(reason, "upstream_confirm_review_pointer_only")


if __name__ == "__main__":
    unittest.main()
