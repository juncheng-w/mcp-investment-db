"""Cross-module offline E2E smoke tests covering L0 -> L2 dual-track golden paths.

Exercises real module collaboration across:
  1. core_store + virtual_clock + logic_vcs (sandbox isolation, network gate, zero lookahead)
  2. logic_vcs + virtual_clock + web_console (claims, event impacts, health tick, strict PoT)
  3. mcp_server HTTP + web_console + logic_vcs (401 auth gate, login cookie, horizon JSON API)

Zero network access, zero LLM calls, isolated temp directories only.
"""

from __future__ import annotations

import http.cookiejar
import json
import re
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from modules.core_store import AppConfig, init_workspace, load_config
from modules.logic_vcs import (
    FixedClock,
    create_claim,
    init_vcs_db,
    record_claim_impact,
    record_commit,
    run_logic_health_tick,
)
from modules.mcp_server.config import McpServerConfig, SmtpConfig
from modules.mcp_server.jobs import JobManager
from modules.mcp_server.server import create_http_server
from modules.virtual_clock import (
    VirtualClockNetworkBlockedError,
    VirtualClockWriteViolationError,
    assert_live_network_allowed,
    create_virtual_session,
    read_latest_financial_period_pit,
)
from modules.web_console import WebUiNotFoundError, handle_get_logic_commit, handle_get_logic_horizon


def _make_isolated_app_config(tmp: Path) -> AppConfig:
    repo_root = Path(__file__).resolve().parent.parent
    base = load_config(project_root=repo_root)
    cfg = AppConfig(
        **{
            **base.__dict__,
            "data_dir": tmp / "data",
            "raw_vault_dir": tmp / "data/01_raw_vault",
            "metrics_db_dir": tmp / "data/02_metrics_db",
            "metrics_db_path": tmp / "data/02_metrics_db/metrics.sqlite",
            "metrics_exports_dir": tmp / "data/02_metrics_db/exports",
            "curated_kb_dir": tmp / "data/03_curated_kb",
            "owner_notes_dir": tmp / "data/04_owner_notes",
            "mandates_dir": tmp / "data/04_owner_notes/mandates",
            "runs_dir": tmp / "runs",
        }
    )
    init_workspace(cfg)
    return cfg


def _make_mcp_config(tmp: Path) -> McpServerConfig:
    app_cfg = _make_isolated_app_config(tmp)
    return McpServerConfig(
        app=app_cfg,
        host="127.0.0.1",
        port=0,
        public_base_url=None,
        api_token="e2e-test-token-0123456789",
        oauth_client_id="e2e-cid",
        oauth_client_secret="e2e-csec",
        owner_password="e2e-owner-password",
        state_dir=tmp / "data/_mcp_state",
        allow_insecure_local=False,
        smtp=SmtpConfig(),
    )


def _seed_metrics_for_pit(app_cfg: AppConfig) -> None:
    conn = sqlite3.connect(str(app_cfg.metrics_db_path))
    try:
        conn.execute(
            "INSERT INTO companies (ticker, company_name, archetype, archetype_confirmed_by_owner, updated_at) "
            "VALUES ('V', 'Visa Inc.', 'compounder', 1, '2025-05-02T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO financial_periods "
            "(ticker, period_type, fiscal_year, fiscal_period, period_end_date, filing_date, source, revenue, updated_at) "
            "VALUES ('V', 'quarterly', 2024, 'Q2', '2024-03-31', '2024-05-01', 'sec_edgar', 8775.0, '2024-05-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO financial_periods "
            "(ticker, period_type, fiscal_year, fiscal_period, period_end_date, filing_date, source, revenue, updated_at) "
            "VALUES ('V', 'quarterly', 2025, 'Q2', '2025-03-31', '2025-05-01', 'sec_edgar', 9594.0, '2025-05-01T00:00:00Z')"
        )
        conn.commit()
    finally:
        conn.close()


