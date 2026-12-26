# 3.0 动态执行看板（BOARD.md）

> **定位**：极薄“活状态机”（体积上限 `< 12 KB`）。只保留**当前活跃聚焦、未清技术债与待复核黄灯决策**；V2.0 全部已完结切片与历史决策已归档至 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)，已生效架构决策见 [DECISIONS.md](../DECISIONS.md)。

---

## 1. Current Focus（当前聚焦 — V3.0 启动）

- **Last Verified Baseline**：`v3.6.0`（V2.0 `v2.4.0` 与 V3.5 `v3.5.0` 稳定运行；V3.6 完成 `RFC-015` 模块化声明式活卡片 `modules/live_cards/`、18 条天气站序列扩容、私有路由骨牌撞击、MCP 4 工具、前端 `#cards` 与 K 线叠加，23 套件全绿）
- **Current Phase**：**V3.6 — 声明式活卡片（Live Cards）与实盘哨兵闭环（首批两张实弹卡片已上线值守）**
- **Active RFC**：`无`（[RFC-015](rfcs/RFC-015-live-cards-and-market-pulse.md) 已结项 `Completed`，零锁区零依赖，`ADR-040`）
- **Active Branch**：`main`

---

## 2. Active Slices（V3.x 演进切片队列）

| Slice | 任务目标 | 状态 | 允许触碰范围 | 反偷懒红线 | 关联 Commit |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `3.3` | 填装 2017–2026 AI 周期物理瓶颈图谱 + 12+3 PoT 版图 + `cycle_reasoner` 四跳推理与双轨盲测（[RFC-010](rfcs/RFC-010-v3-3-ai-cycle-causal-graph-and-blind-reasoning.md), `ADR-035`） | `DONE` | `modules/cycle_reasoner/`, `modules/web_console/` | 0-LLM 基线 `restraint 3/3` / `leak=0` / `Spearman=1.0` | `8b6ae64`..`eba9583` |
| `RFC-011` | L0 三轴时间与粒度契约 + L2 单并发 SQLite 任务时间表 + 15m `systemd` 心跳 + `cycle_eval_8cp` 接入 + 前端「任务时间表」页签（[RFC-011](rfcs/RFC-011-unified-time-contract-and-task-scheduler.md), `ADR-036`） | `DONE` | `modules/causal_ontology/`, `modules/pipelines/`, `modules/web_console/`, `deploy/` | 零锁区零依赖；全局 `scheduler.lock`；`503/429` 自动退避 | `12ec21a`..`6433f29` |
| `3.4` | 周期级三舱同轴复盘舱 + 四大认知视角深链接路由（[RFC-012](rfcs/RFC-012-v3-4-cycle-cockpit-and-shared-timeline.md), `ADR-037`） | `DONE` | `modules/cycle_cockpit/`, `modules/web_console/`, `scripts/gates/isolation.py` | 零锁区零外网 CDN；Lab/Live 双模式隔离；21 套件 / 322 单测 PASS | `6a4f84f`..`24e8661` |
| `RFC-013` | 复盘舱升级离线 `KLineCharts v9.8.12` 原生多窗格 + 0px SVG 对齐 + 外部 Overlay/均线契约（[RFC-013](rfcs/RFC-013-v3-4-klinecharts-multi-pane-and-overlays.md), `ADR-038`） | `DONE` | `modules/cycle_cockpit/`, `modules/web_console/` | 零锁区零外网 CDN、删除旧库；21 套件 / 325 单测 PASS | `0c56c96`..`a566147` |
| `RFC-014-S1` | 盲测正名 + `--independent-blind` 无基线锚定 LLM 真盲测与实跑（[RFC-014](rfcs/RFC-014-v3-5-eval-honesty-and-prod-forward-ledger.md)） | `DONE` | `modules/cycle_reasoner/`, `modules/intel_hub/`, `modules/pipelines/`, `modules/web_console/` | 0-LLM 8/8 零回归；实测 `restraint 1/3`, `tier_agree 0.8085`, `leak=0` | `8301276` |
| `RFC-014-S2` | 填装溯源契约 Schema `2.0.0` + `audit.py` 轻量消融（`full`/`no_hindsight`/`filing_only`） | `DONE` | `modules/causal_ontology/`, `modules/cycle_reasoner/` | 11 条 `10-K/20-F` 核验引用、20/31 推断；pre-`2.0.0` 已删 | `b2807c8` |
| `RFC-014-S3` | 生产实盘通用前向预测台账（`L2 modules/forward_ledger/` + MCP/Web 只读面板双轨接入） | `DONE` | `modules/forward_ledger/`, `modules/logic_vcs/claims_validation.py`, `modules/mcp_server/`, `modules/web_console/`, `scripts/gates/` | 零锁区零改 `contracts/`；修 `milestones_json` 丢失 bug | `8b3b0a3` |
| `RFC-014-S4` | 删旧、异脑红队审查（`2148bf7f`）、诚实校准文档与 `ADR-039` 归档 | `DONE` | `docs/`, `ARCHITECTURE.md`, `ROADMAP.md`, `DECISIONS.md` | 1 HIGH / 6 MED / 低权已全修；22 套件 PASS、重启验活 | `008bd23`..`abd7c53` |
| `RFC-015-S1` | 天气站 18 条跨资产/ETF 序列扩容与同步 + `live_cards` 核心/AST 求值/市场脉搏/隔离门禁（[RFC-015](rfcs/RFC-015-live-cards-and-market-pulse.md)） | `DONE` | `modules/macro_ingestor/`, `modules/live_cards/`, `scripts/gates/` | 18/18 实库同步；零 `eval`；缺值报 `unverified` | `5a0f7fc` |
| `RFC-015-S2` | `domino_matcher` 私有骨牌撞击 + 4 步价格-叙事归因 + `pipelines` 接入 `live_cards_refresh` | `DONE` | `modules/live_cards/`, `modules/pipelines/` | `privacy_scope="private"`；双字段对账；`runner.py` 797L | `f883a89` |
| `RFC-015-S3` | MCP 4 工具（`live_cards_tools.py`）+ `LiveCardsOverlayProvider`（Lab 硬隔离） | `DONE` | `modules/mcp_server/`, `modules/live_cards/`, `modules/cycle_cockpit/` | 两段式 `propose→confirm→commit`；Lab 返回空 | `aac3f25` |
| `RFC-015-S4` | 前端 `#cards` 视图、`cards_api.py` + 两张真实样板卡片挂载与 AI 骨牌实弹验真 | `DONE` | `modules/web_console/` | `api.py` 490L；HTML 全转义；实测命中 `17/60` 零幻觉 | `5b63050` |
| `RFC-015-S5` | 异脑红队审查（`4b2a8b3e`）全量修复 + 文档与 `ADR-040` 归档 + `v3.6.0` 上线 | `DONE` | `modules/live_cards/`, `modules/web_console/`, `docs/` | 3 HIGH / 7 MED / 关键 LOW 已修；23 套件全绿、重启验活 | *HEAD* |

