# 模块说明：market_ingestor

## 1. 模块职责与边界
- **负责**：
  1. 从免费 Yahoo Finance v8 公开接口拉取指定美股 10 年历史日线行情（OHLCV、复权收盘价、历史股息与拆股事件）及最新行情快照，写入 `data/01_raw_vault/<TICKER>/market/` 并登记 `manifest.json`（带 `sha256`）；
  2. 提供 `register-transcript` 命令，允许 Owner 将外部获取的电话会纪要（`.txt` / `.md`）规范导入 `data/01_raw_vault/<TICKER>/manual/` 并纳入统一 `manifest.json` 审计管理；
  3. 记录 `pipeline_runs` 审计流水，返回结构化字典（便于未来接轻量图形界面）。
- **不负责**：估值倍数/分位数计算（由 Stage 3 `metrics_engine` 完成）或 AI 摘要抽取。
- **外部依赖**：无（100% Python 3.12+ 标准库）。

## 2. 一键运行命令（在项目根目录执行）

```powershell
# 拉取 V / MU / ORCL 黄金样本的 10 年历史日线股价与股息/拆股事件
python -m modules.market_ingestor fetch V MU ORCL

# 手工登记一份电话会纪要（按需使用）
python -m modules.market_ingestor register-transcript MU path\to\mu_q4_call.txt --period FY2026Q4 --call-date 2026-09-25

# 运行本模块全部单元测试
python -m unittest discover -s modules/market_ingestor/tests -v
```
