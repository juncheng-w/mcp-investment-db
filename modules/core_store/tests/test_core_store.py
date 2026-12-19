"""core_store 单元测试：覆盖正常路径（含黄金样本 V/MU/ORCL）与边界/异常场景。"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from modules.core_store import (
    EXPECTED_TABLES,
    ConfigError,
    ManifestValidationError,
    StorageError,
    create_run_dir,
    finish_pipeline_run,
    get_db_connection,
    init_workspace,
    load_archetypes,
    load_config,
    load_manifest,
    record_artifact,
    seed_golden_samples,
    start_pipeline_run,
    upsert_company,
    validate_ticker,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


class CoreStoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="harness_core_store_test_"))
        # 复制真实 contracts/ 契约到临时工作区，验证代码与真实契约 100% 对齐
        shutil.copytree(REPO_ROOT / "contracts", self.tmp_dir / "contracts")
        self.env_file = self.tmp_dir / ".env"
        self.env_file.write_text(
            "\n".join(
                [
                    "FMP_API_KEY=secret_fmp_123456789",
                    "SEC_USER_AGENT=TestApp tester@example.com",
                    "LLM_API_KEY=sk-supersecretkey999",
                    "LLM_BASE_URL=https://api.example.com/v1",
                    "LLM_MODEL_FAST=fast-model",
                    "LLM_MODEL_CURATOR=curator-model",
                    "LLM_MODEL_REASONER=reasoner-model",
                    "DATA_DIR=data",
                    "RUNS_DIR=runs",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        # 隔离进程环境变量，防止宿主机环境变量干扰测试
        self._env_patch = mock.patch.dict(os.environ, {}, clear=True)
        self._env_patch.start()
        self.config = load_config(project_root=self.tmp_dir, env_file=self.env_file)

    def tearDown(self) -> None:
        self._env_patch.stop()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # --- 正常路径测试 ---

    def test_init_workspace_is_idempotent_and_creates_all_tables(self) -> None:
        res1 = init_workspace(self.config)
        self.assertEqual(set(res1["tables"]), EXPECTED_TABLES)
        self.assertTrue(self.config.raw_vault_dir.is_dir())
        self.assertTrue(self.config.metrics_db_path.is_file())
        self.assertTrue(self.config.curated_kb_dir.is_dir())
        self.assertTrue(self.config.owner_notes_dir.is_dir())
        self.assertTrue(self.config.runs_dir.is_dir())

        # 二次初始化幂等且不破坏数据
        res2 = init_workspace(self.config)
        self.assertEqual(set(res2["tables"]), EXPECTED_TABLES)

    def test_seed_golden_samples_and_protect_owner_notes(self) -> None:
        init_workspace(self.config)
        seeded = seed_golden_samples(self.config)
        self.assertEqual(seeded, ["V", "MU", "ORCL"])

        conn = get_db_connection(self.config)
        try:
            rows = {
                r["ticker"]: dict(r)
                for r in conn.execute("SELECT * FROM companies").fetchall()
            }
        finally:
            conn.close()

        self.assertEqual(rows["V"]["archetype"], "compounder")
        self.assertEqual(rows["MU"]["archetype"], "cyclical")
        self.assertEqual(rows["ORCL"]["archetype"], "transition_capex")
        self.assertEqual(rows["V"]["archetype_confirmed_by_owner"], 1)

        # 模拟人类 Owner 写入个人笔记，验证再次 seed 绝不覆盖 Layer 4
        v_note = self.config.owner_notes_dir / "V.md"
        custom_text = "# My Private Thesis on Visa\nDo not overwrite!\n"
        v_note.write_text(custom_text, encoding="utf-8")

        seed_golden_samples(self.config)
        self.assertEqual(v_note.read_text(encoding="utf-8"), custom_text)

    def test_manifest_record_and_idempotent_upsert(self) -> None:
        init_workspace(self.config)
        sample_file = self.config.raw_vault_dir / "MU" / "fmp" / "income_q.json"
        sample_file.parent.mkdir(parents=True, exist_ok=True)
        sample_file.write_text('{"symbol": "MU", "revenue": 100}\n', encoding="utf-8")

        m1 = record_artifact(
            self.config,
            "mu",
            {
                "artifact_id": "fmp_income_2026Q2",
                "source": "fmp",
                "doc_type": "fmp_income_statement",
                "fiscal_period": "FY2026Q2",
                "period_end_date": "2026-02-28",
                "relative_path": "fmp/income_q.json",
                "status": "ok",
            },
            cik="0000723125",
        )
        self.assertEqual(m1["ticker"], "MU")
        self.assertEqual(m1["cik"], "0000723125")
        self.assertEqual(len(m1["artifacts"]), 1)
        self.assertEqual(len(m1["artifacts"][0]["sha256"]), 64)

        # 同一 artifact_id 重复写入应幂等更新而非重复追加
        m2 = record_artifact(
            self.config,
            "MU",
            {
                "artifact_id": "fmp_income_2026Q2",
                "source": "fmp",
                "doc_type": "fmp_income_statement",
                "fiscal_period": "FY2026Q2",
                "relative_path": "fmp/income_q.json",
                "status": "ok",
            },
        )
        self.assertEqual(len(m2["artifacts"]), 1)
        reloaded = load_manifest(self.config, "MU")
        self.assertEqual(reloaded["artifacts"][0]["artifact_id"], "fmp_income_2026Q2")

    def test_config_masks_secrets_and_validates_placeholders(self) -> None:
        summary = self.config.safe_summary()
        self.assertNotIn("secret_fmp_123456789", json.dumps(summary))
        self.assertNotIn("sk-supersecretkey999", json.dumps(summary))
        self.assertEqual(summary["LLM_MODEL_FAST"], "fast-model")
        self.assertEqual(summary["LLM_MODEL_CURATOR"], "curator-model")
        self.assertEqual(summary["LLM_MODEL_REASONER"], "reasoner-model")

        # 占位符配置必须显式报错
        placeholder_env = self.tmp_dir / ".env.placeholder"
        placeholder_env.write_text("FMP_API_KEY=your_fmp_api_key_here\n", encoding="utf-8")
        cfg_bad = load_config(project_root=self.tmp_dir, env_file=placeholder_env)
        with self.assertRaises(ConfigError):
            cfg_bad.require_credentials(["FMP_API_KEY"])

    def test_multi_provider_llm_routing_resolves_deepseek_and_google(self) -> None:
        multi_env = self.tmp_dir / ".env.multi"
        multi_env.write_text(
            "\n".join(
                [
                    "DEEPSEEK_API_KEY=sk-ds-real-123456",
                    "DEEPSEEK_BASE_URL=https://api.deepseek.com",
                    "GOOGLE_API_KEY=AIza-google-real-7890",
                    "GOOGLE_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai",
                    "LLM_MODEL_FAST=google:gemini-2.5-flash",
                    "LLM_MODEL_CURATOR=deepseek:deepseek-chat",
                    "LLM_MODEL_REASONER=deepseek-reasoner",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        cfg = load_config(project_root=self.tmp_dir, env_file=multi_env)
        ep_fast = cfg.resolve_llm_tier("fast")
        self.assertEqual(ep_fast.provider, "google")
        self.assertEqual(ep_fast.model, "gemini-2.5-flash")
        self.assertEqual(ep_fast.api_key, "AIza-google-real-7890")

        ep_cur = cfg.resolve_llm_tier("curator")
        self.assertEqual(ep_cur.provider, "deepseek")
        self.assertEqual(ep_cur.model, "deepseek-chat")
        self.assertEqual(ep_cur.api_key, "sk-ds-real-123456")

        # 省略前缀时按 deepseek-* 自动识别提供商
        ep_rea = cfg.resolve_llm_tier("reasoner")
        self.assertEqual(ep_rea.provider, "deepseek")
        self.assertEqual(ep_rea.model, "deepseek-reasoner")

        # 摘要中绝不泄露任何密钥明文
        summary_str = json.dumps(cfg.safe_summary())
        self.assertNotIn("sk-ds-real-123456", summary_str)
        self.assertNotIn("AIza-google-real-7890", summary_str)

        # 未填 Google Key 时，解析到 google 路由必须显式报错
        missing_google_env = self.tmp_dir / ".env.nogoogle"
        missing_google_env.write_text(
            "GOOGLE_API_KEY=your_google_gemini_api_key_here\nLLM_MODEL_FAST=google:gemini-2.5-flash\n",
            encoding="utf-8",
        )
        cfg_ng = load_config(project_root=self.tmp_dir, env_file=missing_google_env)
        with self.assertRaises(ConfigError):
            cfg_ng.require_credentials(["LLM_FAST"])

    def test_fine_grained_task_routing_fallbacks_and_overrides(self) -> None:
        # 1. 未显式配置细粒度任务键时：triage/extractor/repair 回落 fast，auditor 回落 curator
        base_env = self.tmp_dir / ".env.task_fallback"
        base_env.write_text(
            "\n".join(
                [
                    "GOOGLE_API_KEY=AIza-google-real-7890",
                    "DEEPSEEK_API_KEY=sk-ds-real-123456",
                    "LLM_MODEL_FAST=google:gemini-3.5-flash-lite",
                    "LLM_MODEL_CURATOR=google:gemini-4-hydrogen",
                    "LLM_MODEL_REASONER=google:gemini-4-neon",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        cfg = load_config(project_root=self.tmp_dir, env_file=base_env)
        for task_tier in ("triage", "extractor", "repair"):
            ep = cfg.resolve_llm_tier(task_tier)
            self.assertEqual(ep.tier, task_tier)
            self.assertEqual(ep.provider, "google")
            self.assertEqual(ep.model, "gemini-3.5-flash-lite")

        ep_aud = cfg.resolve_llm_tier("auditor")
        self.assertEqual(ep_aud.tier, "auditor")
        self.assertEqual(ep_aud.model, "gemini-4-hydrogen")
        cfg.require_credentials(["LLM_TRIAGE", "LLM_EXTRACTOR", "LLM_REPAIR", "LLM_AUDITOR"])

        summary = cfg.safe_summary()
        self.assertIn("fallback:fast", summary["LLM_MODEL_EXTRACTOR"])
        self.assertIn("fallback:curator", summary["LLM_MODEL_AUDITOR"])

        # 2. 显式配置细粒度覆盖项时：优先使用指定模型与对应提供商密钥
        override_env = self.tmp_dir / ".env.task_override"
        override_env.write_text(
            "\n".join(
                [
                    "GOOGLE_API_KEY=AIza-google-real-7890",
                    "DEEPSEEK_API_KEY=sk-ds-real-123456",
                    "LLM_MODEL_FAST=google:gemini-3.5-flash-lite",
                    "LLM_MODEL_CURATOR=google:gemini-4-hydrogen",
                    "LLM_MODEL_REASONER=google:gemini-4-neon",
                    "LLM_MODEL_EXTRACTOR=deepseek:deepseek-chat",
                    "LLM_MODEL_REPAIR=google:gemini-3.5-flash-lite",
                    "LLM_MODEL_AUDITOR=deepseek:deepseek-reasoner",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        cfg2 = load_config(project_root=self.tmp_dir, env_file=override_env)
        ep_ext = cfg2.resolve_llm_tier("extractor")
        self.assertEqual(ep_ext.provider, "deepseek")
        self.assertEqual(ep_ext.model, "deepseek-chat")
        self.assertEqual(ep_ext.api_key, "sk-ds-real-123456")

        ep_aud2 = cfg2.resolve_llm_tier("auditor")
        self.assertEqual(ep_aud2.provider, "deepseek")
        self.assertEqual(ep_aud2.model, "deepseek-reasoner")

        # 3. 未知层级必须显式报 ConfigError
        with self.assertRaises(ConfigError):
            cfg2.resolve_llm_tier("nonexistent_tier")

        # 4. repr(config) 与 repr(endpoint) 绝不泄露密钥明文
        self.assertNotIn("sk-ds-real-123456", repr(cfg2))
        self.assertNotIn("AIza-google-real-7890", repr(cfg2))
        self.assertNotIn("sk-ds-real-123456", repr(ep_ext))

    def test_pipeline_runs_and_create_run_dir(self) -> None:
        init_workspace(self.config)
        run_id = start_pipeline_run(self.config, "core_store_test", ticker="ORCL")
        finish_pipeline_run(self.config, run_id, "success", records_written=3, message="ok")

        conn = get_db_connection(self.config)
        try:
            row = conn.execute(
                "SELECT status, records_written, finished_at FROM pipeline_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(row["status"], "success")
        self.assertEqual(row["records_written"], 3)
        self.assertIsNotNone(row["finished_at"])

        run_dir = create_run_dir(self.config, "briefing check")
        self.assertTrue(run_dir.is_dir())
        self.assertEqual(run_dir.parent, self.config.runs_dir)

    # --- 边界与异常场景测试（零静默失败） ---

    def test_invalid_ticker_and_path_traversal_fail_loudly(self) -> None:
        init_workspace(self.config)
        for bad in ("", "   ", "../V", "V/MU", "INVALID$", ".", "-", ".ENV", "A.", "A..B"):
            with self.assertRaises(ManifestValidationError):
                validate_ticker(bad)
        for good in ("V", "MU", "BRK.B", "BRK-B"):
            self.assertEqual(validate_ticker(good), good)

        with self.assertRaises(ManifestValidationError):
            record_artifact(
                self.config,
                "V",
                {
                    "artifact_id": "bad_path",
                    "source": "fmp",
                    "doc_type": "fmp_profile",
                    "relative_path": "../secret.json",
                    "status": "ok",
                },
            )

    def test_missing_file_for_ok_artifact_and_corrupt_manifest_fail_loudly(self) -> None:
        init_workspace(self.config)
        # status='ok' 但文件不存在必须报错
        with self.assertRaises(ManifestValidationError):
            record_artifact(
                self.config,
                "V",
                {
                    "artifact_id": "missing_doc",
                    "source": "sec_edgar",
                    "doc_type": "sec_10k",
                    "relative_path": "sec/not_there.txt",
                    "status": "ok",
                },
            )

        # 损坏的 manifest.json 必须显式抛错
        corrupt_path = self.config.raw_vault_dir / "V" / "manifest.json"
        corrupt_path.parent.mkdir(parents=True, exist_ok=True)
        corrupt_path.write_text("{broken json", encoding="utf-8")
        with self.assertRaises(ManifestValidationError):
            load_manifest(self.config, "V")

    def test_invalid_archetype_and_foreign_key_constraint(self) -> None:
        init_workspace(self.config)
        archetypes = load_archetypes(self.config)
        self.assertIn("compounder", archetypes)

        conn = get_db_connection(self.config)
        try:
            with self.assertRaises(StorageError):
                upsert_company(conn, self.config, "V", archetype="unknown_style")

            # 外键约束生效：companies 表里没有 ZZZZ 时禁止插入 financial_periods
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO financial_periods (
                        ticker, period_type, fiscal_year, fiscal_period,
                        period_end_date, source, updated_at
                    ) VALUES ('ZZZZ', 'annual', 2025, 'FY', '2025-12-31', 'fmp', '2026-01-01T00:00:00Z')
                    """
                )
        finally:
            conn.close()

    def test_malformed_dotenv_raises_config_error(self) -> None:
        bad_env = self.tmp_dir / ".env.bad"
        bad_env.write_text("SECRET_TOKEN_LINE_WITHOUT_EQUALS\n", encoding="utf-8")
        with self.assertRaises(ConfigError) as ctx:
            load_config(project_root=self.tmp_dir, env_file=bad_env)
        self.assertNotIn("SECRET_TOKEN_LINE_WITHOUT_EQUALS", str(ctx.exception))

    def test_db_busy_timeout_wal_and_atomic_upsert(self) -> None:
        init_workspace(self.config)
        conn = get_db_connection(self.config)
        try:
            bt = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
            self.assertGreaterEqual(int(bt), 30000)
            jm = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            self.assertEqual(str(jm).lower(), "wal")
            upsert_company(conn, self.config, "BRK.B", company_name="Berkshire Hathaway", archetype="compounder")
            upsert_company(conn, self.config, "BRK.B", sector="Financials")
            row = conn.execute("SELECT company_name, sector, archetype FROM companies WHERE ticker='BRK.B'").fetchone()
            self.assertEqual(row["company_name"], "Berkshire Hathaway")
            self.assertEqual(row["sector"], "Financials")
            self.assertEqual(row["archetype"], "compounder")
        finally:
            conn.close()

    def test_six_archetypes_and_legacy_check_migration_preserves_child_rows(self) -> None:
        archetypes = load_archetypes(self.config)
        for name in (
            "compounder",
            "cyclical",
            "transition_capex",
            "deep_value",
            "real_asset_royalty",
            "cyclical_compounder",
        ):
            self.assertIn(name, archetypes)

        # Simulate a legacy metrics.sqlite with the old 4-archetype CHECK constraint and child FK rows
        self.config.metrics_db_dir.mkdir(parents=True, exist_ok=True)
        legacy_conn = sqlite3.connect(self.config.metrics_db_path)
        try:
            legacy_conn.executescript(
                """
                PRAGMA foreign_keys = ON;
                CREATE TABLE companies (
                    ticker TEXT PRIMARY KEY,
                    company_name TEXT,
                    cik TEXT,
                    sector TEXT,
                    industry TEXT,
                    exchange TEXT,
                    archetype TEXT CHECK (archetype IN ('compounder', 'cyclical', 'transition_capex', 'deep_value') OR archetype IS NULL),
                    archetype_confirmed_by_owner INTEGER NOT NULL DEFAULT 0,
                    notes_summary TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE financial_periods (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticker TEXT NOT NULL REFERENCES companies(ticker) ON DELETE CASCADE,
                    period_type TEXT NOT NULL,
                    fiscal_year INTEGER NOT NULL,
                    fiscal_period TEXT NOT NULL,
                    period_end_date TEXT NOT NULL,
                    source TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                INSERT INTO companies (ticker, company_name, archetype, archetype_confirmed_by_owner, updated_at)
                VALUES ('V', 'Visa Inc.', 'compounder', 1, '2026-01-01T00:00:00Z');
                INSERT INTO financial_periods (ticker, period_type, fiscal_year, fiscal_period, period_end_date, source, updated_at)
                VALUES ('V', 'annual', 2025, 'FY', '2025-09-30', 'sec_edgar', '2026-01-01T00:00:00Z');
                """
            )
            legacy_conn.commit()
        finally:
            legacy_conn.close()

        # init_workspace must migrate companies CHECK constraint without triggering ON DELETE CASCADE
        init_workspace(self.config)

        conn = get_db_connection(self.config)
        try:
            fp_count = conn.execute("SELECT COUNT(*) FROM financial_periods WHERE ticker='V'").fetchone()[0]
            self.assertEqual(fp_count, 1)
            upsert_company(conn, self.config, "FNV", company_name="Franco-Nevada", archetype="real_asset_royalty")
            upsert_company(conn, self.config, "FIX", company_name="Comfort Systems", archetype="cyclical_compounder")
            rows = {
                r["ticker"]: r["archetype"]
                for r in conn.execute("SELECT ticker, archetype FROM companies").fetchall()
            }
            self.assertEqual(rows["V"], "compounder")
            self.assertEqual(rows["FNV"], "real_asset_royalty")
            self.assertEqual(rows["FIX"], "cyclical_compounder")
        finally:
            conn.close()

    def test_google_free_fallback_chain_and_privacy_scope_isolation(self) -> None:
        chain_env = self.tmp_dir / ".env.chain"
        chain_env.write_text(
            "\n".join(
                [
                    "GOOGLE_API_KEY=AIza-paid-key-123456",
                    "GOOGLE_FREE_API_KEY=AIza-free-key-987654",
                    "DEEPSEEK_API_KEY=sk-ds-key-555555",
                    "LLM_MODEL_FAST=google_free:gemini-3.5-flash-lite, deepseek:deepseek-flash",
                    "LLM_MODEL_AUDITOR=google_free:gemini-helium, google_free:gemini-4-hydrogen, google:gemini-helium",
                    "LLM_MODEL_REASONER=google:gemini-helium",
                    "LLM_MODEL_DECISION=google_free:gemini-decision-2, google:gemini-decision-2",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        cfg = load_config(project_root=self.tmp_dir, env_file=chain_env)
        self.assertTrue(cfg.has_decision_model())

        # 1. public 作用域保留完整免费+付费有序链
        pub_aud = cfg.resolve_llm_tier_chain("auditor", privacy_scope="public")
        self.assertEqual(
            [(ep.provider, ep.model, ep.is_free_tier, ep.allows_private_data) for ep in pub_aud],
            [
                ("google_free", "gemini-helium", True, False),
                ("google_free", "gemini-4-hydrogen", True, False),
                ("google", "gemini-helium", False, True),
            ],
        )
        self.assertEqual(pub_aud[0].api_key, "AIza-free-key-987654")
        self.assertEqual(pub_aud[2].api_key, "AIza-paid-key-123456")

        # 2. private 作用域强制过滤全部 google_free 节点，仅保留付费端点
        priv_aud = cfg.resolve_llm_tier_chain("auditor", privacy_scope="private")
        self.assertEqual([(ep.provider, ep.model) for ep in priv_aud], [("google", "gemini-helium")])
        self.assertTrue(priv_aud[0].allows_private_data)
        self.assertFalse(priv_aud[0].is_free_tier)

        priv_rep = cfg.resolve_llm_tier_chain("repair", privacy_scope="private")
        self.assertEqual([(ep.provider, ep.model) for ep in priv_rep], [("deepseek", "deepseek-flash")])

        # 3. decision 层自动使用 Google 原生 REST base_url
        dec_chain = cfg.resolve_llm_tier_chain("decision", privacy_scope="public")
        self.assertEqual(len(dec_chain), 2)
        self.assertEqual(dec_chain[0].provider, "google_free")
        self.assertTrue(dec_chain[0].base_url.endswith("/v1beta"))
        self.assertNotIn("/openai", dec_chain[0].base_url)

        # 4. safe_summary / repr 严禁泄露 GOOGLE_FREE_API_KEY
        self.assertNotIn("AIza-free-key-987654", json.dumps(cfg.safe_summary()))
        self.assertNotIn("AIza-free-key-987654", repr(cfg))
        self.assertNotIn("AIza-free-key-987654", repr(pub_aud[0]))

        # 5. 边界异常：private 作用域遇到纯 google_free 链必须显式抛 ConfigError
        free_only_env = self.tmp_dir / ".env.free_only"
        free_only_env.write_text(
            "GOOGLE_FREE_API_KEY=AIza-free-key-987654\nLLM_MODEL_AUDITOR=google_free:gemini-helium\n",
            encoding="utf-8",
        )
        cfg_free_only = load_config(project_root=self.tmp_dir, env_file=free_only_env)
        with self.assertRaises(ConfigError) as ctx:
            cfg_free_only.resolve_llm_tier_chain("auditor", privacy_scope="private")
        self.assertIn("private", str(ctx.exception))
        with self.assertRaises(ConfigError):
            cfg_free_only.require_credentials(["LLM_AUDITOR"], privacy_scope="private")

        # 6. 边界异常：显式配置 google_free:* 但缺少 GOOGLE_FREE_API_KEY 必须抛 ConfigError
        no_free_key_env = self.tmp_dir / ".env.nofreekey"
        no_free_key_env.write_text(
            "GOOGLE_API_KEY=AIza-paid-key-123456\n"
            "GOOGLE_FREE_API_KEY=your_google_free_api_key_here\n"
            "LLM_MODEL_AUDITOR=google_free:gemini-helium, google:gemini-helium\n",
            encoding="utf-8",
        )
        cfg_nfk = load_config(project_root=self.tmp_dir, env_file=no_free_key_env)
        with self.assertRaises(ConfigError):
            cfg_nfk.resolve_llm_tier_chain("auditor", privacy_scope="public")

        # 7. 边界异常：decision 层配置非 Google 提供商或非法 privacy_scope 必须报错
        bad_dec_env = self.tmp_dir / ".env.baddec"
        bad_dec_env.write_text(
            "DEEPSEEK_API_KEY=sk-ds-123\nLLM_MODEL_DECISION=deepseek:deepseek-flash\n",
            encoding="utf-8",
        )
        cfg_bd = load_config(project_root=self.tmp_dir, env_file=bad_dec_env)
        with self.assertRaises(ConfigError):
            cfg_bd.resolve_llm_tier_chain("decision")
        with self.assertRaises(ConfigError):
            cfg.resolve_llm_tier_chain("auditor", privacy_scope="secret")


if __name__ == "__main__":
    unittest.main()
