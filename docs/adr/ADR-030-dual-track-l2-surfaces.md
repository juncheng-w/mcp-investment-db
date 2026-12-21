# ADR-030：L2 共享领域底座 + 人类前端与外部 AI（MCP）双轨分治架构

- **状态**：`Accepted`
- **日期**：2026-12-21
- **关联规划**：[INTENT.md](../../INTENT.md)（原则 2「边界隔离」与原则 5「低摩擦协同」）、[ROADMAP.md](../../ROADMAP.md)（Epic D）
- **是否涉及 `locked` 锁区**：**否（纯架构治理与机器门禁加固，零业务运行时改动）**。

## 1. 背景
随着 2.0 推进至 `v2.3.0`，系统已同时具备面向人类直观可视化与交互的 `modules/web_console/`，以及面向外部战略 AI（如 Gemini 网页端 / IDE Agent）的 `modules/mcp_server/`。若缺乏顶层分工约束，极易出现两类架构腐化：
1. **业务逻辑双份复制**：前端 REST API 与 MCP 工具各自实现一遍查询、校验或写入逻辑，演进时顾此失彼；
2. **交互轨互相越权纠缠**：让外部 AI 模拟/刮取前端页面，或把前端交互逻辑与 MCP 协议互相导入耦合，同时模糊“人类直改”与“AI 代理写入”的确认边界。

## 2. 决策内容
确立 2.0 及后续阶段的 **「共享领域底座 + L2 双轨交互面（Dual-Track L2 Surfaces）」** 架构范式：
1. **外部 AI 角色定位**：面向前端，外部 L3 AI 被明确定义为 **“可替人类完成前端同类读取与操作的助手”**（追求与人类前端的能力对等，而非替代人类做投资拍板）。
2. **共享数据库与领域服务底座（唯一业务真相源 SSOT）**：
   - 数据库四层仓（`01_raw_vault` / `02_metrics_db` / `03_curated_kb` / `04_owner_notes` + `logic_vcs.sqlite`）与共享领域服务（`logic_vcs`、`briefing_engine`、`delta_monitor` 及后续新增的结构化读写/混合编排服务）承载全部核心读写、校验与投影逻辑；
   - 后续新增的共享读写领域服务应落入独立领域模块，**严禁继续往 `mcp_server` 内部堆放共享核心业务**。
3. **双轨薄交互面严格分治**：
   - **轨道 A — 人类前端轨（`modules/web_console/`）**：针对人类认知优化高信噪比图形拼装与便捷直改；Owner 亲手在前端点击保存即视为隐式确认，直接写入不可变 `logic_vcs` 版本链（保留历史与一键回滚）；
   - **轨道 B — 外部 AI 助手轨（`modules/mcp_server/`）**：针对 LLM 优化紧凑结构化工具返回与分页；AI 代理修改正式逻辑仍强制走 `propose → Owner 确认 → commit` 两段式护栏；
   - **严禁跨轨反向耦合**：`web_console` 严禁导入 `mcp_server` 的业务工具/提示词/笔记处理层（仅允许复用底层 `config` / `jobs` 进程级基础设施）；`mcp_server` 的工具/笔记层严禁导入 `web_console`（仅允许 `server.py` 挂载 HTTP 路由及历史兼容薄壳 `web_ui.py`）。
4. **能力对等演进纪律**：此后任何 RFC 只要在前端新增核心读视图或写操作，必须在 RFC《双轨能力对等核查》中同步评估外部 AI MCP 轨是否暴露对等工具（反之亦然）。

## 3. 机器门禁与治理落地
- **静态门禁**：在 [scripts/gates/l2_isolation.py](../../scripts/gates/l2_isolation.py)（由 [scripts/verify.py](../../scripts/verify.py) 调用）新增 AST 级 L2 双轨隔离守卫，自动拦截 `web_console` 与 `mcp_server` 业务层之间的非法交叉导入；
- **治理同步**：同步更新 [ARCHITECTURE.md](../../ARCHITECTURE.md)（第 1 节双轨架构图）、[docs/rfcs/TEMPLATE.md](../rfcs/TEMPLATE.md)（双轨能力对等核查项）、[INTENT.md](../../INTENT.md) 与 [ROADMAP.md](../../ROADMAP.md)。
