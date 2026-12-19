# RFC-004：分层 LLM 路由降本（Gemini Free Tier 双 Key 隔离、Helium 升级与 Decisions 概率门控）

- **状态**：`Completed`（已于 2026-12-19 验收归档至 [ADR-025](../adr/ADR-025-llm-routing-free-tier-and-decisions.md)，`modules/core_store/` 已恢复 `locked`）
- **提出日期**：2026-12-19
- **所属里程碑**：横切基础设施与成本优化（独立轻量 RFC，不阻塞 `RFC-001~003`，并为 `RFC-002` `logic_claims` 预留通用 `DecisionsClient` 扩展接缝）
- **是否涉及 `locked` 锁区或 `contracts/`**：`是` — 仅触碰 `modules/core_store/config.py`（新增 `google_free` 提供商、有序降级链与 `privacy_scope` 隐私隔离解析；**零触碰** `contracts/`、`core_store/storage.py`、`sec_ingestor/`、`market_ingestor/`、`metrics_engine/`）
- **计划开发分支**：`feat/rfc-004-llm-routing-and-decisions`

> **填写铁律**：本阶段**只做宽设计，不写业务代码**。待 Owner 审阅批准（`Draft → Approved`）并明确授权临时解锁 `modules/core_store/config.py` 后，再按切片施工。

---

## 1. 背景、目标与明确非目标（Why / Goals / Non-Goals）

### 1.1 要解决的核心业务痛点
1. **高阶模型占比过高**：生产账本 `data/_mcp_state/api_cost_ledger.jsonl`（2026-12-13 ~ 12-19，覆盖 20 家标的，总计 ¥10.88）显示，`google:gemini-4-hydrogen` 单一模型占总费用的 **60.4%**（¥6.57），而其新发布继任者 **`gemini-helium`**（2026-12-18 发布）同价（\$1.50/\$7.50）但默认思考输出 Token 减少 40%+、综合能力逼近 `gemini-4-neon`。
2. **未利用 Google AI Studio 免费层配额，且缺乏代码级隐私隔离护栏**：
   - Owner 账号下免费层实盘配额已验证为：`gemini-helium`（5 RPM / 250K TPM / 20 RPD）、`gemini-4-hydrogen`（5 RPM / 250K TPM / 20 RPD）、`gemini-3.5-flash-lite`（15 RPM / 250K TPM / 500 RPD）、`gemini-decision-2`（200 RPM / 50K TPM / 10K RPD）。
   - Google 免费层条款允许输入输出用于产品改进，而付费 Project 不用于训练。本项目 L1 盲审层（`qualitative_curator` / `delta_monitor`）严格不读 `04_owner_notes/`（100% 公开数据），天然适合消费 Free Tier；但 L2 `briefing_engine` 含私有 `04_owner_notes/` 且复用 `auditor` / `repair` 角色，**必须由代码强制阻断 L2 流入免费通道**，绝不能仅靠人工配置自律。
3. **日常新闻巡检存在大量无效生成输出与积压**：`tracking_cycle` 90% 左右待审事件为 `NO_IMPACT`，当前全部由生成模型逐条撰写理由（6 次巡检生成 14.9 万 output tokens），且线上当前存在 **132 条待审积压事件**（分布于 `COIN` 11、`FTNT` 10、`GOOGL` 23、`MSFT` 23、`MU` 17、`ORCL` 19、`PANW` 19、`V` 10）。接入原生 **Decisions API（`gemini-decision-2`，0 输出 Token、单次并发最多 1,000 题、返回校准概率与置信度）** 作为前置门控，既能零成本秒杀常规噪音，也能为 2.0 `RFC-002` 的批量 `logic_claims` 撞针奠定底座。

