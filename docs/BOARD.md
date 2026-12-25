# 3.0 动态执行看板（BOARD.md）

> **定位**：极薄“活状态机”（体积上限 `< 12 KB`）。只保留**当前活跃聚焦、未清技术债与待复核黄灯决策**；V2.0 全部已完结切片与历史决策已归档至 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)，已生效架构决策见 [DECISIONS.md](../DECISIONS.md)。

---

## 1. Current Focus（当前聚焦 — V3.0 启动）

- **Last Verified Baseline**：`v2.4.0`（**V2.0 正式结档**，`ADR-031`；生产库 `31/31` 实体、`133` 条活跃预期、`71` 条上游边 `drifted=0`、`macro_ingestor` `16/16` 全绿、`event_bridge` 35 条影响记录、`pipelines` 6 条管线 + 每日 `06:30` 自动巡检与前端「管线中心」稳定运行）
- **Current Phase**：**V3.0 — 周期级非标情报 + 公司逻辑业务版图 + 产业链瓶颈推演（以 2017–2026 AI 周期历史试验场驱动）**
- **Active RFC**：`无`（[RFC-008](rfcs/RFC-008-v3-2-rolling-momentum-sources-and-blind-eval.md) 已全量落地 `Implemented`，零锁区改动、零第三方依赖，`ADR-033`）
- **Active Branch**：`main`（`feat/rfc-008-intel-v3-2` 收尾合入）

---

## 2. Active Slices（V3.x 演进切片队列）

