# RFC-005：`mcp_server` 高频咽喉模块化拆包（`tools.py` 与 `owner_notes.py` 清债）

- **状态**：`Completed`（2026-12-21 已全量完成 Slice 1–3、独立红队审查修复与服务验真，归档 `ADR-027` 并打补丁里程碑 Tag `v2.1.1`）
- **目标版本（Target Release）**：`v2.1.1`（纯内部结构重构补丁，排在 `RFC-002` `v2.2.0` 之前）
- **提出日期**：2026-12-21
- **所属里程碑**：`M2.1.1 — 核心咽喉清债（消债 TD-001 & TD-003）`
- **是否涉及 `locked` 锁区或 `contracts/`**：**否（零锁区、零契约变更、零业务逻辑变更）**
- **计划开发分支**：`refactor/rfc-005-mcp-modularization`

> **设计定位**：本 RFC 只做宽设计，不写业务代码。目标是在开工 [RFC-002](RFC-002-virtual-clock-and-uncertainty.md)（`v2.2.0`）之前，以**零行为改动、100% 向后兼容**的外科手术式拆包，彻底消灭卡在 2.0 演进咽喉上的两个最大上帝文件——`modules/mcp_server/tools.py`（2110 行，`TD-001`）与 `modules/mcp_server/owner_notes.py`（1326 行，`TD-003`），并建立统一的工具组插件注册缝，使后续 `RFC-002`（`clock_tools`、`claims_ops`）与逻辑分析层接入成本趋近于零。

---

## 1. 背景、目标与明确非目标（Why / Goals / Non-Goals）

### 1.1 要解决的核心工程痛点
1. **`tools.py`（2110 行）上下文过重且路由耦合**：单文件内同时混杂了档案聚合（`~340L`）、SEC 原文检索评分（`~360L`）与 `McpToolRegistry`（1203 行，其中 `list_tools` 547 行 + `call_tool` 648 行巨型 `if/elif` 链）。未来 `RFC-002` 及后续逻辑分析层每次新增 MCP 工具都要打开 2110 行文件修改多处。
2. **`owner_notes.py`（1326 行）职责混杂**：单文件混合了路径解析与规范化、三层 Markdown 模板渲染、只读摘要汇总、两段式提案/提交/回滚与 `logic_vcs` 桥接。紧接着 `RFC-002` 需要在此挂接 `claims_ops` 透传，提前拆清分层可显著降低改 A 坏 B 风险。

### 1.2 本次目标（Goals）
- [x] 将 `modules/mcp_server/owner_notes.py`（1326 行）拆分为 `modules/mcp_server/owner_notes/` 子包，每个子文件 `< 450` 行，彻底清理 `TD-003`。
- [x] 将 `modules/mcp_server/tools.py`（2110 行）拆分为 `modules/mcp_server/tools/` 子包并确立统一的 `ToolGroup` 插件注册协议（兼容已有 `vcs_tools.py`），每个子文件 `< 500` 行，彻底清理 `TD-001`。
- [x] **100% 外部兼容零破坏**：既有所有 `from modules.mcp_server.owner_notes import ...`、`from modules.mcp_server.tools import ...`、MCP 工具名称/Schema/返回值、以及既有单元测试中的 `mock.patch("modules.mcp_server.tools.curate_ticker", ...)` **一行不改直接全部通过**。
- [x] `scripts/verify.py` 监控的历史 `>800` 行基线文件数从 `9` 个降至 `7` 个（零新增超限文件）。

### 1.3 明确非目标（Non-Goals，严防范围蔓延）
- **零业务逻辑修改**：不顺手修改任何 MCP 工具的 Schema 字段、英文文案、两段式校验规则、返回值格式或评分算法（行为必须与 `v2.1.0` 逐字节/逐字段等价）。
- **不顺手拆分其他 7 个历史大文件**：
  - `xbrl_parser.py`（1287 行）在 `locked` 锁区，严禁触碰；
  - `web_ui.py`（1290 行）与 `server.py`（950 行）归属 `RFC-003`（`v2.3.0`）处理，本次不动；
  - `briefing.py`（1734 行）、`curator.py`（1139 行）、`confidence.py`（861 行）、`tracker.py`（845 行）本次不动。
- **不做 `TD-005`（`tracking_tier`/`risk_traits` 迁入 `contracts/`）**：避免为纯结构拆包临时解锁 `contracts/` 锁区。

---

## 2. 终局包结构与不变量（Target Structure & Invariants）

### 2.1 `modules/mcp_server/owner_notes/` 目标拆包结构（消债 `TD-003`）

用目录包替代原单文件 `modules/mcp_server/owner_notes.py`（Python 导入路径 `modules.mcp_server.owner_notes` 完全不变）：

