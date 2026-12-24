# `modules/cycle_lab/` — L0 周期级历史试验场底座（V3.0-S1）

## 设计意图与反面测试（Intent）
- **为什么存在**：为 V3.0 提供与生产实盘物理隔离的 **2017–2026 AI 超级周期历史试验场（AI Cycle Lab）**，复用 L0 确定性采集/算账与 `virtual_clock` 严格 Point-in-Time（PoT）防未来函数机制，验证 12+3 正反对照试验池在 8 个关键周期检查点的数据完备性与零未来泄漏。
- **核心取舍与不变量**：归属 **L0 纯确定性层（零 LLM、零生产笔记区与 `logic_vcs` 访问）**；所有新建底稿、SQLite 与审计报告仅写入 `data/_cycle_lab/`；复用生产 7 家标的时只读拷贝指标行并只读软链 Raw Vault；检查点必须严格单调递增且强制断言 `filing_date <= as_of` 与 `price_date <= as_of`。
- **反面测试（写成这样就偏了）**：往生产 `metrics.sqlite` 或笔记库写入实验标的、用 `period_end_date` 代替 `filing_date` 放行未披露财报、修改 `locked` 模块代码迁就实验脚本、把 `10y` 行情改名导致 `virtual_clock` 读不到 `quote_history_10y.json`。

## 模块结构
- `config.py`：12+3 试验池定义（复用 7 家 + 新增 5 家 + 3 个未上市对象）、8 个周期检查点定义与隔离 `AppConfig` 构造器。
- `workspace.py`：初始化 `data/_cycle_lab/`、只读播种 7 家既有标的、调用现有 `sec_ingestor` / `market_ingestor` / `metrics_engine` 拉齐新增 5 家标的，以及排除 `_cycle_lab/` 的生产数据指纹校验。
- `stepper.py`：基于 `virtual_clock` 的单调步进 PoT 审计器，核验全部 `12 × 8 = 96` 组 `(ticker, checkpoint)` 零未来泄漏并输出 JSON + Markdown 审计报告。
- `__main__.py`：CLI 入口（`init` / `fetch` / `audit` / `status`）。

## 常用命令
```bash
python3 -m modules.cycle_lab init
python3 -m modules.cycle_lab fetch
python3 -m modules.cycle_lab audit
python3 -m modules.cycle_lab status
```
