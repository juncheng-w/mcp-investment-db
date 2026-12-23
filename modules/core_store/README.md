# 模块说明：core_store

## 设计意图与反面测试（Intent）
- **为什么存在**：作为整个系统最底层的 L0 确定性基础设施，统一管好目录布局、配置/LLM 路由解析、SQLite 建表迁移、原子写与文件锁，让上层业务模块零重复造轮子。
- **核心取舍与不变量**：**零网络请求、零 LLM 调用、零业务逻辑**；所有写盘走原子写 + 文件锁；配置摘要严格脱敏（严禁打印密钥）；LLM 隐私域（`private` 禁入 `google_free`）在此统一解析。
- **反面测试（写成这样就偏了）**：在 `core_store` 里塞 HTTP 抓取/财报解析或提示词、日志/报错打印 `.env` 密钥、绕过 `contracts/metrics_tables.sql` 另写第二套建表 SQL、静默吞掉 SQLite 迁移错误。

## 1. 模块职责与边界
- **负责**：
  1. 幂等初始化本地四层数据目录（`data/01_raw_vault`、`data/02_metrics_db`、`data/03_curated_kb`、`data/04_owner_notes`）及 `runs/` 目录；
  2. 严格读取 [contracts/metrics_tables.sql](../../contracts/metrics_tables.sql) 初始化 `metrics.sqlite`；
  3. 加载 `.env` / 环境变量配置（支持三级 LLM 模型路由与密钥脱敏摘要）；
  4. 提供符合 [contracts/raw_vault_manifest.schema.json](../../contracts/raw_vault_manifest.schema.json) 的 `manifest.json` 校验与原子写入工具；
  5. 提供 `companies` 主表幂等更新、`pipeline_runs` 审计登记与 [contracts/archetypes.json](../../contracts/archetypes.json) 读取。
- **不负责**：任何网络请求、API 调用、财务指标计算或 AI 文本抽取。
- **外部依赖**：无（100% Python 3.12+ 标准库）。

## 2. 一键运行命令（在项目根目录执行）

```powershell
# 初始化四层目录与 SQLite 表，并写入 V / MU / ORCL 黄金样本
python -m modules.core_store init --seed-golden

# 查看脱敏配置摘要、表行数与已登记公司
python -m modules.core_store status

# 运行本模块全部单元测试（含正常与异常边界场景）
python -m unittest discover -s modules/core_store/tests -v
```
