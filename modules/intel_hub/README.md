# `modules/intel_hub/` — L1 盲审可插拔非标情报底座与两层正交评级器（V3.1.2）

## 设计意图与反面测试（Intent）
- **为什么存在**：用**同一套自动化采集与清洗管线**支持 `2017–2026` 历史日期回溯与 `2026+` 实盘日更，把复杂一手信息降噪为可溯源的一句话双时态原子事实，并将**可投资产业赛道（14）**与**外生宏观/政策/资本雷达（6）**彻底分离，输出**正交三栏透明评级（`Tailwind` / `Headwind Alert` / `Net Index`）**供人类 Owner 判断。
- **核心取舍与不变量**：
  - **L1 盲审隔离（`ADR-011`）**：严禁读取 `04_owner_notes/`，严禁导入 `mcp_server` / `logic_vcs` / `web_console`；LLM 强制走 `privacy_scope="public"`（默认 `extractor` 档）。`macro_bridge.py` 仅以只读 URI（`?mode=ro`）读取 L0 `macro_series.sqlite`（严格 PoT `obs_date <= end` 且 `vintage_date <= end`）。
  - **事件级聚类去重 + 封顶置信加成**：先按 `(direction, event_key)` 与 7 天跨源语义相似度折叠同事件（`×N` 仅作 `+10%/+20%` 封顶加成，禁止线性叠加）。
  - **买方基本面极性 + 外生白名单传导**：`EXOGENOUS_SPILLOVER_RULES` 硬阻断跨界误传导（直接 `0.65` / 间接 `0.30`）；`impact_scope` 区分 `ecosystem_wide` 与 `localized_or_isolated`；对称放宽 `headwind_alert` 饱和尺度（`scale=5.8`）。
  - **分级门控 + 双条件 `Risk-Alert`**：`S/A/B` 须满足 `unique_dir_events >= 3` 且 `DirSrc >= 2`；单源或仅 2 条事件封顶 `C`/`Watch` 并标 `[1-src]`；强顺风高逆风主线保留评级并标 `[Contested]`。
- **反面测试（写成这样就偏了）**：人工编造历史新闻、跨媒体重复报道线性叠加 HW、把安全事件/救市托底/二级币价暴涨判错方向、把无关赛道塞进监管传导、用 `0.0` 混淆“强利空”与“无覆盖”。

## 6 路 built-in 免月费适配器 + L0 宏观 PoT 桥
`hn_algolia`、`techcrunch_wp`、`siliconangle_wp`、`semiengineering_wp`、`servethehome_wp`、`federal_register` + `manual_drop`，外加只读 `macro_bridge`（`rates.ust_10y`、`rates.ust_real_10y`、`macro.us_core_pce_yoy`、`index.vix`、`index.ndx`）。

## CLI 速查
```bash
python3 -m modules.intel_hub fetch --mode lab --start 2023-03-01 --end 2023-03-31 --reset-lab-db
python3 -m modules.intel_hub extract --mode lab --start 2023-03-01 --end 2023-03-31 --tier extractor --reset-lab-extractions
python3 -m modules.intel_hub apply --mode lab --report runs/intel_extract_<ts>/report.json
python3 -m modules.intel_hub rate --mode lab --start 2023-03-01 --end 2023-03-31 --save --out-md data/_cycle_lab/intel_reports/2023-03.md
```
