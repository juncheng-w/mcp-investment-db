# Contributing to US Value & Cycle Research DB Harness

Thank you for your interest in contributing! Please review our engineering principles before opening a pull request.

## Engineering Rules

1. **Controlled Dependencies (`ADR-024`)**: All 11 current modules in `modules/` run strictly on the **Python 3.12+ standard library**. While V2.0 lifted the strict "stay ultra-lightweight" dogma, any new third-party package still requires an approved RFC documenting rationale, alternatives, host memory impact, and pinned versions.
2. **Respect Four-Layer & Dual-Track Isolation (`ADR-011`, `ADR-028`, `ADR-030`)**:
   - `L0` (`core_store`, `sec_ingestor`, `market_ingestor`, `metrics_engine`, `virtual_clock`) must remain 100% deterministic—never call LLMs here.
   - `L1` (`qualitative_curator`, `delta_monitor`) must never read `04_owner_notes/` (anti-confirmation-bias boundary) or import `logic_vcs`/`web_console`.
   - `L2` shares domain services (`briefing_engine`, `logic_vcs`) across two isolated interaction tracks: `web_console` (human UI, direct save = implicit commit to `logic_vcs`) and `mcp_server` (AI proxy, mandatory `propose -> confirm -> commit` + `_history/` snapshots).
3. **No Silent Data Fabrication**: Never swallow exceptions silently (`except: pass`) or substitute `0` for missing financial facts without an explicit, documented accounting rule.
4. **Locked Foundation Modules**: Changes to `contracts/`, `core_store`, `sec_ingestor`, `market_ingestor`, `metrics_engine`, or `virtual_clock` require an `Approved`/`In Progress` RFC declaring allowed unlock paths before implementation.
5. **Keep Private Data Out of Git**: Never commit `.env`, `data/`, `runs/`, `.backups/`, `AGENTS.local.md`, personal emails, domains, or real API keys.

## Running the Verification Gate & Tests

Every bug fix or feature must include offline unit tests under `modules/<module>/tests/` (and cross-module smoke coverage under `tests/` when applicable) and pass the unified V2.0 governance gate:

```bash
# Full gate: AST isolation, contract sync, locked zones, anti-bloat, docs, all 11 modules + scripts + E2E tests
python3 scripts/verify.py

# Fast static checks only (no unit tests)
python3 scripts/verify.py --fast
```

## Documentation & ADRs

- Architectural or cross-module contract changes should create `docs/adr/ADR-0XX-<slug>.md`, append an index row to [`DECISIONS.md`](DECISIONS.md), and update [`ARCHITECTURE.md`](ARCHITECTURE.md) if module responsibilities or entities change.
- See [`STANDARDS.md`](STANDARDS.md), [`INTENT.md`](INTENT.md), [`AGENTS.md`](AGENTS.md), and [`docs/BOARD.md`](docs/BOARD.md) for the complete governance workflow.
