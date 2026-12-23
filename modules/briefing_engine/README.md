# 模块说明：briefing_engine

## 设计意图与反面测试（Intent）
- **为什么存在**：作为 L2 综合简报与证据网引擎，把确定性数据体检、管理层承诺与 Owner 三层假设拉到同一张桌上交叉对撞，辅助人类自己做判断。
- **核心取舍与不变量**：确定性算账/横评/覆盖度体检绝不交给 LLM；双链边仅接受精确匹配的合法 Anchor ID；含 `04_owner_notes/` 的 LLM 调用锁定 `privacy_scope="private"`（禁入免费链）；绝不给买卖建议或目标价。
- **反面测试（写成这样就偏了）**：让 LLM 自己算估值分位/矩阵、允许悬空或编造 Anchor ID 入库、把私有笔记发给 `google_free`、输出“建议买入/目标价”、往 `briefing.py` 继续堆新业务域逻辑（`TD-002`）。

## 1. 模块职责与边界
- **负责**：
  1. 校验并读取人类 Owner 下发的《研究委托单》（`domain` + `tickers` + `holding_horizon` + `cycle_thesis` + `hard_exclusions` + `focus_questions`）；
  2. 以 **纯确定性代码** 输出信源覆盖度与时效体检（ADR-009）、Form 4 自主交易 vs 10b5-1 计划拆分、硬排雷状态、Excel 友好横向对比矩阵（`peer_matrix.csv`）及合法 Anchor ID 目录；
  3. 调用 **Tier 3 强推理模型（`LLM_MODEL_REASONER`）** 完成久期一致性核查（防周期与持有期错配）、管理层口径 vs 硬事实言行对撞审计、跨公司产业链洞见与三分区单公司简报；若正文通过校验仅双链 `Anchor ID` 不合法，自动由轻量 `repair` 层（默认回落 `fast`）局部修边，避免重跑高阶推理模型；
  4. **ADR-009 双链证据网**：仅接受精确匹配确定性 Anchor ID 的双向边（`supports` / `contradicts` / `depends_on` / `falsifies`），持久化至 `data/03_curated_kb/evidence_links.json` 并生成 Obsidian 兼容的 `evidence_links_readable.md`，支持一键反查 Backlinks；
  5. 所有运行产物按时间戳隔离写入 `runs/<YYYYMMDD_HHMMSS>_briefing_<mandate_id>/`。
- **不负责**：给出任何买卖推荐、仓位建议或目标价；不修改 Layer 1/2 原始与硬指标数据。
- **外部依赖**：无（100% Python 3.12+ 标准库）。

## 2. 一键运行命令（在项目根目录执行）

```powershell
# 方式 A：通过委托单 JSON 文件生成决策简报
python -m modules.briefing_engine run --mandate data/04_owner_notes/mandates/demo.json

# 方式 B：直接通过命令行下发委托单
python -m modules.briefing_engine run --id ai_cycle_check --domain "AI基础设施周期与高质量复利对照" --horizon medium --thesis "检验算力资本开支扩张期中上游存储、重资产云转型与轻资产支付网络的安全边际差异" --tickers V MU ORCL --focus "谁的当前估值与1-3年持有期最错配？"

# 一键查询某公司或某指标锚点的正向与反向证据链（Backlinks）
python -m modules.briefing_engine backlinks MU

# 零 AI 成本同步 Obsidian Vault 视图（生成 data/README.md、05_briefings/ 与各公司 backlinks.md）
python -m modules.briefing_engine sync-obsidian

# 运行本模块全部单元测试
python -m unittest discover -s modules/briefing_engine/tests -v
```
