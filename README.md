# US Value & Cycle Research DB Harness

**English** | [简体中文](README_CN.md)

A **local-first, Python-standard-library-backed** US equity fundamental & cycle research database with a Git-like logic version store (`logic_vcs`), virtual clock sandbox (`virtual_clock`), modular web console (`web_console`), and **Model Context Protocol (MCP)** server (`v2.3.0`).

Instead of one-off AI chat summaries, this system maintains a compounding, local-first research repository where **deterministic code** handles SEC EDGAR filings, XBRL accounting, market history, and valuation percentiles, while **blind-audited LLMs** extract citation-verified qualitative dossiers and monitor thesis-breaking deltas—exposed to external AI clients over **Streamable HTTP + OAuth 2.1** or local **`stdio`**.

In V2.x daily workflows, you read news and discuss theses with your web-connected external AI, then capture concise slow-moving theses plus three-mode lifecycle claims (`standing` / `guardrail` / `forecast`) and structured `claim_rules` (`metric_rule` / `filing_fact` / `event_watch`)—reviewed visually in the **Entity Detail Workbench** and progressive **Bitemporal Horizon Chart** (`web_console`) or via compact Markdown projections in MCP.

> **Disclaimer**: This project is an open-source research database and engineering tool for personal study and fundamental analysis workflows. It does **not** provide investment advice, buy/sell recommendations, or price targets.

---

## Key Highlights

- **Pure Python Stdlib Baseline & Controlled Evolution (`ADR-024`)**: All 11 current modules run strictly on the **Python 3.12+ standard library** (`sqlite3`, `urllib`, `http.server`, `xml.etree`, `smtplib`, `unittest`) with zero-build native ES modules for the web console. New V2.0 third-party dependencies are allowed only via approved RFC with pinned versions and memory assessment.
- **Four-Layer Isolation & Dual-Track L2 Surfaces (`ADR-011`, `ADR-028`, `ADR-030`)**:
  - **L0 Deterministic Core** (`core_store`, `sec_ingestor`, `market_ingestor`, `metrics_engine`, `virtual_clock`): Pure code ingestion, XBRL/Form 4 parsing, dual-basis FCF (standard & ex-SBC), ROIC, cycle valuation percentiles, and isolated past/future clock simulation. **Zero LLM calls.**
  - **L1 Blind-Audited AI Curators** (`qualitative_curator`, `delta_monitor`): Read only raw filings and deterministic metrics; **strictly blocked from reading human notes** (`04_owner_notes/`) or importing `logic_vcs`/`web_console`.
  - **L2 Shared Domain Services + Dual-Track Surfaces** (`briefing_engine`, `logic_vcs` + `web_console` / `mcp_server`): `web_console` provides the human dashboard, entity detail workbench, and native SVG bitemporal horizon chart (direct human saves commit to `logic_vcs`); `mcp_server` exposes 28 compact tools & 5 prompts for external AI proxies (owner-note edits require `propose -> confirm -> commit` + `_history/` snapshots).
  - **L3 External Strategic AI**: Connects via MCP (`Streamable HTTP + OAuth 2.1` or `stdio`) to query zero-token deterministic dossiers, debate theses, and dispatch single-concurrency background jobs.
- **Verbatim Citation Gate**: Every qualitative claim extracted by LLMs must pass schema and anchor-existence verification against real SEC filings (`10-K`, `20-F`, `40-F`, `10-Q`, `8-K`, `6-K`, `DEF 14A`) or manually registered earnings transcripts.
- **Archetype-Aware Analysis**: Computes all financial metrics uniformly at the storage layer, then routes analysis, peer matrices, and red-team kill criteria by company archetype (`compounder`, `cyclical`, `transition_capex`, `deep_value`, `real_asset_royalty`, `cyclical_compounder`) plus deterministic risk traits.
- **Built-in MCP Server (28 Tools & 5 Prompt Templates)**:
  - Zero-token read tools (`list_companies`, `get_decision_dossier`, `search_raw_filings`, `get_owner_notes`, `get_evidence_links`, `get_latest_briefing`, `get_job_status`, `get_api_cost_summary`).
  - Logic VCS & virtual-clock tools (`logic_vcs` commit log/diff/time-travel/tag/export and `clock_tools` health tick/claims/horizon views).
  - Dynamic tracking & delta tools (`check_deltas`, `manage_tracking_policy`, `ingest_market_event`).
  - Two-phase owner note management (`propose_owner_note_update`, `commit_owner_note_update`, `rollback_owner_note`).
  - Serial background dispatchers (`dispatch_ingest_and_metrics`, `dispatch_curate`, `dispatch_briefing`, `dispatch_tracking_cycle`) with deduplication, SSE streaming heartbeats, and configurable-locale/timezone SMTP progress/cost notifications (`OUTPUT_LANG`, `NOTIFY_TIMEZONE`).
  - Built-in MCP `prompts` (`deep-dive-ticker`, `peer-comparison`, `red-team-audit`, `update-research-note`, `opportunity-scout`) with an English control plane and neutral institutional tone.