| 文件路径 | 预估行数 | 职责边界 |
| :--- | :---: | :--- |
| `modules/mcp_server/owner_notes/common.py` | ~190L | `OwnerNotesError`、作用域/动作/标题常量与正则、`_resolve_note_target`、`_normalize_linked_themes_input`、`_normalize_risk_traits_input`、`_extract_section_body`、`_atomic_write` / `_sha256_text` / 路径辅助 |
| `modules/mcp_server/owner_notes/render.py` | ~230L | 三层 Markdown 渲染（`_render_ticker_note_markdown` / `_render_macro_note_markdown` / `_render_theme_note_markdown`）、`_extract_scope_section_bodies`、`_apply_section_edits`、`_merge_section_body`、`_build_unified_diff` |
| `modules/mcp_server/owner_notes/reader.py` | ~340L | `find_affected_tickers_for_scope`、`_summarize_section_bullets`、`build_theme_notes_summary`、`_list_ticker_notes_summary`、`_read_all_theme_contents`、`read_owner_notes` |
| `modules/mcp_server/owner_notes/proposals.py` | ~420L | `_list_pending_proposals`、`_supersede_pending_proposals`、`propose_owner_note_update`、`commit_owner_note_update`、`rollback_owner_note`（含现有 `logic_vcs` 原子桥接） |
| `modules/mcp_server/owner_notes/__init__.py` | ~50L | 统一重导出全部公开 API 与常量（`OwnerNotesError`、`ALLOWED_*`、`read_owner_notes`、`propose_owner_note_update`、`commit_owner_note_update`、`rollback_owner_note`、`find_affected_tickers_for_scope`、`build_theme_notes_summary`） |

### 2.2 `modules/mcp_server/tools/` 目标拆包结构（消债 `TD-001`）

用目录包替代原单文件 `modules/mcp_server/tools.py`（Python 导入路径 `modules.mcp_server.tools` 完全不变）：

| 文件路径 | 预估行数 | 职责边界 |
| :--- | :---: | :--- |
| `modules/mcp_server/tools/common.py` | ~120L | `ToolExecutionError`、`_safe_tickers`、`_merge_llm_usage_dicts`、`_attach_dispatch_hints`、共享 MCP `Tool Annotations` 常量及 `ToolGroup` 协议约定 |
| `modules/mcp_server/tools/filing_search.py` | ~360L | SEC 原文检索与相关性评分（`_compile_single_kw_pattern`、`_compile_filing_search_pattern`、`_is_front_glossary_hit`、`_detect_section_hint`、`_score_snippet_relevance`、`_normalize_doc_types`、`_search_raw_filings`） |
| `modules/mcp_server/tools/dossier.py` | ~330L | 只读档案与汇总组装（`_compact_period_row`、`_deduplicate_ticker_links`、`_aggregate_insider_trades`、`_compact_knowledge`、`_read_decision_dossier`、`_list_companies`、`_get_latest_briefing`） |
| `modules/mcp_server/tools/group_query.py` | ~300L | 只读查询域工具组：工具定义（JSON Schema）与路由分发（`list_companies`、`get_decision_dossier`、`search_raw_filings`、`get_latest_briefing`、`get_api_cost_summary`、`get_job_status` 等） |
| `modules/mcp_server/tools/group_notes.py` | ~260L | 驾驶舱笔记域工具组：`get_owner_notes`、`propose_owner_note_update`、`commit_owner_note_update`、`rollback_owner_note` 的 Schema 与分发 |
| `modules/mcp_server/tools/group_dispatch.py` | ~420L | 异步调度与事件/策略域工具组：`dispatch_ingest_and_compute`、`dispatch_curate`、`dispatch_briefing`、`dispatch_delta_check`、`dispatch_dynamic_tracking`、`ingest_market_event`、`set_tracking_policy` 等 |
| `modules/mcp_server/tools/registry.py` | ~140L | 极薄 `McpToolRegistry`：按注册表元组聚合各 `ToolGroup`（含现有 `vcs_tools`），启动时确定性校验无重名工具冲突，按 `TOOL_NAMES` O(1) 分派调用 |
| `modules/mcp_server/tools/__init__.py` | ~70L | 统一重导出 `McpToolRegistry`、`ToolExecutionError`、`_search_raw_filings`，以及供单测 `mock.patch("modules.mcp_server.tools.<fn>")` 挂接的流水线函数符号（如 `curate_ticker`） |