### 1.2 本次目标（Goals）
- [ ] **双 Google Project 隔离与有序降级链**：在 `core_store/config.py` 引入 `google_free` 提供商（独立未绑卡 Project 密钥 `GOOGLE_FREE_API_KEY`）、所有 `LLM_MODEL_*` 支持逗号分隔有序回退链，以及代码级强制执行的 `privacy_scope`（`"public"` / `"private"`）。
- [ ] **429/503 智能接力与进程内冷却**：在 `qualitative_curator` 新增共享冷却与故障转移引擎，当免费模型撞 RPM/RPD 429 时快速切换至下一顺位（如 `google_free:gemini-helium → google_free:gemini-4-hydrogen → google:gemini-helium`），绝不因免费配额耗尽阻塞任务。
- [ ] **升级 `gemini-helium` 与精确免费记账**：在 `pricing.py` 录入 `gemini-helium`、`gemini-decision-2`、`gemini-decision-1` 单价与 Gemini 缓存命中费率；对 `google_free:*` 显式按 **\$0.00 / ¥0.00（`billing_tier="free"`）** 记账，禁止错误回落匹配付费单价。
- [ ] **零依赖原生 Decisions API 客户端与 `delta_monitor` 概率门控**：使用纯 Python 标准库实现 `POST /v1beta/decisions` 客户端，在 `delta_monitor` 的事件初筛（`triage.py`）与红线初判（`evaluator.py`）前置 0 输出 Token 概率门控，不确定/低置信度/异常项自动透传生成模型。
- [ ] **全量离线单测 + 线上 132 条积压事件实盘验真**：代码完工并过门禁后，完成全部离线单元测试、异脑只读审查，并在实盘环境下切换推荐路由、清完 8 家标的 132 条待审积压事件与黄金样本（`V`/`MU`/`ORCL`）零回归抽检。

### 1.3 明确非目标（Non-Goals，防范围蔓延）
- **不引入第三方 SDK**（如 `google-genai` / `httpx`），继续保持纯 Python 标准库 `urllib.request`，守住低内存 VPS 边界。
- **不实现 Google Batch / Flex 异步文件批处理任务**（延后至月度账单显著扩大后再评估）。
- **不用 Decisions API 替代生成式抽取/红队/简报/修复**（`extractor`、`auditor`、`repair`、`briefing` 仍由生成模型完成）。
- **不修改 SQLite 表结构、`contracts/` 或 `04_owner_notes/` 格式**。

---

## 2. 终局数据模型与不变量（Target Schema & Invariants）

### 2.1 数据结构 / 配置布局 / 账本字段定义

#### A. 环境变量与路由语法（`.env` / `AppConfig`，归属 L0 配置解析）
- 新增密钥与地址字段（全部向后兼容，未填不影响现有单模型配置）：
  - `GOOGLE_FREE_API_KEY`（未绑卡独立 AI Studio Project 的 Key，占位符标记：`your_google_free_api_key_here`，日志与 `safe_summary()` 强制脱敏）
  - `GOOGLE_FREE_BASE_URL`（默认 `https://generativelanguage.googleapis.com/v1beta/openai`）
  - `GOOGLE_NATIVE_BASE_URL`（默认 `https://generativelanguage.googleapis.com/v1beta`，用于 Decisions 等原生 REST 端点）
- 新增可选任务层：
  - `LLM_MODEL_DECISION`（无默认回落；**未配置或为空时自动关闭 Decisions 门控**，直通原有生成式 `triage`）
- **有序降级链语法**（适用于全部 `LLM_MODEL_*` 字段）：
  - 兼容原有单值写法：`google:gemini-helium`
  - 新增逗号分隔有序链：`google_free:gemini-helium, google_free:gemini-4-hydrogen, google:gemini-helium`
  - 合法提供商枚举统一扩展为：`SUPPORTED_LLM_PROVIDERS = ("deepseek", "google", "google_free", "custom")`

#### B. `LlmEndpoint` 终局字段（`modules/core_store/config.py`）
```python
@dataclass(frozen=True)
class LlmEndpoint:
    tier: str
    provider: str               # "deepseek" | "google" | "google_free" | "custom"
    model: str
    api_key: str = field(repr=False)
    base_url: str
    is_free_tier: bool = False          # SSOT: provider == "google_free"
    allows_private_data: bool = True    # SSOT: provider != "google_free"
```
- 新增核心解析方法：`AppConfig.resolve_llm_tier_chain(tier: str, *, privacy_scope: str = "public") -> list[LlmEndpoint]`
- 保留 `AppConfig.resolve_llm_tier(tier: str, *, privacy_scope: str = "public") -> LlmEndpoint`（返回合法链的首个节点，100% 向后兼容既有调用与单测）。

