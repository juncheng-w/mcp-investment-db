# `modules/virtual_clock/` — L0 虚拟时钟与 PoT 仿真底座（RFC-002）

## 设计意图与反面测试（Intent）
- **为什么存在**：为全系统提供统一的确定性时间抽象、严格 Point-in-Time（PoT）防未来函数读视图与物理隔离仿真沙箱，让回测和推演绝不偷看未来、绝不污染生产库。
- **核心取舍与不变量**：归属 **L0 纯确定性层（零 LLM、零 `04_owner_notes/` 访问）**；`VIRTUAL` 模式硬阻断公网与生产 `data/` 写入；财报/内部人 PoT 强制按 `filing_date <= as_of` 过滤；除 `clock.py` 外严禁裸调墙钟。
- **反面测试（写成这样就偏了）**：按 `period_end_date` 过滤财报偷看未披露数据、虚拟时钟下向 `data/` 写盘或发公网请求、把业务 `as_of` 混进 OAuth/SMTP 运维墙钟、导入 `logic_vcs` 或 `web_console`。

纯 Python 标准库 + SQLite 实现的确定性时间基础设施（**零 LLM 调用、零 `04_owner_notes/` 访问**），可被 L0/L1/L2 安全导入。

## 模块结构
- `clock.py`：`ClockProtocol`、`ResearchClock`（`live` / `virtual_past` / `virtual_future`），**本模块内唯一允许调用 `datetime.now()` 的文件**。
- `network_gate.py`：`VirtualClockNetworkBlockedError`、`VirtualClockWriteViolationError` 与公网硬闸门 `assert_live_network_allowed`。
- `pit_reader.py`：严格只读 Point-in-Time（`?mode=ro`）视图：
  - `financial_periods` / `insider_trades` 强制按 `filing_date IS NOT NULL AND filing_date <= as_of` 过滤（严禁用 `period_end_date` 冒充公开日）；
  - 行情日线按 `date <= as_of`；事件收件箱按 `published_at <= as_of`。
- `sandbox.py`：物理隔离仿真沙箱（`runs/_sim_sandboxes/<timestamp>_<session_id>_<uniq>/`），支持 `advance_to()` 步进前拨与 `synthetic_sim` 事件注入。
- `__main__.py`：CLI 仿真入口：
  ```bash
  python3 -m modules.virtual_clock simulate --as-of 2026-01-15 --tickers V MU --cleanup
  ```

## 安全不变量
1. `VIRTUAL` 模式必须提供非空 `sandbox_id`，并硬拦截公网请求与生产 `data/` 写入；
2. 运维墙钟（OAuth、HTTP 超时、SMTP、Job ETA、`recorded_at`）永远保持物理时间；
3. `scripts/verify.py` 强制校验本模块零 LLM、零 `04_owner_notes/` 与零裸调墙钟（除 `clock.py`）。
