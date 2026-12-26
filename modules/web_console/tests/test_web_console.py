"""Offline tests for RFC-003 modules/web_console (static security, compat shim, line limits)."""

from __future__ import annotations

import http.cookiejar
import importlib
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.logic_vcs import (
    FixedClock,
    create_claim,
    init_vcs_db,
    record_claim_impact,
    record_commit,
    resolve_claim,
)
from modules.mcp_server.config import McpServerConfig, SmtpConfig
from modules.mcp_server.jobs import JobManager
from modules.mcp_server.server import create_http_server
from modules.web_console import (
    STATIC_DIR,
    WebUiError,
    WebUiNotFoundError,
    render_ui_app_page,
    render_ui_login_page,
    serve_static_asset,
)


def _make_cfg(tmp: Path) -> McpServerConfig:
    repo_root = Path(__file__).resolve().parents[3]
    app_base = load_config(project_root=repo_root)
    app_cfg = app_base.__class__(
        **{
            **app_base.__dict__,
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


class TestWebConsoleSlice1(unittest.TestCase):
    def test_static_server_mime_and_traversal_security(self) -> None:
        st, mime, body, hdrs = serve_static_asset("js/app.js")
        self.assertEqual(st, 200)
        self.assertIn("javascript", mime)
        self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
        self.assertIn("no-store", hdrs.get("Cache-Control", ""))
        self.assertIn(b"viewRegistry", body)
        self.assertRegex(body, rb"time_studio_view\.js\?v=[0-9a-f]{10}")

        st_css, mime_css, _, _ = serve_static_asset("styles/tokens.css")
        self.assertEqual(st_css, 200)
        self.assertIn("text/css", mime_css)

        # Traversal, encoded traversal, backslash, hidden files, unsupported extension
        for bad_path in (
            "",
            "../api.py",
            "..%2Fapi.py",
            "..%2f..%2f.env",
            "js\\app.js",
            "/etc/passwd",
            ".hidden.js",
            "js/.secret.js",
            "../static_server.py",
            "js/app.py",
        ):
            bad_st, _, _, _ = serve_static_asset(bad_path)
            self.assertEqual(bad_st, 400, f"Expected 400 for {bad_path!r}, got {bad_st}")

        # Missing valid-extension file -> 404
        miss_st, _, _, _ = serve_static_asset("js/does_not_exist.js")
        self.assertEqual(miss_st, 404)

        # Symlink inside static dir MUST be blocked with 400
        link_path = STATIC_DIR / "js" / "_tmp_test_symlink.js"
        try:
            link_path.symlink_to(STATIC_DIR / "js" / "app.js")
            sym_st, _, _, _ = serve_static_asset("js/_tmp_test_symlink.js")
            self.assertEqual(sym_st, 400)
        finally:
            if link_path.is_symlink() or link_path.exists():
                link_path.unlink()

    def test_html_render_and_backward_compat_shim(self) -> None:
        login_html = render_ui_login_page("tok<1>", error_msg="bad<err>")
        self.assertIn("验证 Owner 身份", login_html)
        self.assertIn('name="csrf_token" value="tok&lt;1&gt;"', login_html)
        self.assertIn("bad&lt;err&gt;", login_html)

        app_html = render_ui_app_page(csrf_secret="sec_abc", auth_required=True)
        self.assertIn("美股投研数据库 · 巡检与标的控制台", app_html)
        self.assertIn('const CSRF_SECRET = "sec_abc";', app_html)
        self.assertIn('type="module"', app_html)

        # Red-team M2: </script> breakout and cross-placeholder substitution MUST be neutralized
        xss_html = render_ui_app_page(csrf_secret='"</script><script>alert(1)</script>', auth_required=True)
        self.assertNotIn("</script><script>alert(1)</script>", xss_html)
        self.assertIn("\\u003c/script\\u003e", xss_html)
        cross_login = render_ui_login_page("REAL_SECRET", error_msg="__CSRF_TOKEN__")
        self.assertIn('<div class="err">__CSRF_TOKEN__</div>', cross_login)
        cross_app = render_ui_app_page(csrf_secret="__AUTH_REQ_JSON__", auth_required=True)
        self.assertIn('const CSRF_SECRET = "__AUTH_REQ_JSON__";', cross_app)

        shim = importlib.import_module("modules.mcp_server.web_ui")
        for sym in (
            "WebUiError",
            "WebUiNotFoundError",
            "build_dashboard_payload",
            "dispatch_ui_get_api",
            "dispatch_ui_post_api",
            "handle_get_briefing",
            "handle_policy_update",
            "handle_policy_batch",
            "handle_policy_sync",
            "handle_dispatch_tracking",
            "render_ui_login_page",
            "render_ui_app_page",
            "serve_static_asset",
        ):
            self.assertTrue(hasattr(shim, sym), f"Missing shim symbol: {sym}")

        self.assertTrue(issubclass(WebUiNotFoundError, WebUiError))

    def test_http_auth_401_and_static_asset_route(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            jm = JobManager(cfg.state_dir / "jobs", notifier=None)
            srv = create_http_server(cfg, job_manager=jm)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            try:
                for ep in ("/api/ui/dashboard", "/api/ui/jobs", "/api/ui/briefing?name=x.md"):
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(f"{base}{ep}", timeout=5)
                    self.assertEqual(ctx.exception.code, 401)

                with urllib.request.urlopen(f"{base}/ui/assets/styles/tokens.css", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("text/css", resp.headers.get("Content-Type", ""))
                    self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")

                with self.assertRaises(urllib.error.HTTPError) as ctx_trav:
                    urllib.request.urlopen(f"{base}/ui/assets/..%2F..%2F.env", timeout=5)
                self.assertEqual(ctx_trav.exception.code, 400)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_line_limits(self) -> None:
        mod_dir = Path(__file__).resolve().parents[1]
        for py_file in sorted(mod_dir.glob("*.py")):
            lines = len(py_file.read_text(encoding="utf-8").splitlines())
            self.assertLess(lines, 500, f"{py_file.name} exceeds 500L limit ({lines}L)")
        for js_file in sorted((mod_dir / "static" / "js").rglob("*.js")):
            lines = len(js_file.read_text(encoding="utf-8").splitlines())
            self.assertLess(lines, 500, f"{js_file.name} exceeds 500L limit ({lines}L)")
        shim_lines = len(
            (mod_dir.parent / "mcp_server" / "web_ui.py").read_text(encoding="utf-8").splitlines()
        )
        self.assertLess(shim_lines, 60, f"web_ui.py shim too large ({shim_lines}L)")

    def test_frontend_static_integrity_zero_cdn_and_chart_purity(self) -> None:
        import re

        mod_dir = Path(__file__).resolve().parents[1]
        static_dir = mod_dir / "static"

        # 1. index.html local asset references exist and contain ZERO external CDN links
        index_html = (static_dir / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("http://", index_html)
        self.assertNotIn("https://", index_html)
        for match in re.finditer(r'(?:href|src)="/ui/assets/([^"]+)"', index_html):
            asset_rel = match.group(1)
            self.assertTrue((static_dir / asset_rel).is_file(), f"Missing asset referenced by index.html: {asset_rel}")

        # 2. All ES module relative imports resolve to real files; zero CDN URLs; JS < 500L
        js_files = sorted((static_dir / "js").rglob("*.js"))
        self.assertTrue(js_files)
        for jf in js_files:
            txt = jf.read_text(encoding="utf-8")
            stripped_ns = txt.replace("http://www.w3.org/2000/svg", "")
            self.assertNotIn("http://", stripped_ns, f"External URL found in {jf}")
            self.assertNotIn("https://", stripped_ns, f"External URL found in {jf}")
            for imp_m in re.finditer(r"""from\s+['"](\.[^'"]+)['"]""", txt):
                target = (jf.parent / imp_m.group(1)).resolve()
                self.assertTrue(target.is_file(), f"Broken ES import {imp_m.group(1)!r} in {jf}")

        # 3. horizon_chart.js is pure (zero fetch() calls) and exposes 5.0+ hooks
        chart_txt = (static_dir / "js/charts/horizon_chart.js").read_text(encoding="utf-8")
        chart_code = re.sub(r"//[^\n]*", "", chart_txt)
        self.assertNotRegex(chart_code, r"\bfetch\s*\(")
        for sym in ("export class HorizonChart", "setData(", "setFilters(", "setAsOfCursor(", "registerOverlay("):
            self.assertIn(sym, chart_txt)

        # 4. horizon_api.py has zero direct SQL and zero 04_owner_notes reads
        hapi_txt = (mod_dir / "horizon_api.py").read_text(encoding="utf-8")
        self.assertNotIn("sqlite3", hapi_txt)
        self.assertNotIn("owner_notes_dir", hapi_txt)
        self.assertNotIn("SELECT ", hapi_txt.upper())

        # 6. Check offline vendor bundle integrity (SHA-256 + zero runtime network APIs)
        manifest_path = static_dir / "vendor" / "VENDOR_MANIFEST.json"
        self.assertTrue(manifest_path.is_file(), "Missing static/vendor/VENDOR_MANIFEST.json")
        import hashlib
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        vendor_file = static_dir / "vendor" / str(manifest["file"])
        self.assertTrue(vendor_file.is_file(), f"Missing vendor bundle: {vendor_file}")
        raw_vendor = vendor_file.read_bytes()
        self.assertEqual(hashlib.sha256(raw_vendor).hexdigest(), manifest["sha256"])
        self.assertEqual(len(raw_vendor), int(manifest["bytes"]))
        v_txt = raw_vendor.decode("utf-8")
        for net_tok in ("fetch(", "XMLHttpRequest", "WebSocket"):
            self.assertNotIn(net_tok, v_txt, f"Vendor bundle contains runtime network API {net_tok!r}")
        st_v, mime_v, body_v, _hdrs_v = serve_static_asset(f"vendor/{manifest['file']}")
        self.assertEqual(st_v, 200)
        self.assertIn("javascript", mime_v)
        self.assertEqual(body_v, raw_vendor)

        # 5. Lexer-aware bracket/brace/paren balance check across JS files (no node binary on host)
        def _strip_js_non_code(text: str) -> str:
            out: list[str] = []
            i, n = 0, len(text)
            while i < n:
                ch = text[i]
                nxt = text[i + 1] if i + 1 < n else ""
                if ch == "/" and nxt == "/":
                    while i < n and text[i] != "\n":
                        i += 1
                elif ch == "/" and nxt == "*":
                    i += 2
                    while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                        i += 1
                    i += 2
                elif ch == "/" and nxt not in ("/", "*"):
                    prev = out[-1] if out else ""
                    # Heuristic regex literal detection after (, =, ,, :, !, [, or whitespace following operator
                    trimmed = "".join(out).rstrip()
                    if trimmed and trimmed[-1] in ("(", "=", ",", ":", "!", "[", "?", "&", "|", ";"):
                        i += 1
                        while i < n and text[i] not in ("/", "\n"):
                            i += 2 if text[i] == "\\" else 1
                        i += 1
                    else:
                        out.append(ch)
                        i += 1
                elif ch in ("'", '"'):
                    quote = ch
                    i += 1
                    while i < n and text[i] != quote:
                        i += 2 if text[i] == "\\" else 1
                    i += 1
                else:
                    out.append(ch)
                    i += 1
            return "".join(out)

        for jf in js_files:
            cleaned = _strip_js_non_code(jf.read_text(encoding="utf-8"))
            self.assertEqual(cleaned.count("{"), cleaned.count("}"), f"Unbalanced {{}} in {jf.name}")
            self.assertEqual(cleaned.count("("), cleaned.count(")"), f"Unbalanced () in {jf.name}")


class TestWebConsoleHorizonApi(unittest.TestCase):
    def _login_opener(self, base: str, password: str) -> urllib.request.OpenerDirector:
        cj = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
        import re

        login_html = urllib.request.urlopen(f"{base}/ui", timeout=5).read().decode("utf-8")
        tok = re.search(r'name="csrf_token"\s+value="([^"]+)"', login_html).group(1)
        data = urllib.parse.urlencode({"csrf_token": tok, "owner_password": password}).encode("utf-8")
        opener.open(urllib.request.Request(f"{base}/ui/login", data=data, method="POST"), timeout=5).read()
        return opener

    def test_horizon_api_empty_commits_only_pot_and_errors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            jm = JobManager(cfg.state_dir / "jobs", notifier=None)
            srv = create_http_server(cfg, job_manager=jm)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            try:
                # 1. Unauthenticated requests MUST return 401
                for ep in (
                    "/api/ui/logic-horizon",
                    "/api/ui/logic-commit/abcd1234",
                    "/api/ui/logic-claim/clm_12345678",
                ):
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(f"{base}{ep}", timeout=5)
                    self.assertEqual(ctx.exception.code, 401)

                opener = self._login_opener(base, cfg.owner_password)

                # 2. Empty DB -> valid empty JSON with overlays: []
                empty = json.loads(opener.open(f"{base}/api/ui/logic-horizon", timeout=5).read().decode("utf-8"))
                self.assertEqual(empty["lanes"], [])
                self.assertEqual(empty["past_commits"], [])
                self.assertEqual(empty["future_bars"], [])
                self.assertEqual(empty["overlays"], [])

                # 3. Commits-only (no claims) -> valid JSON
                t0 = FixedClock("2026-01-10T10:00:00Z")
                init_vcs_db(cfg.app, clock=t0)
                c_macro = record_commit(
                    cfg.app, scope="macro", target_id="MARKET", content="# Macro\nRates.\n",
                    action_type="create", commit_message="Init macro", source_channel="mcp_commit", clock=t0,
                )
                c_tkr = record_commit(
                    cfg.app, scope="ticker", target_id="ACME", content="# ACME v1\nThesis.\n",
                    action_type="create", commit_message="Init ACME", source_channel="mcp_commit", clock=t0,
                )
                only_commits = json.loads(opener.open(f"{base}/api/ui/logic-horizon", timeout=5).read().decode("utf-8"))
                self.assertEqual(len(only_commits["lanes"]), 2)
                self.assertEqual(len(only_commits["past_commits"]), 2)
                self.assertEqual(only_commits["future_bars"], [])

                # 4. Add claim, impact, future commit & resolution
                clm = create_claim(
                    cfg.app, created_commit_id=c_tkr["commit_id"], scope="ticker", target_id="ACME",
                    short_label="FY26 Margin >= 50%", claim_text="Gross margin stays >= 50%.",
                    claim_type="fundamental_metric", horizon_end_date="2026-12-31",
                    review_date="2026-06-30", prob_estimate=0.75, uncertainty_band="medium",
                    observable_metric="gross_margin", falsification_rule="Below 47%", clock=t0,
                )
                imp = record_claim_impact(
                    cfg.app, claim_id=clm["claim_id"], event_source="manual", event_ref="evt_1",
                    event_published_at="2026-01-12T08:00:00Z", impact_direction="challenges",
                    impact_weight="high", summary="Cost pressure", clock=FixedClock("2026-01-12T10:00:00Z"),
                )
                t2 = FixedClock("2026-03-01T10:00:00Z")
                c_tkr2 = record_commit(
                    cfg.app, scope="ticker", target_id="ACME", content="# ACME v2\nResolved.\n",
                    action_type="confirm_review", commit_message="Confirm claim", source_channel="mcp_commit", clock=t2,
                )
                resolve_claim(
                    cfg.app, claim_id=clm["claim_id"], resolved_by_commit_id=c_tkr2["commit_id"],
                    status="confirmed", resolution_note="Achieved 51%", clock=t2,
                )
                # Link impact to future commit via direct API
                record_claim_impact(
                    cfg.app, claim_id=clm["claim_id"], event_source="manual", event_ref="evt_1",
                    event_published_at="2026-01-12T08:00:00Z", impact_direction="challenges",
                    impact_weight="high", summary="Cost pressure",
                    resulting_commit_id=c_tkr2["commit_id"], clock=t2,
                )

                # Past as_of rewind (2026-01-20) hides future commit, resolution & future resulting_commit_id
                past_h = json.loads(
                    opener.open(f"{base}/api/ui/logic-horizon?as_of=2026-01-20", timeout=5).read().decode("utf-8")
                )
                self.assertEqual(past_h["clock_mode"], "virtual_past")
                self.assertEqual(len(past_h["past_commits"]), 2)
                self.assertEqual(past_h["future_bars"][0]["status"], "open")
                self.assertIsNone(past_h["event_impacts"][0]["resulting_commit_id"])

                past_c = json.loads(
                    opener.open(f"{base}/api/ui/logic-claim/{clm['claim_id']}?as_of=2026-01-20", timeout=5)
                    .read().decode("utf-8")
                )
                self.assertEqual(past_c["status"], "open")
                self.assertIsNone(past_c["resolved_at"])
                self.assertIsNone(past_c["resolution_note"])
                self.assertIsNone(past_c["impacts"][0]["resulting_commit_id"])

                # Earlier as_of before claim creation -> 404 (zero lookahead)
                with self.assertRaises(urllib.error.HTTPError) as ctx_pre:
                    opener.open(f"{base}/api/ui/logic-claim/{clm['claim_id']}?as_of=2026-01-01", timeout=5)
                self.assertEqual(ctx_pre.exception.code, 404)

                # Full view & filters
                full_h = json.loads(
                    opener.open(f"{base}/api/ui/logic-horizon?tickers=ACME&include_resolved=false", timeout=5)
                    .read().decode("utf-8")
                )
                self.assertEqual(full_h["future_bars"], [])
                full_all = json.loads(
                    opener.open(f"{base}/api/ui/logic-horizon?as_of=2026-04-01", timeout=5).read().decode("utf-8")
                )
                self.assertEqual(full_all["future_bars"][0]["status"], "confirmed")
                self.assertEqual(full_all["event_impacts"][0]["resulting_commit_id"], c_tkr2["commit_id"])
                self.assertEqual(full_all["event_impacts"][0]["impact_id"], imp["impact_id"])

                # Commit detail includes diff & linked claims
                det = json.loads(
                    opener.open(f"{base}/api/ui/logic-commit/{c_tkr2['commit_id']}", timeout=5).read().decode("utf-8")
                )
                self.assertIn("+Resolved.", det["diff_from_parent"])
                self.assertEqual(len(det["resolved_claims"]), 1)
                self.assertEqual(c_macro["scope"], "macro")

                # Red-team H1: logic-commit/<id>?as_of=... must block future commits & project created_claims + drift
                with self.assertRaises(urllib.error.HTTPError) as ctx_fut_c:
                    opener.open(f"{base}/api/ui/logic-commit/{c_tkr2['commit_id']}?as_of=2026-01-20", timeout=5)
                self.assertEqual(ctx_fut_c.exception.code, 404)

                # Add a macro revision AFTER 2026-01-20 to verify live drift is NOT leaked at past as_of
                record_commit(
                    cfg.app, scope="macro", target_id="MARKET", content="# Macro v2\nShift.\n",
                    action_type="revise", commit_message="Macro shift", source_channel="mcp_commit", clock=t2,
                )
                det_past = json.loads(
                    opener.open(f"{base}/api/ui/logic-commit/{c_tkr['commit_id']}?as_of=2026-01-20", timeout=5)
                    .read().decode("utf-8")
                )
                self.assertFalse(det_past["is_drifted"])
                self.assertEqual(det_past["created_claims"][0]["status"], "open")
                self.assertIsNone(det_past["created_claims"][0]["resolution_note"])
                self.assertIsNone(det_past["created_claims"][0]["impacts"][0]["resulting_commit_id"])

                # Red-team M7: empty/missing impact dates fail closed under _project_claim_as_of
                from modules.web_console.horizon_api import _project_claim_as_of

                proj_fc = _project_claim_as_of(
                    cfg,
                    {"as_of_date": "2026-01-10", "status": "open", "impacts": [{"event_published_at": "", "observed_at": ""}]},
                    "2026-01-20",
                    {},
                )
                self.assertEqual(proj_fc["impacts"], [])

                # Error boundaries: 400 invalid as_of/ticker/id, 404 missing commit/claim/trailing slash
                for bad_url, expected in (
                    (f"{base}/api/ui/logic-horizon?as_of=2026-99-99", 400),
                    (f"{base}/api/ui/logic-horizon?include_resolved=maybe", 400),
                    (f"{base}/api/ui/logic-horizon?tickers=BAD!TICKER", 400),
                    (f"{base}/api/ui/logic-commit/", 404),
                    (f"{base}/api/ui/logic-claim/", 404),
                    (f"{base}/api/ui/logic-commit/missing_commit_id", 404),
                    (f"{base}/api/ui/logic-claim/missing_claim_id", 404),
                    (f"{base}/api/ui/logic-commit/a", 400),
                ):
                    with self.assertRaises(urllib.error.HTTPError) as ctx_err:
                        opener.open(bad_url, timeout=5)
                    self.assertEqual(ctx_err.exception.code, expected, f"{bad_url} -> {ctx_err.exception.code}")
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