---

## Architecture Overview

```text
External Sources (SEC EDGAR XBRL/Filings/Form 4 + Yahoo Finance Chart/RSS + Manual Transcripts)
   │
   ▼  [Pipeline 1: Deterministic Ingestion, Accounting & Citation-Gated Curation]
┌──────────────────────────────────────────────────────────────────────────────┐
│  1. sec_ingestor & market_ingestor ──► Layer 1: Raw Vault (immutable files)  │
│  2. metrics_engine (pure Python)   ──► Layer 2: Metrics DB (SQLite + CSV)    │
│  3. qualitative_curator (tiered    ──► Layer 3: Curated KB (JSON + anchors)  │
│     LLM + verbatim citation gate)                                            │
└──────────────────────────────────────────────────────────────────────────────┘
   │                                              ▲
   │  [Pipeline 2 & 3: Briefings, Deltas & MCP]   │  Layer 4: Owner Notes
   ▼                                              │  (macro / theme / ticker)
┌──────────────────────────────────────────────────────────────────────────────┐
│  4. briefing_engine ──► Peer Matrix, 3-Section Dossiers & Evidence Backlinks │
│  5. delta_monitor   ──► Filing/QoQ Diffs, RSS Triage & Theme Propagation     │
│  6. mcp_server      ──► Streamable HTTP (/mcp + OAuth 2.1) & Local stdio     │
└──────────────────────────────────────────────────────────────────────────────┘
```

### Modules

| # | Module | Path | Role |
| :- | :--- | :--- | :--- |
| 1 | `core_store` | `modules/core_store/` | 4-layer storage layout, `.env` loader, SQLite schema init, manifest & logging utilities |
| 2 | `sec_ingestor` | `modules/sec_ingestor/` | SEC EDGAR `submissions`, `companyfacts` (10–15y XBRL), `10-K/20-F/40-F/10-Q/8-K/6-K/DEF 14A`, `Form 4` XML |
| 3 | `market_ingestor` | `modules/market_ingestor/` | 10-year daily price history (with `curl --http2` fallback on 429) & manual transcript ingestion |
| 4 | `metrics_engine` | `modules/metrics_engine/` | Pure deterministic financial metrics, dual FCF, ROIC, cycle percentiles, insider flow & CSV export |
| 5 | `qualitative_curator` | `modules/qualitative_curator/` | Tiered LLM extraction (`extractor` / `auditor` / `repair`) with verbatim citation gate |
| 6 | `briefing_engine` | `modules/briefing_engine/` | Research mandate execution, peer matrix, Map-Reduce resumable briefings, evidence backlinks & Obsidian sync |
| 7 | `delta_monitor` | `modules/delta_monitor/` | Hold-period diffing, Yahoo RSS + event inbox triage funnel, priority-gated escalation & Theme propagation |
| 8 | `mcp_server` | `modules/mcp_server/` | Streamable HTTP (`/mcp`) + OAuth 2.1 & `stdio` MCP gateway (`tools/` ToolGroup registry, `owner_notes/`, `vcs_tools`, `clock_tools`, 28 tools, 5 prompts, serial job queue) |
| 9 | `logic_vcs` | `modules/logic_vcs/` | L2 Git-like immutable logic version control, Point-in-Time snapshots, `logic_claims` three-mode lifecycle, `claim_rules` PoT rule evaluator, entity workbench service & bitemporal horizon projection |
| 10 | `virtual_clock` | `modules/virtual_clock/` | L0 deterministic `live`/`virtual_past`/`virtual_future` clock, network hard-gate, isolated sandboxes & strict `filing_date <= as_of` PoT reader |
| 11 | `web_console` | `modules/web_console/` | L2 modular web console backend & zero-build ES-module UI featuring the native SVG bitemporal horizon chart (no CDN, no direct SQL) |