#### C. Decisions API 终局类型契约（`modules/qualitative_curator/decisions_client.py`）
- `DecisionQuestion`：`question_id: str`, `qtype: Literal["noul", "choice", "score"]`, `instructions: str`, `criteria: dict[str, str] | None = None`, `levels: int | list[str] | None = None`
- `DecisionAnswer`：`question_id: str`, `qtype: str`, `noul: float | None`, `choice: str | None`, `score: float | None`, `probabilities: dict[str, float]`, `confidence: float`
- `DecisionResponse`：`tier: str`, `provider: str`, `model: str`, `answers: dict[str, DecisionAnswer]`, `input_tokens: int | None`, `output_tokens: int = 0`, `created_at: str`（同步可转换为 `LlmResponse` 汇报给 `observe_llm_responses` 与 `summarize_llm_responses`，统一落入 `llm_usage` 和 `api_cost_ledger.jsonl`）

#### D. `event_inbox.jsonl` 的 `triage_result` 增量可审计字段（L1 `delta_monitor`）
在既有 `verdict` / `severity` / `matched_criterion` / `rationale` / `triage_model` / `triaged_at` 基础上，仅在经过 Decisions 门控时追加可选审计字段（老记录读取 100% 兼容）：
- `gate_action`: `"fast_dropped" | "escalated_to_triage" | "bypassed"`
- `decision_model`: `str | None`（例如 `"google_free:gemini-decision-2"`）
- `decision_probabilities`: `dict[str, float] | None`
- `decision_confidence`: `float | None`

#### E. 账本与单价规则（`modules/qualitative_curator/pricing.py`）
- `DEFAULT_MODEL_PRICING` 补充：
  - `"google:gemini-helium"`: `USD`, `input_per_1m=1.50`, `input_cache_hit_per_1m=0.075`, `output_per_1m=7.50`
  - `"google:gemini-decision-2"`: `USD`, `input_per_1m=0.10`, `output_per_1m=0.00`
  - `"google:gemini-decision-1"`: `USD`, `input_per_1m=0.10`, `output_per_1m=0.00`
  - 为既有 `google:gemini-4-hydrogen`（`0.075`）、`google:gemini-4-neon`（`0.15`）、`google:gemini-3.5-flash-lite`（`0.03`）补齐 `input_cache_hit_per_1m`。
- `google_free:*` 零费率硬规则：任何以 `google_free:` 开头的模型标签在 `_resolve_model_rule` 最前面直接命中内置免费规则（`priced=True`, `billing_tier="free"`, `cost_usd=0.0`, `cost_cny=0.0`），**严禁剥离前缀后误匹配 `google:*` 付费单价**。

### 2.2 系统不变量（Invariants，任何 Slice 绝不可打破）
1. **隐私隔离不变量（`ADR-011` 延伸）**：
   - `privacy_scope` 合法值仅限 `{"public", "private"}`；
   - 当 `privacy_scope == "private"` 时，`resolve_llm_tier_chain` 必须过滤掉所有 `allows_private_data == False`（即 `google_free`）节点；若过滤后无剩余合法节点，**必须直接抛出 `ConfigError`**，绝不允许回退或放行到免费层；
   - `briefing_engine` 的全部 LLM 调用强制运行在 `privacy_scope="private"` 下；`LlmClient` / `DecisionsClient` 执行请求前二次断言 `not (privacy_scope == "private" and not endpoint.allows_private_data)`；
   - L1 模块（`qualitative_curator`、`delta_monitor`）保持 `ADR-011` 盲审，绝不读 `04_owner_notes/`。
2. **数据真实性与零误丢不变量**：
   - 仅当 `verdict_choice == "NO_IMPACT"` **且** `P(NO_IMPACT) >= 0.75` **且** `verdict_confidence >= 0.75` **且** `severity_choice == "NONE"` 时，Decisions 门控才允许快筛放行（`fast_dropped`）；
   - 任何高风险（`CHALLENGES` / `REINFORCES`）、非 `NONE` 严重度或低置信度事件，**必须**透传给生成式 `triage` 模型产出 `matched_criterion` 与客观理由；
   - Decisions 门控全链不可用或返回残缺答案时，必须显式打 WARNING 并无损降级回生成式 `triage`，**严禁静默判为 `NO_IMPACT` 丢弃事件**。
3. **账本诚实不变量**：
   - `google_free:*` 记为 `priced=True, cost_usd=0.0, cost_cny=0.0, billing_tier="free"`；
   - 未登记的付费模型继续严格保持 `priced=False` 与 `unpriced_models` 告警，绝不静默填 0。
