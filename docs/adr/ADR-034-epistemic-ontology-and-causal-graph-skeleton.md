# ADR-034：三正交轴认识论本体契约、宏观重标注与 V3.3 因果图谱骨架

- **状态**：Accepted
- **日期**：2026-12-25
- **关联 RFC**：[RFC-009](../rfcs/RFC-009-epistemic-ontology-and-causal-graph-skeleton.md)
- **是否触碰 `locked` 锁区 / 新增依赖**：否 / 否

## 1. 背景
V3.3 规划构建“无公司名物理瓶颈图谱”与“公司分时点逻辑业务版图”，但既有“非公司名”分类过于宽泛：
1. `macro_ingestor/catalog.json` 把实体统计（PCE / 失业率 / SPR 库存）、金融市场交易价格（`^NDX` / `BZ=F` 期货代理）与外部数学模型指标（VIX / HY·IG OAS / CMT·TIPS 收益率）平铺混放；
2. `intel_hub/macro_bridge.py` 将 `Core PCE YoY`（`world`）与 `VIX`/`NDX`（`market`）揉成同一条事实，存在因果循环论证隐患；
3. 数据含义与处理形态（情报 / 量化 / 图表 K 线 / 因果图谱）呈多对多交叉关系，单一树枚举无法自然容纳 `stat_world` 与未来 `P/E`、`名义利率 − 通胀` 等跨源指标。

## 2. 决策
1. **新建纯 L0 确定性模块 `modules/causal_ontology/`**（已注册 `scripts/gates/isolation.py`）：
   - **轴 1 · `epistemic_domain`**（`world | market | mixed`）：管因果权限与时间语义；本地 `derived`/`system_metric` 强制由 `inputs` 域并集自动推导，禁止手填特判；
   - **轴 2 · `derivation_stage`**（`observed | derived | system_metric`）+ `computation_site`（`external | local`）+ `tradable`：区分可交易价格（`market × observed, tradable=true`）与外部数学指数（`market × derived/external, tradable=false`）；
   - **轴 3 · `data_shape`**（`discrete_event | scalar_ts | ohlcv_bar | structural_graph`）：管工坊路由与复用（含未来宽基 → ETF → 个股统一的 `OhlcvBarContract`）。
2. **全量重标注 16 条 `macro_ingestor/catalog.json` 序列**，并由 `registry.py` 强制校验（`commodity.brent_spot` 诚实标注为 `market` 期货代理并附 `proxy_note`）；前端「宏观时序」页展示本体徽章。
3. **拆分 `intel_hub/macro_bridge.py`** 为 `macro_l0_world_inflation`（`world`）、`macro_l0_rates`（`market`）、`macro_l0_market_risk`（`market`），每条桥接事实携带 `BridgeProvenance` 铭牌；`rater`/`rolling` 支持 `epistemic_filter="all" | "world_only"`（且在 `world_only` 下硬禁 `save=True` 覆盖已落库 `"all"` 快照）。
4. **落地 V3.3 骨架三道硬门禁**：无公司名物理瓶颈图谱（仅许绑定 `world` 序列 + 归一化匿名守卫 + Kahn DAG 无环校验）及双时态公司逻辑业务版图（严格 `disclosed_at <= as_of` 且 `effective_from <= as_of`）。

## 3. 后果与待清债务
- 零锁区改动、零新增第三方依赖、零物理拆库，完全符合低内存共享主机边界。
- 本体词表暂落 `modules/causal_ontology/vocab.py`，已登记为技术债 **`TD-006`**，待 V3.3 8 检查点实战稳定后与 `claim_rules`/`macro_series` 一并收口至 `contracts/`。