| Slice | 任务目标 | 状态 | 允许触碰范围 | 反偷懒红线 | 关联 Commit |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `3.0-S1` | 搭建隔离的 `2017–2026 AI Cycle Lab` 实验目录与步进脚本，并用现有 L0 管线补拉 5 家对照标的（`NVDA / AMD / TSM / AVGO / INTC`）至 2015–2026 财报与行情底稿（复用已有 7 家：`GOOGL / MSFT / MU / ORCL / KLAC / ETN / FIX`） | `DONE` | `modules/cycle_lab/`, `scripts/gates/isolation.py`, `data/_cycle_lab/` | 严禁污染生产库与笔记区；严禁修改 6 个 `locked` 模块 | `dd35729` |
| `RFC-007` | 经 Owner 批准临时解锁 `metrics_engine` 修复比较期覆写 `filing_date` 滞后 1–2 年问题并解耦分部成本匹配（已恢复锁定，`ADR-032`） | `DONE` | `modules/metrics_engine/xbrl_parser.py`, `tests/test_metrics_engine.py` | 保留最新重述数值、`0` 数值回归、独立审查过关 | `b46f915` |
| `3.1` | 搭建独立 L1 盲审情报底座 `modules/intel_hub/`（V3.1.3 去泄露与时代中性重构完成，已冻结 `eb10632`）：清空全部测试集泄露词并加静态拦截单测；切换 13 个时代中性底层赛道 + 6 类外生雷达 + `emerging_unclassified` 开放逃生舱；在 `data/_cycle_lab/intel_hub_v313.sqlite` 对从未看过的 **`2020-03` / `2021-11` / `2024-06`** 完成严格闭卷 OOS 盲测 | `DONE` | `modules/intel_hub/`, `scripts/gates/isolation.py`, `ARCHITECTURE.md`, `docs/BOARD.md`, `data/_cycle_lab/` | 零原题泄露、去 2026 后视镜分类、冻结后禁改 Prompt、严守 L1 盲审与零生产污染 | `eb10632` |
| `3.2` | 完善时间序列与信源生态（RFC-008：瑕疵清零、`adverse_headwind` 边界枚举、`clustering.py`、`emerging_theme_registry`、三档因果 EWMA 滚动引擎、`sec_form_d`/`openalex`、双向匿名盲测器、`intel_daily` 并入每日 06:30 定时） | `DONE` | `modules/intel_hub/`, `modules/pipelines/`, `modules/web_console/pipelines_api.py`, `deploy/harness-tracker.service` | 零锁区零依赖；严守 L1 盲审、零案例泄露与零未来引用 | `2f94c24`..`b59e7b2` |
| `3.2+` | **历史与情报库前端控制台**（`web_console` 第 5 顶层视图 `history`：实盘/实验情报库滚动热力矩阵 + 事实/丢弃审阅 + `emerging_theme_registry` 管理 + 手工入库/按月异步补采；Cycle Lab 2017–2026 PoT 财报与股价切片；Macro 双时态序列浏览；Blind Eval 盲测对比报告） | `DONE` | `modules/intel_hub/{console_service,console_ops}.py`, `modules/cycle_lab/console_service.py`, `modules/macro_ingestor/console_service.py`, `modules/web_console/history_api.py`, `modules/web_console/api.py`, `modules/web_console/static/**` | 零锁区零依赖零直连 SQL；GET 纯 `?mode=ro`；白名单防穿越/符号链接；零绝对路径泄露；前端防 XSS 与竞态 | `e238d14` |
| `3.3-pre` | **三正交轴认识论本体契约与 V3.3 因果图谱骨架**（[RFC-009](rfcs/RFC-009-epistemic-ontology-and-causal-graph-skeleton.md)：`causal_ontology`、`macro_ingestor` 16 序列重标注 + 前端徽章、`macro_bridge` `world`/`market` 拆轨与 `world_only`、物理瓶颈 DAG 3 道硬门禁 + PoT 公司业务版图、`ADR-034`） | `DONE` | `modules/causal_ontology/`, `modules/macro_ingestor/`, `modules/intel_hub/{macro_bridge,rater,rolling}.py`, `scripts/gates/isolation.py`, `history_cycle_macro_tab.js` | 零锁区零依赖；禁 `stat_world` 特判；物理节点仅允许 `world` 且无公司名 | 本分支收尾 |
| `3.3` | 填装 2017–2026 AI 周期物理瓶颈图谱包 + 公司分时点「逻辑业务版图」（财报分部硬轨 + 原子事实软轨）+ 8 检查点原名/匿名双轨盲测（基于 `RFC-009` 骨架） | `TODO` | 数据包 + `causal_ontology` 扩展 + 实验沙箱 | 瓶颈图谱禁硬编码公司名；强制匿名脱敏盲测过关 | — |
| `3.4` | 周期级可视化复盘舱（共享时间轴三舱联动：周/月线 K 线或估值曲线 + PoT 主/次因子主导色带 + 甘特图与生命周期） | `TODO` | `modules/web_console/` + 共享投影底座 | 严禁叠压视觉过载；主次因子必须记录 PoT；引第三方图表库前须经 Owner 批准 | — |

> 状态枚举：`TODO` / `IN_PROGRESS` / `IN_REVIEW` / `DONE` / `BLOCKED`

---

## 3. Session Handoff Notes（新对话接力备忘）

