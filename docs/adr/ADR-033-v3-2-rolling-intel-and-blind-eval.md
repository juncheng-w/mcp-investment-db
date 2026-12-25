# ADR-033：V3.2 非标情报滚动动量引擎、非硅谷结构化信源、匿名盲测与 `intel_daily` 定时接入

- **状态**：`Accepted`
- **日期**：2026-12-25
- **关联规划**：[RFC-008](../rfcs/RFC-008-v3-2-rolling-momentum-sources-and-blind-eval.md)、[ADR-031](ADR-031-v2-closeout-and-v3-cycle-lab.md)
- **是否涉及 `locked` 锁区或新增第三方依赖**：**否（零锁区改动、零第三方依赖）**。

## 1. 背景
V3.1.3 已证明时代中性分类与开放逃生舱在 `2020-03` / `2021-11` / `2024-06` 三个闭卷月的基础泛化能力，但距全周期回测与 2026 实盘日更仍缺五块拼图：单月截面无趋势记忆、信源偏科技媒体、闭卷暴露 4 项工程瑕疵（低通胀高波文案、跨源同金额漏并、`headwind_fade` 未过删说明测试、反垄断→逻辑芯片溢出缺口）、缺少可复用实体+年份双向匿名盲测器，以及尚未接入实盘每日管线。

## 2. 决策内容
1. **缺陷清零与 LLM 边界枚举隔离（Slice 1，`2f94c24`）**：
   - LLM Prompt 改用直觉枚举 `adverse_headwind`，由 `extractor.py` 确定性翻译为内部枚举 `headwind_fade` 落库（拒收模型直出 `headwind_fade`）；
   - `EXOGENOUS_SPILLOVER_RULES["antitrust_platform_regulation"]` 补齐 `compute_logic_silicon: 0.30`；
   - 拆出 `modules/intel_hub/clustering.py`（全簇源互斥、全簇 7 天跨度、非投资者主语 + ±5% 规范化百万美元金额去重，排除估值数字与多词 VC 误并）；
   - `macro_bridge.py` 拆分 `inflation_vol` / `market_panic` / 并发文案并加 `120d` 新鲜度守卫及锚定 `cur[0]` 的 `-150d..-84d` 基期窗口；
   - 拆出 `schema_v32.py`，新增 `rolling_wind_state` 与 `emerging_theme_registry`（`seen_months_json` 幂等追踪、别名唯一校验、`promoted_track_slug` 校验）。
2. **严格因果三档 EWMA 滚动动量（Slice 2，`bf5c71e`）**：
   - 新建 `modules/intel_hub/rolling.py`（349L）：正常月（`>=2` 事件 `alpha=0.65`）、稀疏单事件月（`alpha_sparse=0.30`）、零覆盖缺口月（`raw=NULL`, `coverage_gap=1`, 纯衰减 `gap_decay=0.45`）；未完月按 `elapsed_ratio` 自适应缩放（含缺口衰减）；强制维持 `ewma_net = round(ewma_tw - 0.70 * ewma_hw, 1)` 与 3 月滚动 `rolling_sources_3m` / Grade-A 宽幅逆风记忆；`as_of_date < end_month` 硬拒。
3. **非硅谷免月费结构化信源（Slice 3，`3a59ee1`）**：
   - 新增 `adapters/sec_form_d.py`（EFTS 定向行业检索 → `primary_doc.xml` 命名空间无关解析，过滤地产/小额基金，强制合法 `@` `SEC_USER_AGENT` 与 429/5xx 重试）和 `adapters/openalex.py`（`authorships.institutions.type:company` + 摘要重建 + AST 级硬禁 `cited_by_count`）。
4. **实体+年份双向匿名盲测器（Slice 4，`504792a`）**：
   - 新增 `modules/intel_hub/blind_eval.py`：单遍最长优先替换（短全大写 Ticker 大小写敏感、链式后缀剥离），闰年 `2088` 沙箱隔离保留 7 天聚类，`_BlindPromptLlmWrapper` 仅对动态 `Window:`/`published_at` 转 `Year_T0-MM-DD`（保护 hex `item_id` 与静态分类表零误报），检出残留即抛 `BlindEvalLeakError`，并报告非循环 `residual_proper_noun_rate` 与平均秩 Spearman。
5. **实盘日更接入 `daily_patrol` 第 4 步（Slice 5）**：
   - 新增 L1 隔离的 `modules/intel_hub/daily.py`（`rolling_start_ym` 从库内最早事实月续算防 `>3` 月连涨截断、异常路径脱敏、7 天包含口径、零 `pending` 跳过提取）；
   - 注册进 `modules/pipelines/{registry,runner,history}.py` 与 `modules/web_console/pipelines_api.py`，作为 `daily_patrol` 第 4 步每日 06:30 自动串行执行（单步异常不中断前三步）。

## 3. 实测验收证据
- **连续 8 个月滚动验真（`2022-09..2023-04`，`intel_hub_v32.sqlite`）**：`software_ai_analytics` 在 2022 熊市末回落至 `+8.4*` 后于 `2023-01..03` 连续抬升至 **`+53.9 → +48.9`（Tier `A`, Streak `+2`）**；`cloud_network_infra` 由 `-25.8` 转正至 `+17.0`（`C`）；`monetary_banking_macro` 由 `-49.0` 缓和至 `-7.8*`。
- **新信源闭卷实测（`2024-09`，`intel_hub_v32_sources.sqlite`）**：`sec_form_d`（3 条）+ `openalex`（10 条）零幻觉/零冲突抽出 7 条硬信号，将 `biotech_life_sciences` 推至 **`S (+71.4, src=2)`**（NEJM Phase 3 临床 + Form D/A 融资），并捕获 Nokia/Thales 硅光激光器突破。
- **`2024-06` 实盘双向匿名盲测**：脱敏 `164` 条、遮蔽 `1,592` 实体（**0 泄露**，残留专有名词率 **`2.56%`**），**Top-5 重合 `5/5`**、Top-3 重合 `2/3`、Spearman **`0.7455`**、`wind_slug` 一致率 **`92.11%`**、方向 **`84.21%`**、范围 **`81.58%`**。
- **`intel_daily` 实盘冷启动冒烟**：`status=ok`，`8/8` 信源全通，抓取 `122` 条、抽出 `50` 条事实、0 错误，成本 **¥0.58**，落盘 `data/03_curated_kb/intel_hub.sqlite` 且零触碰 `04_owner_notes/`。