4. **向后兼容不变量**：
   - 现有单模型 `.env`、未配 `GOOGLE_FREE_API_KEY` / `LLM_MODEL_DECISION` 的环境，以及现有全部 104+ 单元测试必须零破坏通过。

---

## 3. 扩展接缝与单一事实源（Extension Seams & SSOT）

- **单一事实源（SSOT）声明**：
  - 提供商白名单、隐私级别枚举（`PRIVACY_SCOPES = ("public", "private")`）与链路解析唯一定义在 `modules/core_store/config.py`；
  - 免费标签判定（`is_free_model_tag`）与内置模型单价唯一定义在 `modules/qualitative_curator/pricing.py`；
  - Decisions 门控快筛阈值常量唯一定义在 `modules/delta_monitor/decision_gate.py`。
- **扩展接缝（Extension Seams）**：
  1. **`EndpointCooldownRegistry`（`modules/qualitative_curator/failover.py`）**：统一被 `LlmClient` 与 `DecisionsClient` 复用，负责识别 `429`（区分短时 RPM 退避 vs 日配额/免费限流快速切换）与 `503`，维护进程内 `(provider, model)` 冷却窗口；未来接入其他提供商或批处理端点零重复开发。
  2. **`DecisionsClient`（`modules/qualitative_curator/decisions_client.py`）**：对外暴露通用接口 `evaluate(tier, shared_input, questions, *, privacy_scope="public") -> DecisionResponse`，可直接被 `RFC-002` 的 `logic_claims` 批量撞针调用。
  3. **TPM 安全分片接缝（`modules/delta_monitor/decision_gate.py`）**：针对 `gemini-decision-2` 免费层 **50K TPM** 上限，内置字符/Token 预算估算（按 `<= 35,000` 估算输入 tokens 自动切批并控速），避免大上下文撞 50K TPM。
- **防膨胀模块落位原则（严守 `verify.py` 800 行红线与 `<=30` 行增量限制）**：
  - `modules/qualitative_curator/llm_client.py` 当前已 **754 行**，**禁止**把 Decisions 客户端或复杂冷却逻辑塞进该文件；新能力全部落入新建子模块：
    - `modules/qualitative_curator/failover.py`（新文件，约 120 行）
    - `modules/qualitative_curator/decisions_client.py`（新文件，约 220 行）
    - `modules/delta_monitor/decision_gate.py`（新文件，约 220 行）
  - `modules/qualitative_curator/llm_client.py` 仅做最小接入（净增控制在 ≤ 30 行，总行数严控 `< 790` 行）；
  - `modules/briefing_engine/briefing.py`（1730 行）仅传入 `default_privacy_scope="private"` 与私有凭据校验（净增 ≤ 8 行）。

---

## 4. 变更影响面核查表（Impact Matrix）

对照 [ARCHITECTURE.md](../../ARCHITECTURE.md) 第 4 节《核心实体影响面映射表》逐项核查：

