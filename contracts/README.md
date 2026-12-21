# 模块契约说明（contracts/README.md）

> **契约原则**：依据 [STANDARDS.md](../STANDARDS.md) 第 2.2 条，所有模块间数据交换必须严格遵守本目录中的契约文件。任何字段增删或口径变更均属于破坏性变更，须经 Owner 批准后方可修改。

## 契约清单

| 文件 | 适用模块 | 用途 |
| :--- | :--- | :--- |
| [archetypes.json](archetypes.json) | `core_store`, `qualitative_curator`, `briefing_engine`, `delta_monitor`, `mcp_server` | 定义 6 类公司研究原型（`compounder` / `cyclical` / `transition_capex` / `deep_value` / `real_asset_royalty` / `cyclical_compounder`）的指标优先级、分析焦点与红队证伪主题 |
| [raw_vault_manifest.schema.json](raw_vault_manifest.schema.json) | `core_store`, `sec_ingestor`, `market_ingestor`, `metrics_engine`, `qualitative_curator` | 规范 Layer 1（Raw Vault）中每家公司 `manifest.json` 的索引格式，确保底稿可审计、可去重、可溯源 |
| [metrics_tables.sql](metrics_tables.sql) | `core_store`, `metrics_engine`, `briefing_engine`, `delta_monitor` | Layer 2（Metrics DB）的权威 SQLite 表结构定义；缺失值一律存 `NULL`，严禁静默填 `0` |
| [curated_knowledge.schema.json](curated_knowledge.schema.json) | `qualitative_curator`, `briefing_engine`, `delta_monitor` | Layer 3（Curated Knowledge）的定性结构化档案规范，强制要求每条事实附带原文出处锚点（`citations`） |
| [evidence_links.schema.json](evidence_links.schema.json) | `briefing_engine`, `delta_monitor` | ADR-009 轻量双链证据网索引规范（支持 `supports` / `contradicts` / `depends_on` / `falsifies` 双向查询与 A/B/C 信源分级） |
| [research_mandate.schema.json](research_mandate.schema.json) | `briefing_engine` | 人类 Owner 下发给系统的《研究委托单》输入格式（领域 + 持有周期 + 周期假设 + 硬排雷） |
| [logic_vcs_tables.sql](logic_vcs_tables.sql) | `logic_vcs` | Layer 4 / L2 逻辑版本库（`04_owner_notes/_vcs/logic_vcs.sqlite`）终局 6 表权威 DDL 与不可变触发器 |
| [logic_claims_tables.sql](logic_claims_tables.sql) | `logic_vcs`, `mcp_server` | `RFC-002` 未来不确定性预期（`logic_claims`）与消息冲击桥（`claim_event_impacts`）DDL 及终态不可变触发器 |
| [logic_vcs_vocab.json](logic_vcs_vocab.json) | `logic_vcs`, `mcp_server` | 逻辑版本库受控词表单一事实源（`scopes` / `action_types` / `driver_categories` / `stances` / `confidence_levels` / `holding_horizons` / `source_channels` / `RFC-002` 预期与冲击词表） |
| [virtual_clock.schema.json](virtual_clock.schema.json) | `virtual_clock`, `logic_vcs`, `delta_monitor`, `briefing_engine` | `RFC-002` 虚拟时钟状态、`live`/`virtual_past`/`virtual_future` 模式与严格 Point-in-Time 过滤规则契约 |
