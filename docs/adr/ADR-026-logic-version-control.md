# ADR-026：新增契约并落地 Git-like 逻辑版本管理系统 `modules/logic_vcs/`（`contracts/` 已重新锁定）

- **日期**：2026-12-21
- **状态**：Accepted（Owner 明确批准执行 [RFC-001](../rfcs/RFC-001-logic-version-control.md)，仅临时解锁 `contracts/` 新增 `logic_vcs_tables.sql`、`logic_vcs_vocab.json` 并登记 `contracts/README.md`；既有 L0 契约 `metrics_tables.sql` 与 `core_store`/`sec_ingestor`/`market_ingestor`/`metrics_engine` 零变更，验收后已恢复 `locked`）
- **关联 RFC**：[RFC-001-logic-version-control.md](../rfcs/RFC-001-logic-version-control.md)
- **编号说明**：因 `ADR-025` 已被 `RFC-004` 占用，本决策顺延归档为 `ADR-026`。

---

## 背景
1. 既有 `04_owner_notes/_history/` 仅保存覆盖前文本文件，无法还原某日全局（宏观 + 行业 Theme + 个股）逻辑截面，也无法追溯个股逻辑依赖哪一版上游判断。
2. 缺乏提交瞬间冻结的客观市场锚点（股价、估值分位、公开披露财报期、`tracking_tier`、L1 定性库与双链指纹），未来无法做零未来函数（Zero Lookahead Bias）的严格回测。
3. 覆写式回退易污染审计链；后续 `RFC-002`（虚拟时钟/未来不确定性）与 `RFC-003`（时空图可视化 MVP）需要统一 `ClockProtocol` 接缝、不可变提交主键与纯 JSON 时间轴投影接口。

## 决策内容
1. **独立 L2 存储与 SSOT 契约**：
   - 新增 `contracts/logic_vcs_tables.sql`（6 张核心表 + 8 个 `BEFORE UPDATE/DELETE ABORT` 不可变触发器）与 `contracts/logic_vcs_vocab.json`（受控词表单一事实源）；
   - 数据库默认位于 `data/04_owner_notes/_vcs/logic_vcs.sqlite`（WAL 模式 + 外键强约束），天然继承 `ADR-011` L1 盲审隔离，零改动 `core_store/config.py`。
2. **零未来函数与时钟注入纪律**：
   - 客观上下文捕获强制按 `filing_date IS NOT NULL AND filing_date <= effective_date` 过滤财报（严禁用 `period_end_date`），行情按 `date <= effective_date`；
   - 创世回填（`is_backfilled=1`）严格隔离当前估值分位、`tracking_tier` 与知识库哈希，避免以今污古；
   - 仅 `clock.py` 允许调用墙钟，其余业务代码全部注入 `ClockProtocol`（默认 `LiveClock`，无缝兼容 `RFC-002` `ResearchClock`）。
3. **原子桥接与低膨胀 MCP 暴露**：
   - 业务核心独立拆分为 `modules/logic_vcs/`（单文件全部 `< 450` 行），通过 `bridge.py` 向 `owner_notes.py` 注入两段式提交与非破坏性回滚（含同事务预同步与 VCS 失败补偿还原）；
   - 新增 5 个中性英文控制面 MCP 工具于独立 `modules/mcp_server/vcs_tools.py`（`get_logic_history` / `diff_logic_commits` / `time_travel_logic` / `tag_logic_state` / `sync_manual_logic_notes`）；既有上帝文件净增严格受控（`owner_notes.py` `+4`、`tools.py` `+11`、`server.py` `+7`）。
4. **门禁加固**：
   - `scripts/verify.py` 新增 `logic_vcs` L0/L1 禁用导入清单，并自动对账 `logic_vcs_vocab.json` 与 `logic_vcs_tables.sql` 全部 7 组受控词表 CHECK 约束。

## 验收与重锁
- 经独立只读 `research` 子 Agent 红队审查，全部 High（H1–H4）、Medium（M1–M8）及关键 Low 发现均已修复并补齐回归测试；
- `contracts/` 验收完毕立即恢复 `locked` 状态；既有 `_history/` 保留只读兼容归档，新回滚默认支持 `commit_id` 非破坏性回退。
