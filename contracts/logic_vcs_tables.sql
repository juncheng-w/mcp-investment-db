-- ============================================================================
-- Layer 4 / L2: Logic VCS DB (data/04_owner_notes/_vcs/logic_vcs.sqlite)
-- Authoritative schema contract for RFC-001 Git-like Logic Version Control.
-- Rules:
--   1. L2 only — L0 and L1 blind modules MUST NOT access this database.
--   2. Append-only immutability on blobs, commits, snapshots, and upstream refs
--      (enforced by BEFORE UPDATE / BEFORE DELETE ABORT triggers).
--   3. Missing objective values MUST be stored as NULL, never fabricated as 0.
--   4. Controlled enums MUST match contracts/logic_vcs_vocab.json (SSOT).
-- ============================================================================

PRAGMA foreign_keys = ON;

-- 1. Content-addressable immutable Markdown blob store
CREATE TABLE IF NOT EXISTS logic_blobs (
    blob_hash TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    byte_size INTEGER NOT NULL CHECK (byte_size >= 0),
    created_at TEXT NOT NULL
);

-- 2. Immutable commit DAG (supports future branching & Epic A logic ratings)
CREATE TABLE IF NOT EXISTS logic_commits (
    commit_id TEXT PRIMARY KEY,
    parent_commit_id TEXT REFERENCES logic_commits(commit_id),
    merge_parent_id TEXT REFERENCES logic_commits(commit_id),
    branch TEXT NOT NULL DEFAULT 'main',
    scope TEXT NOT NULL CHECK (scope IN ('macro', 'theme', 'ticker')),
    target_id TEXT NOT NULL,
    blob_hash TEXT NOT NULL REFERENCES logic_blobs(blob_hash),
    diff_from_parent TEXT,
    committed_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    effective_date TEXT NOT NULL,
    source_channel TEXT NOT NULL CHECK (source_channel IN ('mcp_commit', 'manual_sync', 'revert', 'genesis_import')),
    proposal_id TEXT,
    reverted_commit_id TEXT REFERENCES logic_commits(commit_id),
    author TEXT NOT NULL DEFAULT 'owner',
    action_type TEXT NOT NULL CHECK (action_type IN ('create', 'add', 'revise', 'overturn', 'confirm_review', 'revert', 'genesis_import')),
    commit_message TEXT NOT NULL,
    display_title TEXT,
    driver_category TEXT CHECK (driver_category IN ('initial_thesis', 'earnings_or_filing', 'macro_shift', 'industry_cycle', 'valuation_change', 'kill_criteria_triggered', 'management_credibility', 'periodic_review', 'other') OR driver_category IS NULL),
    stance TEXT CHECK (stance IN ('high_conviction', 'constructive', 'neutral_watch', 'cautious', 'falsified', 'excluded') OR stance IS NULL),
    confidence TEXT CHECK (confidence IN ('high', 'medium', 'low') OR confidence IS NULL),
    holding_horizon TEXT CHECK (holding_horizon IN ('short', 'medium', 'long') OR holding_horizon IS NULL),
    next_review_date TEXT,
    archetype TEXT,
    risk_traits_json TEXT,
    linked_themes_json TEXT,
    is_backfilled INTEGER NOT NULL DEFAULT 0 CHECK (is_backfilled IN (0, 1)),
    ext_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_logic_commits_target_time
    ON logic_commits (scope, target_id, branch, committed_at);

CREATE INDEX IF NOT EXISTS idx_logic_commits_effective_date
    ON logic_commits (effective_date);

CREATE INDEX IF NOT EXISTS idx_logic_commits_branch_target_eff
    ON logic_commits (branch, scope, target_id, effective_date);

-- 3. Frozen Point-in-Time objective context snapshot (1:1 per commit)
CREATE TABLE IF NOT EXISTS commit_context_snapshots (
    commit_id TEXT PRIMARY KEY REFERENCES logic_commits(commit_id),
    captured_at TEXT NOT NULL,
    price REAL,
    price_date TEXT,
    market_cap REAL,
    enterprise_value REAL,
    pe_ttm REAL,
    pb REAL,
    ev_sales REAL,
    ev_ebitda REAL,
    fcf_yield_ex_sbc REAL,
    pb_hist_percentile REAL,
    ev_sales_hist_percentile REAL,
    ev_ebitda_hist_percentile REAL,
    fcf_yield_ex_sbc_hist_percentile REAL,
    latest_fiscal_period TEXT,
    latest_filing_date TEXT,
    tracking_tier TEXT,
    strike_zone_val_pctile REAL,
    curated_kb_updated_at TEXT,
    curated_kb_sha256 TEXT,
    evidence_links_sha256 TEXT,
    context_extra_json TEXT
);

-- 4. Cross-layer causal upstream dependency references
CREATE TABLE IF NOT EXISTS commit_upstream_refs (
    commit_id TEXT NOT NULL REFERENCES logic_commits(commit_id),
    upstream_scope TEXT NOT NULL CHECK (upstream_scope IN ('macro', 'theme')),
    upstream_target_id TEXT NOT NULL,
    upstream_commit_id TEXT REFERENCES logic_commits(commit_id),
    PRIMARY KEY (commit_id, upstream_scope, upstream_target_id)
);

CREATE INDEX IF NOT EXISTS idx_commit_upstream_refs_target
    ON commit_upstream_refs (upstream_scope, upstream_target_id);

-- 5. Mutable branch HEAD pointers (analogous to .git/refs/heads/*)
CREATE TABLE IF NOT EXISTS logic_refs (
    scope TEXT NOT NULL CHECK (scope IN ('macro', 'theme', 'ticker')),
    target_id TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT 'main',
    head_commit_id TEXT NOT NULL REFERENCES logic_commits(commit_id),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (scope, target_id, branch)
);

-- 6. Named tags (single-target tag or global milestone snapshot tag when scope IS NULL)
CREATE TABLE IF NOT EXISTS logic_tags (
    tag_name TEXT PRIMARY KEY,
    scope TEXT CHECK (scope IN ('macro', 'theme', 'ticker') OR scope IS NULL),
    target_id TEXT,
    commit_id TEXT REFERENCES logic_commits(commit_id),
    snapshot_heads_json TEXT,
    note TEXT,
    created_at TEXT NOT NULL
);

-- ============================================================================
-- Append-only immutability enforcement triggers
-- ============================================================================

CREATE TRIGGER IF NOT EXISTS trg_logic_blobs_no_update
BEFORE UPDATE ON logic_blobs
BEGIN
    SELECT RAISE(ABORT, 'logic_blobs is append-only; UPDATE is forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_logic_blobs_no_delete
BEFORE DELETE ON logic_blobs
BEGIN
    SELECT RAISE(ABORT, 'logic_blobs is append-only; DELETE is forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_logic_commits_no_update
BEFORE UPDATE ON logic_commits
BEGIN
    SELECT RAISE(ABORT, 'logic_commits is append-only; UPDATE is forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_logic_commits_no_delete
BEFORE DELETE ON logic_commits
BEGIN
    SELECT RAISE(ABORT, 'logic_commits is append-only; DELETE is forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_commit_context_snapshots_no_update
BEFORE UPDATE ON commit_context_snapshots
BEGIN
    SELECT RAISE(ABORT, 'commit_context_snapshots is append-only; UPDATE is forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_commit_context_snapshots_no_delete
BEFORE DELETE ON commit_context_snapshots
BEGIN
    SELECT RAISE(ABORT, 'commit_context_snapshots is append-only; DELETE is forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_commit_upstream_refs_no_update
BEFORE UPDATE ON commit_upstream_refs
BEGIN
    SELECT RAISE(ABORT, 'commit_upstream_refs is append-only; UPDATE is forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_commit_upstream_refs_no_delete
BEFORE DELETE ON commit_upstream_refs
BEGIN
    SELECT RAISE(ABORT, 'commit_upstream_refs is append-only; DELETE is forbidden');
END;