| 涉及实体 | 消费者文件 / 模块 | 影响类型 | 本 RFC 处理方案（对应 Slice） |
| :--- | :--- | :--- | :--- |
| **`LLM Tier Routing`**（核心受影响实体） | `modules/core_store/config.py`（**locked**） | 读/写/校验 | **Slice 1**：新增 `google_free`、`GOOGLE_FREE_API_KEY`、`GOOGLE_NATIVE_BASE_URL`、`LLM_MODEL_DECISION`、逗号分隔降级链、`resolve_llm_tier_chain(..., privacy_scope)` 与 `require_credentials(..., privacy_scope)`（需 Owner 解锁，Slice 4 重锁） |
| **`LLM Tier Routing`** | `modules/qualitative_curator/pricing.py` | 记账/校验 | **Slice 1**：录入 `gemini-helium`、`gemini-decision-2/1` 与缓存命中单价；`google_free:*` 优先命中 \$0 免费记账 |
| **`LLM Tier Routing`** | `modules/qualitative_curator/failover.py`（新） | 调度/容错 | **Slice 2**：抽离 429/503 链路故障转移与进程内冷却表 |
| **`LLM Tier Routing`** | `modules/qualitative_curator/llm_client.py` | 调用/用量 | **Slice 2**：支持 `default_privacy_scope`、遍历降级链、统一 `is_google_provider`（覆盖 `google` 与 `google_free`），保持 `< 800` 行 |
| **`LLM Tier Routing`** | `modules/qualitative_curator/curator.py` | L1 调用 | **Slice 2**：核查显式 `privacy_scope="public"`（默认即 `"public"`），验证 `curate` 全流程兼容降级链，**不改业务逻辑** |
| **`LLM Tier Routing`** | `modules/briefing_engine/briefing.py` | L2 隐私调用 | **Slice 2**：构造 `LlmClient` 与 `require_credentials` 强制指定 `privacy_scope="private"`，硬阻断 `google_free`（净增 ≤ 8 行） |
| **`LLM Tier Routing`** | `modules/qualitative_curator/decisions_client.py`（新） | 原生 API 调用 | **Slice 3**：实现标准库 `POST /v1beta/decisions` 客户端、`DecisionResponse` 与统一 `llm_usage` 回调 |
| **`LLM Tier Routing`** | `modules/delta_monitor/{decision_gate,triage,evaluator,tracker,monitor}.py` | L1 门控调用 | **Slice 3**：新增 `decision_gate.py`，接入 `triage.py`（事件初筛）与 `evaluator.py`（红线初判），在 `tracker.py`/`monitor.py` 透出决策门控统计（快速过滤数/降级原因），严格保持 L1 盲审 |
| **`LLM Tier Routing`** | `modules/mcp_server/{tools,jobs,web_ui}.py` | 展示/派单 | **核查无需修改代码**：`jobs.py` / `pricing.py` 已按 `llm_usage.by_model` 自动聚合与落账；Slice 4 验证 Web/MCP 费用查询对 `google_free:*` 展示正确 |
| **`Archetype` / `TrackingTier` / `RiskTraits` / `OwnerNotes Scope` / `EvidenceLinks`** | 其余全部模块 | 无影响 | **无需修改**（本 RFC 不改动任何业务域 Schema、原形枚举、追踪档位或双链结构） |

---

## 5. 垂直切片实施计划（Vertical Slice Plan）

### Slice 1：配置双 Key 隐私隔离、有序降级链与 Helium / Free 计账底座
- **本步只做什么**：
  - 临时解锁并更新 `modules/core_store/config.py`：支持 `google_free`、`GOOGLE_FREE_API_KEY`、`GOOGLE_FREE_BASE_URL`、`GOOGLE_NATIVE_BASE_URL`、`LLM_MODEL_DECISION`、逗号分隔链、`LlmEndpoint` 隐私属性、`resolve_llm_tier_chain(tier, privacy_scope)`、`require_credentials(names, privacy_scope)` 及脱敏 `safe_summary()`。
  - 更新 `modules/qualitative_curator/pricing.py`：补齐 `gemini-helium`、`gemini-decision-2/1`、缓存单价，以及 `google_free:*` 优先零费率记账。
  - 补齐 `modules/core_store/tests/test_core_store.py` 与 `modules/qualitative_curator/tests/test_pricing.py` 离线单测。
- **允许触碰路径**：`modules/core_store/config.py`、`modules/core_store/tests/`、`modules/qualitative_curator/pricing.py`、`modules/qualitative_curator/tests/`
- **反偷懒红线**：
  - 严禁允许 `privacy_scope="private"` 通过任何方式落到 `google_free`；
  - 严禁让 `google_free:gemini-helium` 走 bare-name 回退被误算成付费 \$1.50/\$7.50；
  - 严禁对未填写 `GOOGLE_FREE_API_KEY` 但显式配置了 `google_free:*` 的情况静默跳过而不报配置错。
- **验收标准**：
  - 正常路径：链式配置 `google_free:gemini-helium, google_free:gemini-4-hydrogen, google:gemini-helium` 在 `public` 下返回 3 节点，在 `private` 下仅返回 `[google:gemini-helium]`；账本中 `google_free:gemini-helium` 计 \$0.00、`google:gemini-helium` 计 \$1.50/\$7.50。
  - 边界异常（≥ 2）：① `private` 作用域遇到纯 `google_free` 链时抛 `ConfigError`；② 配置 `google_free:*` 但缺 `GOOGLE_FREE_API_KEY`（或为占位符）时抛 `ConfigError`；③ `LLM_MODEL_DECISION` 为空时不报错且 `resolve_llm_tier_chain("decision")` 明确区分未配置状态。