class TestCrossModuleE2ESmoke(unittest.TestCase):
    def test_e2e_virtual_clock_sandbox_pit_and_network_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            prod_cfg = _make_isolated_app_config(tmp)
            _seed_metrics_for_pit(prod_cfg)
            prod_vcs_path = prod_cfg.owner_notes_dir / "_vcs" / "logic_vcs.sqlite"
            self.assertFalse(prod_vcs_path.exists())

            session = create_virtual_session(
                prod_cfg,
                "2024-12-31",
                session_id="e2e-pit-smoke",
                tickers=["V"],
                sandbox_root=tmp / "runs" / "_sim_sandboxes",
            )
            try:
                # 1. Live network MUST be blocked inside virtual_past clock
                with self.assertRaises(VirtualClockNetworkBlockedError):
                    assert_live_network_allowed(session.clock, "sec_fetch")

                # 2. Strict PoT reader sees only 2024-05-01 filing (zero lookahead to 2025-05-01)
                latest = read_latest_financial_period_pit(prod_cfg, "V", clock=session.clock)
                self.assertIsNotNone(latest)
                self.assertEqual(latest["filing_date"], "2024-05-01")
                self.assertEqual(latest["revenue"], 8775.0)

                # 3. Default sandbox config blocks writing VCS inside production data_dir (L0/L2 boundary)
                default_sb_cfg = session.build_sandbox_config()
                with self.assertRaises(VirtualClockWriteViolationError):
                    init_vcs_db(default_sb_cfg, clock=session.clock)

                # 4. L2 caller explicitly overrides owner_notes_dir into sandbox -> commit succeeds & prod untouched
                sb_notes_dir = session.sandbox_dir / "04_owner_notes"
                sb_cfg = session.build_sandbox_config(override_dirs={"owner_notes_dir": sb_notes_dir})
                init_vcs_db(sb_cfg, clock=session.clock)
                committed = record_commit(
                    sb_cfg,
                    scope="ticker",
                    target_id="V",
                    content="# V Sandbox\nNetwork moat intact.\n",
                    action_type="create",
                    commit_message="Sandbox init V",
                    source_channel="mcp_commit",
                    clock=session.clock,
                )
                self.assertTrue(committed["commit_id"])
                self.assertFalse(prod_vcs_path.exists())
                self.assertTrue((sb_notes_dir / "_vcs" / "logic_vcs.sqlite").is_file())
            finally:
                session.cleanup()

    def test_e2e_logic_vcs_claims_tick_and_horizon_pot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_mcp_config(Path(td))
            t1 = FixedClock("2025-01-10T10:00:00Z")
            t_imp = FixedClock("2025-01-20T09:00:00Z")
            t2 = FixedClock("2025-08-01T10:00:00Z")
            t_future = FixedClock("2025-09-01T10:00:00Z")

            init_vcs_db(cfg.app, clock=t1)
            c1 = record_commit(
                cfg.app,
                scope="ticker",
                target_id="V",
                content="# V Thesis v1\nCross-border volume > 12%.\n",
                action_type="create",
                commit_message="Create V thesis v1",
                source_channel="mcp_commit",
                clock=t1,
            )
            clm = create_claim(
                cfg.app,
                created_commit_id=c1["commit_id"],
                scope="ticker",
                target_id="V",
                short_label="1H25 Cross-border > 12%",
                claim_text="Cross-border volume grows above 12% YoY.",
                claim_type="fundamental_metric",
                horizon_end_date="2025-06-30",
                review_date="2025-05-01",
                prob_estimate=0.72,
                uncertainty_band="medium",
                observable_metric="cross_border_volume_yoy",
                falsification_rule="Drops below 8%",
                clock=t1,
            )
            record_claim_impact(
                cfg.app,
                claim_id=clm["claim_id"],
                event_source="manual",
                event_ref="evt_e2e_1",
                event_published_at="2025-01-19T18:00:00Z",
                impact_direction="reinforces",
                impact_weight="medium",
                summary="Healthy holiday travel spend",
                clock=t_imp,
            )
            c2 = record_commit(
                cfg.app,
                scope="ticker",
                target_id="V",
                content="# V Thesis v2\nReaffirm moat after H1.\n",
                action_type="revise",
                commit_message="Update V thesis v2",
                source_channel="mcp_commit",
                clock=t2,
            )

            # Virtual-future health tick flags the overdue claim (horizon_end 2025-06-30 < 2025-09-01)
            tick = run_logic_health_tick(cfg.app, clock=t_future)
            self.assertEqual(tick["summary_counts"]["horizon_expired"], 1)

            # Strict PoT horizon at 2025-02-01 sees C1 + claim + impact (still open), hides C2
            h_past = handle_get_logic_horizon(cfg, {"as_of": "2025-02-01", "scope": "ticker", "target_id": "V"})
            past_ids = {c["commit_id"] for c in h_past["past_commits"]}
            self.assertEqual(past_ids, {c1["commit_id"]})
            self.assertEqual(len(h_past["future_bars"]), 1)
            self.assertEqual(h_past["future_bars"][0]["claim_id"], clm["claim_id"])
            self.assertEqual(h_past["future_bars"][0]["status"], "open")
            self.assertEqual(len(h_past["event_impacts"]), 1)
            self.assertEqual(h_past["event_impacts"][0]["event_ref"], "evt_e2e_1")

            # Full view at 2025-09-01 sees both C1 and C2
            h_later = handle_get_logic_horizon(cfg, {"as_of": "2025-09-01", "scope": "ticker", "target_id": "V"})
            later_ids = {c["commit_id"] for c in h_later["past_commits"]}
            self.assertEqual(later_ids, {c1["commit_id"], c2["commit_id"]})

            # Commit detail at 2025-02-01 matches C1 and hides future C2
            detail_c1 = handle_get_logic_commit(cfg, c1["commit_id"], {"as_of": "2025-02-01"})
            self.assertEqual(detail_c1["commit_id"], c1["commit_id"])
            with self.assertRaises(WebUiNotFoundError):
                handle_get_logic_commit(cfg, c2["commit_id"], {"as_of": "2025-02-01"})

    def test_e2e_http_dual_track_auth_and_horizon_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_mcp_config(Path(td))
            t0 = FixedClock("2025-03-01T10:00:00Z")
            init_vcs_db(cfg.app, clock=t0)
            c_seed = record_commit(
                cfg.app,
                scope="ticker",
                target_id="V",
                content="# V E2E HTTP\nSeeded thesis.\n",
                action_type="create",
                commit_message="Seed V for HTTP E2E",
                source_channel="mcp_commit",
                clock=t0,
            )

            jm = JobManager(cfg.state_dir / "jobs", notifier=None)
            srv = create_http_server(cfg, job_manager=jm)
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            try:
                # 1. Health endpoint is public and 200
                with urllib.request.urlopen(f"{base}/health", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)

                # 2. Protected horizon API returns 401 without session cookie
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(
                        f"{base}/api/ui/logic-horizon?scope=ticker&target_id=V", timeout=5
                    )
                self.assertEqual(ctx.exception.code, 401)

                # 3. Owner cookie login unlocks horizon JSON API returning seeded commit
                cj = http.cookiejar.CookieJar()
                opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
                with urllib.request.urlopen(f"{base}/ui", timeout=5) as resp:
                    login_html = resp.read().decode("utf-8")
                match = re.search(r'name="csrf_token"\s+value="([^"]+)"', login_html)
                self.assertIsNotNone(match)
                form = urllib.parse.urlencode(
                    {"csrf_token": match.group(1), "owner_password": cfg.owner_password}
                ).encode("utf-8")
                with opener.open(
                    urllib.request.Request(f"{base}/ui/login", data=form, method="POST"),
                    timeout=5,
                ) as login_resp:
                    login_resp.read()

                with opener.open(
                    f"{base}/api/ui/logic-horizon?scope=ticker&target_id=V", timeout=5
                ) as api_resp:
                    payload = json.loads(api_resp.read().decode("utf-8"))
                commit_ids = {c["commit_id"] for c in payload["past_commits"]}
                self.assertIn(c_seed["commit_id"], commit_ids)
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
