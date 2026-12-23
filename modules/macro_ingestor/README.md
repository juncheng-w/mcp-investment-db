# 模块说明：macro_ingestor

## 设计意图与反面测试（Intent）
- **为什么存在**：以零月费、可插拔、严格 Point-in-Time 的方式沉淀美国宏观经济、能源库存、信用利差、利率与核心市场指数序列（`data/02_metrics_db/macro_series.sqlite` + `data/01_raw_vault/_macro/`），彻底消除更换或升级数据源时的上层改造成本。
- **核心取舍与不变量**：
  - **L0 纯确定性内核**：零 LLM 调用，严禁导入 `qualitative_curator` / `logic_vcs` / `web_console` 或访问 `04_owner_notes/`。
  - **三层解耦低成本换源**：上层规则与简报只认规范指标名（`canonical_id`）；供应商代码、单位换算与有序降级链集中在 `catalog.json`；每个数据源独立实现极简 `SeriesAdapter` 协议。
  - **双时态只追加（防未来函数）**：`series_observations` 主键为 `(canonical_id, obs_date, vintage_date, source_provider)`，只追加不覆写历史修正值与来源标签；读取端强制过滤 `vintage_date <= as_of_date`。
  - **密钥与资源红线**：严禁打印或落盘 `FRED_API_KEY` / `EIA_API_KEY`（URL 强制脱敏）；全程单并发串行限速、低内存（纯 Python 标准库，复用 `market_ingestor.YahooChartClient`）。
- **反面测试（写成这样就偏了）**：在业务规则或前端里硬编码 `FRED` / `EIA` 序列号、换源时覆写抹除历史来源标签、在 URL 或错误日志里泄漏 `api_key`、跳过 `vintage_date <= as_of` 过滤导致偷看未来修正值。

## 一键命令（在项目根目录执行）

```bash
# 查看所有规范指标及有序数据源降级链
python3 -m modules.macro_ingestor list

# 串行同步全部或指定规范指标（无 Key 源直跑，有 FRED/EIA Key 自动升级官方 API）
python3 -m modules.macro_ingestor sync
python3 -m modules.macro_ingestor sync macro.us_core_pce_yoy energy.us_spr_stocks index.ndx

# 检查各数据源可用性、是否发生降级、最新观测期与陈旧度
python3 -m modules.macro_ingestor doctor

# 按严格 Point-in-Time 查看某指标历史序列
python3 -m modules.macro_ingestor show energy.us_spr_stocks --limit 10
python3 -m modules.macro_ingestor show macro.us_core_pce_yoy --as-of 2026-06-01

# 导入外部推送的原始 JSON（如 Win11 计划任务经 SSH stdin 单向推送 EIA SPR；见 deploy/win11_push_eia_spr.ps1）
python3 -m modules.macro_ingestor import energy.us_spr_stocks --provider eia_v2 --stdin
python3 -m modules.macro_ingestor import energy.us_spr_stocks --provider eia_v2 --file path/to/spr.json

# 运行本模块全部离线单元测试
python3 -m unittest discover -s modules/macro_ingestor/tests -v
```

## 新增 / 更换数据源（3 步）
1. 在 `modules/macro_ingestor/adapters/` 新增一个 `<provider>.py`，实现 `SeriesAdapter` 协议。
2. 在 `modules/macro_ingestor/adapters/__init__.py` 的 `build_default_adapters` 中注册 1 行。
3. 在 `modules/macro_ingestor/catalog.json` 调整对应指标的 `providers` 有序列表与 `scale` 换算系数。