### 2.3 系统不变量（Invariants，严禁打破）
1. **严格等价不变量**：重构前后 `McpToolRegistry.list_tools()` 返回的工具名称集合、顺序、JSON Schema 与 Annotations 必须 **100% 一致**（用离线对比测试锁死）。
2. **`mock.patch` 兼容不变量**：经全库扫描，既有测试 [test_mcp_server.py](../../modules/mcp_server/tests/test_mcp_server.py) 在第 772、1085、1241 行直接 `mock.patch("modules.mcp_server.tools.curate_ticker", ...)`，第 2012 行直接导入 `_search_raw_filings`。`group_dispatch.py` 调用此类可被 patch 的流水线函数时，**必须通过包模块查找**（例如 `import modules.mcp_server.tools as tools_pkg; tools_pkg.curate_ticker(...)`），确保既有测试**零修改直通**。
3. **无循环导入不变量**：子包内严格遵循单向依赖：`common` ← `render`/`reader`/`filing_search`/`dossier` ← `proposals`/`group_*` ← `registry` ← `__init__`。
4. **L1 盲审隔离不变量**：`modules/mcp_server/owner_notes/` 保持 L2 归属，`scripts/verify.py` 的 `L1_FORBIDDEN_IMPORTS`（`modules.mcp_server.owner_notes` / `owner_notes`）对目录包继续 100% 拦截生效。

---

## 3. 扩展接缝与单一事实源（Extension Seams & SSOT）

- **统一 `ToolGroup` 扩展接缝**：
  - 全部工具组统一暴露 3 个标准成员：`TOOL_NAMES: frozenset[str]`、`list_tool_definitions(config) -> list[dict]`、`dispatch_tool(name, args, *, config, jobs) -> dict[str, Any]`（对齐现有 `modules/mcp_server/vcs_tools.py`）；
  - 后续 `RFC-002` 新增 `clock_tools.py` 或未来逻辑分析层新增工具组时，只需在 `tools/registry.py` 的 `_TOOL_GROUPS` 注册表追加 1 行，彻底杜绝继续修改巨型路由文件。
- **`owner_notes/proposals.py` 扩展接缝**：
  - 提案载荷构建与提交后置钩子（当前挂接 `logic_vcs`）解耦为清晰 helper，便于 `RFC-002` 无痛接入 `claims_ops` 透传而不增加主函数复杂度。
- **单文件行数硬上限**：本次新建/拆出的全部 `.py` 文件一律严控 `<= 500` 行（远低于 `verify.py` 的 `800` 行红线）。

---

## 4. 变更影响面核查表（Impact Matrix）

经全库扫描所有引用 `modules.mcp_server.tools` 与 `modules.mcp_server.owner_notes` 的消费者：

| 消费者文件 | 当前引用方式 | 本 RFC 处理方案（对应 Slice） |
| :--- | :--- | :--- |
| `modules/mcp_server/__init__.py` | `from .owner_notes import ...` | **无需改动**（由 `owner_notes/__init__.py` 100% 兼容重导出） |
| `modules/mcp_server/server.py` | `from .tools import McpToolRegistry` | **无需改动**（由 `tools/__init__.py` 100% 兼容重导出） |
| `modules/mcp_server/vcs_tools.py` | 被 `tools` 挂载的 5 个 VCS 工具 | **Slice 2**：保留原路径不变，接入 `tools/registry.py` 统一 `ToolGroup` 注册（如签名微适配，保持原函数向后兼容） |
| `modules/mcp_server/tests/test_mcp_server.py` | 导入 `McpToolRegistry`、`ToolExecutionError`、`_search_raw_filings`、`OwnerNotesError`、`propose/commit/rollback/read_owner_notes`，并 `mock.patch("modules.mcp_server.tools.curate_ticker")` | **零修改直接全绿通过**（验证 100% 兼容性的核心回归标尺） |
| `modules/mcp_server/tests/test_vcs_integration.py` | 导入 `owner_notes` 函数与 `McpToolRegistry` | **零修改直接全绿通过** |
| `modules/logic_vcs/tests/test_logic_vcs_redteam.py` | 导入 `owner_notes` 函数 | **零修改直接全绿通过** |
| `scripts/verify.py` & `scripts/tests/test_verify.py` | AST 拦截 `modules.mcp_server.owner_notes` 与 `file_bloat` 扫描 | **Slice 3**：复核 AST 拦截对目录包依然 100% 生效，确认 `tools.py` 与 `owner_notes.py` 退出 `>800` 行基线 |

---

## 5. 垂直切片实施计划（Vertical Slice Plan）

### Slice 1：拆分 `owner_notes.py` → `modules/mcp_server/owner_notes/` 子包（消债 `TD-003`）
- **本步只做什么**：
  - 按第 2.1 节将 `modules/mcp_server/owner_notes.py` 拆分为 `common.py`、`render.py`、`reader.py`、`proposals.py`、`__init__.py` 并移除原单文件 `owner_notes.py`；
  - 补充模块结构与向后兼容导入测试（确认无循环导入、单文件均 `< 450` 行、全量既有单测零修改通过）。
