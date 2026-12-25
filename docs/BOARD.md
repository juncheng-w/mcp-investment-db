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
| `3.1` | 搭建独立 L1 盲审情报底座 `modules/intel_hub/`（V3.1.3 去泄露与时代中性重构完成，已冻结 `eb10632`）：清空全部测试集泄露词并加静态拦截单测；切换 13 个时代中性底层赛道 + 6 类外生雷达 + `emerging_unclassified` 开放逃生舱；在 `data/_cycle_lab/intel_hub_v313.sqlite` 对从未看过的 **`2020-03` / `2021-11` / `2024-06`** 完成严格闭卷 OOS 盲测 | `DONE` | `modules/intel_hub/`, `scripts/gates/isolation.py`, `ARCHITECTURE.md`, `docs/BOARD.md`, `data/_cycle_lab/` | 零原题泄露、去 2026 后视镜分类、冻结后禁改 Prompt、严守 L1 盲审与零生产污染 | `eb10632` |
| `3.2` | 完善时间序列与信源生态（连续多月滑动窗口 + EWMA 动量衰减、修复 `macro_bridge` 低通胀高波动文案、跨源同融资轮微调去重、`headwind_fade` 重命名、补接 `sec_form_d` / `openalex` 与匿名脱敏防泄露编译器、2026 实盘日更接入） | `TODO` | `modules/intel_hub/`, `modules/pipelines/` | 同一套管线覆盖历史与实盘；防泄露硬门禁 | — |
| `3.3` | 产业链无公司名物理瓶颈图谱 + 公司分时点「逻辑业务版图」（财报分部硬轨 + 原子事实软轨）+ 8 检查点原名/匿名双轨盲测 | `TODO` | 新独立模块 + 实验沙箱 | 瓶颈图谱禁硬编码公司名；强制匿名脱敏盲测过关 | — |
| `3.4` | 周期级可视化复盘舱（共享时间轴三舱联动：周/月线 K 线或估值曲线 + PoT 主/次因子主导色带 + 甘特图与生命周期） | `TODO` | `modules/web_console/` + 共享投影底座 | 严禁叠压视觉过载；主次因子必须记录 PoT；引第三方图表库前须经 Owner 批准 | — |

> 状态枚举：`TODO` / `IN_PROGRESS` / `IN_REVIEW` / `DONE` / `BLOCKED`

---

## 3. Session Handoff Notes（新对话接力备忘）

- **刚刚完成了什么**：
  - 完成 **`V3.1.3` 去泄露重构与闭卷 OOS 盲测（分支 `feat/v3.1-intel-hub`，接续 `5f0449f` / `680833a` / `ed13c62`，冻结代码提交 `eb10632`）**：
    - **彻底清除样本泄露**：从 `_build_system_prompt()` 与 `_HIGH_SIGNAL_KEEP_RE` 移除全部历史测试窗口的真实公司/法案/国家/事件名与年份，改用纯抽象买方第一性原理与虚构占位符，并新增 `test_prompt_and_prefilter_have_zero_test_set_leakage` 静态防复发单测；
    - **时代中性分类 + 开放逃生舱**：移除 `generative_ai_models` / `ai_silicon_hardware` / `data_center_power` / `metaverse_vr` 等 2026 后视镜赛道，改为 13 个时代中性底层赛道 + 6 类外生雷达（`financial_markets_regulation`），新增 `entity_layer="emerging"` / `emerging_theme_tag` 逃生舱并在报告独立展示「未映射涌现信号」表；
    - **冻结后三窗口严格闭卷 OOS 盲测**（`eb10632` 提交后再抓 `492` 条全新原始语料至 `intel_hub_v313.sqlite`，共抽取 `140` 条事实，门禁拦下 `1` 幻觉 ID + `1` 非法枚举，全程零改代码/Prompt）：
      - `2020-03`（`50` 事实，`oos_2020-03.md`）：自动涌现 `coronavirus_lockdown` / `global_pandemic_shock`；`venture_capital_cycle` **`Risk-Alert (-6.6)`**（Sequoia 黑天鹅 / SoftBank `$41B`）；L0 PoT 捕获 `VIX 53.5 / NDX -10.5%` 与 `10Y -122bps` 紧急降息；`enterprise_cybersecurity` **`A (+55.6)`**（无提示词泄露仍正确将 Windows/Weibo 安全事件判为需求利好）；
      - `2021-11`（`49` 事实，`oos_2021-11.md`）：`software_ai_analytics` **`S (+68.7, VC=84)`** 映射零利率泡沫顶部；`venture_capital_cycle` **`C [1-src] (+44.3)`**（Paradigm `$2.5B`）；L0 PoT 预警 `Core PCE 4.12% / VIX 27.2`；`enterprise_cybersecurity` **`A (+63.3)`**（GoDaddy/Vestas 入侵正确判 `+`）；
      - `2024-06`（`41` 事实，`oos_2024-06.md`）：无预设“数据中心电力”仍自然跑出 `energy_power_utilities` **`A (+51.2)`**（EnerVenue `$515M` / FERC 1920）、`biotech_life_sciences` **`B (+49.2)`**（Tempus AI / Gilead 100% HIV）、`memory_storage_foundry` **`B [Contested] (+43.7)`**（SK `$74.6B` / Micron GDDR7 / BIS）、`antitrust_platform_regulation` **`Risk-Alert (-38.6)`**。
    - **诚实记录闭卷暴露的 4 项瑕疵（留归 V3.2）**：① `macro_bridge` 在 `Core PCE 1.82%` + `VIX 53.5`（`2020-03`）下仍写出 `"inflation & volatility"` 文案；② `2021-11` 跨源各漏并 1 对（`Podium $201M`、`XM Cyber $700M`）；③ `2020-03` 疫情冲击拆成 2 个 `Early` 标签；④ `2024-06` DOJ 调查 Nvidia 未传导至 `compute_logic_silicon`（未在反垄断白名单内）。
- **下一步入口**：
  1. 请 Owner 审阅三份闭卷盲测报告（`oos_{2020-03,2021-11,2024-06}.md`）并确认是否将 `feat/v3.1-intel-hub` 合并回 `main`（及推送 `origin`）；
  2. 启动 **`3.2`**：连续多月滑动窗口 + EWMA 动量衰减、修复上述 `macro_bridge` 文案与跨源微漏并、重命名 `headwind_fade`、补接 `sec_form_d` / `openalex` 与匿名脱敏盲测编译器。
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
