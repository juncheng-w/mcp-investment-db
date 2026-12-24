# 3.0 动态执行看板（BOARD.md）

> **定位**：极薄“活状态机”（体积上限 `< 12 KB`）。只保留**当前活跃聚焦、未清技术债与待复核黄灯决策**；V2.0 全部已完结切片与历史决策已归档至 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)，已生效架构决策见 [DECISIONS.md](../DECISIONS.md)。

---

## 1. Current Focus（当前聚焦 — V3.0 启动）

- **Last Verified Baseline**：`v2.4.0`（**V2.0 正式结档**，`ADR-031`；生产库 `31/31` 实体、`133` 条活跃预期、`71` 条上游边 `drifted=0`、`macro_ingestor` `16/16` 全绿、`event_bridge` 35 条影响记录、`pipelines` 6 条管线 + 每日 `06:30` 自动巡检与前端「管线中心」稳定运行）
- **Current Phase**：**V3.0 — 周期级非标情报 + 公司逻辑业务版图 + 产业链瓶颈推演（以 2017–2026 AI 周期历史试验场驱动）**
- **Active RFC**：`待立项`（先以轻量架构/契约对齐起步；触及锁区或引入第三方依赖时仍须先经 RFC 与 Owner 拍板）
- **Active Branch**：`feat/v3-s1-ai-cycle-lab`

---

## 2. Active Slices（V3.0 切片队列）

| Slice | 任务目标 | 状态 | 允许触碰范围 | 反偷懒红线 | 关联 Commit |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `3.0-S1` | 搭建隔离的 `2017–2026 AI Cycle Lab` 实验目录与步进脚本，并用现有 L0 管线补拉 5 家对照标的（`NVDA / AMD / TSM / AVGO / INTC`）至 2015–2026 财报与行情底稿（复用已有 7 家：`GOOGL / MSFT / MU / ORCL / KLAC / ETN / FIX`） | `DONE` | `modules/cycle_lab/`, `scripts/gates/isolation.py`, `data/_cycle_lab/` | 严禁污染生产库与笔记区；严禁修改 6 个 `locked` 模块 | `dd35729` |
| `RFC-007` | 经 Owner 批准临时解锁 `metrics_engine` 修复比较期覆写 `filing_date` 滞后 1–2 年问题并解耦分部成本匹配（已恢复锁定，`ADR-032`） | `DONE` | `modules/metrics_engine/xbrl_parser.py`, `tests/test_metrics_engine.py` | 保留最新重述数值、`0` 数值回归、独立审查过关 | `b46f915` |
| `3.0-S2` | 设计并落地独立非标情报底座（L1 客观情报对象注册表，覆盖 `OpenAI / Anthropic / SK Hynix` 及大宗/技术标准 + 一句话双时态原子事实库 + 产业链物理/供给瓶颈传导图），灌入 2017–2026 分季度里程碑事实包与**匿名脱敏对照集** | `TODO` | 新独立模块（待命名，如 `modules/intel_hub/`）+ 实验目录 | 事实与观点硬切分；严守双时态防未来函数；同源事件聚类去重 + 信源评级 | — |
| `3.0-S3` | 设计并落地公司「逻辑业务版图」（`business_units` + 分时点演化 + 财报分部硬事实轨与原子事实软轨分离），在 8 个历史检查点（`2017-Q4`..`2025-Q1`）跑通**原名 + 实体/年份匿名脱敏双轨盲测**，验证 `2023-04/06` 推出 AI 硬件（算力 + 内存）且躲开 `2018/2022` 反例 | `TODO` | 新独立模块 + 独立实验沙箱 | 强制匿名脱敏盲测过关（杜绝 LLM 背书作弊）；每步推理强制绑定沙箱内 PoT 事实/指标 ID；逻辑业务单元与会计分部解耦映射 | — |
| `3.0-S4` | 升级周期级可视化复盘舱（共享时间轴三舱联动：周/月线 K 线或估值曲线 + 主/次因子主导色带 + 升级版 Horizon 甘特图与生命周期），支持 10 年历史回放并无缝复用至 2026 实盘 | `TODO` | `modules/web_console/` + 共享投影底座 | 严禁把 K 线/甘特图/因子硬叠在一层画布导致视觉过载；主次因子必须记录 PoT（事后不改写历史）；引入离线开源图表库前须先获 Owner 批准 | — |