### Slice 2：链路 429/503 智能接力冷却 + `briefing_engine` 隐私硬闸门
- **本步只做什么**：
  - 新建 `modules/qualitative_curator/failover.py`：实现线程安全的 `EndpointCooldownRegistry`（记录 429/503 冷却截止时间，区分“还有下一候补时快速切链”与“链尾最后节点正常退避重试”）。
  - 最小化更新 `modules/qualitative_curator/llm_client.py`（严控总行数 `< 790`）：接入 `default_privacy_scope`、遍历 `resolve_llm_tier_chain` 并在 429/503 时自动切链、统一 `is_google_provider` 处理 `google` 与 `google_free` 思考流透传与超时降档。
  - 最小化更新 `modules/briefing_engine/briefing.py`（净增 ≤ 8 行）：强制以 `privacy_scope="private"` 校验凭据并初始化 `LlmClient`。
  - 补齐 `qualitative_curator` 与 `briefing_engine` 离线单测。
- **允许触碰路径**：`modules/qualitative_curator/failover.py`、`modules/qualitative_curator/llm_client.py`、`modules/qualitative_curator/tests/`、`modules/briefing_engine/briefing.py`、`modules/briefing_engine/tests/`
- **反偷懒红线**：
  - 严禁把冷却表与大段故障转移代码直接堆进 `llm_client.py` 导致突破 800 行；
  - 严禁在首节点报 HTTP 401/403（密钥错误）或 HTTP 400（参数错误）时静默吞掉配置问题——仅限 429/503/网络不可达才切链（或清晰记录失败原因链）；
  - 严禁仅在 `briefing_engine` 某个分支加 `private`，必须覆盖全路径。
- **验收标准**：
  - 正常路径：Mock `google_free:gemini-helium` 返回 429 时，自动秒切 `google_free:gemini-4-hydrogen` 成功，且后续调用在冷却期内直接跳过已冷却节点。
  - 边界异常（≥ 2）：① 全链均返回 429 时抛出包含各节点脱敏原因的 `LlmClientError`；② `briefing_engine` 哪怕全局配置了 `LLM_MODEL_AUDITOR=google_free:gemini-helium, google:gemini-helium` 也绝不请求 `google_free`（单测断言请求目标仅含付费端点，且纯免费配置直接拒跑）。

### Slice 3：原生 Decisions API 客户端 + `delta_monitor` 零输出概率门控
- **本步只做什么**：
  - 新建 `modules/qualitative_curator/decisions_client.py`：纯标准库调用 `POST {native_base_url}/decisions`（`x-goog-api-key` 头、代理回退、复用的 `failover` 切链与冷却、解析 `noul`/`choice`/`score` 与 `usage_metadata.input_token_count`、`output_tokens=0` 记账与 `observe_llm_responses` 联动）。
  - 新建 `modules/delta_monitor/decision_gate.py`：实现 `prescreen_events_with_decisions()`（含 50K TPM 安全批切分、双题评估 `verdict` + `severity`、高置信快筛规则 `NO_IMPACT & p>=0.75 & conf>=0.75 & NONE`）及 `prescreen_kill_criteria_with_decisions()`。
  - 接入 `modules/delta_monitor/triage.py` 与 `modules/delta_monitor/evaluator.py`（未配 `LLM_MODEL_DECISION` 或调用全链失败时，打 WARNING 并无损降级至原有生成式 `triage`）。
  - 补齐 `decisions_client` 与 `delta_monitor` 离线单测。
- **允许触碰路径**：`modules/qualitative_curator/decisions_client.py`、`modules/qualitative_curator/tests/`、`modules/delta_monitor/decision_gate.py`、`modules/delta_monitor/triage.py`、`modules/delta_monitor/evaluator.py`、`modules/delta_monitor/tests/`
- **反偷懒红线**：
  - 严禁把低置信度 `NO_IMPACT` 静默丢弃；
  - 严禁把 `04_owner_notes/` 注入 Decisions 上下文（严守 L1 盲审）；
  - 严禁让 Decisions 调用漏记 `llm_usage` 或遗漏 `decision_probabilities`/`decision_confidence` 审计字段。
- **验收标准**：
  - 正常路径：Mock 12 条事件中 10 条高置信 `NO_IMPACT` 被 0 输出 Token 快筛，仅 2 条进入生成式 `triage`，总生成输出大幅下降且全部 12 条事件完整落盘 `event_inbox.jsonl`。
  - 边界异常（≥ 2）：① 低置信 `NO_IMPACT`（`p=0.62` 或 `conf=0.60`）强制透传生成式 `triage`；② Decisions 接口返回 503/残缺响应时自动告警并 100% 无损回退原有生成式 `triage`；③ `LLM_MODEL_DECISION` 未配置时 0 额外请求、行为与现状完全一致。

