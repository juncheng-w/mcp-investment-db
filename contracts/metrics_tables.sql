-- ============================================================================
-- Layer 2: Metrics DB (data/02_metrics_db/metrics.sqlite) 权威表结构契约
-- 规则：
--   1. 仅由确定性 Python 代码写入（core_store 建表，metrics_engine 计算写入）。
--   2. 数据缺失一律存 NULL，严禁静默填 0。
--   3. 所有指标保持透明可复算，同时保留含/扣 SBC 双口径 FCF。
-- ============================================================================

PRAGMA foreign_keys = ON;

-- 1. 公司主表
CREATE TABLE IF NOT EXISTS companies (
    ticker TEXT PRIMARY KEY,
    company_name TEXT,
    cik TEXT,
    sector TEXT,
    industry TEXT,
    exchange TEXT,
    archetype TEXT CHECK (archetype IN ('compounder', 'cyclical', 'transition_capex', 'deep_value', 'real_asset_royalty', 'cyclical_compounder') OR archetype IS NULL),
    archetype_confirmed_by_owner INTEGER NOT NULL DEFAULT 0, -- 0=未确认/AI建议, 1=Owner已拍板
    notes_summary TEXT,
    updated_at TEXT NOT NULL
);

-- 2. 财务周期指标表（季度与年度共用，通过 period_type 区分）
CREATE TABLE IF NOT EXISTS financial_periods (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL REFERENCES companies(ticker) ON DELETE CASCADE,
    period_type TEXT NOT NULL CHECK (period_type IN ('annual', 'quarterly')),
    fiscal_year INTEGER NOT NULL,
    fiscal_period TEXT NOT NULL, -- 'FY' 或 'Q1'/'Q2'/'Q3'/'Q4'
    period_end_date TEXT NOT NULL, -- YYYY-MM-DD
    filing_date TEXT,              -- YYYY-MM-DD
    currency TEXT NOT NULL DEFAULT 'USD',
    source TEXT NOT NULL,          -- 例如 'fmp' 或 'sec_edgar'

    -- 利润表原始核心项
    revenue REAL,
    gross_profit REAL,
    operating_income REAL,
    ebitda REAL,
    net_income REAL,
    eps_diluted REAL,
    interest_expense REAL,

    -- 现金流量表核心项（注意：capex 按正数现金流出绝对值或统一口径说明，入库统一约定为正数表示资本开支投入）
    ocf REAL,                      -- Operating Cash Flow
    capex REAL,                    -- Capital Expenditure（统一存非负投入额）
    sbc REAL,                      -- Stock-Based Compensation
    depreciation_amortization REAL,
    fcf_standard REAL,             -- OCF - CapEx
    fcf_ex_sbc REAL,               -- OCF - CapEx - SBC

    -- 资产负债表与补充项
    cash_and_st_inv REAL,
    total_debt REAL,
    net_debt REAL,                 -- total_debt - cash_and_st_inv
    shareholders_equity REAL,
    tangible_book_value REAL,
    inventory REAL,
    accounts_receivable REAL,
    accounts_payable REAL,
    diluted_shares REAL,
    rpo_backlog REAL,              -- 剩余履约义务（如披露，否则 NULL）

    -- 确定性衍生比率（由 metrics_engine 计算；分母<=0或缺失时为 NULL）
    gross_margin REAL,             -- gross_profit / revenue
    operating_margin REAL,         -- operating_income / revenue
    roic REAL,                     -- NOPAT / Invested Capital
    capex_to_dep REAL,             -- capex / depreciation_amortization
    ocf_to_capex REAL,             -- ocf / capex
    dio REAL,                      -- 存货周转天数
    dso REAL,                      -- 应收周转天数
    net_debt_to_ebitda REAL,       -- net_debt / ebitda (年度或TTM口径注明)
    interest_coverage REAL,        -- operating_income / interest_expense
    sbc_to_revenue REAL,           -- sbc / revenue

    updated_at TEXT NOT NULL,
    UNIQUE(ticker, period_type, period_end_date)
);

-- 3. 估值与历史周期分位快照表
CREATE TABLE IF NOT EXISTS valuation_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL REFERENCES companies(ticker) ON DELETE CASCADE,
    snapshot_date TEXT NOT NULL,   -- YYYY-MM-DD
    price REAL,
    market_cap REAL,
    enterprise_value REAL,
    pe_ttm REAL,
    pb REAL,
    ev_sales REAL,
    ev_ebitda REAL,
    ev_ebit REAL,
    fcf_yield_standard REAL,       -- FCF_TTM_standard / Market Cap
    fcf_yield_ex_sbc REAL,         -- FCF_TTM_ex_sbc / Market Cap
    net_buyback_yield REAL,        -- 过去12个月净股本变化率（正值代表净缩减）
    dividend_yield REAL,
    -- 历史周期分位（0.0 ~ 1.0，基于可用历史期间，不足样本时 NULL）
    pb_hist_percentile REAL,
    ev_sales_hist_percentile REAL,
    ev_ebitda_hist_percentile REAL,
    fcf_yield_ex_sbc_hist_percentile REAL,
    history_years_used REAL,
    source TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(ticker, snapshot_date)
);

-- 4. 内部人交易流水表（来自 Form 4 / FMP Insider）
CREATE TABLE IF NOT EXISTS insider_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL REFERENCES companies(ticker) ON DELETE CASCADE,
    trade_uid TEXT NOT NULL,       -- 幂等去重键
    filing_date TEXT,
    transaction_date TEXT,
    insider_name TEXT,
    insider_title TEXT,
    transaction_type TEXT,         -- 'P-Purchase', 'S-Sale', 'M-Exercise' 等
    is_10b5_1 INTEGER,             -- 1=自动计划交易, 0=自主交易, NULL=未披露
    shares REAL,
    price REAL,
    total_value REAL,
    source TEXT NOT NULL,
    source_doc TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE(ticker, trade_uid)
);

-- 5. 流水线运行审计日志表
CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id TEXT PRIMARY KEY,
    module_name TEXT NOT NULL,
    ticker TEXT,
    status TEXT NOT NULL CHECK (status IN ('running', 'success', 'partial', 'failed')),
    records_written INTEGER NOT NULL DEFAULT 0,
    message TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);