---

## LLM Roles & Model Routing

To run the full research pipeline (`qualitative_curator`, `briefing_engine`, and AI-assisted `delta_monitor` / MCP `dispatch_*` workflows), **at least one OpenAI-compatible LLM API key and model routing for the 5 functional AI roles are required**. (Only the L0 deterministic ingestion and SQLite metrics modules run without an LLM key.)

Rather than routing entire modules to a single expensive model, every LLM call in the codebase invokes one of **5 explicit functional roles** (plus the external L3 MCP client):

| Role / Layer | Env Variable (Optional Shorthand Fallback) | Modules | Responsibility |
| :--- | :--- | :--- | :--- |
| **`triage`** | `LLM_MODEL_TRIAGE` (`-> LLM_MODEL_FAST`) | `qualitative_curator`, `delta_monitor` | Extracts 3–5 index highlights from 8-K / DEF 14A filings; batch-triages market/RSS events (`NO_IMPACT` / `REINFORCES` / `CHALLENGES`) and performs initial kill-criteria screening (`SAFE` / `APPROACHING` / `TRIGGERED` / `INSUFFICIENT_DATA`). |
| **`extractor`** | `LLM_MODEL_EXTRACTOR` (`-> LLM_MODEL_FAST`) | `qualitative_curator` | Digests large sliced 10-K/20-F/40-F/10-Q/8-K/6-K/DEF 14A filings and transcripts to extract `profile`, append-only `cycle_timeline`, and `promise_tracker` with verbatim English quotes. |
| **`repair`** | `LLM_MODEL_REPAIR` (`-> LLM_MODEL_FAST`) | `qualitative_curator`, `briefing_engine` | Performs localized JSON/citation or Anchor ID repair when validation gates reject a block, avoiding expensive full re-runs. |
| **`auditor`** | `LLM_MODEL_AUDITOR` (`-> LLM_MODEL_CURATOR`) | `qualitative_curator`, `briefing_engine`, `delta_monitor` | Models downside failure pathways & quantitative `kill_criteria`; runs Map-stage single-company drafts when a briefing covers `> 3` tickers; performs budget-gated Stage B escalation reviews (`core` / `strike_zone` only). |
| **`reasoner`** | `LLM_MODEL_REASONER` | `briefing_engine` | Synthesizes single-pass briefings (`<= 3` tickers) or Stage B Reduce cross-company synthesis and `Theme:` hub evidence links (`> 3` tickers). |
| **External L3 AI** | Connected via MCP client (e.g. Claude, Gemini, Cursor) | `mcp_server` | Queries 0-token dossiers & raw filings, debates theses with the user, proposes scoped `04_owner_notes/` updates (`propose -> confirm -> commit`), and dispatches background pipeline jobs. |

> **Convenience Fallbacks**: Production code never calls `fast` or `curator` directly—`LLM_MODEL_FAST` (for `triage`/`extractor`/`repair`) and `LLM_MODEL_CURATOR` (for `auditor`) exist purely as optional shorthand fallbacks if you prefer a minimal 3-line setup instead of configuring all 5 roles explicitly.

> **Language Separation (`ADR-018`)**: Internal LLM reasoning prompts, MCP tool schemas, and verbatim SEC `quote_snippet` citations always remain in English. Set `OUTPUT_LANG=en` (default) or `OUTPUT_LANG=zh` and `NOTIFY_TIMEZONE=UTC` (or e.g. `Asia/Shanghai`) in `.env` to control generated Markdown reports and SMTP email notifications.

---

## Quick Start

### 1. Prerequisites
- **Python 3.12+** (tested on Python 3.13)
- Optional: `curl` in `PATH` (used automatically as HTTP/2 fallback if Yahoo Finance rate-limits `urllib`)
- An email address for the SEC EDGAR `User-Agent` header (required by SEC fair-access policy)
- An OpenAI-compatible LLM API key (DeepSeek, Google Gemini OpenAI endpoint, or any custom provider) — **required** for `qualitative_curator`, `briefing_engine`, and AI-assisted `delta_monitor` workflows (L0 ingestion and SQLite metrics can run standalone without LLM keys)