- **允许触碰路径**：`modules/mcp_server/owner_notes.py`（删除）、`modules/mcp_server/owner_notes/`（新建）、`modules/mcp_server/tests/`。
- **反偷懒红线**：
  - 严禁修改任何业务逻辑、Markdown 模板文案、文件锁命名或 `logic_vcs` 桥接行为；
  - 严禁留着旧 `owner_notes.py` 与新目录双轨并存（Python 中同级 `.py` 与目录同名会引发导入歧义，必须干净替换为目录包）；
  - 每个子文件必须 `< 450` 行。
- **验收标准**：`python3 scripts/verify.py` 全量通过（既有单测一行不改 100% 绿）+ 独立只读 Reviewer 审查确认零行为漂移。

### Slice 2：拆分 `tools.py` → `modules/mcp_server/tools/` 子包 + 统一 `ToolGroup` 注册表（消债 `TD-001`）
- **本步只做什么**：
  - 按第 2.2 节将 `modules/mcp_server/tools.py` 拆分为 `common.py`、`filing_search.py`、`dossier.py`、`group_query.py`、`group_notes.py`、`group_dispatch.py`、`registry.py`、`__init__.py` 并移除原单文件 `tools.py`；
  - 将既有 `modules/mcp_server/vcs_tools.py` 纳入 `registry.py` 统一 `ToolGroup` 列表（启动校验工具名零冲突）；
  - 编写离线回归测试，锁死 `McpToolRegistry.list_tools()` 工具集合与注册冲突报错边界。
- **允许触碰路径**：`modules/mcp_server/tools.py`（删除）、`modules/mcp_server/tools/`（新建）、`modules/mcp_server/vcs_tools.py`（极薄适配，如需要）、`modules/mcp_server/tests/`。
- **反偷懒红线**：
  - 严禁修改既有测试 `test_mcp_server.py` 来迁就重构（必须保持 `mock.patch("modules.mcp_server.tools.curate_ticker")` 与 `_search_raw_filings` 导入 100% 兼容）；
  - 严禁把 `list_tools` 547 行 Schema 整块平移成一个 >800 行新文件（必须按 query / notes / dispatch 域拆开，每个子文件 `< 500` 行）；
  - 严禁修改任何工具名称、入参 Schema 或返回结构。
- **验收标准**：`python3 scripts/verify.py` 全量通过（`>800` 行监控基线从 9 个降至 7 个）+ 独立只读 Reviewer 审查通过。

### Slice 3（固定收尾）：线上服务验真、文档同步与清债归档
- **本步只做什么**：
  - 合并分支至 `main`，重启 `harness-mcp` 服务并核查 `/health` 与在线 MCP `tools/list` 工具数与 `v2.1.0` 一致；
  - 更新 [ARCHITECTURE.md](../../ARCHITECTURE.md) 第 4 节 Impact Map 中 `owner_notes` / `tools` 路径描述；
  - 更新 [docs/BOARD.md](../BOARD.md)：标记 `RFC-005` `Completed`，将 `TD-001` 与 `TD-003` 标为已清理，并将焦点指向 `RFC-002`（`v2.2.0`）；
  - 独立归档 `docs/adr/ADR-027-mcp-tools-and-owner-notes-modularization.md` 并在根目录 [DECISIONS.md](../../DECISIONS.md) 追加一行；
  - 全量跑通 `python3 scripts/verify.py` 并打补丁里程碑 Tag `v2.1.1`。

---

## 6. 退场、风险与回滚策略（Deprecation & Rollback）

- **风险评估**：唯一常见风险是包内循环导入与单测 `mock.patch` 路径失效，已在第 2.3 节与 Slice 1–2 反偷懒红线中显式锁死防护。
- **零数据风险**：本 RFC 不触碰 `data/`、不触碰 `metrics.sqlite`、不触碰 `logic_vcs.sqlite`、不触碰 `contracts/`。
- **一键回滚**：若上线后发现任何未预见导入问题，直接切回 `v2.1.0` Tag 并 `systemctl restart harness-mcp` 即可秒级恢复。
- **宿主机资源评估**：纯代码拆包，零新增依赖、零内存增量。

---

## 7. Owner 审批记录

- **Owner 拍板结论**：`[x] 同意冻结并按 Slice 1 开工` / `[ ] 需修订`（2026-12-21 Owner 指令："接下来推进RFC-005吧。"）
- **锁区解锁授权**：`不适用（本 RFC 零锁区改动）`
- **补充意见**：
