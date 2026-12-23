# 模块说明：sec_ingestor

## 设计意图与反面测试（Intent）
- **为什么存在**：把 SEC EDGAR 的一手原始财报、公告、委托书与 Form 4 忠实、幂等、可审计地沉淀到 Layer 1 `01_raw_vault`，作为全部下游计算与定性抽取的唯一原始事实底座。
- **核心取舍与不变量**：**L0 纯确定性、零 LLM、零财务算账**；严格遵守 SEC `<= 5 req/s` 限流与 `SEC_USER_AGENT`；全部落盘经 `manifest.json`（含 `sha256`）登记；绝不覆写 Owner 已确认的 `archetype`。
- **反面测试（写成这样就偏了）**：在采集阶段顺手调 LLM 做摘要或算比率、跳过 `manifest.json` 散落写入、并发扫荡大量股票触发 SEC 限流或 OOM、静默吞掉下载失败不留痕。

## 1. 模块职责与边界
- **负责**：
  1. 严格遵守 SEC EDGAR 官方访问规范（必须配置 `SEC_USER_AGENT`，内置 `<= 5 req/s` 限流、30s 超时、Gzip 解压与指数退避重试）；
  2. 本地缓存官方 `company_tickers.json` 解析 10 位 CIK，同步公司名称/CIK/行业/交易所到 `companies` 表（不覆盖 Owner 已确认的 `archetype`）；
  3. 拉取 `submissions.json` 与全历史 XBRL `companyfacts.json`；
  4. 增量下载最新 `10-K`、`20-F`、`40-F`（含 `EX-99.1~99.3`）、`10-Q`、`DEF 14A`、`8-K`、`6-K`（自动去除 Inline-XBRL 隐藏垃圾并保存为带审计头的干净 `.txt`；对 `6-K` 同步抓取 `EX-99` 附件与内联 XBRL XML）及 `Form 4`（自动剥离 `xsl*/` 前缀保存原始可机读 `.xml`）；
  5. 全部底稿经 `core_store.record_artifact` 写入 `manifest.json`（带 `sha256`），并在 `pipeline_runs` 留痕；已存在底稿默认跳过（幂等）。
- **不负责**：财务比率计算、行情拉取或 AI 文本抽取。
- **外部依赖**：无（100% Python 3.12+ 标准库）。

## 2. 一键运行命令（在项目根目录执行）

```powershell
# 拉取 V / MU / ORCL 黄金样本的 SEC 全量一手底稿（默认：2份10-K、4份10-Q、1份DEF 14A、5份8-K、15份Form 4）
python -m modules.sec_ingestor fetch V MU ORCL

# 自定义表单数量（例如仅拉取年报与季报）
python -m modules.sec_ingestor fetch MU --10k 3 --10q 6 --8k 0 --form4 0

# 运行本模块全部单元测试
python -m unittest discover -s modules/sec_ingestor/tests -v
```