### 2. Configure Environment
```bash
cp .env.example .env
```
Edit `.env` and fill in:
- `SEC_USER_AGENT=YourAppName your_email@example.com`
- **Required for the AI pipeline**: at least one provider key (`DEEPSEEK_API_KEY`, `GOOGLE_API_KEY`, or `LLM_API_KEY` + `LLM_BASE_URL`) and model routing for the 5 functional roles (`LLM_MODEL_TRIAGE`, `LLM_MODEL_EXTRACTOR`, `LLM_MODEL_REPAIR`, `LLM_MODEL_AUDITOR`, `LLM_MODEL_REASONER` — or use `LLM_MODEL_FAST` / `LLM_MODEL_CURATOR` as shared fallbacks).
- Optional localization: `OUTPUT_LANG=en` (`en` or `zh`) and `NOTIFY_TIMEZONE=UTC` (e.g. `Asia/Shanghai`).

### 3. Initialize Storage & Run the L0 Deterministic Pipeline
```bash
# 1. Initialize 4-layer data directories and SQLite schema
python3 -m modules.core_store init

# 2. Fetch SEC EDGAR filings, XBRL facts, and Form 4 XML (golden samples: V, MU, ORCL)
python3 -m modules.sec_ingestor fetch V MU ORCL

# 3. Fetch 10-year historical daily prices
python3 -m modules.market_ingestor fetch V MU ORCL

# 4. Deterministically compute financial metrics, valuation percentiles, and export CSVs
python3 -m modules.metrics_engine compute V MU ORCL

# 5. Inspect database status
python3 -m modules.core_store status
```

### 4. Run Qualitative Curation, Briefings & Delta Monitoring (Requires LLM API Key)
```bash
# Extract citation-verified qualitative profile, timeline, promises, and red-team criteria
python3 -m modules.qualitative_curator curate V

# Run deterministic + AI-assisted delta check (use without --with-ai for 0-token deterministic diff)
python3 -m modules.delta_monitor check V --with-ai

# Run daily serial dynamic tracking cycle (SEC + market + RSS triage + budget-gated escalation)
python3 -m modules.delta_monitor track --with-sec
```

### 5. Connect via MCP Server

#### Local `stdio` Mode (IDE / CLI MCP clients)
```json
{
  "mcpServers": {
    "harness-investment-db": {
      "command": "python3",
      "args": ["-m", "modules.mcp_server", "stdio"],
      "cwd": "/path/to/harness"
    }
  }
}
```

#### Remote Streamable HTTP + OAuth 2.1 Mode (Web AI clients)
```bash
# Generate random bearer token, OAuth client credentials, and owner password
python3 -m modules.mcp_server init-auth
# Append generated lines to .env, then start the server:
python3 -m modules.mcp_server serve --host 127.0.0.1 --port 28080
```
See [`deploy/DEPLOY_CLOUD_CN.md`](deploy/DEPLOY_CLOUD_CN.md) and the `systemd` templates in [`deploy/`](deploy/) for running behind Cloudflare Tunnel or a reverse proxy with strict memory guardrails.

---

## Running Verification & Tests

Run the unified V2.0 engineering governance gate (AST isolation, contract sync, locked-zone RFC guard, anti-bloat guard, governance docs checks, all 11 module suites, `scripts/tests`, and cross-module `tests/` E2E smoke tests):

```bash
python3 scripts/verify.py
python3 scripts/verify.py --fast   # static checks only
```

---

## Project Documentation

- [`ARCHITECTURE.md`](ARCHITECTURE.md) — Module boundaries, data flow, locked status table, and Impact Map
- [`INTENT.md`](INTENT.md) — Six core design axioms and AI autonomy matrix
- [`SPEC.md`](SPEC.md) — System specification, archetypes, and non-goals
- [`DECISIONS.md`](DECISIONS.md) — Architecture Decision Records index (`ADR-001` through `ADR-030`)
- [`ROADMAP.md`](ROADMAP.md) & [`docs/BOARD.md`](docs/BOARD.md) — V2.0 roadmap and live execution board
- [`AGENTS.md`](AGENTS.md) — Multi-agent collaboration & operations handbook
- [`STANDARDS.md`](STANDARDS.md) — Multi-agent modular engineering constitution
- [`contracts/README.md`](contracts/README.md) — Cross-module JSON Schemas, SQL DDL, and archetype definitions
- [`CONTRIBUTING.md`](CONTRIBUTING.md) — Contribution workflow and testing requirements
- [`SECURITY.md`](SECURITY.md) — Security hygiene and vulnerability reporting

---

## License

Released under the [MIT License](LICENSE).
