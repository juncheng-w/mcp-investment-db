"""Offline unit tests for modules/cycle_lab (L0 isolated workspace & PoT stepper)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from modules.core_store import AppConfig, init_workspace, load_config
from modules.cycle_lab import (
    CHECKPOINTS,
    CheckpointSpec,
    bootstrap_lab_workspace,
    build_lab_config,
    compute_prod_fingerprint,
    get_lab_status,
    ingest_new_lab_tickers,
    run_checkpoint_audit,
)
from modules.cycle_lab.stepper import _validate_checkpoints_monotonic


def _make_prod_fixture(root: Path) -> AppConfig:
    repo_root = Path(__file__).resolve().parents[3]
    (root / "contracts").mkdir(parents=True, exist_ok=True)
    for name in ("metrics_tables.sql", "archetypes.json"):
        (root / "contracts" / name).write_text(
            (repo_root / "contracts" / name).read_text(encoding="utf-8"),
            encoding="utf-8",
        )
    env = root / ".env"
    env.write_text("", encoding="utf-8")
    cfg = load_config(project_root=root, env_file=env)
    init_workspace(cfg)

    conn = sqlite3.connect(str(cfg.metrics_db_path))
    conn.execute(
        """
        INSERT INTO companies (ticker, company_name, cik, archetype, archetype_confirmed_by_owner, updated_at)
        VALUES ('MU', 'Micron', '0000723125', 'cyclical', 1, '2026-12-01T00:00:00Z')
        """
    )
    conn.executemany(
        """
        INSERT INTO financial_periods (
            ticker, period_type, fiscal_year, fiscal_period, period_end_date, filing_date,
            currency, source, revenue, gross_margin, dio, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'USD', 'sec_edgar', ?, ?, ?, '2026-12-01T00:00:00Z')
        """,
        [
            ("MU", "quarterly", 2017, "Q4", "2017-08-31", "2017-10-16", 6.1e9, 0.51, 95.0),
            ("MU", "quarterly", 2023, "Q2", "2023-03-02", "2023-03-31", 3.69e9, -0.32, 154.0),
            # Period ended before 2023-04-01 but filed AFTER 2023-04-01 — must be excluded at 2023-04!
            ("MU", "quarterly", 2023, "Q3", "2023-03-30", "2023-04-20", 3.75e9, -0.17, 145.0),
        ],
    )
    conn.execute(
        """
        INSERT INTO insider_trades (
            ticker, trade_uid, filing_date, transaction_date, insider_name,
            transaction_type, shares, price, total_value, source, updated_at
        ) VALUES ('MU', 'uid_1', '2023-04-05', '2023-04-03', 'Exec', 'S-Sale', 100, 60, 6000, 'sec_form4', '2026-12-01T00:00:00Z')
        """
    )
    conn.commit()
    conn.close()

    mkt_dir = cfg.raw_vault_dir / "MU" / "market"
    mkt_dir.mkdir(parents=True, exist_ok=True)
    (mkt_dir / "quote_history_10y.json").write_text(
        json.dumps(
            {
                "daily_bars": [
                    {"date": "2017-12-29", "close": 41.12},
                    {"date": "2023-03-31", "close": 60.34},
                    {"date": "2023-05-31", "close": 68.20},
                ]
            }
        ),
        encoding="utf-8",
    )
    return cfg


class TestCycleLab(unittest.TestCase):
    def test_bootstrap_and_monotonic_pot_audit_excludes_future_filings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prod_cfg = _make_prod_fixture(root)
            before_fp = compute_prod_fingerprint(prod_cfg.data_dir)

            boot = bootstrap_lab_workspace(prod_cfg, existing_tickers=("MU",))
            self.assertEqual(boot["status"], "ok")
            self.assertTrue(boot["prod_data_untouched"])
            self.assertEqual(boot["seed"]["seeded_tickers"], ["MU"])
            self.assertEqual(boot["seed"]["copied_rows"]["financial_periods"], 3)

            lab_cfg = build_lab_config(prod_cfg)
            self.assertTrue((lab_cfg.raw_vault_dir / "MU").is_symlink())

            cps = (
                CheckpointSpec("2017-Q4", "2017-12-31", "early", "negative_control", "t1"),
                CheckpointSpec("2023-04", "2023-04-01", "gpt4", "positive_test", "t2"),
                CheckpointSpec("2023-06", "2023-06-01", "guide", "positive_test", "t3"),
            )
            audit = run_checkpoint_audit(prod_cfg, tickers=("MU",), checkpoints=cps)
            self.assertEqual(audit["status"], "ok")
            self.assertTrue(audit["network_gate_verified"])
            self.assertTrue(audit["prod_data_untouched"])
            self.assertEqual(audit["leak_violations"], [])
            self.assertEqual(before_fp, compute_prod_fingerprint(prod_cfg.data_dir))

            r1 = audit["checkpoints"][0]["rows"][0]
            self.assertEqual(r1["visible_periods"], 1)
            self.assertEqual(r1["excluded_future_filed"], 2)
            self.assertAlmostEqual(r1["latest_price"], 41.12)

            r2 = audit["checkpoints"][1]["rows"][0]
            # 2023-04-20 filing MUST be hidden on 2023-04-01 even though period_end_date is 2023-03-30!
            self.assertEqual(r2["visible_periods"], 2)
            self.assertEqual(r2["excluded_future_filed"], 1)
            self.assertEqual(r2["latest_filing_date"], "2023-03-31")
            self.assertEqual(r2["visible_insider_trades_sample"], 0)
            self.assertAlmostEqual(r2["latest_price"], 60.34)

            r3 = audit["checkpoints"][2]["rows"][0]
            self.assertEqual(r3["visible_periods"], 3)
            self.assertEqual(r3["excluded_future_filed"], 0)
            self.assertEqual(r3["visible_insider_trades_sample"], 1)
            self.assertAlmostEqual(r3["latest_price"], 68.20)

            status = get_lab_status(prod_cfg)
            self.assertTrue(status["initialized"])
            self.assertEqual(status["ready_count"], 1)
            self.assertEqual(len(status["unlisted_intel_entities"]), 3)

    def test_rejects_non_monotonic_checkpoints(self) -> None:
        bad = [
            CheckpointSpec("later", "2023-06-01", "p", "positive_test", ""),
            CheckpointSpec("earlier", "2023-04-01", "p", "positive_test", ""),
        ]
        with self.assertRaises(ValueError):
            _validate_checkpoints_monotonic(bad)

    def test_rejects_reingesting_prod_symlinked_ticker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prod_cfg = _make_prod_fixture(Path(tmp))
            with self.assertRaises(ValueError):
                ingest_new_lab_tickers(prod_cfg, tickers=["MU"])

    def test_rejects_lab_root_equal_to_prod_data_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prod_cfg = _make_prod_fixture(Path(tmp))
            with self.assertRaises(ValueError):
                build_lab_config(prod_cfg, lab_root=prod_cfg.data_dir)

    def test_default_checkpoints_are_strictly_monotonic(self) -> None:
        ordered = _validate_checkpoints_monotonic(CHECKPOINTS)
        self.assertEqual(len(ordered), 8)

    def test_first_filed_extractor_recovers_earliest_primary_filing(self) -> None:
        from modules.cycle_lab.first_filed import _extract_first_filed_from_facts

        sample = {
            "facts": {
                "us-gaap": {
                    "Revenues": {
                        "units": {
                            "USD": [
                                {"end": "2023-04-30", "filed": "2024-05-29", "form": "10-Q", "val": 7192},
                                {"end": "2023-04-30", "filed": "2023-05-26", "form": "10-Q", "val": 7192},
                                {"end": "2023-04-30", "filed": "2023-04-01", "form": "10-Q", "val": 7192},  # bogus < end
                                {"end": "2023-04-30", "filed": "2023-05-24", "form": "8-K", "val": 7192},  # ignored non-primary
                            ]
                        }
                    }
                }
            }
        }
        res = _extract_first_filed_from_facts(sample)
        self.assertEqual(res[("quarterly", "2023-04-30")], ("2023-05-26", "10-Q", "Revenues"))


if __name__ == "__main__":
    unittest.main()
