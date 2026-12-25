# 2.0 看板历史归档（BOARD_ARCHIVE.md）

> 本文件保存已完结里程碑（V2.0 全周期 `v2.0.x` – `v2.4.0`）的历史切片记录、已清理技术债与已确认的施工中黄灯决策，供审计与回溯使用；日常接手只需阅读极薄活看板 [BOARD.md](BOARD.md)。

---

## 1. 已完结切片历史（V2.0 全周期：`v2.0.x` – `v2.4.0` 正式结档）

| Slice | 任务目标 | 状态 | 关联 Commit |
| :--- | :--- | :--- | :--- |
| `M2.0-S1` | 搭建 2.0 文档骨架、影响面映射表与 `scripts/verify.py` 自动门禁 | `DONE` | `7db9437` |
| `M2.0-S2` | 落地 Git 提交规范与三道自动 Hook（`git_guard.py` / `auto_commit.py` / `.githooks/`） | `DONE` | `ad61be0` |
| `RFC-001-Design` | 完成 Git-like 逻辑版本管理宽设计（含 `ClockProtocol` & `filing_date` 接缝） | `DONE` | `7db9437` |
| `RFC-002-Design` | 完成虚拟时钟（回拨/前拨/沙箱）与未来不确定性（`logic_claims`）宽设计 | `DONE` | `7db9437` |
| `RFC-003-Design` | 完成模块化前端拆解与「双态时空逻辑图」可视化 MVP 宽设计 | `DONE` | `7db9437` |
| `RFC-004-Design` | 完成轻量 LLM 路由降本宽设计（Free Tier 双 Key 隔离 + Helium + Decisions 概率门控） | `DONE` | `8022bb9` |
| `RFC-004-S1..S4` | 落地 `google_free` 隔离与降级链、Helium/Free 记账、Decisions 门控，实盘清空 132 条积压并重锁 `core_store`（`ADR-025`） | `DONE` | `8022bb9`..`2c6354d` |
| `RFC-001-S1..S5` | 落地 `modules/logic_vcs/` 6 表不可变版本库、PoT 上下文、创世导入、原子桥接、5 个 MCP 工具、红队修复与门禁升级（`v2.1.0` / `ADR-026`） | `DONE` | `7a17b98`..`5a60647` |
| `RFC-005-Design` | 完成 `mcp_server` 咽喉拆包宽设计（`tools.py` + `owner_notes.py`，目标 `v2.1.1`） | `DONE` | `13656c3` |
| `RFC-005-S1..S3` | 拆包 `owner_notes/`（6 文件）与 `tools/`（9 文件 + `ToolGroup` 注册表），加固 L1 相对导入门禁，清债 `TD-001`/`TD-003`（`v2.1.1` / `ADR-027`） | `DONE` | `328e92d`..`72ec2c9` |
| `RFC-002-S1..S5` | 落地 `modules/virtual_clock/`、`logic_claims`/`claim_event_impacts`、`tick.py`、3 个 `clock_tools`、红队加固与门禁升级（`v2.2.0` / `ADR-028`） | `DONE` | `bb2ec04`..`253dcb8` |
| `RFC-003-S1..S4` | 落地 `modules/web_console/`、只读 Horizon API、原生 SVG 时空逻辑图 MVP、红队加固与门禁升级，清债 `TD-004`（`v2.3.0` / `ADR-029`） | `DONE` | `0bc43dc`..`2310af1` |
| `GOV-ADR-030` | 确立 L2 共享底座 + 双轨分治架构（`ADR-030`）、`INTENT.md` 7 原则、新增 `dev_inspect.py` 与 L2 AST 门禁 | `DONE` | `7fa161d`..`1eca188` |
| `2A-Pilot & Rules` | 三态生命周期（`standing`/`guardrail`/`forecast`）、`claim_rules` PoT 评估器、实体详情工作台、Horizon 渐进染色与防叠字、规则评估修复（`GOOGL`/`Theme` 双样板） | `DONE` | `4a925e5`..`6536205` |
| `RFC-006` | 全仓库 `verified` 与 `locked` 模块 `README.md` 统一补齐设计意图与反面测试（已完结并恢复锁区） | `DONE` | `c831a1f`..`8e79b00` |
| `2A-Migration & Distiller` | 新增 `modules/logic_distiller/`（PoT 试算 + `expected_verdict_now` 对账 + 0 成本 `apply`），完成全库 `31/31` 实体（133 活跃预期）迁入三态生命周期 | `DONE` | `a308ecd`..`b8fa09f` |
| `2C-Drift` | 新增 `drift_review.py` 漂移廉价分诊与一键对齐闭环，全库 `71` 条上游边 `drifted` 由 `38` 清零至 `0` | `DONE` | `3f1fb41` |
| `Macro-S1/S2` | 新增零月费可插拔 L0 `modules/macro_ingestor/`（5 适配器 + 双时态 `macro_series.sqlite` + Win11 `eia_v2` 推送脚本），全库 `16/16` `[OK]` 并接通 7 条生产规则 | `DONE` | `844222b`..`a2d6fe5` |
| `Event-Bridge & Prompt` | 新增 `event_bridge.py` 闭环落库 35 条真实 `claim_event_impacts` 激活 8 条规则，并沉淀 [PROMPT_ENGINEERING.md](PROMPT_ENGINEERING.md) 规范 | `DONE` | `5ee36b0`..`dd28473` |
| `Filing-Backfill` | 新增 `filing_extractor.py` 对本地 SEC 原文做 0-Token 切片 + 逐字引文/数值绑定/防倒灌回填 | `DONE` | `8dbac2e` |
| `Pipelines-Center` | 新增共享 L2 `modules/pipelines/`（6 条标准管线）、切换 `06:30` 每日定时巡检至 `daily_patrol` 并落地前端「管线中心」标签页（V2.0 收官基线 `v2.4.0` / `ADR-031`） | `DONE` | `d0ac95b` |
| `3.0-S1` | 搭建隔离 `2017–2026 AI Cycle Lab` 实验目录与步进脚本，补拉 5 家对照标的至 2015–2026 底稿（`ADR-031`） | `DONE` | `dd35729` |
| `RFC-007` | 临时解锁 `metrics_engine` 修复比较期覆写 `filing_date` 滞后并已重锁（`ADR-032`） | `DONE` | `b46f915` |
| `3.1` | 落地独立 L1 盲审情报底座 `modules/intel_hub/`（V3.1.3 去泄露重构与闭卷 OOS 盲测冻结） | `DONE` | `eb10632` |
| `3.2` | `RFC-008`：瑕疵清零、`clustering.py`、三档因果 EWMA 滚动引擎、`sec_form_d`/`openalex`、双向匿名盲测与 `intel_daily` 并入每日 06:30（`ADR-033`） | `DONE` | `2f94c24`..`b59e7b2` |
| `3.2+` | 历史与情报库前端控制台（`web_console` 第 5 顶层视图 `history`，覆盖实盘/实验情报、Cycle Lab、Macro、Blind Eval 与安全写操作） | `DONE` | `e238d14` |
| `3.3-pre` | `RFC-009`：三正交轴认识论本体（`causal_ontology`）、16 宏观序列重标注、`macro_bridge` 分轨与物理瓶颈 DAG 骨架（`v3.2.1` / `ADR-034`） | `DONE` | `2ffa6ff` |