> 状态枚举：`TODO` / `IN_PROGRESS` / `IN_REVIEW` / `DONE` / `BLOCKED`

---

## 3. Session Handoff Notes（新对话接力备忘）

- **刚刚完成了什么**：
  - 完成 **[RFC-015](rfcs/RFC-015-live-cards-and-market-pulse.md) / V3.6.0（`ADR-040`）**：① `macro_ingestor/catalog.json` 新增并同步 18 条 `market` 域天气站序列（总计 34 条）；② 落地 `L2 modules/live_cards/`（5 积木 + 纯 AST 白名单 + 快照回滚 + 市场脉搏 + 私有路由骨牌撞击器 + 4 步归因）；③ 接入 `pipelines`（`live_cards_refresh`）、`mcp_server`（4 工具两段式挂载）、`cycle_cockpit`（`LiveCardsOverlayProvider` 仅 Live 模式）与前端 `#cards` 视图；④ 实弹挂载《一月做空计划》（`jan_2027_short_playbook`）与《AI 形式化验证 → 网安骨牌链》（`ai_formal_verification_cybersec_chain`，AI 骨牌命中 `17/60` 条真实事实、`0` 幻觉、`0` 极性冲突，骨牌 1–3 `confirmed`）；⑤ 完成独立红队审查（`4b2a8b3e`）全部 3 HIGH（URL `_sanitize` 误损、跨卡回滚前缀碰撞、过期 `base_revision` 覆写）+ 7 MED（异步 AI 刷新、`sha256` 确定性 Inbox ID、`checked_fact_ids` 去重缓存、结构化买卖词/投影校验、`selected_ids` 过滤、K 线指数深链接、`overlay` 注释校准）+ LOW（`0.0` 排序、量比阈值一致、symlink 检查、CLI 路径边界）修复。
  - 完成 **[RFC-014](rfcs/RFC-014-v3-5-eval-honesty-and-prod-forward-ledger.md) / V3.5.0（`ADR-039`）**。
  - *历史已结档切片（V2.0–V3.2+、`3.3-pre`）已归档至 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)。*
- **下一步入口**：
  1. 浏览器强刷访问 `#cards` 体验两张实弹活卡片（赶在 `2027-01-05` JOLTS + ANT 解禁与 `01-08` 非农前值守），并用外部 AI 调用 `get_live_cards(include_market_pulse=true)` 实战复盘；
  2. 将 `live_cards_refresh` 挂入每日 `06:30` 定时计划（可选开 `with_ai=true` 自动盯骨牌）；
  3. 决定是否将 `main` 与 `v3.6.0` Tag 推送至 `origin`；
  4. 后续按需规划：World Info 动态卡片上下文注入（`ROADMAP.md` Next #2）或 `TD-007`（`emerging` 闭环）。
