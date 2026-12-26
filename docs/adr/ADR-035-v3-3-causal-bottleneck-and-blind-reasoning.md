# ADR-035：V3.3 AI 周期物理瓶颈因果引擎、双时态业务版图与 8 检查点双轨盲测

- **状态**：`Accepted`
- **日期**：2026-12-25
- **关联 RFC**：[RFC-010](../rfcs/RFC-010-v3-3-ai-cycle-causal-graph-and-blind-reasoning.md)
- **是否触碰 `locked` 锁区**：`否`（零锁区改动、零新增第三方依赖）

---

## 1. 背景

在 `RFC-009`（`ADR-034`）建立三正交轴认识论本体与纯实体物理瓶颈 DAG 骨架后，V3.3 需要落地可审计、可机检、防作弊的四跳因果推演闭环：
1. 纯 `world` 物理与供给约束信号激活；
2. 时代中性、无公司名的 DAG 下游传导；
3. 严格 PoT 的 12+3 双时态逻辑业务版图纯度匹配；
4. 严格 PoT 的财务信号验真与克制门控，并在 8 个历史检查点执行原名与全匿名双轨对比。

## 2. 核心决策

1. **新增 L1 盲审模块 `modules/cycle_reasoner/`**：
   - 注册进 `scripts/gates/isolation.py` 的 `L1_BLIND_MODULES`，严禁读 `04_owner_notes/` 或导入 `logic_vcs` / `web_console` / `mcp_server`。
   - 公开审计包（`compute_cycle_graph.json` 16 节点 17 边、`ai_cycle_business_units.json` 12+3 分时点版图）直接纳入 Git `modules/cycle_reasoner/packs/`；严禁在 2025 年之前记录中预填 FY24/FY25 `revenue_share`（经独立红队审查拦截并拆分）。
2. **移除盲目 `wind_slug` 广播并收紧直接证据激活**：
   - 首轮 0-LLM 基线暴露未命中事实按 `wind_slug` 广播 `0.35 * w` 导致 `open_weight_inference_efficiency_shock` 在 6/8 检查点误报、`restraint_passed=0/3`。
   - 改为纯物理机制关键词激活、对冲击节点强制赛道对齐，并仅按直接证据（`fact_count >= 2` 或 `abs(direct_score) >= 35.0`）触发 `contested_stress`，严禁硬编码年份、公司名或商标。
3. **强制双向匿名与 Prompt 级泄露硬拦**：
   - `blind_runner.py` 先应用 `Company_A..O` 映射再调用 `TextAnonymizer`，共享无公司名的 Hop 1/2 物理节点激活分，剥离盲测财务快照中的真实日期，并由 `_BlindPromptGuardClient` 对最终发送的 `user_prompt` 做零泄露扫描。
4. **先以已验证 0-LLM 基线结项**：
   - `cycle_eval_20261225_142303` 达成 `prod_data_untouched=True`、`leak_count=0`、`restraint_passed=3/3`、`avg_top5_overlap=4.38/5`、`avg_spearman=1.0`，`contested_stress` 仅在 `2025-Q1` 触发。
   - 因 Google 服务端临时 `HTTP 503` 拥堵，`eval-8cp --with-ai` 暂缓并排入后续 `RFC-011` 统一调度队列首批补跑（另登记 `TD-009`）。
5. **Web Console 只读投影**：
   - 通过 `modules/cycle_reasoner/console_service.py` 纯只读读取 `runs/cycle_eval_*`，严防符号链接/路径穿越与绝对路径泄露，并在 `web_console`「历史与情报库 → 盲测对比」页签展示。

## 3. 后果与约束

- **正面**：零后视镜作弊、零生产污染，所有结论可追溯至物理节点、原子事实 ID 与真实 SEC 首报日。
- **诚实限制**：`2023-06` 检查点下 PoT XBRL 尚未包含前瞻指引反转，故确定性财务评分仍偏保守；后续如需纳入业绩指引信号，须以严格 PoT 的 8-K/新闻事件轨补强。
- **扩展路径**：`cycle_reasoner` 全部参数化，后续多周期图谱包、V3.4 三舱可视化与 `RFC-011` 定时补跑可直接复用。

## 4. V3.5 诚实校准补注（2026-12-26，`RFC-014` / `ADR-039`）

- 本 ADR 中 `cycle_eval_20261225_142303` 的 `0-LLM` `Spearman=1.0` **仅证明双轨管道无泄露与可复现**（因共享节点分与确定性函数），**不构成预测判断力证明**。
- 经 `RFC-014` 补跑**无基线锚定 LLM 真盲测**（`cycle_eval_20261226_024641`，`llm_tier=extractor`，零泄露）：`restraint_passed=1/3`（`2017-Q4` 与 `2018-Q4` 失败）、`avg_tier_agreement=0.8085`、`avg_top5_overlap=4.38`，且 `2023-04`/`2023-06` 仍未将 `NVDA` 推入 Top-5。
- 经 Schema `2.0.0` 溯源审计与三组轻量消融（`pack_audit_latest`）：17/17 边与 31/31 映射均为事后填装，20/31 缺 `revenue_share`，`AMD` 存 915 天、`NVDA` 存 210 天版图空窗，`no_hindsight` 0/8 活跃、`filing_only` 仅 1/8 活跃。
- 因此在后续 **引擎 V2 RFC** 解决历史分部硬数据与非事后机制之前，V3.3 引擎定性为 **v0.1 原型**；未来重验须排除已进训练集的 `2024-06`。
