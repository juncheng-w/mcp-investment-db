"""RFC-004 专项离线单测：免费层零费率记账、Helium/Decisions 单价、故障转移与 Decisions 客户端。"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from modules.core_store import ConfigError, load_config
from modules.qualitative_curator.decisions_client import (
    DecisionQuestion,
    DecisionsClient,
    DecisionsClientError,
)
from modules.qualitative_curator.failover import EndpointCooldownRegistry
from modules.qualitative_curator.llm_client import (
    LlmClient,
    LlmClientError,
    observe_llm_responses,
)
from modules.qualitative_curator.pricing import (
    calculate_usage_cost,
    is_free_model_tag,
)


class _FakeJsonHttpResp:
    def __init__(self, payload: dict) -> None:
        self._body = json.dumps(payload).encode("utf-8")
        self.headers = {"Content-Type": "application/json"}

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeJsonHttpResp:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def _http_err(code: int, body: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url="https://example.test",
        code=code,
        msg="err",
        hdrs={},
        fp=io.BytesIO(body.encode("utf-8")),
    )


class PricingRfc004Tests(unittest.TestCase):
    def test_google_free_always_zero_cost_and_never_falls_back_to_paid(self) -> None:
        self.assertTrue(is_free_model_tag("google_free:gemini-helium"))
        self.assertFalse(is_free_model_tag("google:gemini-helium"))

        usage = {
            "total_calls": 3,
            "total_prompt_tokens": 1_500_000,
            "total_cached_tokens": 200_000,
            "total_completion_tokens": 300_000,
            "by_model": {
                "google_free:gemini-helium": {
                    "calls": 1,
                    "prompt_tokens": 1_000_000,
                    "cached_tokens": 0,
                    "completion_tokens": 200_000,
                },
                "google_free:gemini-decision-2": {
                    "calls": 1,
                    "prompt_tokens": 400_000,
                    "cached_tokens": 0,
                    "completion_tokens": 0,
                },
                "google:gemini-helium": {
                    "calls": 1,
                    "prompt_tokens": 100_000,
                    "cached_tokens": 50_000,
                    "completion_tokens": 100_000,
                },
            },
        }
        cost = calculate_usage_cost(usage, usd_to_cny=7.25)
        self.assertTrue(cost["pricing_complete"])
        self.assertEqual(cost["unpriced_models"], [])

        free_h = cost["by_model"]["google_free:gemini-helium"]
        self.assertTrue(free_h["priced"])
        self.assertEqual(free_h["billing_tier"], "free")
        self.assertEqual(free_h["cost_usd"], 0.0)
        self.assertEqual(free_h["cost_cny"], 0.0)

        free_d = cost["by_model"]["google_free:gemini-decision-2"]
        self.assertEqual(free_d["billing_tier"], "free")
        self.assertEqual(free_d["cost_usd"], 0.0)

        # Paid helium: 50k miss * $1.50/M + 50k hit * $0.075/M + 100k out * $7.50/M
        # = 0.075 + 0.00375 + 0.75 = 0.82875 USD
        paid_h = cost["by_model"]["google:gemini-helium"]
        self.assertEqual(paid_h["billing_tier"], "paid")
        self.assertAlmostEqual(paid_h["cost_usd"], 0.82875, places=6)
        self.assertAlmostEqual(cost["cost_usd"], 0.82875, places=6)

    def test_paid_decisions_and_unknown_paid_model(self) -> None:
        usage = {
            "total_calls": 2,
            "total_prompt_tokens": 1_000_000,
            "total_cached_tokens": 0,
            "total_completion_tokens": 0,
            "by_model": {
                "google:gemini-decision-2": {
                    "calls": 1,
                    "prompt_tokens": 1_000_000,
                    "cached_tokens": 0,
                    "completion_tokens": 0,
                },
                "google:gemini-future-unpriced": {
                    "calls": 1,
                    "prompt_tokens": 10_000,
                    "cached_tokens": 0,
                    "completion_tokens": 0,
                },
            },
        }
        cost = calculate_usage_cost(usage, usd_to_cny=7.25)
        self.assertFalse(cost["pricing_complete"])
        self.assertEqual(cost["unpriced_models"], ["google:gemini-future-unpriced"])
        self.assertAlmostEqual(cost["by_model"]["google:gemini-decision-2"]["cost_usd"], 0.10, places=6)

    def test_legacy_pricing_json_on_disk_preserves_new_cache_hit_defaults(self) -> None:
        from modules.qualitative_curator.pricing import load_pricing_config, pricing_file_path

        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            legacy_file = pricing_file_path(state_dir)
            legacy_file.write_text(
                json.dumps(
                    {
                        "schema_version": "1.0.0",
                        "unit": "per_1m_tokens",
                        "usd_to_cny": 7.25,
                        "models": {
                            "google:gemini-4-hydrogen": {
                                "currency": "USD",
                                "input_per_1m": 1.50,
                                "output_per_1m": 7.50,
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            cfg = load_pricing_config(state_dir)
            h_rule = cfg["models"]["google:gemini-4-hydrogen"]
            self.assertEqual(h_rule["input_cache_hit_per_1m"], 0.075)
            self.assertIn("google:gemini-helium", cfg["models"])
            self.assertIn("google:gemini-decision-2", cfg["models"])


class FailoverAndPrivacyRfc004Tests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        env_path = self.tmp_dir / ".env"
        env_path.write_text(
            "\n".join(
                [
                    "GOOGLE_API_KEY=AIza-paid-key-111111",
                    "GOOGLE_FREE_API_KEY=AIza-free-key-222222",
                    "DEEPSEEK_API_KEY=sk-ds-key-333333",
                    "LLM_MODEL_AUDITOR=google_free:gemini-helium, google_free:gemini-4-hydrogen, google:gemini-helium",
                    "LLM_MODEL_REASONER=google:gemini-helium",
                    "LLM_MODEL_REPAIR=google_free:gemini-3.5-flash-lite, deepseek:deepseek-flash",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        self.config = load_config(project_root=self.tmp_dir, env_file=env_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_429_fast_failover_and_cooldown_skips_exhausted_free_node(self) -> None:
        now = [1000.0]
        reg = EndpointCooldownRegistry(clock=lambda: now[0])
        client = LlmClient(
            self.config,
            stream_by_default=False,
            max_retries=2,
            backoff_base_sec=0.01,
            cooldown_registry=reg,
        )
        seen_models: list[tuple[str, str]] = []

        def fake_urlopen(req, timeout=120.0, logger_name="qualitative_curator"):
            body = json.loads(req.data.decode("utf-8"))
            auth = req.headers.get("Authorization", "")
            seen_models.append((body["model"], auth))
            if body["model"] == "gemini-helium" and "AIza-free-key-222222" in auth:
                raise _http_err(429, '{"error":{"status":"RESOURCE_EXHAUSTED","message":"daily quota"}}')
            return _FakeJsonHttpResp(
                {
                    "choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 30},
                }
            )

        with mock.patch("modules.qualitative_curator.llm_client.urlopen_with_proxy_fallback", side_effect=fake_urlopen):
            r1 = client.chat("auditor", "sys", "usr")
            self.assertEqual(r1.model_tag, "google_free:gemini-4-hydrogen")
            # 第 2 次调用：gemini-helium 仍在冷却期，应直接命中 gemini-4-hydrogen（不重复撞 429）
            r2 = client.chat("auditor", "sys", "usr")
            self.assertEqual(r2.model_tag, "google_free:gemini-4-hydrogen")

        self.assertEqual(
            [m for m, _ in seen_models],
            ["gemini-helium", "gemini-4-hydrogen", "gemini-4-hydrogen"],
        )

        # 冷却到期后重新优先尝试 gemini-helium
        now[0] += 305.0
        self.assertFalse(reg.is_cooling_down(self.config.resolve_llm_tier("auditor")))

    def test_401_does_not_silently_failover(self) -> None:
        reg = EndpointCooldownRegistry()
        client = LlmClient(self.config, stream_by_default=False, max_retries=0, cooldown_registry=reg)
        calls: list[str] = []

        def fake_urlopen(req, timeout=120.0, logger_name="qualitative_curator"):
            calls.append(json.loads(req.data.decode("utf-8"))["model"])
            raise _http_err(401, "invalid api key")

        with mock.patch("modules.qualitative_curator.llm_client.urlopen_with_proxy_fallback", side_effect=fake_urlopen):
            with self.assertRaises(LlmClientError) as ctx:
                client.chat("auditor", "sys", "usr")
        self.assertEqual(calls, ["gemini-helium"])
        self.assertIn("401", str(ctx.exception))

    def test_all_nodes_429_raises_combined_error_without_leaking_keys(self) -> None:
        reg = EndpointCooldownRegistry()
        client = LlmClient(self.config, stream_by_default=False, max_retries=0, cooldown_registry=reg)

        def fake_urlopen(req, timeout=120.0, logger_name="qualitative_curator"):
            raise _http_err(429, "RESOURCE_EXHAUSTED AIza-free-key-222222 AIza-paid-key-111111")

        with mock.patch("modules.qualitative_curator.llm_client.urlopen_with_proxy_fallback", side_effect=fake_urlopen):
            with self.assertRaises(LlmClientError) as ctx:
                client.chat("auditor", "sys", "usr")
        msg = str(ctx.exception)
        self.assertIn("降级链全部节点失败", msg)
        self.assertNotIn("AIza-free-key-222222", msg)
        self.assertNotIn("AIza-paid-key-111111", msg)

    def test_private_scope_client_never_touches_google_free(self) -> None:
        reg = EndpointCooldownRegistry()
        base_client = LlmClient(self.config, stream_by_default=False, cooldown_registry=reg)
        priv_client = base_client.with_privacy_scope("private")
        seen_auth: list[str] = []

        def fake_urlopen(req, timeout=120.0, logger_name="qualitative_curator"):
            seen_auth.append(req.headers.get("Authorization", ""))
            return _FakeJsonHttpResp(
                {
                    "choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 10},
                }
            )

        with mock.patch("modules.qualitative_curator.llm_client.urlopen_with_proxy_fallback", side_effect=fake_urlopen):
            resp = priv_client.chat("auditor", "sys", "private owner notes")
        self.assertEqual(resp.model_tag, "google:gemini-helium")
        self.assertEqual(seen_auth, ["Bearer AIza-paid-key-111111"])
        # 派生视图共享 call_history
        self.assertEqual(len(base_client.call_history), 1)

        # 纯免费链在 private 作用域下绝不发起任何请求
        free_only_env = self.tmp_dir / ".env.free_only"
        free_only_env.write_text(
            "GOOGLE_FREE_API_KEY=AIza-free-key-222222\nLLM_MODEL_AUDITOR=google_free:gemini-helium\n",
            encoding="utf-8",
        )
        cfg_free = load_config(project_root=self.tmp_dir, env_file=free_only_env)
        priv_bad = LlmClient(cfg_free, stream_by_default=False, default_privacy_scope="private")
        with self.assertRaises(ConfigError):
            priv_bad.chat("auditor", "sys", "private owner notes")


class DecisionsClientRfc004Tests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        env_path = self.tmp_dir / ".env"
        env_path.write_text(
            "\n".join(
                [
                    "GOOGLE_API_KEY=AIza-paid-dec-111111",
                    "GOOGLE_FREE_API_KEY=AIza-free-dec-222222",
                    "LLM_MODEL_DECISION=google_free:gemini-decision-2, google:gemini-decision-2",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        self.config = load_config(project_root=self.tmp_dir, env_file=env_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_decisions_evaluate_parses_answers_usage_and_429_failover(self) -> None:
        reg = EndpointCooldownRegistry()
        client = DecisionsClient(
            self.config, max_retries=0, backoff_base_sec=0.01, cooldown_registry=reg
        )
        seen_urls: list[tuple[str, str]] = []

        def fake_urlopen(req, timeout=45.0, logger_name="qualitative_curator"):
            seen_urls.append((req.full_url, req.headers.get("X-goog-api-key", "")))
            if "AIza-free-dec-222222" in req.headers.get("X-goog-api-key", ""):
                raise _http_err(429, '{"error":{"status":"RESOURCE_EXHAUSTED"}}')
            return _FakeJsonHttpResp(
                {
                    "answers": {
                        "q_verdict": {
                            "type": "choice",
                            "choice": "NO_IMPACT",
                            "probabilities": {"NO_IMPACT": 0.94, "REINFORCES": 0.04, "CHALLENGES": 0.02},
                            "confidence": 0.95,
                        },
                        "q_flag": {
                            "type": "noul",
                            "noul": 0.12,
                            "confidence": 0.91,
                        },
                    },
                    "usageMetadata": {"inputTokenCount": 420, "outputTokenCount": 0},
                }
            )

        observed: list = []
        questions = {
            "q_verdict": DecisionQuestion(
                question_id="q_verdict",
                qtype="choice",
                instructions="Classify event impact",
                criteria={"NO_IMPACT": "none", "REINFORCES": "up", "CHALLENGES": "down"},
            ),
            "q_flag": DecisionQuestion(
                question_id="q_flag",
                qtype="noul",
                instructions="Is this critical?",
            ),
        }

        with observe_llm_responses(observed.append), mock.patch(
            "modules.qualitative_curator.decisions_client.urlopen_with_proxy_fallback",
            side_effect=fake_urlopen,
        ):
            resp = client.evaluate("shared context", questions)

        self.assertEqual(resp.model_tag, "google:gemini-decision-2")
        self.assertEqual(resp.input_tokens, 420)
        self.assertEqual(resp.output_tokens, 0)
        self.assertEqual(resp.answers["q_verdict"].choice, "NO_IMPACT")
        self.assertAlmostEqual(resp.answers["q_verdict"].probabilities["NO_IMPACT"], 0.94)
        self.assertAlmostEqual(resp.answers["q_flag"].noul or 0.0, 0.12)
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0].prompt_tokens, 420)
        self.assertEqual(observed[0].completion_tokens, 0)
        self.assertTrue(seen_urls[0][0].endswith("/v1beta/decisions"))
        self.assertEqual(seen_urls[0][1], "AIza-free-dec-222222")
        self.assertEqual(seen_urls[1][1], "AIza-paid-dec-111111")

    def test_decisions_parses_top_level_usage_total_input_and_cached_tokens(self) -> None:
        reg = EndpointCooldownRegistry()
        client = DecisionsClient(self.config, max_retries=0, cooldown_registry=reg)
        with mock.patch(
            "modules.qualitative_curator.decisions_client.urlopen_with_proxy_fallback",
            return_value=_FakeJsonHttpResp(
                {
                    "answers": {"q1": {"type": "noul", "noul": 0.9, "confidence": 0.92}},
                    "usage": {
                        "total_input_tokens": 1234,
                        "total_cached_tokens": 500,
                    },
                }
            ),
        ):
            resp = client.evaluate("ctx", {"q1": DecisionQuestion("q1", "noul", "yes?")})
        self.assertEqual(resp.input_tokens, 1234)
        self.assertEqual(resp.cached_tokens, 500)
        self.assertEqual(resp.to_llm_response().cached_tokens, 500)

    def test_paid_fallback_retries_when_free_node_already_cooling(self) -> None:
        reg = EndpointCooldownRegistry()
        free_ep = self.config.resolve_llm_tier_chain("decision", privacy_scope="public")[0]
        reg.mark_cooldown(free_ep, 300.0)
        client = DecisionsClient(
            self.config, max_retries=1, backoff_base_sec=0.001, cooldown_registry=reg
        )
        keys_seen: list[str] = []

        def fake_urlopen(req, timeout=45.0, logger_name="qualitative_curator"):
            k = req.headers.get("X-goog-api-key", "")
            keys_seen.append(k)
            if len(keys_seen) == 1:
                raise _http_err(429, "brief paid RPM spike")
            return _FakeJsonHttpResp(
                {
                    "answers": {"q1": {"type": "noul", "noul": 0.1, "confidence": 0.95}},
                    "usage": {"total_input_tokens": 100},
                }
            )

        with mock.patch(
            "modules.qualitative_curator.decisions_client.urlopen_with_proxy_fallback",
            side_effect=fake_urlopen,
        ), mock.patch("modules.qualitative_curator.decisions_client.time.sleep"):
            resp = client.evaluate("ctx", {"q1": DecisionQuestion("q1", "noul", "yes?")})
        self.assertEqual(resp.provider, "google")
        # 应仅在付费节点上完成重试，绝不应倒退去打已冷却的免费节点
        self.assertEqual(keys_seen, ["AIza-paid-dec-111111", "AIza-paid-dec-111111"])

    def test_gzip_compressed_429_error_body_decoded_cleanly(self) -> None:
        import gzip

        from modules.qualitative_curator.failover import decode_http_error_body

        raw = gzip.compress(b'{"error":{"status":"RESOURCE_EXHAUSTED"}}')
        decoded = decode_http_error_body(raw, "gzip")
        self.assertIn("RESOURCE_EXHAUSTED", decoded)

    def test_decisions_validation_and_malformed_response_errors(self) -> None:
        client = DecisionsClient(self.config, max_retries=0)
        with self.assertRaises(ValueError):
            client.evaluate("ctx", {})
        with self.assertRaises(ValueError):
            DecisionQuestion("q", "choice", "inst", criteria={"ONLY_ONE": "x"}).to_api_dict()

        with mock.patch(
            "modules.qualitative_curator.decisions_client.urlopen_with_proxy_fallback",
            return_value=_FakeJsonHttpResp({"answers": "not-a-dict"}),
        ):
            with self.assertRaises(DecisionsClientError):
                client.evaluate(
                    "ctx",
                    {"q1": DecisionQuestion("q1", "noul", "yes or no?")},
                )


if __name__ == "__main__":
    unittest.main()
