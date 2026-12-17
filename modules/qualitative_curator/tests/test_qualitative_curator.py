"""qualitative_curator 单元测试：覆盖入库门禁反幻觉拦截、纠错重试、Append-Only 保护与章节切片。"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from modules.core_store import (
    get_db_connection,
    init_workspace,
    load_config,
    record_artifact,
    seed_golden_samples,
)
from modules.qualitative_curator import (
    LlmClient,
    LlmResponse,
    ValidationGateError,
    curate_ticker,
)
from modules.qualitative_curator.llm_client import extract_json_object
from modules.qualitative_curator.slicer import slice_filing_text

REPO_ROOT = Path(__file__).resolve().parents[3]


def _make_valid_knowledge(
    ticker: str, archetype: str, source_doc: str, period: str, end_date: str, quote: str
) -> dict:
    cit = {
        "source_doc": source_doc,
        "period": period,
        "location": "Item 7 MD&A",
        "quote_snippet": quote,
    }
    return {
        "schema_version": "1.0.0",
        "ticker": ticker,
        "archetype": archetype,
        "updated_at": "2026-12-11T00:00:00Z",
        "profile": {
            "business_model": "存储芯片制造与销售（DRAM 与 NAND）",
            "revenue_drivers": ["HBM 高带宽内存放量", "数据中心 DRAM 涨价"],
            "moat_sources": ["先进制程良率", "规模成本优势"],
            "moat_erosion_signs": ["竞争对手扩产节奏"],
            "capital_allocation_incentives": "高管年度激励挂钩自由现金流与营收增长",
            "citations": [cit],
        },
        "cycle_timeline": [
            {
                "fiscal_period": period,
                "period_end_date": end_date,
                "demand_tone": "AI 服务器需求强劲",
                "pricing_power_tone": "DRAM 合约价环比上行",
                "inventory_or_capacity_note": "客户库存恢复正常，产能满载",
                "capex_guidance_note": "资本开支聚焦 HBM 与先进节点",
                "capital_return_note": "优先降杠杆与维持股息",
                "delta_vs_prior_quarter": "相比上季从去库转向供不应求",
                "citations": [cit],
            }
        ],
        "promise_tracker": [
            {
                "made_in_period": "FY2025",
                "commitment": "严控传统节点晶圆扩产",
                "target_window": "FY2026",
                "status": "kept",
                "verification_note": "年报显示资本开支集中在 HBM",
                "citations": [cit],
            }
        ],
        "red_team": {
            "top_failure_paths": [
                {
                    "scenario": "云厂 AI CapEx 见顶回落",
                    "mechanism": "HBM 需求骤降触发行业供给过剩与毛利塌方",
                    "early_warning_signal": "超大规模云厂下调年度资本开支指引",
                },
                {
                    "scenario": "同行逆周期激进扩产",
                    "mechanism": "供给出清被破坏导致存储价格二次探底",
                    "early_warning_signal": "行业 CapEx/折旧持续超过 3x 且 DIO 连续两季上升",
                },
            ],
            "kill_criteria": [
                {
                    "metric_or_event": "存货周转天数 DIO",
                    "threshold": "连续 2 个季度环比上升且超过 150 天",
                    "rationale": "意味着下游需求转弱且库存再度积压",
                },
                {
                    "metric_or_event": "单季毛利率",
                    "threshold": "较周期高点回落超过 10 个百分点",
                    "rationale": "定价权瓦解，周期已越过拐点向下",
                },
            ],
            "citations": [cit],
        },
    }


def _make_facts_payload(
    ticker: str, archetype: str, source_doc: str, period: str, end_date: str, quote: str
) -> dict:
    full = _make_valid_knowledge(ticker, archetype, source_doc, period, end_date, quote)
    return {
        "schema_version": full["schema_version"],
        "ticker": full["ticker"],
        "archetype": full["archetype"],
        "updated_at": full["updated_at"],
        "profile": full["profile"],
        "cycle_timeline": full["cycle_timeline"],
        "promise_tracker": full["promise_tracker"],
    }


def _make_red_team_payload(source_doc: str, period: str, quote: str) -> dict:
    full = _make_valid_knowledge("MU", "cyclical", source_doc, period, "2026-09-03", quote)
    return {"red_team": full["red_team"]}


class _FakeLlmClient(LlmClient):
    """按预设回复序列返回的可控 LLM 替身（记录每次调用层级与 user_prompt）。"""

    def __init__(self, config, responses: list[dict]) -> None:
        super().__init__(config, max_retries=0)
        self._responses = list(responses)
        self.calls: list[str] = []
        self.prompts: list[str] = []
        self.system_prompts: list[str] = []

    def chat_json(self, tier: str, system_prompt: str, user_prompt: str, *, max_tokens: int = 8192):
        self.calls.append(tier)
        self.prompts.append(user_prompt)
        self.system_prompts.append(system_prompt)
        payload = self._responses.pop(0)
        resp = LlmResponse(
            tier=tier,
            provider="mock",
            model=f"mock-{tier}",
            content=json.dumps(payload),
            prompt_tokens=1000 if tier == "extractor" else 300,
            completion_tokens=400 if tier == "extractor" else 150,
        )
        return payload, resp


class QualitativeCuratorTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="harness_curator_test_"))
        shutil.copytree(REPO_ROOT / "contracts", self.tmp_dir / "contracts")
        self._env_patch = mock.patch.dict(os.environ, {}, clear=True)
        self._env_patch.start()
        self.config = load_config(project_root=self.tmp_dir)
        init_workspace(self.config)
        seed_golden_samples(self.config)

        # 在 Raw Vault 中写入一份真实可查证的模拟 10-K
        self.doc_rel = "sec/10-K/2026-10-09_test.txt"
        self.real_quote = "Data center HBM demand accelerated while wafer starts remained disciplined."
        doc_path = self.config.raw_vault_dir / "MU" / self.doc_rel
        doc_path.parent.mkdir(parents=True, exist_ok=True)
        doc_path.write_text(
            "=== SEC FILING METADATA ===\nTicker: MU\n===========================\n"
            "Item 1. Business\nMicron manufactures DRAM and NAND.\n"
            f"Item 7. Management's Discussion and Analysis\n{self.real_quote}\n",
            encoding="utf-8",
        )
        record_artifact(
            self.config,
            "MU",
            {
                "artifact_id": "sec_10k_2026",
                "source": "sec_edgar",
                "doc_type": "sec_10k",
                "period_end_date": "2026-09-03",
                "filing_date": "2026-10-09",
                "relative_path": self.doc_rel,
                "status": "ok",
            },
        )

    def tearDown(self) -> None:
        self._env_patch.stop()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # --- 1. 正常入库（extractor + auditor 拆步）与 Append-Only 历史保护 ---

    def test_curate_passes_gate_and_preserves_append_only_timeline(self) -> None:
        f1 = _make_facts_payload("MU", "cyclical", self.doc_rel, "FY2026Q3", "2026-05-28", self.real_quote)
        rt1 = _make_red_team_payload(self.doc_rel, "FY2026Q3", self.real_quote)
        f2 = _make_facts_payload("MU", "cyclical", self.doc_rel, "FY2026Q4", "2026-09-03", self.real_quote)
        rt2 = _make_red_team_payload(self.doc_rel, "FY2026Q4", self.real_quote)

        fake1 = _FakeLlmClient(self.config, [f1, rt1])
        r1 = curate_ticker(self.config, "MU", llm_client=fake1, enable_fast_triage=False)
        self.assertEqual(r1["status"], "success")
        self.assertEqual(fake1.calls, ["extractor", "auditor"])
        self.assertEqual(r1["timeline_entries"], 1)
        self.assertGreaterEqual(r1["verified_citations_count"], 4)
        self.assertTrue(Path(r1["knowledge_md_path"]).is_file())
        self.assertEqual(r1["extracted_by_model"], "mock:mock-extractor")
        self.assertEqual(r1["audited_by_model"], "mock:mock-auditor")
        self.assertEqual(r1["llm_usage"]["total_calls"], 2)
        self.assertIn("extractor", r1["llm_usage"]["by_tier"])
        self.assertIn("auditor", r1["llm_usage"]["by_tier"])

        # 二次入库新财季 Q4，必须保留已有 Q3 历史记录
        fake2 = _FakeLlmClient(self.config, [f2, rt2])
        r2 = curate_ticker(self.config, "MU", llm_client=fake2, enable_fast_triage=False)
        self.assertEqual(r2["timeline_entries"], 2)
        saved = json.loads(Path(r2["knowledge_json_path"]).read_text(encoding="utf-8"))
        periods = [e["fiscal_period"] for e in saved["cycle_timeline"]]
        self.assertEqual(periods, ["FY2026Q3", "FY2026Q4"])
        self.assertEqual(saved["curation_meta"]["extracted_by_model"], "mock:mock-extractor")
        self.assertEqual(saved["curation_meta"]["audited_by_model"], "mock:mock-auditor")

    # --- 2. 门禁拦截幻觉引文并自动触发 1 次轻量局部修正（走 repair 层而非重跑高阶模型） ---

    def test_gate_repairs_bad_quote_on_retry(self) -> None:
        good_facts = _make_facts_payload(
            "MU", "cyclical", self.doc_rel, "FY2026Q4", "2026-09-03", self.real_quote
        )
        bad_rt = _make_red_team_payload(
            self.doc_rel,
            "FY2026Q4",
            "This sentence was completely hallucinated by the model and never appeared.",
        )
        fixed_rt_patch = _make_red_team_payload(self.doc_rel, "FY2026Q4", self.real_quote)

        fake = _FakeLlmClient(self.config, [good_facts, bad_rt, fixed_rt_patch])
        res = curate_ticker(self.config, "MU", llm_client=fake, enable_fast_triage=False)
        self.assertTrue(res["repair_attempted"])
        self.assertEqual(fake.calls, ["extractor", "auditor", "repair"])
        self.assertEqual(res["repaired_by_model"], "mock:mock-repair")
        # 确认局部修复 Prompt 只请求修 red_team，未把通过校验的 profile/cycle_timeline 整包重修
        self.assertIn('["red_team"]', fake.prompts[2])

    # --- 3. 持续不合规时，门禁坚决拒绝写入 Layer 3 并记录 failed ---

    def test_persistent_hallucination_blocked_from_writing_to_disk(self) -> None:
        good_facts = _make_facts_payload(
            "MU", "cyclical", self.doc_rel, "FY2026Q4", "2026-09-03", self.real_quote
        )
        bad_rt = _make_red_team_payload(
            self.doc_rel,
            "FY2026Q4",
            "Fabricated quote that does not exist anywhere in the filing.",
        )
        fake = _FakeLlmClient(self.config, [good_facts, bad_rt, bad_rt])
        with self.assertRaises(ValidationGateError):
            curate_ticker(self.config, "MU", llm_client=fake, enable_fast_triage=False)
        self.assertEqual(fake.calls, ["extractor", "auditor", "repair"])

        # 确认磁盘上绝没有被写入脏数据
        self.assertFalse((self.config.curated_kb_dir / "MU" / "knowledge.json").exists())

        conn = get_db_connection(self.config)
        try:
            row = conn.execute(
                "SELECT status FROM pipeline_runs WHERE module_name='qualitative_curator' AND ticker='MU'"
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(row["status"], "failed")

    # --- 4. 工具函数：代码围栏剥离与章节目录跳过 ---

    def test_extract_json_and_slicer_skips_toc(self) -> None:
        parsed = extract_json_object('```json\n{"ok": 1}\n```')
        self.assertEqual(parsed, {"ok": 1})

        fake_10k = (
            "Table of Contents\nItem 7. Management's Discussion and Analysis ... 42\n"
            + ("filler " * 600)
            + "\nItem 7. Management's Discussion and Analysis\nReal MD&A discussion content here.\n"
            + ("padding " * 4000)
            + "\nNote 15. Under our CHIPS Act direct funding agreements, share repurchase restrictions apply until Dec 9, 2026.\n"
            + ("morepadding " * 1000)
            + "\nNote 22. Geographic Information: Long-lived assets in Taiwan were $27,613 million out of $64,031 million.\n"
        )
        sliced = slice_filing_text("sec_10k", fake_10k)
        self.assertIn("Real MD&A discussion content here.", sliced)
        self.assertIn("CHIPS Act direct funding agreements", sliced)
        self.assertIn("Taiwan were $27,613 million", sliced)

    def test_dead_local_proxy_auto_fallback_and_no_proxy_bypass(self) -> None:
        import os
        import socket
        import urllib.error
        import urllib.request
        from unittest import mock

        from modules.qualitative_curator.llm_client import (
            _configured_proxy_for_url,
            urlopen_with_proxy_fallback,
        )

        # 找一个确定未监听的本机高端口模拟个人电脑 VPN 离线
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        dead_port = sock.getsockname()[1]
        sock.close()

        class _FakeResp:
            def __enter__(self) -> "_FakeResp":
                return self

            def __exit__(self, *args: Any) -> None:
                return None

            def read(self) -> bytes:
                return b'{"ok":true}'

        class _FakeOpener:
            def __init__(self) -> None:
                self.seen_hosts: list[str | None] = []

            def open(self, req: Any, timeout: float = 10.0) -> _FakeResp:
                self.seen_hosts.append(req.host)
                return _FakeResp()

        with mock.patch.dict(
            os.environ,
            {
                "HTTPS_PROXY": f"http://127.0.0.1:{dead_port}",
                "NO_PROXY": "127.0.0.1,localhost,.sec.gov,api.deepseek.com",
            },
            clear=False,
        ):
            self.assertIsNone(_configured_proxy_for_url("https://api.deepseek.com/chat/completions"))
            self.assertIsNone(_configured_proxy_for_url("https://data.sec.gov/submissions/CIK0001.json"))
            self.assertEqual(
                _configured_proxy_for_url("https://query1.finance.yahoo.com/rss"),
                ("127.0.0.1", dead_port),
            )

            req = urllib.request.Request("https://feeds.finance.yahoo.com/rss/2.0/headline?s=GOOGL")
            # 模拟 urllib.ProxyHandler 在首次失败前把 req.host 原地篡改为代理地址的真实行为
            def _fail_and_mutate(r: urllib.request.Request, timeout: float = 5.0) -> Any:
                r.set_proxy(f"127.0.0.1:{dead_port}", "https")
                raise urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))

            fake_opener = _FakeOpener()
            with (
                mock.patch("urllib.request.urlopen", side_effect=_fail_and_mutate),
                mock.patch("urllib.request.build_opener", return_value=fake_opener) as mocked_opener,
            ):
                with urlopen_with_proxy_fallback(req, timeout=5.0) as resp:
                    self.assertEqual(resp.read(), b'{"ok":true}')
                self.assertEqual(mocked_opener.call_count, 1)
                # 降级直连请求必须是未被代理地址污染的新 Request
                self.assertEqual(fake_opener.seen_hosts, ["feeds.finance.yahoo.com"])

    def test_sse_streaming_parsing_usage_and_smart_timeout_retry(self) -> None:
        import io
        from unittest import mock

        from modules.core_store import LlmEndpoint
        from modules.qualitative_curator.llm_client import (
            LlmClient,
            LlmClientError,
            observe_llm_stream_progress,
        )

        sse_lines = [
            b': keep-alive\n',
            b'data: {"choices":[{"delta":{"reasoning_content":"thinking..."}}]}\n',
            b'data: {"choices":[{"delta":{"content":"{\\"answer\\":"}}]}\n',
            b'data: {"choices":[{"delta":{"content":" 42}"},"finish_reason":"stop"}]}\n',
            b'data: {"choices":[],"usage":{"prompt_tokens":1200,"completion_tokens":300,"prompt_cache_hit_tokens":400}}\n',
            b'data: [DONE]\n',
        ]

        class _FakeSseResp:
            headers = {"Content-Type": "text/event-stream; charset=utf-8"}

            def __init__(self, lines: list[bytes]) -> None:
                self._buf = io.BytesIO(b"".join(lines))

            def __enter__(self) -> "_FakeSseResp":
                return self

            def __exit__(self, *args: Any) -> None:
                return None

            def readline(self) -> bytes:
                return self._buf.readline()

        ep = LlmEndpoint(
            tier="reasoner",
            provider="google",
            model="gemini-4-neon",
            api_key="test_secret_key",
            base_url="https://example.invalid/v1",
        )
        client = LlmClient(
            self.config,
            timeout_sec=30.0,
            max_retries=3,
            max_timeout_retries=1,
            backoff_base_sec=0.01,
            stream_by_default=True,
        )
        progress_events: list[dict[str, Any]] = []
        with (
            mock.patch.object(type(self.config), "resolve_llm_tier", return_value=ep),
            mock.patch(
                "modules.qualitative_curator.llm_client.urlopen_with_proxy_fallback",
                return_value=_FakeSseResp(sse_lines),
            ),
            observe_llm_stream_progress(progress_events.append),
        ):
            parsed, resp = client.chat_json("reasoner", "sys", "user", max_tokens=2048)

        self.assertEqual(parsed, {"answer": 42})
        self.assertEqual(resp.prompt_tokens, 1200)
        self.assertEqual(resp.cached_tokens, 400)
        self.assertEqual(resp.completion_tokens, 300)
        self.assertGreaterEqual(len(progress_events), 1)
        self.assertGreater(progress_events[0]["reasoning_chars"], 0)

        # 验证读超时最多只重试 max_timeout_retries=1 次（总共调用 2 次，而非 max_retries+1=4 次）
        call_count = 0

        def _always_timeout(*args: Any, **kwargs: Any) -> Any:
            nonlocal call_count
            call_count += 1
            raise TimeoutError("The read operation timed out")

        with (
            mock.patch.object(type(self.config), "resolve_llm_tier", return_value=ep),
            mock.patch(
                "modules.qualitative_curator.llm_client.urlopen_with_proxy_fallback",
                side_effect=_always_timeout,
            ),
        ):
            with self.assertRaises(LlmClientError):
                client.chat("reasoner", "sys", "user")
        self.assertEqual(call_count, 2)

        # 验证思考模型被 max_tokens 截断时，报错信息透出思考字符数以便快速定位
        trunc_sse = [
            b'data: {"choices":[{"delta":{"reasoning_content":"deep thought..."}}]}\n',
            b'data: {"choices":[{"delta":{"content":"{\\"partial\\":"},"finish_reason":"length"}]}\n',
            b'data: [DONE]\n',
        ]
        with (
            mock.patch.object(type(self.config), "resolve_llm_tier", return_value=ep),
            mock.patch(
                "modules.qualitative_curator.llm_client.urlopen_with_proxy_fallback",
                return_value=_FakeSseResp(trunc_sse),
            ),
        ):
            with self.assertRaises(LlmClientError) as trunc_ctx:
                client.chat_json("reasoner", "sys", "user", max_tokens=4096)
        self.assertIn("思考 15 字符", str(trunc_ctx.exception))

    # --- 7. 双语输出路由 (OUTPUT_LANG=en/zh) 与英文推理/防过拟合验证 ---

    def test_output_lang_en_and_zh_prompts_and_markdown_rendering(self) -> None:
        f_en = _make_facts_payload("MU", "cyclical", self.doc_rel, "FY2026Q4", "2026-09-03", self.real_quote)
        rt_en = _make_red_team_payload(self.doc_rel, "FY2026Q4", self.real_quote)

        fake_en = _FakeLlmClient(self.config, [f_en, rt_en])
        res_en = curate_ticker(self.config, "MU", llm_client=fake_en, enable_fast_triage=False)
        md_en = Path(res_en["knowledge_md_path"]).read_text(encoding="utf-8")
        self.assertIn("# Qualitative Dossier: MU", md_en)
        self.assertIn("## 4. Downside Scenarios & Falsification Criteria", md_en)
        for sp in fake_en.system_prompts:
            for forbidden in ("铁律", "高锐度", "亏大钱"):
                self.assertNotIn(forbidden, sp)
            self.assertIn("verbatim", sp.lower())

        # Switch to OUTPUT_LANG=zh via .env -> English reasoning skeleton + Chinese narrative instruction & MD
        (self.tmp_dir / ".env").write_text("OUTPUT_LANG=zh\n", encoding="utf-8")
        fake_zh = _FakeLlmClient(self.config, [f_en, rt_en])
        res_zh = curate_ticker(self.config, "MU", llm_client=fake_zh, enable_fast_triage=False)
        md_zh = Path(res_zh["knowledge_md_path"]).read_text(encoding="utf-8")
        self.assertIn("# 定性知识档案：MU", md_zh)
        self.assertIn("## 4. 下行风险与证伪红线", md_zh)
        for sp in fake_zh.system_prompts:
            self.assertIn("Simplified Chinese", sp)
            self.assertIn("verbatim", sp.lower())

    def test_neutral_archetype_guidance_and_risk_traits(self) -> None:
        from modules.qualitative_curator import (
            get_archetype_prompt_guidance,
            infer_deterministic_risk_traits,
            merge_archetype_and_trait_guidance,
        )

        comp = get_archetype_prompt_guidance("compounder", {})
        cyc = get_archetype_prompt_guidance("cyclical", {})
        blob = json.dumps([comp, cyc])
        for residue in ("payment rails", "interchange", "wafer/"):
            self.assertNotIn(residue, blob.lower())

        traits = infer_deterministic_risk_traits(
            {
                "recent_annuals": [
                    {
                        "capex_to_dep": 2.6,
                        "net_debt_to_ebitda": 2.7,
                        "dio": 120.0,
                        "fcf_standard": 180.0,
                        "net_income": 100.0,
                    }
                ]
            }
        )
        self.assertEqual(traits, ["capex_surge", "cyclical_demand", "leveraged_ma", "prepayment_fcf"])

        merged = merge_archetype_and_trait_guidance(
            "compounder",
            {},
            ["commodity_royalty", "commodity_royalty", "unknown_ignored"],
        )
        self.assertEqual(merged["active_risk_traits"], ["commodity_royalty"])
        self.assertGreater(len(merged["qualitative_focus"]), len(comp["qualitative_focus"]))
        self.assertGreater(len(merged["red_team_themes"]), len(comp["red_team_themes"]))

        for new_arch in ("real_asset_royalty", "cyclical_compounder"):
            g = get_archetype_prompt_guidance(new_arch, {})
            self.assertTrue(g["qualitative_focus"])
            self.assertTrue(g["red_team_themes"])
            ticker = "FNV" if new_arch == "real_asset_royalty" else "FIX"
            valid_payload = _make_valid_knowledge(
                ticker,
                new_arch,
                "sec_40f_1",
                "FY2025",
                "2025-12-31",
                "Royalty revenue grew strongly.",
            )
            from modules.qualitative_curator import validate_knowledge_schema

            self.assertEqual(
                validate_knowledge_schema(
                    valid_payload,
                    expected_ticker=valid_payload["ticker"],
                    expected_archetype=new_arch,
                ),
                [],
            )

    def test_fast_triage_enabled_with_8k_runs_cleanly(self) -> None:
        doc_8k_rel = "sec/8-K/2026-11-12_ex99_1.txt"
        doc_8k_path = self.config.raw_vault_dir / "MU" / doc_8k_rel
        doc_8k_path.parent.mkdir(parents=True, exist_ok=True)
        doc_8k_path.write_text(
            "=== SEC FILING METADATA ===\nTicker: MU\n===========================\n"
            f"{self.real_quote}\n",
            encoding="utf-8",
        )
        record_artifact(
            self.config,
            "MU",
            {
                "artifact_id": "sec_8k_2026_triage",
                "source": "sec_edgar",
                "doc_type": "sec_8k",
                "period_end_date": "2026-11-12",
                "filing_date": "2026-11-12",
                "relative_path": doc_8k_rel,
                "status": "ok",
            },
        )
        triage_payload = {
            "highlights": [
                {"source_doc": doc_8k_rel, "topic": "demand", "verbatim_quote": self.real_quote}
            ]
        }
        facts_payload = _make_facts_payload(
            "MU", "cyclical", self.doc_rel, "FY2026Q4", "2026-09-03", self.real_quote
        )
        rt_payload = _make_red_team_payload(self.doc_rel, "FY2026Q4", self.real_quote)
        fake = _FakeLlmClient(self.config, [triage_payload, facts_payload, rt_payload])
        res = curate_ticker(self.config, "MU", llm_client=fake, enable_fast_triage=True)
        self.assertEqual(res["status"], "success")
        self.assertEqual(fake.calls, ["triage", "extractor", "auditor"])

    def test_40f_ex99_selected_and_8k_cover_deprioritized(self) -> None:
        from modules.core_store import load_manifest, upsert_company
        from modules.qualitative_curator.slicer import build_source_packet

        conn = get_db_connection(self.config)
        try:
            upsert_company(conn, self.config, ticker="FNV", company_name="Franco-Nevada", archetype="real_asset_royalty")
            conn.commit()
        finally:
            conn.close()
        files = [
            ("sec_40f_cover", "sec_10k", "2025-12-31", "2026-03-19", "sec/40-F/2026-03-19_0001558370-26-001234.txt",
             "Form 40-F cover wrapper text for foreign private issuer."),
            ("sec_40f_ex99_1", "sec_10k", "2025-12-31", "2026-03-19", "sec/40-F/2026-03-19_0001558370-26-001234_ex99_1.txt",
             "=== SEC FILING METADATA ===\nTicker: FNV\n===========================\n"
             "Annual Information Form\nRoyalty portfolio details across gold mines."),
            ("sec_8k_cover", "sec_8k", "2026-05-01", "2026-05-01", "sec/8-K/2026-05-01_0001558370-26-005678.txt",
             "Item 2.02 Results of Operations and Financial Condition. Exhibit 99.1 furnished."),
            ("sec_8k_ex99_1", "sec_8k", "2026-05-01", "2026-05-01", "sec/8-K/2026-05-01_0001558370-26-005678_ex99_1.txt",
             "Earnings release headline: quarterly revenue beat consensus expectations."),
        ]
        for aid, dtype, pend, fdate, rel, body in files:
            p = self.config.raw_vault_dir / "FNV" / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")
            record_artifact(
                self.config,
                "FNV",
                {
                    "artifact_id": aid,
                    "source": "sec_edgar",
                    "doc_type": dtype,
                    "period_end_date": pend,
                    "filing_date": fdate,
                    "relative_path": rel,
                    "status": "ok",
                },
            )

        manifest = load_manifest(self.config, "FNV")
        packet = build_source_packet(self.config.raw_vault_dir / "FNV", manifest)
        docs = [d["source_doc"] for d in packet]
        self.assertIn("sec/40-F/2026-03-19_0001558370-26-001234_ex99_1.txt", docs)
        self.assertNotIn("sec/40-F/2026-03-19_0001558370-26-001234.txt", docs)
        self.assertIn("sec/8-K/2026-05-01_0001558370-26-005678_ex99_1.txt", docs)
        self.assertNotIn("sec/8-K/2026-05-01_0001558370-26-005678.txt", docs)

    def test_gate_non_dict_entries_and_timeline_overwrite_and_unwrapped_red_team_repair(self) -> None:
        from modules.core_store import load_manifest
        from modules.qualitative_curator.gate import (
            merge_append_only_knowledge,
            validate_knowledge_schema,
            verify_citations_against_vault,
        )

        malformed = {
            "schema_version": "1.0.0",
            "ticker": "MU",
            "archetype": "cyclical",
            "updated_at": "2026-12-11T00:00:00Z",
            "profile": {
                "business_model": "DRAM",
                "revenue_drivers": ["HBM"],
                "moat_sources": ["Yield"],
                "moat_erosion_signs": [],
                "capital_allocation_incentives": "FCF",
                "citations": ["bad_not_dict"],
            },
            "cycle_timeline": ["not_a_dict"],
            "promise_tracker": ["not_a_dict"],
            "red_team": "not_a_dict",
        }
        schema_errs = validate_knowledge_schema(
            malformed,
            expected_ticker="MU",
            expected_archetype="cyclical",
        )
        self.assertTrue(schema_errs)
        cit_errs, verified_cnt = verify_citations_against_vault(
            malformed, self.config.raw_vault_dir / "MU", load_manifest(self.config, "MU")
        )
        self.assertEqual(cit_errs, [])
        self.assertEqual(verified_cnt, 0)

        existing = _make_valid_knowledge("MU", "cyclical", self.doc_rel, "FY2025Q4", "2025-09-01", self.real_quote)
        incoming = _make_valid_knowledge("MU", "cyclical", self.doc_rel, "FY2026Q4", "2026-09-03", self.real_quote)
        incoming["promise_tracker"] = []
        merged = merge_append_only_knowledge(existing, incoming, force_overwrite_timeline=True)
        self.assertEqual(len(merged["promise_tracker"]), 1)
        self.assertEqual(merged["promise_tracker"][0]["made_in_period"], "FY2025")

        # 测试 Repair 返回未包裹 "red_team" 键时 curator.py 能自动规范化并过门
        facts_payload = _make_facts_payload(
            "MU", "cyclical", self.doc_rel, "FY2026Q4", "2026-09-03", self.real_quote
        )
        bad_rt = _make_red_team_payload(self.doc_rel, "FY2026Q4", "Fabricated quote not in filing.")
        unwrapped_good_rt = _make_red_team_payload(self.doc_rel, "FY2026Q4", self.real_quote)["red_team"]
        fake = _FakeLlmClient(self.config, [facts_payload, bad_rt, unwrapped_good_rt])
        res = curate_ticker(self.config, "MU", llm_client=fake, force_overwrite_timeline=True)
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["repair_attempted"])

    def test_curator_blind_excludes_notes_summary_and_triggers_prepayment_fcf(self) -> None:
        secret_note = "OWNER_SECRET_CONVICTION_NOTE_DO_NOT_LEAK"
        conn = get_db_connection(self.config)
        try:
            conn.execute(
                "UPDATE companies SET notes_summary = ? WHERE ticker = 'MU'",
                (secret_note,),
            )
            conn.execute(
                """
                INSERT INTO financial_periods (
                    ticker, period_type, fiscal_year, fiscal_period, period_end_date, source,
                    revenue, net_income, ocf, capex, depreciation_amortization,
                    fcf_standard, total_debt, cash_and_st_inv, roic, capex_to_dep, net_debt_to_ebitda,
                    updated_at
                ) VALUES (
                    'MU', 'annual', 2026, 'FY', '2026-09-03', 'sec_edgar',
                    1000.0, 100.0, 400.0, 150.0, 50.0, 250.0, 500.0, 100.0, 20.0, 3.0, 1.2,
                    '2026-10-09T00:00:00Z'
                )
                """
            )
            conn.commit()
        finally:
            conn.close()

        facts_payload = _make_facts_payload(
            "MU", "cyclical", self.doc_rel, "FY2026Q4", "2026-09-03", self.real_quote
        )
        rt_payload = _make_red_team_payload(self.doc_rel, "FY2026Q4", self.real_quote)
        fake = _FakeLlmClient(self.config, [facts_payload, rt_payload])
        res = curate_ticker(self.config, "MU", llm_client=fake, force_overwrite_timeline=True)
        self.assertEqual(res["status"], "success")
        combined_prompts = "\n".join(fake.prompts + fake.system_prompts)
        self.assertNotIn(secret_note, combined_prompts)
        self.assertIn("prepayment_fcf", combined_prompts)

    def test_llm_client_records_billed_usage_on_length_and_retries_sse_eof(self) -> None:
        from modules.core_store.config import AppConfig, LlmEndpoint
        from modules.qualitative_curator import LlmClientError, observe_llm_responses

        import io

        class _FakeHttpResp:
            def __init__(self, body: bytes, content_type: str = "application/json") -> None:
                self._buf = io.BytesIO(body)
                self.headers = {"Content-Type": content_type}

            def read(self) -> bytes:
                return self._buf.read()

            def readline(self) -> bytes:
                return self._buf.readline()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        ep = LlmEndpoint(tier="extractor", provider="deepseek", model="deepseek-flash", api_key="k", base_url="https://example.com/v1")
        client = LlmClient(self.config, max_retries=0)

        truncated_body = json.dumps(
            {
                "choices": [{"finish_reason": "length", "message": {"content": "{\"partial\":"}}],
                "usage": {"prompt_tokens": 222, "completion_tokens": 88},
            }
        ).encode("utf-8")

        observed: list[LlmResponse] = []
        with mock.patch.object(AppConfig, "resolve_llm_tier", return_value=ep), mock.patch(
            "modules.qualitative_curator.llm_client.urlopen_with_proxy_fallback",
            return_value=_FakeHttpResp(truncated_body),
        ):
            with observe_llm_responses(observed.append):
                with self.assertRaises(LlmClientError):
                    client.chat("extractor", "sys", "usr", stream=False)
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0].prompt_tokens, 222)
        self.assertEqual(observed[0].completion_tokens, 88)

        # SSE premature EOF (no [DONE], no finish_reason) retries and succeeds on 2nd try
        retry_client = LlmClient(self.config, max_retries=1)
        sse_eof = (
            b'data: {"choices":[{"delta":{"content":"{\\"ok\\": "}}]}\n\n'
        )
        sse_ok = (
            b'data: {"choices":[{"delta":{"content":"{\\"ok\\": true}"},"finish_reason":"stop"}],'
            b'"usage":{"prompt_tokens":10,"completion_tokens":5}}\n\n'
            b"data: [DONE]\n\n"
        )
        with mock.patch.object(AppConfig, "resolve_llm_tier", return_value=ep), mock.patch(
            "modules.qualitative_curator.llm_client.urlopen_with_proxy_fallback",
            side_effect=[
                _FakeHttpResp(sse_eof, "text/event-stream"),
                _FakeHttpResp(sse_ok, "text/event-stream"),
            ],
        ), mock.patch("modules.qualitative_curator.llm_client.time.sleep"):
            resp = retry_client.chat("extractor", "sys", "usr", stream=True)
        self.assertEqual(json.loads(resp.content), {"ok": True})
        self.assertEqual(resp.prompt_tokens, 10)

    def test_pricing_slot_priced_requires_all_entries_priced(self) -> None:
        from modules.core_store.logging_utils import utc_now_iso
        from modules.qualitative_curator.pricing import (
            _to_cst_date_str,
            ledger_file_path,
            summarize_cost_ledger,
        )

        state_dir = self.config.data_dir / "_mcp_state"
        lpath = ledger_file_path(state_dir)
        lpath.parent.mkdir(parents=True, exist_ok=True)
        now_iso = utc_now_iso()
        c_date, c_month = _to_cst_date_str(now_iso)
        rows = [
            {
                "recorded_at": now_iso,
                "cst_date": c_date,
                "cst_month": c_month,
                "calls": 1,
                "prompt_tokens": 100,
                "cached_tokens": 0,
                "completion_tokens": 50,
                "total_cost_cny_est": 0.01,
                "by_model": {
                    "custom:model-x": {
                        "calls": 1,
                        "prompt_tokens": 100,
                        "cached_tokens": 0,
                        "completion_tokens": 50,
                        "cost_usd": 0.001,
                        "cost_cny": 0.01,
                        "priced": True,
                    }
                },
            },
            {
                "recorded_at": now_iso,
                "cst_date": c_date,
                "cst_month": c_month,
                "calls": 1,
                "prompt_tokens": 100,
                "cached_tokens": 0,
                "completion_tokens": 50,
                "total_cost_cny_est": 0.0,
                "by_model": {
                    "custom:model-x": {
                        "calls": 1,
                        "prompt_tokens": 100,
                        "cached_tokens": 0,
                        "completion_tokens": 50,
                        "priced": False,
                    }
                },
            },
        ]
        lpath.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        summary = summarize_cost_ledger(state_dir)
        self.assertFalse(summary["by_model_this_month"]["custom:model-x"]["priced"])

    def test_gate_repair_surgical_citation_patches_and_sparse_merge(self) -> None:
        # 1. 纯引文报错时走 surgical citation_patches：只修坏引文，不丢 period/location 或正文
        bad_facts = _make_facts_payload(
            "MU", "cyclical", self.doc_rel, "FY2026Q4", "2026-09-03", "Fabricated quote one."
        )
        bad_facts["cycle_timeline"][0]["citations"][0]["quote_snippet"] = "Fabricated quote two."
        bad_facts["promise_tracker"][0]["citations"][0]["quote_snippet"] = "Fabricated quote three."
        good_rt = _make_red_team_payload(self.doc_rel, "FY2026Q4", self.real_quote)

        surgical_patch = {
            "citation_patches": {
                "profile.citations[0]": {
                    "source_doc": self.doc_rel,
                    "quote_snippet": self.real_quote,
                },
                "cycle_timeline[0].citations[0]": {
                    "source_doc": self.doc_rel,
                    "quote_snippet": self.real_quote,
                },
                "promise_tracker[0].citations[0]": {
                    "source_doc": self.doc_rel,
                    "quote_snippet": self.real_quote,
                },
            }
        }
        fake1 = _FakeLlmClient(self.config, [bad_facts, good_rt, surgical_patch])
        res1 = curate_ticker(
            self.config,
            "MU",
            llm_client=fake1,
            enable_fast_triage=False,
            force_overwrite_timeline=True,
        )
        self.assertEqual(res1["status"], "success")
        self.assertTrue(res1["repair_attempted"])
        self.assertIn("citation_patches", fake1.prompts[2])
        saved1 = json.loads(Path(res1["knowledge_json_path"]).read_text(encoding="utf-8"))
        self.assertTrue(saved1["profile"]["business_model"])
        self.assertEqual(saved1["profile"]["citations"][0]["period"], "FY2026Q4")
        self.assertEqual(saved1["cycle_timeline"][0]["fiscal_period"], "FY2026Q4")
        self.assertEqual(saved1["promise_tracker"][0]["made_in_period"], "FY2025")

        # 2. 复现 CME 场景：即使 Repair 返回省略大量未改字段的残缺区块，非破坏性合并仍能保住全部有效字段并过门
        sparse_section_patch = {
            "profile": {
                "business_model": "",
                "citations": [{"source_doc": self.doc_rel, "quote_snippet": self.real_quote}],
            },
            "cycle_timeline": [
                {
                    "citations": [{"source_doc": self.doc_rel, "quote_snippet": self.real_quote}],
                }
            ],
            "promise_tracker": [
                {
                    "commitment": bad_facts["promise_tracker"][0]["commitment"],
                    "status": "kept",
                    "citations": [{"source_doc": self.doc_rel, "quote_snippet": self.real_quote}],
                }
            ],
        }
        fake2 = _FakeLlmClient(self.config, [bad_facts, good_rt, sparse_section_patch])
        res2 = curate_ticker(
            self.config,
            "MU",
            llm_client=fake2,
            enable_fast_triage=False,
            force_overwrite_timeline=True,
        )
        self.assertEqual(res2["status"], "success")
        saved2 = json.loads(Path(res2["knowledge_json_path"]).read_text(encoding="utf-8"))
        self.assertEqual(saved2["profile"]["business_model"], bad_facts["profile"]["business_model"])
        self.assertEqual(saved2["profile"]["citations"][0]["location"], "Item 7 MD&A")
        self.assertEqual(saved2["cycle_timeline"][0]["demand_tone"], bad_facts["cycle_timeline"][0]["demand_tone"])
        self.assertEqual(saved2["promise_tracker"][0]["target_window"], "FY2026")

    def test_gate_repair_degradation_guard_preserves_original_errors(self) -> None:
        bad_facts = _make_facts_payload(
            "MU", "cyclical", self.doc_rel, "FY2026Q4", "2026-09-03", "Fabricated quote only once."
        )
        good_rt = _make_red_team_payload(self.doc_rel, "FY2026Q4", self.real_quote)
        worse_patch = {
            "profile": {
                "business_model": "replaced",
                "revenue_drivers": ["only_one"],
                "moat_sources": ["only_one"],
                "capital_allocation_incentives": "replaced",
                "citations": [
                    {"source_doc": "bad/path.txt", "period": "X", "location": "Y", "quote_snippet": "bad1"},
                    {"source_doc": "bad/path2.txt", "period": "X", "location": "Y", "quote_snippet": "bad2"},
                ],
            }
        }
        fake = _FakeLlmClient(self.config, [bad_facts, good_rt, worse_patch])
        with self.assertRaises(ValidationGateError) as ctx:
            curate_ticker(self.config, "MU", llm_client=fake, enable_fast_triage=False)
        # 报错数增加（3 -> 4）时自动回滚保底，最终报错仍反映初版 3 条错误而非被放大的错误
        self.assertEqual(len(ctx.exception.errors), 3)
        self.assertFalse((self.config.curated_kb_dir / "MU" / "knowledge.json").exists())

    def test_google_thought_streaming_and_timeout_effort_downgrade(self) -> None:
        import io
        import urllib.error
        from unittest import mock

        from modules.core_store import LlmEndpoint
        from modules.qualitative_curator.llm_client import LlmClient, LlmClientError

        ep = LlmEndpoint(
            tier="reasoner",
            provider="google",
            model="gemini-4-neon",
            api_key="test_secret_key",
            base_url="https://example.invalid/v1beta/openai",
        )
        client = LlmClient(
            self.config,
            timeout_sec=30.0,
            max_retries=3,
            max_timeout_retries=1,
            backoff_base_sec=0.01,
            stream_by_default=True,
        )

        class _FakeSseResp:
            headers = {"Content-Type": "text/event-stream; charset=utf-8"}

            def __init__(self, lines: list[bytes]) -> None:
                self._buf = io.BytesIO(b"".join(lines))

            def __enter__(self) -> "_FakeSseResp":
                return self

            def __exit__(self, *args: Any) -> None:
                return None

            def readline(self) -> bytes:
                return self._buf.readline()

        # 1. 首次超时后自动将 thinking_level 降为 medium（保持 include_thoughts=True 且不与 reasoning_effort 并存）
        seen_payloads: list[dict[str, Any]] = []

        def _timeout_then_succeed(req: Any, **kwargs: Any) -> Any:
            seen_payloads.append(json.loads(req.data.decode("utf-8")))
            if len(seen_payloads) == 1:
                raise TimeoutError("The read operation timed out")
            return _FakeSseResp(
                [
                    b'data: {"choices":[{"delta":{"thought":"step 1"}}]}\n',
                    b'data: {"choices":[{"delta":{"content":"{\\"ok\\": true}"},"finish_reason":"stop"}]}\n',
                    b'data: {"choices":[],"usage":{"prompt_tokens":100,"completion_tokens":20}}\n',
                    b"data: [DONE]\n",
                ]
            )

        with (
            mock.patch.object(type(self.config), "resolve_llm_tier", return_value=ep),
            mock.patch(
                "modules.qualitative_curator.llm_client.urlopen_with_proxy_fallback",
                side_effect=_timeout_then_succeed,
            ),
        ):
            parsed, resp = client.chat_json("reasoner", "sys", "user", max_tokens=2048)

        self.assertEqual(parsed, {"ok": True})
        self.assertEqual(resp.completion_tokens, 20)
        self.assertEqual(len(seen_payloads), 2)
        self.assertEqual(
            seen_payloads[0].get("google"),
            {"thinking_config": {"include_thoughts": True}},
        )
        self.assertNotIn("reasoning_effort", seen_payloads[0])
        self.assertEqual(
            seen_payloads[1].get("google"),
            {"thinking_config": {"include_thoughts": True, "thinking_level": "medium"}},
        )
        self.assertNotIn("reasoning_effort", seen_payloads[1])

        # 2. 若端点返回 HTTP 400 不支持 google.thinking_config，自动剥离并在后续超时重试时回退 reasoning_effort=medium
        compat_payloads: list[dict[str, Any]] = []

        def _reject_google_then_timeout(req: Any, **kwargs: Any) -> Any:
            body = json.loads(req.data.decode("utf-8"))
            compat_payloads.append(body)
            if "google" in body:
                raise urllib.error.HTTPError(
                    req.full_url,
                    400,
                    "Bad Request",
                    hdrs=None,  # type: ignore[arg-type]
                    fp=io.BytesIO(b'{"error":"Unknown field google.thinking_config"}'),
                )
            if "reasoning_effort" not in body:
                raise TimeoutError("The read operation timed out")
            return _FakeSseResp(
                [
                    b'data: {"choices":[{"delta":{"content":"{\\"fallback\\": 1}"},"finish_reason":"stop"}]}\n',
                    b"data: [DONE]\n",
                ]
            )

        with (
            mock.patch.object(type(self.config), "resolve_llm_tier", return_value=ep),
            mock.patch(
                "modules.qualitative_curator.llm_client.urlopen_with_proxy_fallback",
                side_effect=_reject_google_then_timeout,
            ),
        ):
            parsed2, _ = client.chat_json("reasoner", "sys", "user", max_tokens=2048)

        self.assertEqual(parsed2, {"fallback": 1})
        self.assertIn("google", compat_payloads[0])
        self.assertNotIn("google", compat_payloads[1])
        self.assertEqual(compat_payloads[2].get("reasoning_effort"), "medium")

        # 3. 流式读取中途超时时，报错附带已接收字符进度
        class _MidStreamTimeoutResp:
            headers = {"Content-Type": "text/event-stream; charset=utf-8"}

            def __init__(self) -> None:
                self._step = 0

            def __enter__(self) -> "_MidStreamTimeoutResp":
                return self

            def __exit__(self, *args: Any) -> None:
                return None

            def readline(self) -> bytes:
                self._step += 1
                if self._step == 1:
                    return b'data: {"choices":[{"delta":{"reasoning_content":"abcde"}}]}\n'
                raise TimeoutError("The read operation timed out")

        with (
            mock.patch.object(type(self.config), "resolve_llm_tier", return_value=ep),
            mock.patch(
                "modules.qualitative_curator.llm_client.urlopen_with_proxy_fallback",
                side_effect=lambda *a, **kw: _MidStreamTimeoutResp(),
            ),
        ):
            with self.assertRaises(LlmClientError) as mid_ctx:
                client.chat("reasoner", "sys", "user")
        self.assertIn("思考 5 字", str(mid_ctx.exception))


if __name__ == "__main__":
    unittest.main()
