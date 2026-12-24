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
| `3.1` | 搭建独立 L1 盲审情报底座 `modules/intel_hub/`（V3.1.2 深度校准完成）：6 路免月费真实历史+实盘适配器 + 只读 L0 宏观 PoT 桥（`macro_bridge.py`）+ 两层分离（14 赛道 / 6 外生雷达 + 白名单传导 `0.65/0.30`）+ 锚点事件聚类去重（`+10%/+20%` 封顶）+ 买方基本面极性与 `impact_scope` + 对称 TW/HW（`scale=5.8`）+ 分级门控与双条件 `Risk-Alert`，实盘验真 `2017-12` / `2022-09` / `2023-03` | `DONE` | `modules/intel_hub/`, `scripts/gates/isolation.py`, `ARCHITECTURE.md`, `docs/BOARD.md`, `data/_cycle_lab/` | 零人工编造历史、严守 L1 盲审、`privacy_scope="public"`、硬剔 `micro_noise`、100% 账实相符 | *(本轮提交)* |
| `3.2` | 完善时间序列与信源生态（连续多月滑动窗口 + EWMA 动量衰减、补齐 `sec_form_d` / `openalex` 等适配器、匿名脱敏防泄露编译器、`headwind_fade` 重命名与 2026 实盘日更接入） | `TODO` | `modules/intel_hub/`, `modules/pipelines/` | 同一套管线覆盖历史与实盘；防泄露硬门禁 | — |
| `3.3` | 产业链无公司名物理瓶颈图谱 + 公司分时点「逻辑业务版图」（财报分部硬轨 + 原子事实软轨）+ 8 检查点原名/匿名双轨盲测 | `TODO` | 新独立模块 + 实验沙箱 | 瓶颈图谱禁硬编码公司名；强制匿名脱敏盲测过关 | — |
| `3.4` | 周期级可视化复盘舱（共享时间轴三舱联动：周/月线 K 线或估值曲线 + PoT 主/次因子主导色带 + 甘特图与生命周期） | `TODO` | `modules/web_console/` + 共享投影底座 | 严禁叠压视觉过载；主次因子必须记录 PoT；引第三方图表库前须经 Owner 批准 | — |

> 状态枚举：`TODO` / `IN_PROGRESS` / `IN_REVIEW` / `DONE` / `BLOCKED`

---

## 3. Session Handoff Notes（新对话接力备忘）

- **刚刚完成了什么**：
  - 完成 **`3.1` 体系的 `V3.1.2` 二轮红队深度校准（分支 `feat/v3.1-intel-hub`，接续 `5f0449f` / `680833a`）**：
    - **事件级锚点聚类去重 + 播客过滤**：预过滤拦截 `/podcast/` 等音频/视频页；LLM 产出规范 `event_key`，`rater.py` 先按 `(direction, event_key)` 折叠，再以**锚点非传递 7 天跨源语义合并**（禁同源误并、排除实体自触发），多源仅加 `+10%/+20%` 封顶置信加成；
    - **买方基本面极性 + 监管拆分与白名单传导**：`EXOGENOUS_RADARS` 拆为 6 类，硬编码 `EXOGENOUS_SPILLOVER_RULES`（直接 `0.65` / 间接 `0.30` / 未列阻断）；明确安全事件=需求利好、SVB 托底=中性、币价暴涨/拍卖=背景中性、未成年人社媒法=消费互联利空；
    - **对称 TW/HW + 分级门控 + 双条件 `Risk-Alert`**：`impact_scope` 区分 `ecosystem_wide`/`localized_or_isolated`（HW 系数 `1.0/0.45`），`headwind_alert` 尺度放宽至 `scale=5.8`；`S/A/B` 须 `unique_dir_events >= 3` 且 `DirSrc >= 2`，`1-src` 封顶 `C/Watch` 且单 B 源禁触发 `Risk-Alert`；强顺风高逆风标 `[Contested]`；
    - **只读 L0 宏观 PoT 桥（`macro_bridge.py`）**：以 `?mode=ro` 读取 `macro_series.sqlite`（严格 `obs_date <= end` 且 `vintage_date <= end`），零 LLM 成本根治 `2022-09` 宏观盲区。
    - **独立红队审查修复 4 项实质问题**：修复传递合并误吞 `Adept $350M` / `NVIDIA L4` / `Synergy Research`、修复 `top_facts[:6]` 静默截断（保底逆风条+显式省略计数）、补强单 B 源 `Risk-Alert` 门禁、补齐 `privacy_scope="public"` / 极性 / 幻觉 / 负向去重单测。
  - **三窗口重抽重评验真（481 原始 → 138 精选事实，0 锁区修改，生产指纹 `7542a42f...c98` 完全一致）**：
    - `2017-12`：`cloud_enterprise_it` **`A (+63.4)`**（Hyperscale / K8s / Tomahawk 3 / L0 金发姑娘）、`fintech_payments` **`Unrated (+8.9)`**、币价波动归入中性背景、`financial_crypto_enforcement` **`Risk-Alert (-32.3)`**；
    - `2022-09`：`monetary_banking_macro` **`Risk-Alert (-49.0, HW 70.0)`**（L0 PoT `10Y +95bps`, `real +114bps`, `PCE 4.91%`, `VIX 31.6`）、`cloud_enterprise_it` 由 `S +75.0` 回落 **`Watch (+15.2)`**、`cybersecurity` **`A (+57.0, HW 0.0)`**（IHG 利好，无伊朗/AB2273 污染）、`ai_silicon_hardware` **`B (+40.6)`**；
    - `2023-03`：**`generative_ai_models` 升至 `S (+80.2, TW 85.9 / HW 8.2, 10/1/2)`**（`ChatGPT Plugins ×3` / `GPT-4` / `API` / `Adept $350M` / `Bard PaLM` / 意大利封禁 `×2 [local]`），领先第二名 `autonomous_ev` (`C +27.2`) 53 分；`Risk-Alert` 仅剩 `fintech_payments` 与 `export_controls_geopolitics`。
- **下一步入口**：
  1. 请 Owner 审阅 V3.1.2 三份新版报告并确认是否将 `feat/v3.1-intel-hub` 合并回 `main`（及推送 `origin`）；
  2. 启动 **`3.2`**：连续多月滑动窗口 + EWMA 动量衰减、重命名 `headwind_fade`、`macro_bridge` 过期守卫、补接 `sec_form_d` / `openalex` 与匿名脱敏盲测编译器。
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
