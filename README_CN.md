# 美股价值投资与周期研究数据库（US Value & Cycle Research DB Harness）

[English](README.md) | **简体中文**

一个**零第三方 Python 依赖**（全量 8 模块纯 Python 3.12+ 标准库实现）的美股基本面与周期研究数据库，内置远程/本地 **MCP（Model Context Protocol）Server**。

本系统不是“一次性问答报告生成器”，而是可随时间复利沉淀的本地私有投研资产库：**确定性代码**负责采集 SEC EDGAR 一手财报/XBRL/Form 4、拉取 10 年历史行情与全量算账；**盲审 AI** 在严格引文门禁约束下抽取定性档案与红队证伪清单；通过 **Streamable HTTP + 内置单人 OAuth 2.1** 或本地 **`stdio`** 对接外部战略 AI。

> **免责声明**：本项目仅作为个人投资研究与数据工程的开源工具，**不构成任何投资建议、买卖推荐或目标价指引**。

---

## 核心特性

- **零第三方依赖**：全部 8 个模块严格基于 Python 3.12+ 标准库（`sqlite3`、`urllib`、`http.server`、`xml.etree`、`smtplib`、`unittest`），无需 `pip install`、无需 Docker，空闲常驻内存仅约 **35 MB**，适合低内存云服务器长期托管。
- **四层防幻觉 / 防确认偏误隔离架构（`ADR-011`）**：
  - **L0 确定性内核**（`core_store` / `sec_ingestor` / `market_ingestor` / `metrics_engine`）：纯代码采集、XBRL 与 Form 4 解析、双口径 FCF（含/扣 SBC）、ROIC、历史周期估值分位与增量 Diff，**零 LLM 调用**。
  - **L1 库内盲审 AI**（`qualitative_curator` / `delta_monitor`）：只读原始底稿与硬指标库，**严禁读取人类主观笔记 `04_owner_notes/`**，避免迎合确认偏误。
  - **L2 人类驾驶舱与 MCP 网关**（`04_owner_notes/`、`evidence_links.json`、`mcp_server`）：宏观/行业 Theme/个股三层笔记架构，强制走 **`propose -> 人类确认 -> commit`** 两段式提交与 `_history/` 自动快照回滚。
  - **L3 外部战略 AI**：经由 `/mcp`（HTTPS + OAuth 2.1）或本地 `stdio` 接入，秒查 0 Token 确定性档案并异步派发单并发后台任务。
- **原文溯源门禁（Verbatim Citation Gate）**：AI 抽取的所有商业模式、周期口径与管理层承诺必须通过 Schema 校验及原文锚点存在性核验，杜绝编造引用。
- **底层全量算账 + 上层原型路由（Archetype）**：底层统一并行计算多口径财务与估值指标，上层按 6 大公司原型（`compounder`、`cyclical`、`transition_capex`、`deep_value`、`real_asset_royalty`、`cyclical_compounder`）及辅助风控标签路由横评矩阵与红队证伪清单。
- **内置 MCP Server（18 项工具 + 5 项 Prompt 模板）**：覆盖 0 Token 只读档案查询、原文全文检索、动态跟踪四关漏斗、三层驾驶舱两段式提交、API 费用账本与单并发防重任务队列（英文控制面，支持 SSE 流式保活与可配置语言/时区的 SMTP 进度/费用通知）。

---

## 8 大核心模块

| 顺序 | 模块 | 路径 | 职责概要 |
| :- | :--- | :--- | :--- |
| 1 | `core_store` | `modules/core_store/` | 四层目录初始化、`.env` 加载、SQLite 建表、Manifest 读写与日志工具 |
| 2 | `sec_ingestor` | `modules/sec_ingestor/` | SEC EDGAR `submissions`、`companyfacts`（10–15 年 XBRL）、`10-K/20-F/40-F/10-Q/8-K/6-K/DEF 14A`、`Form 4` 采集 |
| 3 | `market_ingestor` | `modules/market_ingestor/` | 10 年日线行情拉取（内置 429 自动回退 `curl --http2`）与手工电话会底稿登记 |
| 4 | `metrics_engine` | `modules/metrics_engine/` | 纯确定性财务指标、双口径 FCF、历史分位与内部人交易计算及 CSV 导出 |
| 5 | `qualitative_curator` | `modules/qualitative_curator/` | 分层 LLM 抽取（`extractor`/`auditor`/`repair`）+ 原文出处门禁校验 |
| 6 | `briefing_engine` | `modules/briefing_engine/` | 《研究委托单》执行、横评矩阵、Map-Reduce 断点续跑简报、双链证据网与 Obsidian 同步 |
| 7 | `delta_monitor` | `modules/delta_monitor/` | 持有期增量 Diff、Yahoo RSS + 事件收件箱四关漏斗、优先级门控复核与 Theme 反链传导 |
| 8 | `mcp_server` | `modules/mcp_server/` | 零依赖 Streamable HTTP (`/mcp`) + OAuth 2.1 & `stdio` MCP 网关（18 项工具 + 5 项 Prompt 模板） |

