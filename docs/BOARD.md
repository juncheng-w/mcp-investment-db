# 3.0 动态执行看板（BOARD.md）

> **定位**：极薄“活状态机”（体积上限 `< 12 KB`）。只保留**当前活跃聚焦、未清技术债与待复核黄灯决策**；V2.0 全部已完结切片与历史决策已归档至 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)，已生效架构决策见 [DECISIONS.md](../DECISIONS.md)。

---

## 1. Current Focus（当前聚焦 — V3.0 启动）

- **Last Verified Baseline**：`v3.5.0`（V2.0 基线 `v2.4.0` 稳定运行；V3.5 完成 `RFC-014` 盲测口径诚实化、溯源 Schema `2.0.0`、轻量消融与生产实盘通用前向台账 `modules/forward_ledger/`，22 套件 / 334+ 单测全绿）
- **Current Phase**：**V3.5 — 盲测口径诚实化与生产实盘前向预测台账（待 Owner 确认首批实盘前向 claim 概率与证伪线）**
- **Active RFC**：`无`（[RFC-014](rfcs/RFC-014-v3-5-eval-honesty-and-prod-forward-ledger.md) 已结项 `Completed`，零锁区零依赖，`ADR-039`）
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
| `RFC-014-S4` | 删旧、异脑红队审查（`2148bf7f`）、诚实校准文档与 `ADR-039` 归档 | `DONE` | `docs/`, `ARCHITECTURE.md`, `ROADMAP.md`, `DECISIONS.md` | 1 HIGH / 6 MED / 低权已全修；22 套件 PASS、重启验活 | *HEAD* |

> 状态枚举：`TODO` / `IN_PROGRESS` / `IN_REVIEW` / `DONE` / `BLOCKED`

---

## 3. Session Handoff Notes（新对话接力备忘）

- **刚刚完成了什么**：
  - 完成 **[RFC-014](rfcs/RFC-014-v3-5-eval-honesty-and-prod-forward-ledger.md) / V3.5.0（`ADR-039`）**：① 盲测正名与 `--independent-blind` 无锚定真盲测实跑（`cycle_eval_20261226_024641`：`restraint 1/3`、`avg_tier_agreement 0.8085`、`leak=0`），修复小数年份误报与 `macro_*` `fact_id` 年份泄露；② `causal_ontology` Schema `2.0.0` 必填溯源契约与 3 组轻量消融（`pack_audit_latest`：`20/31` 缺 `revenue_share`、`no_hindsight 0/8`、`filing_only 1/8`、AMD 915d/NVDA 210d 空窗）；③ 落地 `L2 modules/forward_ledger/` 生产通用前向台账 + MCP 两段式工具 + Web `#horizon/ledger` 只读面板（并顺带修复 `claims_validation.py` 二次校验静默丢弃 `milestones_json` 的存量 bug）；④ 完成独立红队审查（`2148bf7f`）全部 HIGH/MED 修复。
  - 完成 **[RFC-013](rfcs/RFC-013-v3-4-klinecharts-multi-pane-and-overlays.md)（`ADR-038`）** 与 **[RFC-012](rfcs/RFC-012-v3-4-cycle-cockpit-and-shared-timeline.md)（`ADR-037`）**。
  - *历史已结档切片（V2.0–V3.2+、`3.3-pre`）已归档至 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)。*
- **下一步入口**：
  1. Owner 审阅首批 3 条生产实盘前向 claim 草案（`MU` / `V` / `ORCL`），拍板概率与证伪线后通过 `propose_forward_claim` → `commit_owner_note_update` 入账；浏览器强刷查看 `#horizon/ledger` 只读面板；
  2. 决定是否将 `main` 与 `v3.5.0` Tag 推送至 `origin`；
  3. 后续按需规划：`TD-007`（`emerging` 闭环）或 **引擎 V2 RFC**（补历史分部硬数据、去事后正则、采用不含 `2024-06` 的干净样本外集）。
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
