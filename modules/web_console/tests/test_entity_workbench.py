"""End-to-end offline HTTP & static asset tests for Entity Detail Workbench (ADR-030)."""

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

from modules.core_store import init_workspace, load_config
from modules.logic_vcs import verify_chain
from modules.mcp_server.config import McpServerConfig, SmtpConfig
from modules.mcp_server.jobs import JobManager
from modules.mcp_server.server import create_http_server
from modules.web_console import serve_static_asset


def _make_cfg(tmp: Path) -> McpServerConfig:
    repo_root = Path(__file__).resolve().parents[3]
    base = load_config(project_root=repo_root)
    app_cfg = base.__class__(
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
    init_workspace(app_cfg)
    conn = sqlite3.connect(str(app_cfg.metrics_db_path))
    try:
        conn.execute(
            "INSERT INTO companies (ticker, company_name, archetype, updated_at) "
            "VALUES ('ACME', 'Acme Corp', 'compounder', '2026-12-20T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO valuation_snapshots ("
            "ticker, snapshot_date, price, ev_ebitda, pb, fcf_yield_ex_sbc, net_buyback_yield, "
            "source, updated_at) VALUES ('ACME', '2026-12-20', 100.0, 18.0, 4.5, 0.03, -0.015, 'yahoo', '2026-12-20T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO financial_periods ("
            "ticker, period_type, fiscal_year, fiscal_period, period_end_date, filing_date, "
            "source, revenue, operating_margin, roic, fcf_ex_sbc, capex_to_dep, updated_at) "
            "VALUES ('ACME', 'quarterly', 2026, 'Q3', '2026-09-30', '2026-10-29', 'sec_edgar', 5e9, 0.30, 0.22, -1e9, 5.2, '2026-12-20T00:00:00Z')"
        )
        conn.commit()
    finally:
        conn.close()
    return McpServerConfig(
        app=app_cfg,
        host="127.0.0.1",
        port=0,
        public_base_url=None,
        api_token="test-token-1234567890",
        oauth_client_id="cid",
        oauth_client_secret="csec",
        owner_password="test-owner-password",
        state_dir=tmp / "data/_mcp_state",
        allow_insecure_local=False,
        smtp=SmtpConfig(),
    )


def _login(base: str, password: str) -> tuple[urllib.request.OpenerDirector, str]:
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    login_html = urllib.request.urlopen(f"{base}/ui", timeout=5).read().decode("utf-8")
    tok = re.search(r'name="csrf_token"\s+value="([^"]+)"', login_html).group(1)
    data = urllib.parse.urlencode({"csrf_token": tok, "owner_password": password}).encode("utf-8")
    app_html = opener.open(
        urllib.request.Request(f"{base}/ui/login", data=data, method="POST"), timeout=5
    ).read().decode("utf-8")
    csrf = re.search(r'const CSRF_SECRET = "([^"]+)";', app_html).group(1)
    return opener, csrf


def _post_json(opener: urllib.request.OpenerDirector, url: str, csrf: str, payload: dict) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
    )
    return json.loads(opener.open(req, timeout=5).read().decode("utf-8"))