---

## LLM 分层角色与职责分工

要跑通完整的投研流水线（`qualitative_curator`、`briefing_engine` 及带 AI 核查的 `delta_monitor` / MCP `dispatch_*` 派单），**必须配置至少一个 OpenAI 兼容大模型 API 密钥，以及 5 个功能角色对应的模型路由**（仅 L0 确定性采集与 SQLite 算账可无密钥独立运行）。

系统代码内没有任何直接调用粗糙层级的地方，**所有 LLM 调用均按 5 个细粒度功能角色发起**（外加外部 L3 MCP 客户端），从而把大文档吞吐与高频初筛压到低价模型、把高阶模型留给关键推理：

| 角色 / 层级 | 环境变量（可选共享缺省） | 调用模块 | 负责内容 |
| :--- | :--- | :--- | :--- |
| **`triage`** | `LLM_MODEL_TRIAGE`（`-> LLM_MODEL_FAST`） | `qualitative_curator`、`delta_monitor` | 从 `8-K / DEF 14A` 提炼 3–5 条关键原文线索；对突发新闻 / RSS 事件做批量假设初筛（`NO_IMPACT` / `REINFORCES` / `CHALLENGES`）及红线初评（`SAFE` / `APPROACHING` / `TRIGGERED` / `INSUFFICIENT_DATA`）。 |
| **`extractor`** | `LLM_MODEL_EXTRACTOR`（`-> LLM_MODEL_FAST`） | `qualitative_curator` | 消化大上下文切片底稿（`10-K / 20-F / 40-F / 10-Q / 8-K / 6-K / DEF 14A` 与电话会），抽取 `profile`、Append-Only `cycle_timeline` 与 `promise_tracker`，并附上严格逐字的英文原话引文。 |
| **`repair`** | `LLM_MODEL_REPAIR`（`-> LLM_MODEL_FAST`） | `qualitative_curator`、`briefing_engine` | 当引用门禁、Anchor ID 或 JSON 结构校验失败时，仅对出错区块做局部修复，避免整包重跑浪费高阶模型费用。 |
| **`auditor`** | `LLM_MODEL_AUDITOR`（`-> LLM_MODEL_CURATOR`） | `qualitative_curator`、`briefing_engine`、`delta_monitor` | 设计下行风险路径与可量化证伪指标（`kill_criteria`）；当简报标的数 `> 3` 时负责 Map 阶段单公司分批初审；在预算门控放行时（仅 `core` / 阈值区）对受挑战假设做 Stage B 复核裁决。 |
| **`reasoner`** | `LLM_MODEL_REASONER` | `briefing_engine` | 执行 `<= 3` 标的的单次全量简报推演，或 `> 3` 标的 Map-Reduce Reduce 阶段的跨公司横向总装与 `Theme:` 枢纽双链构建。 |
| **外部 L3 AI** | 经 MCP 客户端接入（如 Claude、Gemini、Cursor） | `mcp_server` | 调用 0 Token 只读档案与 SEC 原文检索工具，与用户辩论逻辑、发起两段式笔记提案（`propose -> confirm -> commit`）并派发异步后台任务。 |

> **共享缺省快捷写法**：`LLM_MODEL_FAST`（服务于 `triage` / `extractor` / `repair`）与 `LLM_MODEL_CURATOR`（服务于 `auditor`）仅作为可选共享缺省保留。如果这 5 个功能角色都已显式配置，无需再填 `FAST` 与 `CURATOR`；仅在只想用 3 行简化起步时才需要它们。

> **语言分离设计（`ADR-018`）**：内部 LLM 推理骨架、MCP 工具控制面与 SEC `quote_snippet` 原文引文始终保持英文；通过 `.env` 中的 `OUTPUT_LANG=en|zh`（开源默认 `en`）与 `NOTIFY_TIMEZONE=UTC`（如改为 `Asia/Shanghai`）即可切换落盘 Markdown 档案/简报与 SMTP 通知邮件的语言和时区。