- **明确提醒**：
  - `TSM` 为台湾 FPI（`20-F`），仅含 `8` 条年度 XBRL（`2018-04-19..2025-04-17`，无季度 XBRL）；`AVGO` 因 2018 年迁册主体变更，财报自 `2018-06-14` 起；`INTC` 早期（2017–2020）`CapEx/Dep` 异常偏高（`33x–71x`），`3.0-S3` 读取时须保留数据注释与防畸值逻辑。
  - V2.0 生产实盘（`harness-mcp`、`daily_patrol`、`04_owner_notes/`、`logic_vcs.sqlite`）完全未动，保持独立稳定运行。

---

## 4. Open Tech Debt（V2.0 结转未清技术债台账）

| Debt ID | 模块 / 路径 | 问题描述 | 风险等级 | 计划清理时机 |
| :--- | :--- | :--- | :--- | :--- |
| `TD-002` | `modules/briefing_engine/briefing.py` (1734L) | 单文件过大，混合数据组装、Prompt 构建、Map-Reduce 与渲染 | Medium | 触及简报 3.0 改造前先拆层 |
| `TD-005` | `tracking_tier` / `risk_traits` 契约散落 | `ALLOWED_TRACKING_TIERS` 定义在 `delta_monitor/policy.py`，`RISK_TRAIT_GUIDANCE` 定义在 `qualitative_curator/locale.py`，尚未收口到 `contracts/` 单一事实源 | Medium | 契约集中收口 RFC 时统一迁入 `contracts/` |
| `TD-006` | `causal_ontology/vocab.py` 与 `macro_ingestor/catalog.json` / `logic_vcs/rules.py` 暂未入 `contracts/` | 按 `RFC-009` 零锁区原则暂置于模块内；且 `rater`/`rolling` 的 `epistemic_filter="world_only"` 暂禁 `save=True`（如需同时落库 `all` 与 `world_only`，后续再扩 SQLite 主键） | Low | V3.3 8 检查点稳定后与 `TD-005` 统一经锁区 RFC 收口至 `contracts/` |
| `TD-007` | `modules/intel_hub/{rater,rolling,schema,schema_v32,daily}.py` | `emerging` 蓄水池闭环断裂：`rolling.py` 调 `rate_window(..., save=False)` 致历史重算不登记 `emerging_theme_registry`（`v32.sqlite` 3 条 `quantum_computing`、台账 0 行）；`promoted` 仅允许挂靠旧 13 桶且被 `rater.py`/`extractor.py` 忽略（假转正）；`_summarize_emerging_candidates` 未复用 `clustering.py`（转载虚增跨源数）；`rolling_wind_state` 硬限不含 `emerging`；`daily.py` `report.json` 仅出 `emerging_count`（`summary.md` 有表） | Medium | 下次触及 `intel_hub` 小修或实盘出现 `emerging` 信号前补齐闭环 |
| `TD-008` | `modules/intel_hub/{extractor,adapters/{openalex,sec_form_d}}.py` | 粗粒度 13 桶稀释子风口 + 上游词表偏见：实库 `v32.sqlite` 中 Stable Diffusion/ChatGPT/GPT-4 并入 `software_ai_analytics`、核聚变点火并入 `energy_power_utilities`、后量子密码并入 `enterprise_cybersecurity`；`2020-03` 自由标签拆成双词难达跨源门槛；`openalex`/`sec_form_d` 预筛词表偏已知领域 | Low | 后续 `intel_hub` RFC：保留 13 桶坐标并评估正交 `sub_theme_tag` 30d/90d 去重跨源 Burst 检测与宽采样入口 |
| `TD-009` | `modules/core_store/`, `modules/qualitative_curator/failover.py` | 单免费 Key 池：当前 `.env` 仅支持单个 `GOOGLE_FREE_API_KEY`（高峰 `503` 已由 `RFC-011` 调度器 `waiting_retry` 退避自然吸收，不再急改付费混用链） | Low | 仅当持续撞到真 `429` 日额度瓶颈时，单开小 RFC 解锁 `core_store` 支持 `GOOGLE_FREE_API_KEYS` 轮询 |

---

## 5. In-Flight Decisions Log（待复核黄灯决策）

> 规则见 [INTENT.md](../INTENT.md) 第 3 节；Owner 验收确认后移入 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)。

| 日期 | 来源 | 决策点 | 选了什么（及理由） | 放弃的备选 | 状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| *(当前无待复核项)* | — | — | — | — | — |