class TestEntityWorkbench(unittest.TestCase):
    def test_entity_static_assets_served(self) -> None:
        for rel, expected_mime in (
            ("styles/entity_view.css", "text/css"),
            ("js/views/entity_view.js", "javascript"),
            ("js/views/entity_modals.js", "javascript"),
        ):
            st, mime, body, _ = serve_static_asset(rel)
            self.assertEqual(st, 200, rel)
            self.assertIn(expected_mime, mime)
            self.assertGreater(len(body), 100)

    def test_entity_api_auth_csrf_and_full_human_direct_write_flow(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            jm = JobManager(cfg.state_dir / "jobs", notifier=None)
            srv = create_http_server(cfg, job_manager=jm)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            try:
                # 1. Auth 401 guard
                for ep in ("/api/ui/entities", "/api/ui/entity/ticker/ACME"):
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(f"{base}{ep}", timeout=5)
                    self.assertEqual(ctx.exception.code, 401)

                opener, csrf = _login(base, cfg.owner_password)

                # 2. CSRF guard on POST
                req_no_csrf = urllib.request.Request(
                    f"{base}/api/ui/entity/note",
                    data=json.dumps({"scope": "ticker", "target_id": "ACME", "content": "hi"}).encode("utf-8"),
                    method="POST",
                    headers={"Content-Type": "application/json"},
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_csrf:
                    opener.open(req_no_csrf, timeout=5)
                self.assertEqual(ctx_csrf.exception.code, 403)

                # 3. Save note directly (creates file + VCS commit)
                saved = _post_json(
                    opener,
                    f"{base}/api/ui/entity/note",
                    csrf,
                    {
                        "scope": "ticker",
                        "target_id": "ACME",
                        "stance": "neutral_watch",
                        "confidence": "medium",
                        "holding_horizon": "long",
                        "next_review_date": "2027-02-15",
                        "commit_message": "Initial core thesis",
                        "content": "# Owner Notes: ACME\n\n## Core Thesis\nDurable business.\n",
                    },
                )
                self.assertEqual(saved["status"], "saved")
                self.assertTrue((cfg.app.owner_notes_dir / "ACME.md").is_file())

                # 4. Save again -> creates _history/ backup
                saved2 = _post_json(
                    opener,
                    f"{base}/api/ui/entity/note",
                    csrf,
                    {
                        "scope": "ticker",
                        "target_id": "ACME",
                        "stance": "constructive",
                        "commit_message": "Upgrade stance",
                        "content": "# Owner Notes: ACME\n\n## Core Thesis\nDurable business v2.\n",
                    },
                )
                self.assertIsNotNone(saved2["backup_snapshot"])

                # 5. Create claim with initial filing_fact rule
                clm_res = _post_json(
                    opener,
                    f"{base}/api/ui/entity/claim",
                    csrf,
                    {
                        "scope": "ticker",
                        "target_id": "ACME",
                        "claim_op": {
                            "op": "create",
                            "claim_type": "kill_condition",
                            "short_label": "Off-BS leases <= 180B",
                            "claim_text": "Uncommenced leases stay below 180B.",
                            "horizon_precision": "open_ended",
                            "review_date": "2027-02-15",
                        },
                        "initial_rule": {
                            "rule_kind": "filing_fact",
                            "label": "Uncommenced leases > 180B",
                            "severity": "kill",
                            "rule_spec": {"op": ">", "threshold": 180, "warn_threshold": 150, "unit": "B"},
                            "observed_value": 160.0,
                            "observed_period": "FY2026Q3",
                            "observed_source": "10-Q",
                        },
                    },
                )
                self.assertEqual(clm_res["status"], "applied")
                cid = clm_res["claims_result"]["created"][0]["claim_id"]
                rid = clm_res["created_rule"]["rule_id"]

                # 6. Record manual event impact
                imp = _post_json(
                    opener,
                    f"{base}/api/ui/entity/impact",
                    csrf,
                    {
                        "claim_id": cid,
                        "event_source": "manual",
                        "event_ref": "evt_ui_1",
                        "event_published_at": "2026-12-20T00:00:00Z",
                        "impact_direction": "challenges",
                        "summary": "New lease announcement",
                    },
                )
                self.assertFalse(imp["idempotent_reused"])

                # 7. Directory & workspace GET
                dir_data = json.loads(opener.open(f"{base}/api/ui/entities", timeout=5).read().decode("utf-8"))
                acme_entry = next(e for e in dir_data["entities"] if e["target_id"] == "ACME")
                self.assertEqual(acme_entry["open_claims_count"], 1)
                self.assertEqual(acme_entry["rules_approaching"], 1)

                ws = json.loads(
                    opener.open(f"{base}/api/ui/entity/ticker/ACME", timeout=5).read().decode("utf-8")
                )
                self.assertEqual(ws["entity_view"]["head_commit"]["stance"], "constructive")
                self.assertEqual(ws["metrics_card"]["price"], 100.0)
                self.assertEqual(ws["entity_view"]["claims_by_lifecycle"]["guardrail"][0]["rules"][0]["verdict"], "approaching")

                # 7b. Horizon view & claim detail expose matching rule_verdict + lifecycle_mode
                hz = json.loads(opener.open(f"{base}/api/ui/logic-horizon", timeout=5).read().decode("utf-8"))
                hz_bar = next(b for b in hz["future_bars"] if b["claim_id"] == cid)
                self.assertEqual(hz_bar["lifecycle_mode"], "guardrail")
                self.assertEqual(hz_bar["rule_verdict"], "approaching")
                self.assertEqual(hz_bar["rules_approaching"], 1)
                hz_clm = json.loads(
                    opener.open(f"{base}/api/ui/logic-claim/{cid}", timeout=5).read().decode("utf-8")
                )
                self.assertEqual(hz_clm["lifecycle_mode"], "guardrail")
                self.assertEqual(hz_clm["rule_verdict"], "approaching")
                self.assertEqual(len(hz_clm["rule_evaluations"]), 1)

                # 8. Update observation -> safe & deactivate rule
                obs = _post_json(
                    opener,
                    f"{base}/api/ui/entity/rule",
                    csrf,
                    {
                        "action": "record_observation",
                        "rule_id": rid,
                        "observed_value": 120.0,
                        "observed_period": "FY2026Q4",
                        "observed_source": "10-K",
                    },
                )
                self.assertEqual(obs["status"], "updated")
                deact = _post_json(
                    opener, f"{base}/api/ui/entity/rule", csrf, {"action": "deactivate", "rule_id": rid}
                )
                self.assertEqual(deact["status"], "deactivated")

                # 9. Resolve claim & verify VCS chain
                res_clm = _post_json(
                    opener,
                    f"{base}/api/ui/entity/claim",
                    csrf,
                    {
                        "scope": "ticker",
                        "target_id": "ACME",
                        "claim_op": {
                            "op": "resolve",
                            "claim_id": cid,
                            "status": "confirmed",
                            "resolution_note": "Cleared safely in FY26 10-K.",
                        },
                    },
                )
                self.assertEqual(res_clm["status"], "applied")
                self.assertTrue(verify_chain(cfg.app)["ok"])
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
