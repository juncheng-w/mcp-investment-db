# 模块说明：core_store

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
