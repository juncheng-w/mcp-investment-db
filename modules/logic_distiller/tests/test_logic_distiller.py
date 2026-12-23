"""Offline unit tests for modules.logic_distiller (privacy, menu, gate, repair, apply)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Any

from modules.core_store import init_workspace, load_config
from modules.logic_distiller import (
    apply_distilled_batch,
    build_metrics_menu,
    distill_document,
    distill_owner_notes_batch,
    format_metrics_menu_text,
    resolve_privacy_scope,
    validate_and_dry_eval,
)
from modules.logic_vcs import FixedClock, build_entity_view, init_vcs_db, record_commit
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


def _seed_db(cfg) -> None:
    init_workspace(cfg)
    conn = sqlite3.connect(str(cfg.metrics_db_path))
    try:
        conn.execute(
            "INSERT INTO companies (ticker, company_name, archetype, updated_at) "
            "VALUES ('ACME', 'Acme Sec', 'compounder', '2026-12-01T00:00:00Z')"
        )
        # roic intentionally NULL to simulate FTNT/RBRK behavior
        conn.execute(
            "INSERT INTO financial_periods ("
            "ticker, period_type, fiscal_year, fiscal_period, period_end_date, filing_date, "
            "source, revenue, gross_margin, operating_margin, roic, fcf_ex_sbc, updated_at"
            ") VALUES ('ACME', 'quarterly', 2026, 'Q3', '2026-09-30', '2026-10-30', 'sec_edgar', 1000000000.0, 0.79, 0.30, NULL, 200000000.0, '2026-12-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO valuation_snapshots ("
            "ticker, snapshot_date, net_buyback_yield, ev_ebitda, source, updated_at"
            ") VALUES ('ACME', '2026-12-22', 0.02, 20.0, 'yahoo', '2026-12-22T00:00:00Z')"
        )
        conn.commit()
    finally:
        conn.close()


class _FakeClient:
    def __init__(self, payloads: list[dict[str, Any]]) -> None:
        self._payloads = list(payloads)
        self.calls: list[tuple[str, str | None]] = []
        self.call_history: list[LlmResponse] = []

    def chat_json(
        self,
        tier: str,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 16384,
        privacy_scope: str | None = None,
    ) -> tuple[dict[str, Any], LlmResponse]:
        self.calls.append((tier, privacy_scope))
        payload = self._payloads.pop(0)
        resp = LlmResponse(
            tier=tier,
            provider="deepseek",
            model="deepseek-flash",
            content=json.dumps(payload, ensure_ascii=False),
            prompt_tokens=100,
            completion_tokens=50,
            cached_tokens=0,
            created_at="2026-12-23T00:00:00Z",
        )
        self.call_history.append(resp)
        return payload, resp


def _valid_payload() -> dict[str, Any]:
    return {
        "display_title": "个股瘦身：拆入三态生命周期",
        "stance": "neutral_watch",
        "confidence": "medium",
        "holding_horizon": "long",
        "next_review_date": "2027-02-15",
        "thesis": "- 轻资产平台化护城河，RPO $7.98B。",
        "anchor": "- EV/EBITDA <= 15x；证伪红线与下期必查项：已全部迁入 logic_claims。",
        "claims": [
            {
                "short_label": "毛利率连2季<77%触发预警",
                "claim_text": "毛利与RPO $7.98B红线。",
                "claim_type": "kill_condition",
                "horizon_end_date": None,
                "horizon_precision": "open_ended",
                "review_date": "2027-02-15",
                "observable_metric": "gross_margin",
                "falsification_rule": "gross_margin < 77%",
                "rules": [
                    {
                        "rule_kind": "metric_rule",
                        "severity": "kill",
                        "label": "毛利率<77%",
                        "rule_spec": {
                            "table": "financial_periods",
                            "period_type": "quarterly",
                            "aggregation": "single",
                            "metric": "gross_margin",
                            "op": "<",
                            "threshold": 0.77,
                            "consecutive_periods": 1,
                            "unit": "%",
                        },
                    }
                ],
            },
            {
                "short_label": "FY26Q4核验毛利守稳77%",
                "claim_text": "下季财报必查窗口。",
                "claim_type": "fundamental_metric",
                "horizon_end_date": "2027-02-28",
                "horizon_precision": "quarter",
                "review_date": "2027-02-15",
                "observable_metric": "FY26Q4 gross_margin",
                "falsification_rule": "FY26Q4 gross_margin < 77%",
                "rules": [
                    {
                        "rule_kind": "metric_rule",
                        "severity": "warning",
                        "label": "FY26Q4毛利率<77%",
                        "rule_spec": {
                            "table": "financial_periods",
                            "period_type": "quarterly",
                            "aggregation": "single",
                            "metric": "gross_margin",
                            "op": "<",
                            "threshold": 0.77,
                            "consecutive_periods": 1,
                            "min_period_end_date": "2026-12-31",
                            "unit": "%",
                        },
                    }
                ],
            },
        ],
    }


class TestLogicDistiller(unittest.TestCase):
    def test_privacy_scope_and_menu_excludes_nulls(self) -> None:
        self.assertEqual(resolve_privacy_scope("owner_note"), "private")
        self.assertEqual(resolve_privacy_scope("external_article"), "public")
        with self.assertRaises(ValueError):
            resolve_privacy_scope("unknown")

        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            _seed_db(cfg)
            menu = build_metrics_menu(cfg, "ACME", as_of="2026-12-23")
            self.assertTrue(menu["has_db_data"])
            self.assertIn("gross_margin", menu["quarterly"]["metrics"])
            self.assertNotIn("roic", menu["quarterly"]["metrics"])
            txt = format_metrics_menu_text(menu)
            self.assertIn("gross_margin", txt)
            self.assertNotIn("roic=", txt)

    def test_gate_catches_null_metric_bad_pct_and_missing_min_period(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            _seed_db(cfg)
            menu = build_metrics_menu(cfg, "ACME", as_of="2026-12-23")
            bad = _valid_payload()
            # NULL metric roic -> insufficient_data
            bad["claims"][0]["rules"][0]["rule_spec"]["metric"] = "roic"
            # Bad percentage 77 instead of 0.77 + inverted op polarity ("跌破" with ">=")
            bad["claims"][0]["rules"][0]["label"] = "毛利率跌破77%"
            bad["claims"][0]["rules"][0]["rule_spec"]["op"] = ">="
            bad["claims"][0]["rules"][0]["rule_spec"]["threshold"] = 77
            # Forecast missing min_period_end_date
            bad["claims"][1]["rules"][0]["rule_spec"].pop("min_period_end_date")

            res = validate_and_dry_eval(
                cfg,
                bad,
                source_mode="owner_note",
                scope="ticker",
                target_id="ACME",
                source_text="RPO $7.98B, gross margin 79%.",
                metrics_menu=menu,
                as_of="2026-12-23",
            )
            self.assertFalse(res["ok"])
            joined = "\n".join(res["hard_errors"])
            self.assertIn("疑似未转为小数", joined)
            self.assertIn("语义方向反转", joined)
            self.assertIn("insufficient_data", joined)
            self.assertIn("min_period_end_date", joined)

            # Double-negation Chinese label ("未降至20%以下" with op=">") must NOT be flagged.
            neg_ok = _valid_payload()
            neg_ok["claims"][0]["rules"][0]["label"] = "全年SBC占收比未降至20%以下"
            neg_ok["claims"][0]["rules"][0]["rule_spec"]["op"] = ">"
            neg_ok["claims"][0]["rules"][0]["rule_spec"]["threshold"] = 0.20
            res_neg = validate_and_dry_eval(
                cfg,
                neg_ok,
                source_mode="owner_note",
                scope="ticker",
                target_id="ACME",
                source_text="SBC 23%, gross margin 79%.",
                metrics_menu=menu,
                as_of="2026-12-23",
            )
            self.assertTrue(res_neg["ok"], res_neg["hard_errors"])

            # expected_verdict_now mismatch catches inverted op deterministically even with neutral label.
            mismatch = _valid_payload()
            mismatch["claims"][0]["rules"][0]["label"] = "毛利率阈值检查"
            mismatch["claims"][0]["rules"][0]["rule_spec"]["op"] = ">="
            mismatch["claims"][0]["rules"][0]["rule_spec"]["threshold"] = 0.77
            mismatch["claims"][0]["rules"][0]["expected_verdict_now"] = "safe"
            res_mis = validate_and_dry_eval(
                cfg,
                mismatch,
                source_mode="owner_note",
                scope="ticker",
                target_id="ACME",
                source_text="gross margin 79%.",
                metrics_menu=menu,
                as_of="2026-12-23",
            )
            self.assertFalse(res_mis["ok"])
            self.assertIn("语义对账失败", "\n".join(res_mis["hard_errors"]))

            # Matching expected_verdict_now passes cleanly.
            matched = _valid_payload()
            matched["claims"][0]["rules"][0]["expected_verdict_now"] = "safe"
            matched["claims"][1]["rules"][0]["expected_verdict_now"] = "unverified"
            res_match = validate_and_dry_eval(
                cfg,
                matched,
                source_mode="owner_note",
                scope="ticker",
                target_id="ACME",
                source_text="RPO $7.98B, gross margin 79%.",
                metrics_menu=menu,
                as_of="2026-12-23",
            )
            self.assertTrue(res_match["ok"], res_match["hard_errors"])

    def test_repair_flow_and_apply_batch_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            _seed_db(cfg)
            t0 = FixedClock("2026-12-23T00:00:00Z")
            init_vcs_db(cfg, clock=t0)
            note_text = "# Owner Notes: ACME\n\n- **已确认原型（Archetype）**：`compounder`\n\n## 我的投资逻辑\nRPO $7.98B.\n"
            (cfg.owner_notes_dir / "ACME.md").write_text(note_text, encoding="utf-8")
            record_commit(
                cfg,
                scope="ticker",
                target_id="ACME",
                content=note_text,
                action_type="create",
                commit_message="Initial",
                source_channel="manual_sync",
                archetype="compounder",
                clock=t0,
            )

            bad = _valid_payload()
            bad["claims"][0]["rules"][0]["rule_spec"]["threshold"] = 77
            fake = _FakeClient([bad, _valid_payload()])
            summary = distill_owner_notes_batch(cfg, [("ticker", "ACME")], client=fake, clock=t0)
            self.assertEqual(summary["passed_items"], 1)
            self.assertEqual(fake.calls, [("extractor", "private"), ("repair", "private")])
            self.assertEqual(summary["items"][0]["repairs_used"], 1)

            applied = apply_distilled_batch(cfg, Path(summary["batch_path"]), clock=t0)
            self.assertEqual(len(applied), 1)
            self.assertEqual(applied[0]["claims_created"], 2)
            self.assertEqual(applied[0]["rules_created"], 2)
            self.assertEqual(applied[0]["h1_count"], 1)
            ev = build_entity_view(cfg, scope="ticker", target_id="ACME", clock=t0)
            self.assertEqual(ev["counts"]["rules_breached"], 0)

    def test_external_article_uses_public_scope_and_cannot_apply(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            _seed_db(cfg)
            t0 = FixedClock("2026-12-23T00:00:00Z")
            fake = _FakeClient([_valid_payload()])
            res = distill_document(
                cfg,
                source_mode="external_article",
                scope="ticker",
                target_id="ACME",
                source_text="News: ACME RPO reached $7.98B.",
                client=fake,
                source_meta={"title": "Press release", "source": "PR"},
                clock=t0,
            )
            self.assertEqual(fake.calls, [("extractor", "public")])
            self.assertTrue(res["gate"]["ok"])

            bad_batch = Path(td) / "article_batch.json"
            bad_batch.write_text(json.dumps({"items": [res]}), encoding="utf-8")
            with self.assertRaises(ValueError):
                apply_distilled_batch(cfg, bad_batch, clock=t0)


if __name__ == "__main__":
    unittest.main()