---

## 快速开始

### 1. 环境准备
- **Python 3.12+**（已在 Python 3.13 验证通过），零第三方包依赖
- 复制环境变量模板并填入真实配置：
  ```bash
  cp .env.example .env
  ```
  - 仅跑 L0 确定性采集与算账，只需配置 `SEC_USER_AGENT`（格式：`YourAppName your_email@example.com`）。
  - 完整运行 L1/L2 定性抽取、简报推演与动态跟踪管线时，**必须**配置 `DEEPSEEK_API_KEY` / `GOOGLE_API_KEY`（或自定义 `LLM_API_KEY` + `LLM_BASE_URL`）及 5 个功能角色路由 `LLM_MODEL_TRIAGE`、`LLM_MODEL_EXTRACTOR`、`LLM_MODEL_REPAIR`、`LLM_MODEL_AUDITOR`、`LLM_MODEL_REASONER`（也可改用 `LLM_MODEL_FAST` / `LLM_MODEL_CURATOR` 作为共享缺省）。
  - 可按需配置输出语言与通知时区：`OUTPUT_LANG=zh`（开源默认 `en`）与 `NOTIFY_TIMEZONE=Asia/Shanghai`（开源默认 `UTC`）。

### 2. 初始化并跑通 L0 确定性流水线
```bash
# 1. 初始化四层目录与 SQLite 数据库
python3 -m modules.core_store init

# 2. 采集 SEC EDGAR 财报底稿、XBRL 与 Form 4（以黄金样本 V / MU / ORCL 为例）
python3 -m modules.sec_ingestor fetch V MU ORCL

# 3. 采集 10 年历史日线行情
python3 -m modules.market_ingestor fetch V MU ORCL

# 4. 纯确定性计算全量财务与周期估值分位并导出 CSV
python3 -m modules.metrics_engine compute V MU ORCL

# 5. 查看库状态
python3 -m modules.core_store status
```

### 3. 运行 L1 / L2 定性抽取、简报与动态跟踪（需已配置 LLM API）
```bash
# 1. 抽取过原文引用门禁的定性档案与红队证伪指标
python3 -m modules.qualitative_curator curate V

# 2. 执行确定性 + AI 红线增量检查（不加 --with-ai 则为 0 Token 纯确定性对比）
python3 -m modules.delta_monitor check V --with-ai

# 3. 执行每日单并发动态跟踪周期（增量行情/SEC/RSS + 批量初筛 + 预算门控复核）
python3 -m modules.delta_monitor track --with-sec
```

### 4. 启动 MCP Server
```bash
# 生成随机 MCP 密钥与 OAuth 客户端凭据（写入 .env 第 7 节）
python3 -m modules.mcp_server init-auth

# 远程 Streamable HTTP 模式（默认监听 127.0.0.1:28080）
python3 -m modules.mcp_server serve --host 127.0.0.1 --port 28080

# 或本地 stdio 模式（供本机 IDE / CLI 客户端直接挂载）
python3 -m modules.mcp_server stdio
```
低内存云服务器 + Cloudflare Tunnel 部署模板详见 [`deploy/DEPLOY_CLOUD_CN.md`](deploy/DEPLOY_CLOUD_CN.md)。

---

## 运行全量离线单元测试

```bash
for m in core_store sec_ingestor market_ingestor metrics_engine qualitative_curator briefing_engine delta_monitor mcp_server; do
  echo "=== Testing $m ==="
  python3 -m unittest discover -s "modules/$m/tests" || exit 1
done
```

---

## 核心文档导航

1. [`STANDARDS.md`](STANDARDS.md) — 多 Agent 模块化工程宪法
2. [`SPEC.md`](SPEC.md) — 业务规格、原型分类与非目标边界
3. [`ARCHITECTURE.md`](ARCHITECTURE.md) — 模块拆分、数据流向与锁区状态表
4. [`DECISIONS.md`](DECISIONS.md) — 架构决策账本（`ADR-001` ~ `ADR-023`）
5. [`contracts/README.md`](contracts/README.md) — 跨模块 JSON Schema、SQL DDL 与原型定义
6. [`CONTRIBUTING.md`](CONTRIBUTING.md) — 贡献规范与测试要求
7. [`SECURITY.md`](SECURITY.md) — 安全规范与漏洞反馈

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
