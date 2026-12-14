# Contributing to US Value & Cycle Research DB Harness

Thank you for your interest in contributing! Please review our engineering principles before opening a pull request.

## Engineering Rules

1. **Zero Third-Party Dependencies**: All 8 modules in `modules/` must use **Python 3.12+ standard library only**. Do not introduce external packages (`pandas`, `requests`, `yfinance`, `fastapi`, etc.) without an approved ADR.
2. **Respect Four-Layer Isolation (`ADR-011`)**:
   - `L0` (`core_store`, `sec_ingestor`, `market_ingestor`, `metrics_engine`) must remain 100% deterministic—never call LLMs here.
   - `L1` (`qualitative_curator`, `delta_monitor`) must never read `04_owner_notes/` (anti-confirmation-bias boundary).
   - `L2` (`mcp_server`) must preserve two-phase commit (`propose -> confirm -> commit`) and `_history/` snapshots for owner notes.
3. **No Silent Data Fabrication**: Never swallow exceptions silently (`except: pass`) or substitute `0` for missing financial facts without an explicit, documented accounting rule.
4. **Locked Foundation Modules**: Changes to `contracts/`, `core_store`, `sec_ingestor`, `market_ingestor`, or `metrics_engine` require an RFC/Issue explaining root cause, contract impact, and backward compatibility before implementation.
5. **Keep Private Data Out of Git**: Never commit `.env`, `data/`, `runs/`, `.backups/`, `AGENTS.local.md`, personal emails, domains, or real API keys.

## Running the Test Suite

Every bug fix or feature must include offline unit tests under `modules/<module>/tests/` and pass the full 8-module suite:

```bash
for m in core_store sec_ingestor market_ingestor metrics_engine qualitative_curator briefing_engine delta_monitor mcp_server; do
  echo "=== Testing $m ==="
  python3 -m unittest discover -s "modules/$m/tests" || exit 1
done
```

## Documentation & ADRs

- Architectural or cross-module contract changes should append a new entry to [`DECISIONS.md`](DECISIONS.md) and update [`ARCHITECTURE.md`](ARCHITECTURE.md) if module responsibilities change.
- See [`STANDARDS.md`](STANDARDS.md) for the complete engineering constitution.
