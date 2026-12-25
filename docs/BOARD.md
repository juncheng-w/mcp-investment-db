# 3.0 动态执行看板（BOARD.md）

> **定位**：极薄“活状态机”（体积上限 `< 12 KB`）。只保留**当前活跃聚焦、未清技术债与待复核黄灯决策**；V2.0 全部已完结切片与历史决策已归档至 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)，已生效架构决策见 [DECISIONS.md](../DECISIONS.md)。

---

## 1. Current Focus（当前聚焦 — V3.0 启动）

- **Last Verified Baseline**：`v2.4.0`（**V2.0 正式结档**，`ADR-031`；生产库 `31/31` 实体、`133` 条活跃预期、`71` 条上游边 `drifted=0`、`macro_ingestor` `16/16` 全绿、`event_bridge` 35 条影响记录、`pipelines` 6 条管线 + 每日 `06:30` 自动巡检与前端「管线中心」稳定运行）
- **Current Phase**：**V3.0 — 周期级非标情报 + 公司逻辑业务版图 + 产业链瓶颈推演（以 2017–2026 AI 周期历史试验场驱动）**
- **Active RFC**：`无`（[RFC-010](rfcs/RFC-010-v3-3-ai-cycle-causal-graph-and-blind-reasoning.md) 已结项 `Completed`，零锁区改动、零第三方依赖，`ADR-035`；下一步规划 `RFC-011` 统一时间体系与任务时间表）
- **Active Branch**：`feat/rfc-010-v3-3-cycle-reasoner`（收尾合入 `main`）

---

## 2. Active Slices（V3.x 演进切片队列）

| Slice | 任务目标 | 状态 | 允许触碰范围 | 反偷懒红线 | 关联 Commit |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `3.3` | 填装 2017–2026 AI 周期物理瓶颈图谱包 + 12+3 双时态逻辑业务版图 + 8 检查点隔离情报底座 + `cycle_reasoner` 四跳推理与双轨盲测 + 前端只读视图（[RFC-010](rfcs/RFC-010-v3-3-ai-cycle-causal-graph-and-blind-reasoning.md), `ADR-035`） | `DONE` | `modules/cycle_reasoner/`, `scripts/gates/isolation.py`, `modules/web_console/{history_api.py,static/js/views/history_blind_tab.js}`, `data/_cycle_lab/` | 零锁区零依赖；禁硬编码年份/公司名；禁未来 `revenue_share` 泄露；0-LLM 基线 `restraint 3/3` / `leak=0` / `Spearman=1.0` | `8b6ae64`..`eba9583` |
| `3.4` | 周期级可视化复盘舱（共享时间轴三舱联动：周/月线 K 线或估值曲线 + PoT 主/次因子主导色带 + 甘特图与生命周期） | `TODO` | `modules/web_console/` + 共享投影底座 | 严禁叠压视觉过载；主次因子必须记录 PoT；引第三方图表库前须经 Owner 批准 | — |

> 状态枚举：`TODO` / `IN_PROGRESS` / `IN_REVIEW` / `DONE` / `BLOCKED`

---

## 3. Session Handoff Notes（新对话接力备忘）

- **刚刚完成了什么**：
  - 完成 **[RFC-010](rfcs/RFC-010-v3-3-ai-cycle-causal-graph-and-blind-reasoning.md) / V3.3（`ADR-035`）**：补采 `data/_cycle_lab/intel_hub_v33.sqlite`（`1,686` 原始 / `508` 原子事实，7 个缺口月全 `6/6 ok, errs=0, rejected=0`）；落地 L1 `modules/cycle_reasoner/`（16 节点 17 边无公司名 DAG + 12+3 严格 PoT 业务版图 + 四跳确定性引擎 + 综合器 + 双向匿名盲测器 + 前端只读视图）；全部 9 项独立红队问题已修复，并移除盲目 `wind_slug` 广播。
  - 0-LLM 实盘双轨评估（`cycle_eval_20261225_142303`）：`prod_data_untouched=True`、`leak_count=0`、`restraint_passed=3/3`、`avg_top5_overlap=4.38/5`、`avg_spearman=1.0`、`2024-Q2` 命中 `MU`、`2025-Q1` 唯一触发 `contested_stress`（`AVGO`/`NVDA`/`MU`）。
  - *历史已结档切片（V2.0–V3.2+、`3.3-pre`）已归档至 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)。*
- **下一步入口**：
  1. 确认是否打 `v3.3.0` Tag 并推送 `main` 与 Tags 至 `origin` 异地备份；
  2. 起草 **`RFC-011`**：统一全系统时间契约与颗粒度 + 扩展 `daily_patrol` 为单并发积压/预约任务时间表（首单自动补跑 `cycle_reasoner eval-8cp --with-ai`）；随后推进 **`3.4`** 周期级可视化复盘舱。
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
| `TD-009` | `modules/core_store/`, `modules/qualitative_curator/{llm_client,failover}.py` | 单免费 Key 与 503 慢重试：当前 `.env` 仅支持单个 `GOOGLE_FREE_API_KEY`，冷却表按 `(provider, model)` 键记录，无法挂载第二个免费 Key 轮询抗真 `429`；且遇 Google 服务端 `HTTP 503` 时每节点默认重试 3 次 + 120s 读超时，切链极慢（无异构 `deepseek` 跨提供商快速兜底） | Low | 后续单开小 RFC 解锁 `core_store` 支持 `GOOGLE_FREE_API_KEYS` 多 Key 轮询，并优化 `503`/超时快速切链（缩短重试预算、`auditor`/`curator` 链评估跨厂商兜底） |

---

## 5. In-Flight Decisions Log（待复核黄灯决策）

> 规则见 [INTENT.md](../INTENT.md) 第 3 节；Owner 验收确认后移入 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)。

| 日期 | 来源 | 决策点 | 选了什么（及理由） | 放弃的备选 | 状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| *(当前无待复核项)* | — | — | — | — | — |
