# US Value & Cycle Research DB Harness

**English** | [简体中文](README_CN.md)

A **zero-third-party-dependency** US equity fundamental & cycle research database and **Model Context Protocol (MCP)** server built entirely on the Python standard library.

Instead of one-off AI chat summaries, this system maintains a compounding, local-first research repository where **deterministic code** handles SEC EDGAR filings, XBRL accounting, market history, and valuation percentiles, while **blind-audited LLMs** extract citation-verified qualitative dossiers and monitor thesis-breaking deltas—exposed to external AI clients over **Streamable HTTP + OAuth 2.1** or local **`stdio`**.

> **Disclaimer**: This project is an open-source research database and engineering tool for personal study and fundamental analysis workflows. It does **not** provide investment advice, buy/sell recommendations, or price targets.

---

## Key Highlights

- **Zero Third-Party Dependencies**: All 8 modules run strictly on the **Python 3.12+ standard library** (`sqlite3`, `urllib`, `http.server`, `xml.etree`, `smtplib`, `unittest`). No `pip install`, no Docker, ~35 MB idle RSS—runs comfortably on low-memory Linux VPS instances.
- **Four-Layer Isolation Against Hallucination & Confirmation Bias (`ADR-011`)**:
  - **L0 Deterministic Core** (`core_store`, `sec_ingestor`, `market_ingestor`, `metrics_engine`): Pure code ingestion, XBRL/Form 4 parsing, dual-basis FCF (standard & ex-SBC), ROIC, cycle valuation percentiles, and diffs. **Zero LLM calls.**
  - **L1 Blind-Audited AI Curators** (`qualitative_curator`, `delta_monitor`): Read only raw filings and deterministic metrics; **strictly blocked from reading human notes** (`04_owner_notes/`) to avoid confirmation bias.
  - **L2 Human Cockpit & MCP Gateway** (`04_owner_notes/`, `evidence_links.json`, `mcp_server`): Three-scope note hierarchy (`macro` / `theme` / `ticker`) protected by **two-phase commit** (`propose -> confirm -> commit`) and automatic `_history/` snapshot rollback.
  - **L3 External Strategic AI**: Connects via MCP (`Streamable HTTP + OAuth 2.1` or `stdio`) to query zero-token deterministic dossiers, debate theses, and dispatch single-concurrency background jobs.
- **Verbatim Citation Gate**: Every qualitative claim extracted by LLMs must pass schema and anchor-existence verification against real SEC filings (`10-K`, `20-F`, `10-Q`, `8-K`, `6-K`, `DEF 14A`) or manually registered earnings transcripts.
- **Archetype-Aware Analysis**: Computes all financial metrics uniformly at the storage layer, then routes analysis, peer matrices, and red-team kill criteria by company archetype (`compounder`, `cyclical`, `transition_capex`, `deep_value`).
- **Built-in MCP Server (17 Tools)**:
  - Zero-token read tools (`list_companies`, `get_decision_dossier`, `search_raw_filings`, `get_evidence_links`, `get_latest_briefing`, `get_job_status`, `get_api_cost_summary`).
  - Dynamic tracking & delta tools (`check_deltas`, `manage_tracking_policy`, `ingest_market_event`).
  - Two-phase owner note management (`propose_owner_note_update`, `commit_owner_note_update`, `rollback_owner_note`).
  - Serial background dispatchers (`dispatch_ingest_and_metrics`, `dispatch_curate`, `dispatch_briefing`, `dispatch_tracking_cycle`) with deduplication, SSE streaming heartbeats, and optional SMTP progress/cost notifications.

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
| 2 | `sec_ingestor` | `modules/sec_ingestor/` | SEC EDGAR `submissions`, `companyfacts` (10–15y XBRL), `10-K/20-F/10-Q/8-K/6-K/DEF 14A`, `Form 4` XML |
| 3 | `market_ingestor` | `modules/market_ingestor/` | 10-year daily price history (with `curl --http2` fallback on 429) & manual transcript ingestion |
| 4 | `metrics_engine` | `modules/metrics_engine/` | Pure deterministic financial metrics, dual FCF, ROIC, cycle percentiles, insider flow & CSV export |
| 5 | `qualitative_curator` | `modules/qualitative_curator/` | Tiered LLM extraction (`extractor` / `auditor` / `repair`) with verbatim citation gate |
| 6 | `briefing_engine` | `modules/briefing_engine/` | Research mandate execution, peer matrix, Map-Reduce resumable briefings, evidence backlinks & Obsidian sync |
| 7 | `delta_monitor` | `modules/delta_monitor/` | Hold-period diffing, Yahoo RSS + event inbox triage funnel, priority-gated escalation & Theme propagation |
| 8 | `mcp_server` | `modules/mcp_server/` | Zero-dependency Streamable HTTP (`/mcp`) + OAuth 2.1 & `stdio` MCP server (17 tools, serial job queue) |

---

## Quick Start

### 1. Prerequisites
- **Python 3.12+** (tested on Python 3.13)
- Optional: `curl` in `PATH` (used automatically as HTTP/2 fallback if Yahoo Finance rate-limits `urllib`)
- An email address for the SEC EDGAR `User-Agent` header (required by SEC fair-access policy)
- An OpenAI-compatible LLM API key (DeepSeek, Google Gemini OpenAI endpoint, or any custom provider) for `L1`/`L2` qualitative pipelines (`L0` ingestion and metrics work with **zero API keys**)

### 2. Configure Environment
```bash
cp .env.example .env
```
Edit `.env` and fill in at minimum:
- `SEC_USER_AGENT=YourAppName your_email@example.com`
- Optional for AI curation/briefings: `DEEPSEEK_API_KEY` and/or `GOOGLE_API_KEY` (and model tier routing `LLM_MODEL_FAST`, `LLM_MODEL_CURATOR`, `LLM_MODEL_REASONER`)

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

### 4. Run Qualitative Curation & Delta Monitoring (Optional, requires LLM API key)
```bash
# Extract citation-verified qualitative profile, timeline, promises, and red-team criteria
python3 -m modules.qualitative_curator curate V

# Run deterministic + optional AI delta check
python3 -m modules.delta_monitor check V

# Run daily serial dynamic tracking cycle (SEC + market + RSS triage)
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

## Running Tests

All 8 modules include offline `unittest` suites (no live network calls required):

```bash
for m in core_store sec_ingestor market_ingestor metrics_engine qualitative_curator briefing_engine delta_monitor mcp_server; do
  echo "=== Testing $m ==="
  python3 -m unittest discover -s "modules/$m/tests" || exit 1
done
```

---

## Project Documentation

- [`ARCHITECTURE.md`](ARCHITECTURE.md) — Module boundaries, data flow, and stability tiers
- [`SPEC.md`](SPEC.md) — System specification, archetypes, and non-goals
- [`DECISIONS.md`](DECISIONS.md) — Architecture Decision Records (`ADR-001` through `ADR-017`)
- [`STANDARDS.md`](STANDARDS.md) — Multi-agent modular engineering constitution
- [`contracts/README.md`](contracts/README.md) — Cross-module JSON Schemas, SQL DDL, and archetype definitions
- [`CONTRIBUTING.md`](CONTRIBUTING.md) — Contribution workflow and testing requirements
- [`SECURITY.md`](SECURITY.md) — Security hygiene and vulnerability reporting

---

## License

Released under the [MIT License](LICENSE).
