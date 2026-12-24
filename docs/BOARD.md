# 3.0 动态执行看板（BOARD.md）

> **定位**：极薄“活状态机”（体积上限 `< 12 KB`）。只保留**当前活跃聚焦、未清技术债与待复核黄灯决策**；V2.0 全部已完结切片与历史决策已归档至 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)，已生效架构决策见 [DECISIONS.md](../DECISIONS.md)。

---

## 1. Current Focus（当前聚焦 — V3.0 启动）

- **Last Verified Baseline**：`v2.4.0`（**V2.0 正式结档**，`ADR-031`；生产库 `31/31` 实体、`133` 条活跃预期、`71` 条上游边 `drifted=0`、`macro_ingestor` `16/16` 全绿、`event_bridge` 35 条影响记录、`pipelines` 6 条管线 + 每日 `06:30` 自动巡检与前端「管线中心」稳定运行）
- **Current Phase**：**V3.0 — 周期级非标情报 + 公司逻辑业务版图 + 产业链瓶颈推演（以 2017–2026 AI 周期历史试验场驱动）**
- **Active RFC**：`无`（V3.1 纯新增 L1 独立模块 `modules/intel_hub/`，零锁区改动、零第三方依赖）
- **Active Branch**：`feat/v3.1-intel-hub`

---

## 2. Active Slices（V3.x 演进切片队列）

| Slice | 任务目标 | 状态 | 允许触碰范围 | 反偷懒红线 | 关联 Commit |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `3.0-S1` | 搭建隔离的 `2017–2026 AI Cycle Lab` 实验目录与步进脚本，并用现有 L0 管线补拉 5 家对照标的（`NVDA / AMD / TSM / AVGO / INTC`）至 2015–2026 财报与行情底稿（复用已有 7 家：`GOOGL / MSFT / MU / ORCL / KLAC / ETN / FIX`） | `DONE` | `modules/cycle_lab/`, `scripts/gates/isolation.py`, `data/_cycle_lab/` | 严禁污染生产库与笔记区；严禁修改 6 个 `locked` 模块 | `dd35729` |
| `RFC-007` | 经 Owner 批准临时解锁 `metrics_engine` 修复比较期覆写 `filing_date` 滞后 1–2 年问题并解耦分部成本匹配（已恢复锁定，`ADR-032`） | `DONE` | `modules/metrics_engine/xbrl_parser.py`, `tests/test_metrics_engine.py` | 保留最新重述数值、`0` 数值回归、独立审查过关 | `b46f915` |
| `3.1` | 搭建独立 L1 盲审情报底座 `modules/intel_hub/`：4 路已实测免月费真实历史+实盘适配器（HN Algolia / TechCrunch 全文 / SemiEng+ServeTheHome 全文 / Federal Register + 人工投喂）+ 遵守 `PROMPT_ENGINEERING.md` 的两段式一句话原子事实清洗器 + 候选创投风向透明五维评级器（只评级不替人拍板），实盘验真 `2017-12` / `2022-09` / `2023-03` 三个真实历史窗口 | `DONE` | `modules/intel_hub/`, `scripts/gates/isolation.py`, `ARCHITECTURE.md`, `docs/BOARD.md`, `data/_cycle_lab/` | 零人工编造历史、严守 L1 盲审（禁读 `04_owner_notes/` 与 `logic_vcs`）、`privacy_scope="public"`、双字段对账拦截极性矛盾、只给透明评级不替人拍板 | *(本轮提交)* |
| `3.2` | 完善新闻源生态（补齐 `sec_form_d` / `openalex` 等适配器、匿名脱敏防泄露编译器、多月度回放与 2026 实盘日更接入） | `TODO` | `modules/intel_hub/`, `modules/pipelines/` | 同一套管线覆盖历史与实盘；防泄露硬门禁 | — |
| `3.3` | 产业链无公司名物理瓶颈图谱 + 公司分时点「逻辑业务版图」（财报分部硬轨 + 原子事实软轨）+ 8 检查点原名/匿名双轨盲测 | `TODO` | 新独立模块 + 实验沙箱 | 瓶颈图谱禁硬编码公司名；强制匿名脱敏盲测过关 | — |
| `3.4` | 周期级可视化复盘舱（共享时间轴三舱联动：周/月线 K 线或估值曲线 + PoT 主/次因子主导色带 + 甘特图与生命周期） | `TODO` | `modules/web_console/` + 共享投影底座 | 严禁叠压视觉过载；主次因子必须记录 PoT；引第三方图表库前须经 Owner 批准 | — |

> 状态枚举：`TODO` / `IN_PROGRESS` / `IN_REVIEW` / `DONE` / `BLOCKED`

---

## 3. Session Handoff Notes（新对话接力备忘）

- **刚刚完成了什么**：
  - 完成 **`3.1`（L1 盲审情报底座 `modules/intel_hub/` + 透明五维风向评级器，分支 `feat/v3.1-intel-hub`）**：新增 5 路免月费真实历史+实盘适配器（`hn_algolia` / `techcrunch_wp` / `semiengineering_wp` / `servethehome_wp` / `federal_register` + `manual_drop`），严守 `PROMPT_ENGINEERING.md` 与 `ADR-011`（`privacy_scope="public"`、SSOT 动态枚举、默认 `--dry-run`、双字段极性对账、1 次 `repair` 补漏重试、系统元数据覆盖），独立只读红队审查挑出的 6 项问题（日期切片截断、静默丢批、`neutral` 虚高加分、`top_facts` 去重、`Notice` 降级、`supply_policy` 极性）已全部修复。
  - **三窗口真实历史验真（总花费 `¥0.00`，100% `google_free:gemini-3.5-flash-lite`，生产指纹零变动）**：
    - `2017-12`：`59` 条原子事实，`cloud_enterprise_it` **`S · 78.8`**，`crypto_blockchain` 与 `metaverse_vr` 被反信号压回 `Watch`，`generative_ai_models` 为 `0` 条；
    - `2022-09`：`86` 条原子事实，全场无 `S`/`A`（最高 `B · 48.8`），`generative_ai_models` 首次在低位萌芽（Whisper / Make-A-Video / DreamFusion）；
    - `2023-03`：`101` 条原子事实（升级门禁后新补批 **0 幻觉 / 0 枚举错误 / 0 极性冲突 / 0 遗漏**），**`generative_ai_models` 跃升 `#1 · A · 63.4`**（覆盖 ChatGPT API/Plugins、Copilot X、Adept $350M、Firefly、Llama.cpp、暂停 AI 公开信及 FDIC 接管 SVB）。报告见 `data/_cycle_lab/intel_reports/{2017-12,2022-09,2023-03}.md`。
- **下一步入口**：
  1. 请 Owner 审阅 3 份真实历史评级榜并确认合并 `feat/v3.1-intel-hub` 回 `main`；
  2. 启动 **`3.2`**：补齐 `hn_algolia` 高热度 `search` 端点防超级大周（如 GPT-4 周）漏召回、接入 `sec_form_d` / `openalex`、构建匿名脱敏防泄露编译器并对接 2026 实盘日更。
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
