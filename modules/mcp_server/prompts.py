"""MCP prompt templates exposing standard institutional research workflows."""

from __future__ import annotations

from typing import Any

from modules.core_store import validate_ticker


class PromptError(ValueError):
    """Raised when an MCP prompt request references an unknown name or invalid arguments."""


class McpPromptRegistry:
    """Registry for MCP `prompts/list` and `prompts/get` workflow templates."""

    def list_prompts(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "deep-dive-ticker",
                "description": (
                    "Synthesize an evidence-grounded equity research overview for a single ticker "
                    "using deterministic financials, curated qualitative dossiers, and primary SEC filings."
                ),
                "arguments": [
                    {
                        "name": "ticker",
                        "description": "US equity ticker symbol (e.g., AAPL, MSFT).",
                        "required": True,
                    },
                    {
                        "name": "holding_horizon",
                        "description": "Optional evaluation horizon: short, medium, or long.",
                        "required": False,
                    },
                ],
            },
            {
                "name": "peer-comparison",
                "description": (
                    "Compare two or more companies across valuation percentiles, capital intensity, "
                    "balance-sheet leverage, management commentary, and shared Theme links."
                ),
                "arguments": [
                    {
                        "name": "tickers",
                        "description": "Comma-separated list of ticker symbols (e.g., AAPL,MSFT).",
                        "required": True,
                    },
                    {
                        "name": "holding_horizon",
                        "description": "Optional evaluation horizon: short, medium, or long.",
                        "required": False,
                    },
                    {
                        "name": "cycle_thesis",
                        "description": "Optional sector or cycle hypothesis to test across peers.",
                        "required": False,
                    },
                ],
            },
            {
                "name": "red-team-audit",
                "description": (
                    "Audit downside scenarios, falsification criteria, recent deltas, and "
                    "primary-source filing footnotes for a single company."
                ),
                "arguments": [
                    {
                        "name": "ticker",
                        "description": "US equity ticker symbol.",
                        "required": True,
                    },
                ],
            },
            {
                "name": "update-research-note",
                "description": (
                    "Draft and preview a scoped update to 04_owner_notes (macro, theme, or ticker) "
                    "using the mandatory two-phase propose -> user approval -> commit workflow."
                ),
                "arguments": [
                    {
                        "name": "scope",
                        "description": "Target note scope: ticker, macro, or theme.",
                        "required": True,
                    },
                    {
                        "name": "target",
                        "description": "Ticker symbol (for scope=ticker) or Theme:<Slug> (for scope=theme).",
                        "required": False,
                    },
                ],
            },
            {
                "name": "opportunity-scout",
                "description": (
                    "Identify macro/Theme coverage gaps, exclude conflicting in-database names, and "
                    "propose new out-of-database companies or sectors for investigation."
                ),
                "arguments": [
                    {
                        "name": "focus_theme",
                        "description": "Optional Theme:<Slug> or macro angle to scout around.",
                        "required": False,
                    },
                    {
                        "name": "holding_horizon",
                        "description": "Optional evaluation horizon: short, medium, or long.",
                        "required": False,
                    },
                ],
            },
        ]

    def get_prompt(
        self, name: str, arguments: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        args = arguments if isinstance(arguments, dict) else {}

        if name == "deep-dive-ticker":
            raw_t = str(args.get("ticker") or "").strip()
            if not raw_t:
                raise PromptError("Missing required argument: ticker")
            try:
                ticker = validate_ticker(raw_t)
            except ValueError as exc:
                raise PromptError(str(exc)) from exc
            horizon = str(args.get("holding_horizon") or "medium").strip().lower()
            if horizon not in ("short", "medium", "long"):
                horizon = "medium"
            text = (
                f"Conduct a structured fundamental review of {ticker} (evaluation horizon: {horizon}).\n\n"
                "Workflow:\n"
                f"1. Call `get_decision_dossier(tickers=['{ticker}'], detail_level='standard')` to inspect "
                "deterministic financial metrics (TTM, FY, Latest Q), through-cycle valuation percentiles, "
                "source coverage gaps, curated qualitative records, layered research notes, and insider activity.\n"
                f"2. Call `check_deltas(tickers=['{ticker}'], with_ai=False)` to inspect any recent material "
                "filing or metric changes.\n"
                "3. If a key figure, covenant, debt maturity, or footnote detail requires primary-source "
                f"verification, call `search_raw_filings(ticker='{ticker}', keywords=[...])`.\n"
                "4. Present a concise, neutral institutional memo covering: (a) financial trajectory & "
                "valuation context with explicit period labels, (b) management commentary vs. financial "
                "execution, (c) primary downside risks and falsification thresholds, and (d) explicit data gaps "
                "and any out-of-database peers worth benchmarking. Clearly separate verified database facts "
                "from your independent analytical conclusions."
            )
            return {
                "description": f"Structured fundamental deep dive for {ticker}.",
                "messages": [
                    {"role": "user", "content": {"type": "text", "text": text}}
                ],
            }

        if name == "peer-comparison":
            raw_tickers = str(args.get("tickers") or "").strip()
            if not raw_tickers:
                raise PromptError("Missing required argument: tickers")
            parsed_tickers: list[str] = []
            for part in raw_tickers.replace(" ", ",").split(","):
                tok = part.strip()
                if tok:
                    try:
                        parsed_tickers.append(validate_ticker(tok))
                    except ValueError as exc:
                        raise PromptError(str(exc)) from exc
            if len(parsed_tickers) < 2:
                raise PromptError("peer-comparison requires at least 2 valid tickers")
            horizon = str(args.get("holding_horizon") or "medium").strip().lower()
            if horizon not in ("short", "medium", "long"):
                horizon = "medium"
            thesis = str(args.get("cycle_thesis") or "").strip()
            thesis_line = f" Core hypothesis to evaluate: {thesis}." if thesis else ""
            text = (
                f"Compare {', '.join(parsed_tickers)} on a {horizon} holding horizon.{thesis_line}\n\n"
                "Workflow:\n"
                f"1. Call `get_decision_dossier(tickers={parsed_tickers}, detail_level='compact')` and "
                "`get_evidence_links()` to inspect aligned TTM/FY/Latest Q metrics, valuation percentiles, "
                "and shared Theme links.\n"
                "2. Compare relative margins of safety, capital intensity (CapEx/Depreciation, ex-SBC FCF "
                "conversion), balance-sheet leverage, and management execution across peers.\n"
                "3. Highlight shared sector exposures and where peers diverge. Exclude tickers whose Theme "
                "risks or red-team flags conflict with the thesis rather than forcing them in, note any "
                "out-of-database peers worth adding, and clearly separate database facts from analytical views."
            )
            return {
                "description": f"Cross-company comparison for {', '.join(parsed_tickers)}.",
                "messages": [
                    {"role": "user", "content": {"type": "text", "text": text}}
                ],
            }

        if name == "red-team-audit":
            raw_t = str(args.get("ticker") or "").strip()
            if not raw_t:
                raise PromptError("Missing required argument: ticker")
            try:
                ticker = validate_ticker(raw_t)
            except ValueError as exc:
                raise PromptError(str(exc)) from exc
            text = (
                f"Run a focused downside and falsification audit on {ticker}.\n\n"
                "Workflow:\n"
                f"1. Call `get_decision_dossier(tickers=['{ticker}'], detail_level='standard')` and "
                f"`check_deltas(tickers=['{ticker}'], with_ai=False)`.\n"
                f"2. Use `search_raw_filings(ticker='{ticker}', keywords=[...], match_mode='all')` to "
                "verify primary-source risk disclosures, debt covenants, customer/geographic concentration, "
                "or accounting assumptions behind the key kill criteria.\n"
                "3. Summarize: (a) strongest counter-evidence against the existing thesis, (b) mitigating "
                "buffers documented in filings, (c) status of measurable falsification thresholds, and "
                "(d) remaining evidence gaps requiring manual review. Maintain a neutral, non-sensationalist tone."
            )
            return {
                "description": f"Downside and falsification audit for {ticker}.",
                "messages": [
                    {"role": "user", "content": {"type": "text", "text": text}}
                ],
            }

        if name == "update-research-note":
            scope = str(args.get("scope") or "").strip().lower()
            if scope not in ("ticker", "macro", "theme"):
                raise PromptError("scope must be one of: ticker, macro, theme")
            target = str(args.get("target") or "").strip()
            if scope == "ticker":
                if not target:
                    raise PromptError("target (ticker symbol) is required when scope='ticker'")
                try:
                    target = validate_ticker(target)
                except ValueError as exc:
                    raise PromptError(str(exc)) from exc
                target_clause = f"ticker='{target}'"
            elif scope == "theme":
                if not target:
                    raise PromptError("target (Theme:<Slug>) is required when scope='theme'")
                target_clause = f"theme_id='{target}'"
            else:
                target_clause = "macro market note (_macro/MARKET.md)"

            text = (
                f"Prepare a scoped update to `04_owner_notes` (`scope='{scope}'`, {target_clause}).\n\n"
                "Workflow:\n"
                "1. Call `get_owner_notes` directly for the target scope/identifier to inspect existing note text, "
                "`entity_view` (active `standing` / `guardrail` / `forecast` lifecycle claims and drift status), "
                "and `rendered_markdown` (including note-only tickers without a database record).\n"
                "2. Keep the Markdown body concise (slow-moving core thesis only; do not duplicate stale financial "
                "snapshots or long kill-criteria essays in prose). Route falsification rules (`kill_condition` "
                "guardrail, open-ended + `review_date`), time-bounded forecasts/checkpoints (`fundamental_metric` / "
                "`catalyst_event`), and evolving qualitative theses (`competitive_moat` / `industry_cycle` / "
                "`macro_regime`) into `claims_ops`.\n"
                "3. Call `propose_owner_note_update` with `claims_ops` (pure `claims_ops` updates on an existing "
                "note leave the Markdown body untouched). When editing note prose, use `patch_mode='append'` or "
                "`section_edits` (or `patch_mode='replace'` for new notes or intentional streamlining).\n"
                "4. Present `diff_preview` (and `claims_ops_preview` if present) with a concise summary to the user "
                "(include `proposed_content` in full only when creating a new note or explicitly requested) and ask "
                "for explicit approval.\n"
                "5. Only after the user explicitly confirms, call `commit_owner_note_update(proposal_id=..., confirmed=true)`. "
                "When the update originates from a concrete market or sector news event, offer to also record the "
                "objective event via `ingest_market_event` (using `ticker`, `tickers`, or `theme_id`) for downstream triage."
            )
            return {
                "description": f"Two-phase research note update ({scope}).",
                "messages": [
                    {"role": "user", "content": {"type": "text", "text": text}}
                ],
            }

        if name == "opportunity-scout":
            focus_theme = str(args.get("focus_theme") or "").strip()
            horizon = str(args.get("holding_horizon") or "medium").strip().lower()
            if horizon not in ("short", "medium", "long"):
                horizon = "medium"
            theme_clause = f" Focus theme/angle: {focus_theme}." if focus_theme else ""
            text = (
                f"Scout new investment research opportunities and database coverage gaps on a {horizon} horizon."
                f"{theme_clause}\n\n"
                "Workflow:\n"
                "1. Call `get_owner_notes(scope='all')` and `list_companies()` to inspect the active macro "
                "thesis, Theme judgments, and current database coverage.\n"
                "2. Identify in-database companies whose Theme warnings, cycle stage, or red-team risks conflict "
                "with the macro thesis and explicitly exclude them rather than forcing them into an idea.\n"
                "3. Pinpoint investable sectors, value-chain links, or hedges demanded by the macro/Theme thesis "
                "that are missing or under-covered in the current database.\n"
                "4. Using external research alongside database context, propose 2-4 concrete out-of-database "
                "candidates or research directions, stating for each: (a) thesis fit, (b) key falsification "
                "questions to verify first, and (c) whether to ingest into the database. Ask for user approval "
                "before calling `dispatch_ingest_and_metrics`. Clearly separate database facts from external "
                "research hypotheses."
            )
            return {
                "description": "Open-universe opportunity scouting and research backlog proposal.",
                "messages": [
                    {"role": "user", "content": {"type": "text", "text": text}}
                ],
            }

        raise PromptError(f"Unknown prompt: {name}")