---

## 2. 已清理技术债

| Debt ID | 模块 / 路径 | 清理摘要 | 完工日期 / 版本 |
| :--- | :--- | :--- | :--- |
| `TD-001` | `modules/mcp_server/tools.py` (2110L) | `RFC-005` 拆分为 9 文件 `tools/` + `ToolGroup` 注册表 | 2026-12-21 / `v2.1.1` |
| `TD-003` | `modules/mcp_server/owner_notes.py` (1326L) | `RFC-005` 拆分为 6 文件 `owner_notes/` | 2026-12-21 / `v2.1.1` |
| `TD-004` | `modules/mcp_server/web_ui.py` (1300+L) | `RFC-003` 迁至 `modules/web_console/`，仅留 33L 兼容薄壳 | 2026-12-21 / `v2.3.0` |
| `TD-006` | `SPEC.md` 局部文案滞后 | `RFC-001-S5` 同步 6 大主原型与零月费 SEC + Yahoo 口径 | 2026-12-21 / `v2.1.0` |

---

## 3. 已确认施工中决策记录

| 日期 | 来源 | 决策点 | 选了什么（及理由） | 放弃的备选 | 状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 2026-12-21 | `v2.3.0` (`db7b72e`) | 时空图依赖连线排版 | 依赖弧线独立使用左侧 gutter 通道避让时间刻度（防叠成“鱼骨”） | 保持锚定在首日期刻度下 | `已确认` |
| 2026-12-21 | `v2.3.0` (`9f35bdb`) | 前端静态资源防缓存 | `static_server.py` 自动追加内容哈希 `?v=<hash>` + `Cache-Control: no-store`（防 ES Module 代理缓存） | 仅靠 `no-cache` 响应头 | `已确认` |
| 2026-12-21 | `v2.3.0` (`9cddab6`) | `genesis_import` 展示语义 | 底层库诚实保留 `genesis_import` + `is_backfilled=1`，前端拆分为 `基线导入` 与 `历史快照` | 修改底层枚举或前端统称创世导入 | `已确认` |
| 2026-12-21 | `Owner 访谈` | 人工直改 vs AI 代理写入 | Owner 前端点击保存 = 隐式确认直写 `logic_vcs` 版本链；AI 代理仍强制走 `propose → 确认 → commit` | 前后端一律强制二段式弹窗确认 | `已确认` |
| 2026-12-21 | `Owner 访谈` | 结构化数据 vs Markdown 分工 | 结构化数据为 SSOT（供量化与程序读取），Markdown 退居长文本叙述载体；前端拼装高可读可编辑二级页 | 继续把关键量化字段写死在 Markdown 中 | `已确认` |