> 状态枚举：`TODO` / `IN_PROGRESS` / `IN_REVIEW` / `DONE` / `BLOCKED`

---

## 3. Session Handoff Notes（新对话接力备忘）

- **刚刚完成了什么**：
  - 完成 **`3.0-S1`（隔离 `2017–2026 AI Cycle Lab` 底座与 12×8 PoT 审计）**：新增 L0 模块 `modules/cycle_lab/`（`config` / `workspace` / `first_filed` / `stepper` / CLI + 6 项单测），并加入 `scripts/gates/isolation.py` L0 AST 隔离名单；初始化 `/opt/harness/data/_cycle_lab/`（只读播种 7 家既有标的 + 软链 Raw Vault），补拉 `NVDA / AMD / TSM / AVGO / INTC` 全量 SEC + 10y Yahoo 日线（`2016-12-27..2026-12-23`）+ 确定性指标（`prod_data_untouched: true`），跑通 12×8 检查点单调步进 PoT 审计（`leak_violations=0`，报告见 `data/_cycle_lab/audits/s1_pot_audit.md`）。
  - **已完成 `RFC-007`（`b46f915` / `ADR-032`，锁区已恢复全锁定）**：修复 `metrics_engine/xbrl_parser.py` 比较期覆写 `filing_date` 缺陷（独立红队审查拦截并修复 `ORCL` 0.5% 相近季报串表 `$110M` 回归，补齐非 Q4 `fp='FY'` 防遮蔽与分部成本回归单测）；冷备 `.backups/20261224_113000/` 后全量重算 20 家生产标的及 5 家实验室标的：**`948 / 1,065` 行恢复真实首报日、`0` 处数值差异**；同步移除 `cycle_lab/first_filed.py` 中的 `Assets` 锚点使实验室与 `metrics_engine` 严格对齐。
- **下一步入口**：
  1. 启动 **`3.0-S2`**（对齐 `intel_topics` / `intel_facts` / `bottleneck_graph` 契约，并灌入 2017–2026 里程碑事实包与匿名脱敏对照集）；
  2. 确认是否将 `feat/v3-s1-ai-cycle-lab` 合并回 `main`（并按需推送 `v2.4.0` 与 `main` 至 `origin`）。
- **明确提醒**：
  - `TSM` 为台湾 FPI（`20-F`），仅含 `8` 条年度 XBRL（`2018-04-19..2025-04-17`，无季度 XBRL）；`AVGO` 因 2018 年迁册主体变更，财报自 `2018-06-14` 起；`INTC` 早期（2017–2020）`CapEx/Dep` 异常偏高（`33x–71x`），`3.0-S3` 读取时须保留数据注释与防畸值逻辑。
  - V2.0 生产实盘（`harness-mcp`、`daily_patrol`、`04_owner_notes/`、`logic_vcs.sqlite`）完全未动，保持独立稳定运行。

---

## 4. Open Tech Debt（V2.0 结转未清技术债台账）

| Debt ID | 模块 / 路径 | 问题描述 | 风险等级 | 计划清理时机 |
| :--- | :--- | :--- | :--- | :--- |
| `TD-002` | `modules/briefing_engine/briefing.py` (1734L) | 单文件过大，混合数据组装、Prompt 构建、Map-Reduce 与渲染 | Medium | 触及简报 3.0 改造前先拆层 |
| `TD-005` | `tracking_tier` / `risk_traits` 契约散落 | `ALLOWED_TRACKING_TIERS` 定义在 `delta_monitor/policy.py`，`RISK_TRAIT_GUIDANCE` 定义在 `qualitative_curator/locale.py`，尚未收口到 `contracts/` 单一事实源 | Medium | 契约集中收口 RFC 时统一迁入 `contracts/` |

---

## 5. In-Flight Decisions Log（待复核黄灯决策）

> 规则见 [INTENT.md](../INTENT.md) 第 3 节；Owner 验收确认后移入 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)。

| 日期 | 来源 | 决策点 | 选了什么（及理由） | 放弃的备选 | 状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| *(当前无待复核项)* | — | — | — | — | — |
