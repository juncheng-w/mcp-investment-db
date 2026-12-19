# ADR-025：临时解锁 `core_store` 落地 Gemini Free Tier 双 Key 隐私隔离、有序降级链、Helium 升级与原生 Decisions API 概率门控（已重新锁定）

- **日期**：2026-12-19
- **状态**：Accepted（Owner 明确批准冻结 [RFC-004](../rfcs/RFC-004-llm-routing-free-tier-and-decisions.md) 并临时解锁 `modules/core_store/config.py`，全量验收与实盘清积压完成后已立即恢复 `locked`；`contracts/`、`storage.py` 及其他 L0 底座零变更）
- **关联 RFC**：[RFC-004-llm-routing-free-tier-and-decisions.md](../rfcs/RFC-004-llm-routing-free-tier-and-decisions.md)

---

## 背景
1. 线上消费账本显示 `google:gemini-4-hydrogen` 占总 LLM 开销 60.4%，而其新继任者 `gemini-helium`（2026-12-18 发布）同价但输出 Token 减少 40%+ 且能力逼近 `gemini-4-neon`。
2. Google AI Studio Free Tier 为独立未绑卡 Project 提供可用配额（`gemini-helium` 20 RPD、`gemini-4-hydrogen` 20 RPD、`gemini-3.5-flash-lite` 500 RPD、`gemini-decision-2` 10K RPD / 50K TPM），但条款允许训练使用；本系统 L1 盲审层（`qualitative_curator` / `delta_monitor`）严格不读 `04_owner_notes/` 属 100% 公开数据，而 L2 `briefing_engine` 含私有笔记且复用 `auditor` / `repair` 角色，必须通过代码强制隔离隐私作用域。
3. 日常事件巡检 65%+ 属于常规 `NO_IMPACT` 噪音，适合前置零输出 Token 的 Google 原生 Decisions API（`POST /v1beta/decisions`）概率门控。

## 决策内容
1. **双 Google Project 隔离与隐私作用域硬闸门（`modules/core_store/config.py`）**：
   - 新增 `google_free` 提供商（独立密钥 `GOOGLE_FREE_API_KEY`）、`GOOGLE_NATIVE_BASE_URL`、`LLM_MODEL_DECISION` 与全层级逗号分隔有序降级链；
   - 新增 `AppConfig.resolve_llm_tier_chain(tier, privacy_scope="public" | "private")`：当 `privacy_scope="private"` 时代码强制过滤所有 `google_free` 节点，若无付费兜底直接抛 `ConfigError`；`briefing_engine` 全路径强制锁定 `privacy_scope="private"`。
2. **共享 429/503 冷却与故障转移引擎（`modules/qualitative_curator/failover.py`、`llm_client.py`）**：
   - 抽离进程内 `EndpointCooldownRegistry`、gzip/deflate 错误体解码、隐私二次断言与密钥全链脱敏；仅在仍有未冷却候补节点时对 429 快速切链，400/401/403/404 显式报错不静默吞错。
3. **Helium 升级与免费层零费率精准记账（`modules/qualitative_curator/pricing.py`）**：
   - 录入 `google:gemini-helium`、`google:gemini-decision-2/1` 与 Gemini 缓存命中费率（深合并保留存量 `llm_pricing.json` 兼容）；`google_free:*` 优先命中 `billing_tier="free"`、\$0.00 计费，严禁回落误匹配付费单价。
4. **零依赖原生 Decisions API 客户端与 `delta_monitor` 概率门控（`decisions_client.py`、`decision_gate.py`、`triage.py`、`evaluator.py`、`tracker.py`）**：
   - 纯 Python 标准库实现 `POST /v1beta/decisions`（`noul`/`choice`/`score`，兼容 `usage.total_input_tokens` 与 `usageMetadata`，0 输出 Token 纳入统一账本），同时作为 `RFC-002` `logic_claims` 批量撞针的可复用接缝；
   - 仅当自动 RSS 事件满足 `NO_IMPACT` + `NONE` 且双向概率与置信度均 ≥ 0.75 时才快筛放行；手工/MCP 事件、高风险项与低置信项一律透传生成式 `triage`，接口故障时告警并无损降级。

## 验收与重锁
- 经独立只读 `research` 子 Agent 红队审查并修复全部 1 项 Critical + 4 项 Medium 缺陷；
- `scripts/verify.py` 全量 9 个测试套件 **144/144** 项单测与全部静态门禁 100% 通过；
- 实盘验证 `google_free:gemini-helium`、付费 `google:gemini-helium`、`google_free:gemini-decision-2` 与 50K TPM 触发 429 自动秒切付费 `google:gemini-decision-2` 全链路生效，分 3 批清空线上 8 家标的 **132 条积压待审事件**（Decisions 零输出快筛 **86/132 = 65.2%**，全部 132 条总实付费用仅 **¥0.011**）；
- `modules/core_store/` 验收完毕立即恢复 `locked` 状态。
