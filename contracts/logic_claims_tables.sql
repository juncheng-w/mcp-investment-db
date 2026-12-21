-- RFC-002 Future Uncertainty Lifecycle & Event Impact Tables (coexists in logic_vcs.sqlite).
-- Controlled vocabularies MUST stay strictly synced with contracts/logic_vcs_vocab.json.
-- Inherits ADR-011 L1 blind isolation because logic_vcs.sqlite resides under 04_owner_notes/_vcs/.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS logic_claims (
    claim_id TEXT PRIMARY KEY,
    claim_group_id TEXT NOT NULL,
    supersedes_claim_id TEXT REFERENCES logic_claims(claim_id),
    created_commit_id TEXT NOT NULL REFERENCES logic_commits(commit_id),
    scope TEXT NOT NULL CHECK (scope IN ('macro', 'theme', 'ticker')),
    target_id TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT 'main',
    short_label TEXT NOT NULL CHECK (length(short_label) > 0 AND length(short_label) <= 40),
    claim_text TEXT NOT NULL CHECK (length(trim(claim_text)) > 0),
    claim_type TEXT NOT NULL CHECK (claim_type IN (
        'fundamental_metric', 'industry_cycle', 'competitive_moat',
        'catalyst_event', 'macro_regime', 'kill_condition'
    )),
    as_of_date TEXT NOT NULL,
    horizon_start_date TEXT,
    horizon_end_date TEXT,
    horizon_precision TEXT NOT NULL DEFAULT 'day' CHECK (horizon_precision IN (
        'day', 'month', 'quarter', 'event', 'open_ended'
    )),
    review_date TEXT,
    milestones_json TEXT,
    prob_estimate REAL CHECK (prob_estimate IS NULL OR (prob_estimate >= 0.01 AND prob_estimate <= 0.99)),
    uncertainty_band TEXT CHECK (uncertainty_band IS NULL OR uncertainty_band IN (
        'low', 'medium', 'high', 'extreme'
    )),
    observable_metric TEXT,
    falsification_rule TEXT,
    status TEXT NOT NULL CHECK (status IN (
        'open', 'under_review', 'confirmed', 'partially_confirmed',
        'falsified', 'expired_unresolved', 'superseded'
    )),
    resolved_at TEXT,
    resolved_by_commit_id TEXT REFERENCES logic_commits(commit_id),
    resolution_note TEXT,
    recorded_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS claim_event_impacts (
    impact_id TEXT PRIMARY KEY,
    claim_id TEXT NOT NULL REFERENCES logic_claims(claim_id),
    event_source TEXT NOT NULL CHECK (event_source IN (
        'sec_filing', 'delta_event_inbox', 'earnings_call', 'synthetic_sim', 'manual'
    )),
    event_ref TEXT NOT NULL CHECK (length(trim(event_ref)) > 0),
    event_published_at TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    impact_direction TEXT NOT NULL CHECK (impact_direction IN (
        'reinforces', 'challenges', 'invalidates', 'inconclusive'
    )),
    impact_weight TEXT NOT NULL DEFAULT 'medium' CHECK (impact_weight IN (
        'low', 'medium', 'high'
    )),
    summary TEXT NOT NULL CHECK (length(trim(summary)) > 0),
    resulting_commit_id TEXT REFERENCES logic_commits(commit_id),
    recorded_at TEXT NOT NULL,
    CHECK (substr(event_published_at, 1, 10) <= substr(observed_at, 1, 10))
);

CREATE INDEX IF NOT EXISTS idx_logic_claims_lookup
    ON logic_claims (scope, target_id, branch, status);
CREATE INDEX IF NOT EXISTS idx_logic_claims_group
    ON logic_claims (claim_group_id);
CREATE INDEX IF NOT EXISTS idx_logic_claims_created_commit
    ON logic_claims (created_commit_id);
CREATE INDEX IF NOT EXISTS idx_logic_claims_review_date
    ON logic_claims (review_date);
CREATE INDEX IF NOT EXISTS idx_logic_claims_horizon_end
    ON logic_claims (horizon_end_date);
CREATE INDEX IF NOT EXISTS idx_claim_event_impacts_claim
    ON claim_event_impacts (claim_id);
CREATE INDEX IF NOT EXISTS idx_claim_event_impacts_event_ref
    ON claim_event_impacts (event_ref);

-- Immutability triggers: uncertainty collapses forward and is never rewritten retroactively.
CREATE TRIGGER IF NOT EXISTS trg_logic_claims_no_delete
BEFORE DELETE ON logic_claims
BEGIN
    SELECT RAISE(ABORT, 'logic_claims is append-only/collapsible; DELETE is forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_logic_claims_terminal_immutable
BEFORE UPDATE ON logic_claims
WHEN OLD.status IN ('confirmed', 'partially_confirmed', 'falsified', 'expired_unresolved', 'superseded')
BEGIN
    SELECT RAISE(ABORT, 'Terminal logic_claims cannot be modified');
END;

CREATE TRIGGER IF NOT EXISTS trg_logic_claims_core_immutable
BEFORE UPDATE ON logic_claims
WHEN NEW.claim_id IS NOT OLD.claim_id
  OR NEW.claim_group_id IS NOT OLD.claim_group_id
  OR NEW.supersedes_claim_id IS NOT OLD.supersedes_claim_id
  OR NEW.created_commit_id IS NOT OLD.created_commit_id
  OR NEW.scope IS NOT OLD.scope
  OR NEW.target_id IS NOT OLD.target_id
  OR NEW.branch IS NOT OLD.branch
  OR NEW.claim_text IS NOT OLD.claim_text
  OR NEW.claim_type IS NOT OLD.claim_type
  OR NEW.as_of_date IS NOT OLD.as_of_date
  OR NEW.prob_estimate IS NOT OLD.prob_estimate
  OR NEW.recorded_at IS NOT OLD.recorded_at
BEGIN
    SELECT RAISE(ABORT, 'Immutable logic_claims fields cannot be rewritten; supersede with a new claim');
END;

CREATE TRIGGER IF NOT EXISTS trg_claim_event_impacts_no_delete
BEFORE DELETE ON claim_event_impacts
BEGIN
    SELECT RAISE(ABORT, 'claim_event_impacts is append-only; DELETE is forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_claim_event_impacts_no_update
BEFORE UPDATE ON claim_event_impacts
WHEN OLD.resulting_commit_id IS NOT NULL
  OR NEW.impact_id IS NOT OLD.impact_id
  OR NEW.claim_id IS NOT OLD.claim_id
  OR NEW.event_source IS NOT OLD.event_source
  OR NEW.event_ref IS NOT OLD.event_ref
  OR NEW.event_published_at IS NOT OLD.event_published_at
  OR NEW.observed_at IS NOT OLD.observed_at
  OR NEW.impact_direction IS NOT OLD.impact_direction
  OR NEW.impact_weight IS NOT OLD.impact_weight
  OR NEW.summary IS NOT OLD.summary
  OR NEW.recorded_at IS NOT OLD.recorded_at
BEGIN
    SELECT RAISE(ABORT, 'claim_event_impacts only allows linking resulting_commit_id once from NULL');
END;
