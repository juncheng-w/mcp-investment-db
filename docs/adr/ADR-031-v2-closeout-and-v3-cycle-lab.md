# ADR-031：V2.0 正式结档（`v2.4.0`）与 V3.0 周期级 AI 逻辑试验场立项

- **状态**：`Accepted`
- **日期**：2026-12-24
- **关联规划**：[ROADMAP.md](../../ROADMAP.md)、[docs/BOARD.md](../BOARD.md)、[docs/BOARD_ARCHIVE.md](../BOARD_ARCHIVE.md)
- **是否涉及 `locked` 锁区**：**否（纯治理结档、路线切换与里程碑基线确认，零代码改动）**。

## 1. V2.0 正式结档基线（`v2.4.0`）

自 `v2.0` 启动至 `v2.4.0`，本项目已完成 2.0 阶段“时间维度底座 + 结构化数据与规则引擎 + 双轨交互与自动化管线”的全部核心建设并稳定运行：

1. **核心基础设施（`v2.1.0` – `v2.3.0`）**：
   - `ADR-025`：LLM 任务级隐私隔离路由、免费层降级链与 Decisions 概率门控；
   - `ADR-026`：`modules/logic_vcs/` 不可变逻辑版本库与 Point-in-Time 上下文快照；
   - `ADR-027`：`mcp_server` 模块化拆包（`owner_notes/` + `tools/` `ToolGroup` 注册表）；
   - `ADR-028`：`modules/virtual_clock/` 物理隔离虚拟时钟沙箱与 `logic_claims` 未来不确定性表；
   - `ADR-029` / `ADR-030`：`modules/web_console/` 原生 SVG 双态时空图与 L2 双轨分治治理门禁。
2. **结构化升级与自动化闭环（`v2.3.0` → `v2.4.0`）**：
   - **三态生命周期与确定性 PoT 规则引擎**：落地 `standing` / `guardrail` / `forecast`、独立扩展表 `claim_rules`（`metric_rule` / `filing_fact` / `event_watch`）、实体详情工作台与 Horizon 渐进染色，完成全库 **`31/31`** 实体（`133` 条活跃预期、`71` 条上游边）全量迁入与零漂移对齐（`drifted=0`）；
   - **低成本蒸馏、事件桥接与附注回填（`modules/logic_distiller/`）**：落地 `owner_note` / `external_article` 逻辑蒸馏器、`drift_review` 漂移分诊、`event_bridge` 事件桥接（35 条真实影响记录激活 8 条规则）及 `filing_extractor` SEC 附注逐字核验回填，并沉淀 [docs/PROMPT_ENGINEERING.md](../PROMPT_ENGINEERING.md) 规范；
   - **可插拔零月费宏观底座（`modules/macro_ingestor/`）**：5 类适配器 + 双时态 `macro_series.sqlite`，`16/16` 指标全绿并接通 7 条生产规则；
   - **共享管线与前端「管线中心」（`modules/pipelines/`）**：统一打包 6 条管线并挂接 `06:30` 每日定时巡检与 Web 可视化派单审阅；
   - **全仓库模块级 Intent 收口**：全量 `verified` 与 `locked` 模块（经轻量 `RFC-006` 授权后重锁）补齐设计意图与反面测试说明。
3. **结转技术债**：`TD-002`（`briefing_engine/briefing.py` 拆层）与 `TD-005`（`tracking_tier` / `risk_traits` 及稳定后的扩展表契约收口至 `contracts/`）按需在 3.0 触及对应区域时顺手清理。

## 2. V3.0 阶段定义与验收公理（Owner 拍板）

V3.0 正式转向 **「周期级非标情报 + 逻辑业务版图 + 产业链瓶颈推演与可视化」**，不急于做复杂的高噪天级分析，而是采用 **“以 2017–2026 整个 AI 超级周期为历史试验场（AI Cycle Lab）倒逼架构”** 的测试驱动路线：

1. **北极星验收目标**：在严格 PoT 历史回放中，系统须能够在 2023-03 GPT-4 发布后（及 2023-05 财报拐点前后）有机推导出「投资 AI 硬件 → 算力龙头（英伟达）与内存厂（美光等）」，同时在 2018 矿难、2020 过早信号、2022 内存去库底部前等反例检查点保持克制、不被假信号误导。
2. **硬验收标准 — 匿名脱敏盲测**：为根除大模型预训练权重“偷看历史答案”的假阳性漏洞，核心历史检查点必须通过**实体名、产品名与年份脱敏的盲测**，验证结论确由「一句话原子事实 → 产业链物理瓶颈传导 → 公司逻辑业务单元纯度 → PoT 周期财务位置」四跳结构推导得出，而非背诵历史记忆。
3. **首批 12+3 正反对照试验池**：
   - 复用库内已有（2015 起）：`GOOGL`、`MSFT`、`MU`、`ORCL`、`KLAC`、`ETN`、`FIX`（7 家）；
   - 新增补拉美股正反对照：`NVDA`、`AMD`、`TSM`、`AVGO`、`INTC`（5 家）；
   - 无 Ticker / 未上市情报对象：`OpenAI`、`Anthropic`、`SK Hynix`（3 个）。
4. **严格边界隔离**：历史试验场运行于独立隔离目录/沙箱，复用 `virtual_clock` 严格 `filing_date <= as_of` 只读视图，严禁污染生产 `04_owner_notes/` 与 `logic_vcs.sqlite`。
