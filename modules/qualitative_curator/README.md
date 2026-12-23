# 模块说明：qualitative_curator

## 设计意图与反面测试（Intent）
- **为什么存在**：把非结构化的 SEC 财报、8-K、DEF 14A 与电话会底稿，提炼成**可逐句回查原文**的结构化档案、周期时间线、承诺追踪与红队证伪清单。
- **核心取舍与不变量**：归属 **L1 盲审层**，严禁读取 `04_owner_notes/`（防带着 Owner 观点去摘录财报）；每条引用必须过原文磁盘溯源门禁（不通过宁可拒写报错）；历史 `cycle_timeline` 严格 Append-Only。
- **反面测试（写成这样就偏了）**：允许无引用或编造 `quote_snippet` 的内容入库、读取 Owner 笔记做迎合式摘录、用 LLM 自己算财务指标、覆写擦除历史周期时间线。

## 1. 模块职责与边界
- **负责**：
  1. 从 Layer 1 Raw Vault 切片提取最新 `10-K`、`20-F`、`40-F`（含 `EX-99.1~99.3`）、`10-Q`、`DEF 14A`、`8-K`、`6-K` 及手工电话会文本，并只读加载 Layer 2 `Metrics DB` 硬数字摘要；
  2. 按公司所属 `Archetype`（读取 [contracts/archetypes.json](../../contracts/archetypes.json)）执行任务级细粒度模型路由（ADR-012）：
     - `triage`（默认回落 `fast`）：对 `8-K` 与 `DEF 14A` 做重点线索初筛；
     - `extractor`（默认回落 `fast`，可由 `LLM_MODEL_EXTRACTOR` 单独覆盖）：从全量底稿摘录 `profile`、`cycle_timeline` 与 `promise_tracker`；
     - `auditor`（默认回落 `curator`）：仅读取精简后的结构化事实 + 确定性裁出的风险/关键词原文片段设计 `red_team`（红队路径 + 量化证伪阈值）；
     - `repair`（默认回落 `fast`）：门禁校验不通过时仅对出错区块发起 1 次局部修复，避免整包回炉给高阶模型；
  3. **ADR-006 强制入库校验门禁（Validation Gate）**：校验 JSON 严格对齐 [contracts/curated_knowledge.schema.json](../../contracts/curated_knowledge.schema.json)，并逐条核查每个 `citations[].source_doc` 真实存在、每句 `quote_snippet` 均可在对应磁盘底稿原文中查证（支持最多 1 次定向纠错，仍不通过则拒绝写入并显式报错）；
  4. **Append-Only 历史保护**：更新时绝不覆写删除历史 `cycle_timeline`，记录 `extracted_by_model` 与 `prompt_version`，同时输出机器可读 `knowledge.json` 与人类易读 `knowledge_readable.md`。
- **不负责**：任何财务公式计算、修改 Raw Vault / Metrics DB / Owner Notes、或给出买卖推荐。
- **外部依赖**：无（100% Python 3.12+ 标准库）。

## 2. 一键运行命令（在项目根目录执行）

```powershell
# 为 V / MU / ORCL 黄金样本抽取结构化定性档案并过门禁入库
python -m modules.qualitative_curator curate V MU ORCL

# 运行本模块全部单元测试
python -m unittest discover -s modules/qualitative_curator/tests -v
```
