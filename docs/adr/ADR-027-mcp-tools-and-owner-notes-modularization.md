# ADR-027：`mcp_server` 咽喉拆包与统一 `ToolGroup` 插件注册表（消债 `TD-001` & `TD-003`）

- **日期**：2026-12-21
- **状态**：Accepted（纯内部结构重构，零锁区、零契约变更、零业务逻辑变更；对应 [RFC-005](../rfcs/RFC-005-mcp-tools-and-owner-notes-modularization.md)，目标版本 `v2.1.1`）
- **关联 RFC**：[RFC-005-mcp-tools-and-owner-notes-modularization.md](../rfcs/RFC-005-mcp-tools-and-owner-notes-modularization.md)

---

## 背景
1. `modules/mcp_server/tools.py`（2110 行，`TD-001`）与 `modules/mcp_server/owner_notes.py`（1326 行，`TD-003`）是 2.0 演进的最高频咽喉文件；紧接着开工的 `RFC-002`（`v2.2.0`）需要在两处挂接 `clock_tools` 与 `claims_ops`。
2. 直接往超 1300–2100 行单文件叠加新能力不仅触发 `scripts/verify.py` 防膨胀红线，还会显著抬高上下文读取成本与改 A 坏 B 风险。

## 决策内容
1. **`modules/mcp_server/owner_notes/` 6 文件子包（消债 `TD-003`，每文件 `< 400` 行）**：
   - 拆分为 `common.py`（221L）、`render.py`（291L）、`reader.py`（398L）、`proposals.py`（351L，预留 `_build_proposal_payload` 接缝）、`lifecycle.py`（252L，预留 `_apply_commit_hooks` 接缝）与 `__init__.py`（63L），并删除原单文件 `owner_notes.py`；
   - 通过 `__init__.py` 100% 兼容重导出既有公开与单测辅助符号（零修改调用方与单测）。
2. **`modules/mcp_server/tools/` 9 文件子包 + 统一 `ToolGroup` 插件注册表（消债 `TD-001`，每文件 `< 470` 行）**：
   - 拆分为 `common.py`（162L，含 `ToolGroup` 协议）、`filing_search.py`（339L）、`dossier.py`（393L）、`group_query.py`（301L）、`group_notes.py`（278L）、`group_dispatch.py`（468L）、`group_tracking.py`（340L）、`registry.py`（115L）与 `__init__.py`（30L），并删除原单文件 `tools.py`；
   - 将已有 `modules/mcp_server/vcs_tools.py` 纳入 `registry.py` 的 `_TOOL_GROUPS` 统一注册，启动与 `list_tools()` 阶段确定性校验工具名零冲突与定义一致性，同时保持既有 23 个工具顺序与 Schema 逐字段 100% 等价；
   - `group_dispatch.py` 通过 `modules.mcp_server.tools` 包命名空间解析流水线函数，确保既有单测中 `mock.patch("modules.mcp_server.tools.curate_ticker", ...)` 一行不改直接通过。
3. **L1 盲审 AST 门禁同步加固（红队审查发现）**：
   - 升级 `scripts/verify.py` `_matches_forbidden_import` 增加中间路径段匹配（`f".{item}." in target`），封堵子包化后类似 `from ..mcp_server.owner_notes.reader import ...` 或 `from ..logic_vcs.store import ...` 的相对子模块绕过路径。

## 验收与清债
- 经独立只读 `research` 子 Agent 红队审查，确认零行为漂移、零锁区触碰、零循环导入、全部 23 个 MCP 工具 `list_tools()` 与 `v2.1.0` 逐字段深相等，并修复 1 项 High（L1 相对子模块导入门禁）及 1 项 Medium（注册表边界单测）；
- `scripts/verify.py --strict-size` 监控的 `>800` 行历史大文件基线由 `9` 个降至 `7` 个（`TD-001` 与 `TD-003` 清零），全量 10 个测试套件 165/165 项单测全绿。
