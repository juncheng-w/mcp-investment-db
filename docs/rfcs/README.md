# RFC 设计文档目录（`docs/rfcs/`）

本目录用于存放 2.0 阶段所有**跨模块特性、数据模型演进或锁区变更**的《变更设计提案（RFC）》。

## 使用流程
1. **立项（Draft）**：复制 [TEMPLATE.md](TEMPLATE.md) 新建 `RFC-00X-<slug>.md`。此阶段**只做宽设计，不写业务代码**，通过问答把终局数据结构、扩展接缝、影响面与切片计划彻底定清。
2. **冻结（Approved）**：Owner 审阅并明确拍板同意后，将状态改为 `Approved`，并在 [docs/BOARD.md](../BOARD.md) 登记切片队列。
3. **按切片施工（In Progress）**：每个 Slice 在独立分支开发，经独立 Reviewer 审查并通过 `python3 scripts/verify.py` 门禁后逐个合入。
4. **完结归档（Completed）**：最后一个《收口、删旧与清债》切片完成后，将关键不可逆决策浓缩归档为 `docs/adr/ADR-0XX-<slug>.md` 并在根目录 [DECISIONS.md](../../DECISIONS.md) 登记。

## 命名与版本解耦规范
- **文件名采用不可变流水号**：`RFC-00X-<short-english-slug>.md`（三位数字递增，如 `RFC-005-mcp-tools-and-owner-notes-modularization.md`），作为永久身份证号，永不因插队或重排改名。
- **发布版本号写在元数据与看板中**：每份 RFC 顶部显式标注 `目标版本（Target Release）`（如 `v2.1.1`、`v2.2.0`），合入 `main` 验收完成后打对应 Git Tag 落定。
