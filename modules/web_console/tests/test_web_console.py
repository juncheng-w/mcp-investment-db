"""Offline tests for RFC-003 modules/web_console (static security, compat shim, line limits)."""

from __future__ import annotations

import importlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from modules.core_store import init_workspace, load_config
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
        self.assertIn(b"viewRegistry", body)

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


if __name__ == "__main__":
    unittest.main()
