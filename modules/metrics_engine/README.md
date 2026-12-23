# 模块说明：metrics_engine

## 设计意图与反面测试（Intent）
- **为什么存在**：用 100% 确定性数学代码把原始 XBRL/Form 4 与 10 年行情算成可审计、可复现的硬财务指标与历史估值分位，写入 `metrics.sqlite` 与 CSV，彻底杜绝 LLM 幻觉算账。
- **核心取舍与不变量**：**L0 纯确定性、零网络、零 LLM**；严格区分 `fcf_standard` 与扣 SBC 的 `fcf_ex_sbc`；**严禁给缺失字段静默填 `0`**（唯一合法例外：同期锚点齐全且金融负债标签全空时 `total_debt = 0.0`）；季度 `roic` 为单季年化口径，奇异小分母返回 `None`。
- **反面测试（写成这样就偏了）**：缺失数据瞎填 `0` 或 `except: pass`、把 `period_end_date` 混作 `filing_date` 埋下未来函数、忽略拆股调整或 10-K Q4 累计差值还原、引入 LLM 补全数字。

## 1. 模块职责与边界
- **负责**：
  1. 读取 Layer 1 Raw Vault（SEC `companyfacts.json`、`Form 4` XML、10-K 多类别股本回退文本与 Yahoo 10 年日线股价）；
  2. 以 **100% 确定性 Python 数学公式**计算全量口径年度/季度财务指标（并行保留 `fcf_standard = OCF - CapEx` 与 `fcf_ex_sbc = OCF - CapEx - SBC`，自动从累计 6M/9M/12M 现金流还原单季流量）、ROIC、CapEx/折旧、库存周转天数 DIO、Net Debt/EBITDA、利息覆盖倍数；
  3. 结合 10 年历史日线股价计算最新估值快照与历史周期分位（`P/B`、`EV/Sales`、`EV/EBITDA`、`FCF Yield ex-SBC`）；
  4. 解析 Form 4 原始 XML 提取内部人买卖流水及 `10b5-1` 自动计划标记；
  5. 幂等写入 `data/02_metrics_db/metrics.sqlite`，并导出 Excel 友好（UTF-8-BOM、百万美元 `$M` 单位）审计 CSV 至 `data/02_metrics_db/exports/`。
- **不负责**：任何网络请求或 AI / LLM 文本总结。
- **外部依赖**：无（100% Python 3.12+ 标准库）。

## 2. 一键运行命令（在项目根目录执行）

```powershell
# 计算 V / MU / ORCL 全部硬指标并导出 Excel 审计 CSV
python -m modules.metrics_engine compute V MU ORCL

# 运行本模块全部单元测试
python -m unittest discover -s modules/metrics_engine/tests -v
```