### Slice 4（固定收尾）：收口、重锁、实盘切换与 132 条积压事件清库验真
- **删除退场旧代码与文档同步**：
  - 更新 `.env.example`（补充 `GOOGLE_FREE_API_KEY`、`LLM_MODEL_DECISION` 与降级链示例）、`ARCHITECTURE.md`（同步第 4 节 `LLM Tier Routing` 消费者清单与 `core_store` 恢复 `locked`）、`docs/BOARD.md`；
  - 归档决策 `docs/adr/ADR-025-llm-routing-free-tier-and-decisions.md` 并在根目录 `DECISIONS.md` 追加索引。
- **全量门禁与异脑审查**：
  - 全部 Slice 均通过干净上下文只读 `research` 子 Agent 红队审查；
  - `python3 scripts/verify.py --allow-locked-rfc RFC-004`（合入并重锁前）及全量单元测试 100% 通过。
- **实盘测试与积压事件清空（Owner 明确要求）**：
  - 按 Owner 确认的 `.env` 路由方案更新线上配置（付费 `hydrogen → helium`、若 Owner 已提供 `GOOGLE_FREE_API_KEY` 则启用免费链 + `google_free:gemini-decision-2`，否则先用付费 `google:gemini-decision-2` 验真）；
  - 对当前 **8 家标的 132 条待审积压事件**（`COIN`/`FTNT`/`GOOGL`/`MSFT`/`MU`/`ORCL`/`PANW`/`V`）分批执行真实 `delta_monitor` 跟踪清理直至全部 `remaining_pending == 0`，核对 Decisions 快筛命中率、回退链路、黄金样本 `V`/`MU`/`ORCL` 零回归与 `api_cost_ledger.jsonl` 账单准确性；
  - 合入 `main` 后重启 `harness-mcp` 服务并验证 `systemctl is-active harness-mcp` 与 `http://127.0.0.1:28080/health`。

---

## 6. 退场、风险与回滚策略（Deprecation & Rollback）

- **旧路径退场时间点**：本 RFC 完全向后兼容单模型配置，无过渡僵尸分支；Slice 4 同步把 `.env` 与 `.env.example` 中的 `gemini-4-hydrogen` 主力位置替换为 `gemini-helium`（仅保留在免费链第二顺位及历史单价表中供旧账单核算）。
- **主要风险与缓解**：
  1. *免费层配额（20 RPD / 50K TPM）突发耗尽* → 进程内冷却 + 自动切链至第二免费模型/DeepSeek/付费层，单任务零中断；Decisions 批大小按估算 TPM ≤ 35K 自动切分。
  2. *Google AI Studio 误把绑卡项目当免费项目* → 在部署交付前提醒 Owner 核对 AI Studio 后台“Billing 未关联”状态，并用 1 次实测调用确认账单无扣费。
  3. *`gemini-decision-2` 实盘 JSON 响应字段微调* → Slice 3 严格按 Google `/v1beta/decisions` 官方 Schema 实现并在 Slice 4 用真实 API 实跑校准，异常即无损回退生成式 `triage`。
- **生产回滚方案**：零数据库表迁移，回滚仅需 `git revert`（或将 `.env` 恢复为单模型配置并清空 `LLM_MODEL_DECISION`）+ `systemctl restart harness-mcp`，秒级可逆。
- **主机资源评估**：零新增常驻进程、零新增第三方依赖，仅增加极小的内存冷却字典（< 10 KB），完全符合低内存 VPS 与 `AGENTS.local.md` 约束。

---

## 7. Owner 审批记录

- **Owner 拍板结论**：`[x] 同意冻结并按 Slice 1 开工`（2026-12-19）
- **锁区解锁授权**：`[x] 同意临时解锁 modules/core_store/config.py（验收后立即重锁）`
- **补充确认（已拍板）**：
  1. Owner 已将独立未绑卡项目的 `GOOGLE_FREE_API_KEY` 填入 `/opt/harness/.env`；
  2. `briefing` 的 `LLM_MODEL_REASONER` 同步由 `google:gemini-4-neon` 切至付费 `google:gemini-helium`。
