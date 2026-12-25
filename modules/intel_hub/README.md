# `modules/intel_hub/` — L1 盲审可插拔非标情报底座与滚动动量引擎（V3.2）

## 设计意图与反面测试（Intent）
- **为什么存在**：用**同一套自动化采集与清洗管线**支持 `2017–2026` 历史日期回溯与 `2026+` 实盘日更（`intel_daily` 作为 `daily_patrol` 第 4 步每日 06:30 自动运行），将一手媒体/法规/SEC Form D/OpenAlex 企业前沿论文降噪为可溯源的双时态原子事实，并输出**13 个时代中性底层赛道**、**6 类外生雷达**、**开放式 `emerging_unclassified` 逃生舱**与**严格因果三档 EWMA 滚动动量**。
- **核心取舍与不变量**：
  - **零测试集泄露（`PROMPT_ENGINEERING.md` 铁律六）**：Prompt 与预过滤正则严禁包含具体历史测试案例；单测静态拦截泄露词。
  - **LLM 边界枚举隔离（铁律一）**：Prompt 使用直觉枚举 `adverse_headwind`，由 `extractor.py` 确定性翻译为内部枚举 `headwind_fade` 落库。
  - **L1 盲审隔离（`ADR-011`）**：严禁读取 `04_owner_notes/`，严禁导入 `logic_vcs` / `web_console` / `mcp_server`；LLM 强制 `privacy_scope="public"`；`macro_bridge.py` 只读 `?mode=ro`（含 `120d` 新鲜度与 `-150d..-84d` 基期守卫）。
  - **去重与零未来函数**：`clustering.py` 执行全簇源互斥 + 7 天跨度 + 非传递锚点合并（含非投资者主语 + ±5% 规范化交易金额去重）；`openalex.py` AST 级硬禁 `cited_by_count`；`rolling.py` 严格单向因果（正常 `0.65` / 稀疏 `0.30` / 缺口纯衰减 `0.45` 且 `raw=NULL`），实盘按 `elapsed_ratio` 防月初断崖且从库内最早事实月续算防连涨计数被截断。
  - **双向匿名盲测（`blind_eval.py`）**：实体/Ticker 最长优先脱敏 + 闰年安全相对纪元平移（`2088-MM-DD` / Prompt 内 `Year_T0-MM-DD`），检出残留即抛 `BlindEvalLeakError` 并诚实输出 `residual_proper_noun_rate`。

## CLI 速查
```bash
# 采集 / 抽取 / 单窗口评级（8 路免月费信源）
python3 -m modules.intel_hub fetch --mode lab --db-path data/_cycle_lab/intel_hub_v32.sqlite --start 2024-09-01 --end 2024-09-30
python3 -m modules.intel_hub extract --mode lab --db-path data/_cycle_lab/intel_hub_v32.sqlite --start 2024-09-01 --end 2024-09-30 --apply
python3 -m modules.intel_hub rate --mode lab --db-path data/_cycle_lab/intel_hub_v32.sqlite --start 2024-09-01 --end 2024-09-30 --save

# 连续多月因果 EWMA 滚动动量
python3 -m modules.intel_hub rate-series --mode lab --db-path data/_cycle_lab/intel_hub_v32.sqlite --start-month 2022-09 --end-month 2023-04 --save --out-md data/_cycle_lab/intel_reports/rolling_2022-09_2023-04.md

# 实体+年份双向匿名盲测
python3 -m modules.intel_hub blind-eval --mode lab --db-path data/_cycle_lab/intel_hub_v313.sqlite --start 2024-06-01 --end 2024-06-30

# 新兴主题逃生舱归并台账
python3 -m modules.intel_hub emerging-list --mode lab --db-path data/_cycle_lab/intel_hub_v32.sqlite
python3 -m modules.intel_hub emerging-alias --mode lab --canonical <canon> --alias <alias>
python3 -m modules.intel_hub emerging-status --mode lab --canonical <canon> --status promoted --promoted-track-slug <slug>

# 实盘每日管线（已纳入 daily_patrol 第 4 步，每日 06:30 自动运行）
python3 -m modules.pipelines run intel_daily
```
