# RFC-006：为 5 个 `locked` 底层模块 `README.md` 补充局部设计意图（Intent）

- **状态**：`Completed`（2026-12-23 已完成 5 个锁区模块 `README.md` 顶部 Intent 补齐，commit `bb94988`，锁区已恢复全锁定）
- **提出日期**：2026-12-23
- **是否涉及 `locked` 锁区或 `contracts/`**：**是（仅限 5 个模块说明文档 `README.md`，零代码/契约变更）**
- **允许解锁路径**：`modules/core_store/README.md`、`modules/sec_ingestor/README.md`、`modules/market_ingestor/README.md`、`modules/metrics_engine/README.md`、`modules/virtual_clock/README.md`

---

## 1. 背景与目标
- 仓库此前仅有全局 [INTENT.md](../../INTENT.md)，各模块目录内缺少模块级“设计意图与反面测试”速查入口；此前已完成 6 个 `verified` 活跃模块的 `README.md` 补全（commit `c831a1f`）。
- 经 Owner 指示，为其余 5 个 `locked` 底层模块的 `README.md` 同步补齐顶部「设计意图与反面测试（Intent）」小节（每个 5–8 行），使全仓库 11 个模块文档格式统一、高信噪比。

## 2. 边界与验收
- **零代码改动**：严禁修改任何 `.py` / `.sql` / `.json` 文件或 `contracts/`。
- **验收门禁**：`python3 scripts/verify.py --fast --allow-locked-rfc RFC-006` 全绿通过；完成后将本 RFC 状态更新为 `Completed`，锁区立即恢复全锁定。