- **刚刚完成了什么**：
  - 完成 **[RFC-008](rfcs/RFC-008-v3-2-rolling-momentum-sources-and-blind-eval.md) / V3.2 全 5 个切片并已纳入 `ADR-033`**：
    - **Slice 1 (`2f94c24`)**：`adverse_headwind` → `headwind_fade` 边界枚举翻译、`antitrust_platform_regulation` 补 `compute_logic_silicon: 0.30`、拆出 `clustering.py`（全簇互斥/7d/±5% 交易金额去重）与 `schema_v32.py`（`rolling_wind_state` + `emerging_theme_registry` 幂等 `seen_months_json`）、`macro_bridge.py` 拆分恐慌/并发文案 + `120d` 新鲜度 + `-150d..-84d` 基期守卫；0-LLM 重评确认 `2020-03` 文案与 `2021-11` Podium/XM Cyber 合并（`×2`）修复。
    - **Slice 2 (`bf5c71e`)**：落地 `modules/intel_hub/rolling.py`（349L）三档因果 EWMA 滚动引擎，**连续 8 个月实跑（`2022-09..2023-04`，`rolling_2022-09_2023-04.md`）**：`software_ai_analytics` 自 `+8.4*` 拐点抬升至 **`+53.9 → +48.9`（`A`, Streak `+2`）**、`cloud_network_infra` 由 `-25.8` 转正至 `+17.0`（`C`）、`monetary_banking_macro` 由 `-49.0` 缓和至 `-7.8*`。
    - **Slice 3 (`3a59ee1`)**：新增 `sec_form_d`（EFTS + 命名空间无关 XML + `@` UA 校验 + 429/5xx 重试）与 `openalex`（企业机构过滤 + AST 级硬禁 `cited_by_count`）；全新闭卷月 **`2024-09`**（`v32_sources_2024-09.md`）零错误抽出 7/13 条硬信号，将 `biotech_life_sciences` 推至 **`S (+71.4, src=2)`**（NEJM Phase 3 + Form D/A），`2021-11` OpenAlex 偶发一次 HTTP 429（已如实记错未崩溃）。
    - **Slice 4 (`504792a`)**：新增 `blind_eval.py`（闰年 `2088` 隔离沙箱 + 动态 Prompt 日期掩码保护 hex `item_id` + `BlindEvalLeakError` 硬拦）；**`2024-06` 实盘盲测**（`164` 条、`1,592` 实体、0 泄露、残留专有名词率 **`2.56%`**）实现 **Top-5 重合 `5/5`**、Top-3 重合 `2/3`、Spearman **`0.7455`**、`wind_slug` **`92.11%`**、方向 **`84.21%`**、范围 **`81.58%`**。
    - **Slice 5 (`7bccc85`) + 数据质量修复 (`b59e7b2`)**：新增 L1 隔离 `daily.py`（最早事实月续算防截断连涨、异常路径脱敏、7 天包含口径、零 `pending` 跳过抽取），接入 `daily_patrol` 第 4 步（每日 06:30）；修复 Form D 实缴门槛、OpenAlex 学术灌水过滤与 `mailto` 脱敏、`blind_eval` 专名残留（`2.56% → 1.95%`）。
  - **新增「历史与情报库」前端控制台（`web_console` 第 5 视图 `history`）**：新增 `intel_hub/{console_service,console_ops}.py`、`cycle_lab/console_service.py`、`macro_ingestor/console_service.py`、`web_console/history_api.py`（零直连 SQL）与 5 个原生 ES Modules 视图模块；覆盖全部历史库（实盘 + 实验情报库、Cycle Lab 8 检查点 PoT 切片、Macro 双时态序列、Blind Eval 报告），并支持 `emerging` 别名合并/转正/忽略、手工入库与按月异步补采重算。独立红队审查发现 0 HIGH / 6 MED / 6 LOW，已全部修完（`live` 符号链接拦截、内嵌绝对路径脱敏、500 错误脱敏、“全部月份”下拉状态、全子标签防竞态守卫、Macro 时间窗与 `revision_rows` 一致性等）。
- **下一步入口**：
  1. 确认是否打 `v3.2.0` Tag 并推送 `main` 与 Tags 至 `origin` 异地备份；
  2. 启动 **`3.3`**：产业链无公司名物理瓶颈图谱 + 公司分时点「逻辑业务版图」（复用 `blind_eval.py` 脱敏内核做 8 检查点双轨盲测）。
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

---

## 5. In-Flight Decisions Log（待复核黄灯决策）

> 规则见 [INTENT.md](../INTENT.md) 第 3 节；Owner 验收确认后移入 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)。

| 日期 | 来源 | 决策点 | 选了什么（及理由） | 放弃的备选 | 状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| *(当前无待复核项)* | — | — | — | — | — |
