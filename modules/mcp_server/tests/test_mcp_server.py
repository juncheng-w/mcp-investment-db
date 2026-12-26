"""mcp_server 单元测试与端到端 HTTP/OAuth/stdio/两段式驾驶舱回归测试。"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any
from unittest import mock

from modules.core_store import (
    get_db_connection,
    init_workspace,
    load_config,
    record_artifact,
    upsert_company,
)
from modules.mcp_server import (
    JobManager,
    McpConfigError,
    load_mcp_config,
)
from modules.mcp_server.server import create_http_server


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


def _http_call(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    opener = urllib.request.build_opener(_NoRedirectHandler())
    try:
        with opener.open(req, timeout=5) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()


class McpServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        src_contracts = Path(__file__).resolve().parents[3] / "contracts"
        dst_contracts = self.root / "contracts"
        dst_contracts.mkdir(parents=True, exist_ok=True)
        for f in src_contracts.iterdir():
            if f.is_file():
                (dst_contracts / f.name).write_bytes(f.read_bytes())

        (self.root / ".env").write_text(
            "\n".join(
                [
                    "SEC_USER_AGENT=TestBot test@example.com",
                    "MCP_API_TOKEN=static_test_token_123",
                    "MCP_OAUTH_CLIENT_ID=gemini_web_cid",
                    "MCP_OAUTH_CLIENT_SECRET=gemini_web_csec",
                    "MCP_OWNER_PASSWORD=owner_pin_999",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        self.app_cfg = load_config(project_root=self.root)
        init_workspace(self.app_cfg)
        self._seed_fixture()

        self.mcp_cfg = load_mcp_config(
            project_root=self.root,
            host_override="127.0.0.1",
            port_override=0,
        )
        self.httpd = create_http_server(self.mcp_cfg)
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def _seed_fixture(self) -> None:
        conn = get_db_connection(self.app_cfg)
        try:
            upsert_company(
                conn,
                self.app_cfg,
                "MU",
                company_name="Micron Technology, Inc.",
                archetype="cyclical",
            )
            conn.execute(
                """
                INSERT INTO financial_periods (
                    ticker, period_type, fiscal_year, fiscal_period, period_end_date,
                    filing_date, source, revenue, gross_profit, gross_margin,
                    fcf_ex_sbc, capex, capex_to_dep, dio, net_debt_to_ebitda, rpo_backlog, updated_at
                ) VALUES ('MU', 'annual', 2026, 'FY', '2026-09-03', '2026-10-15', 'sec_edgar',
                    37000000000, 30000000000, 0.81, 50000000000, 14000000000, 3.2, 147.4, -0.2, 134000000000, '2026-12-10T00:00:00Z')
                """
            )
            conn.execute(
                """
                INSERT INTO valuation_snapshots (
                    ticker, snapshot_date, price, market_cap, enterprise_value,
                    pb, pb_hist_percentile, ev_ebitda, ev_ebitda_hist_percentile,
                    fcf_yield_ex_sbc, history_years_used, source, updated_at
                ) VALUES ('MU', '2026-12-10', 120.0, 140000000000, 138000000000,
                    2.5, 0.65, 5.2, 0.25, 0.071, 10.0, 'yahoo_finance', '2026-12-10T00:00:00Z')
                """
            )
            conn.commit()
        finally:
            conn.close()

        # Raw vault 10-K sample for search_raw_filings
        sec_dir = self.app_cfg.raw_vault_dir / "MU" / "sec" / "10-K"
        sec_dir.mkdir(parents=True, exist_ok=True)
        f10k = sec_dir / "2026-10-15_mu_10k.txt"
        f10k.write_text(
            "Note 22 Geographic Information: Approximately 43.1% of our property, plant and equipment is located in Taiwan. "
            "Under the CHIPS Act agreement, share repurchases are restricted for two years.",
            encoding="utf-8",
        )
        record_artifact(
            self.app_cfg,
            "MU",
            {
                "artifact_id": "sec_10k_2026-10-15_acc1",
                "doc_type": "sec_10k",
                "source": "sec_edgar",
                "relative_path": "sec/10-K/2026-10-15_mu_10k.txt",
                "filing_date": "2026-10-15",
                "period_end_date": "2026-09-03",
                "status": "ok",
            },
        )
        (self.app_cfg.owner_notes_dir / "MU.md").write_text(
            "# Owner Notes: MU\n\n- **已确认原型（Archetype）**：`cyclical`\n- **核心定位备注**：初始存储周期观察\n\n"
            "## 我的周期判断与持有期设定\n- 初期看多 HBM 景气延续 1-2 年\n\n"
            "## 我的估值心理锚与证伪红线\n- P/B < 3x 持有\n",
            encoding="utf-8",
        )

    def _mcp_rpc(
        self,
        payload: dict[str, Any],
        *,
        token: str,
        session_id: str | None = None,
    ) -> tuple[int, dict[str, str], dict[str, Any]]:
        hdrs = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if session_id:
            hdrs["Mcp-Session-Id"] = session_id
        st, rh, raw = _http_call(
            f"{self.base}/mcp",
            method="POST",
            body=json.dumps(payload).encode("utf-8"),
            headers=hdrs,
        )
        return st, rh, json.loads(raw.decode("utf-8"))

    def test_requires_auth_config_for_http_and_401_challenge(self) -> None:
        # 1. 未配置鉴权时启动 HTTP 必须 fail loudly
        noauth_root = self.root / "noauth"
        noauth_root.mkdir()
        (noauth_root / "contracts").mkdir()
        for f in (self.root / "contracts").iterdir():
            (noauth_root / "contracts" / f.name).write_bytes(f.read_bytes())
        cfg = load_mcp_config(project_root=noauth_root, env_file=noauth_root / ".env")
        with self.assertRaises(McpConfigError):
            create_http_server(cfg)

        # 2. 未带 token 请求 /mcp 必须返回 401 + WWW-Authenticate resource_metadata
        st, hdrs, _ = _http_call(
            f"{self.base}/mcp",
            method="POST",
            body=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}',
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 401)
        self.assertIn("oauth-protected-resource", hdrs.get("www-authenticate", ""))

        # 3. /health 探针正常无泄漏
        st_h, _, raw_h = _http_call(f"{self.base}/health")
        self.assertEqual(st_h, 200)
        self.assertEqual(json.loads(raw_h.decode("utf-8"))["status"], "ok")

    def test_full_oauth21_pkce_flow_and_dcr_and_mcp_dossier(self) -> None:
        # 1. RFC 9728 / RFC 8414 元数据发现
        st1, _, prm_raw = _http_call(f"{self.base}/.well-known/oauth-protected-resource")
        self.assertEqual(st1, 200)
        prm = json.loads(prm_raw.decode("utf-8"))
        self.assertTrue(prm["resource"].endswith("/mcp"))

        st2, _, asm_raw = _http_call(f"{self.base}/.well-known/oauth-authorization-server")
        self.assertEqual(st2, 200)
        asm = json.loads(asm_raw.decode("utf-8"))
        self.assertEqual(asm["code_challenge_methods_supported"], ["S256"])

        # 2. Gemini Web 静态客户端 + PKCE S256 流程
        verifier = "v_" + secrets.token_urlsafe(32)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        redir = "https://gemini.google.com/oauth/callback"

        # GET /oauth/authorize 页面可渲染（含一次性 csrf_token）
        auth_qs = urllib.parse.urlencode(
            {
                "client_id": "gemini_web_cid",
                "redirect_uri": redir,
                "response_type": "code",
                "state": "st_xyz",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        st_page, _, html_raw = _http_call(f"{self.base}/oauth/authorize?{auth_qs}")
        self.assertEqual(st_page, 200)
        html_str = html_raw.decode("utf-8")
        self.assertIn("MCP_OWNER_PASSWORD", html_str)
        csrf_m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html_str)
        self.assertIsNotNone(csrf_m)
        csrf1 = csrf_m.group(1)

        # 错误密码拦截 401，且重新渲染的表单带有新 csrf_token
        bad_form = urllib.parse.urlencode(
            {
                "csrf_token": csrf1,
                "client_id": "gemini_web_cid",
                "redirect_uri": redir,
                "response_type": "code",
                "state": "st_xyz",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "owner_password": "wrong_password",
            }
        ).encode("utf-8")
        st_bad, _, bad_html_raw = _http_call(f"{self.base}/oauth/authorize", method="POST", body=bad_form)
        self.assertEqual(st_bad, 401)
        csrf2 = re.search(r'name="csrf_token"\s+value="([^"]+)"', bad_html_raw.decode("utf-8")).group(1)

        # 正确密码 302 跳转并带出一次性 code
        ok_form = urllib.parse.urlencode(
            {
                "csrf_token": csrf2,
                "client_id": "gemini_web_cid",
                "redirect_uri": redir,
                "response_type": "code",
                "state": "st_xyz",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "owner_password": "owner_pin_999",
            }
        ).encode("utf-8")
        st_ok, ok_hdrs, _ = _http_call(f"{self.base}/oauth/authorize", method="POST", body=ok_form)
        self.assertEqual(st_ok, 302)
        loc = ok_hdrs["location"]
        loc_qs = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)
        self.assertEqual(loc_qs["state"][0], "st_xyz")
        auth_code = loc_qs["code"][0]

        # 错误 verifier 被拒
        bad_tok_body = urllib.parse.urlencode(
            {
                "grant_type": "authorization_code",
                "code": auth_code,
                "redirect_uri": redir,
                "client_id": "gemini_web_cid",
                "client_secret": "gemini_web_csec",
                "code_verifier": "wrong_verifier",
            }
        ).encode("utf-8")
        st_bt, _, _ = _http_call(f"{self.base}/oauth/token", method="POST", body=bad_tok_body)
        self.assertEqual(st_bt, 400)

        # 注意：auth_code 与 csrf_token 均是一次性的，重新 GET /oauth/authorize 后换取新 code
        _, _, html_raw2 = _http_call(f"{self.base}/oauth/authorize?{auth_qs}")
        csrf3 = re.search(r'name="csrf_token"\s+value="([^"]+)"', html_raw2.decode("utf-8")).group(1)
        ok_form2 = urllib.parse.urlencode(
            {
                "csrf_token": csrf3,
                "client_id": "gemini_web_cid",
                "redirect_uri": redir,
                "response_type": "code",
                "state": "st_xyz",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "owner_password": "owner_pin_999",
            }
        ).encode("utf-8")
        st_ok2, ok_hdrs2, _ = _http_call(f"{self.base}/oauth/authorize", method="POST", body=ok_form2)
        self.assertEqual(st_ok2, 302)
        auth_code2 = urllib.parse.parse_qs(urllib.parse.urlparse(ok_hdrs2["location"]).query)["code"][0]

        tok_body = urllib.parse.urlencode(
            {
                "grant_type": "authorization_code",
                "code": auth_code2,
                "redirect_uri": redir,
                "client_id": "gemini_web_cid",
                "client_secret": "gemini_web_csec",
                "code_verifier": verifier,
            }
        ).encode("utf-8")
        st_tok, _, tok_raw = _http_call(f"{self.base}/oauth/token", method="POST", body=tok_body)
        self.assertEqual(st_tok, 200)
        tok_json = json.loads(tok_raw.decode("utf-8"))
        access_token = tok_json["access_token"]
        refresh_token = tok_json["refresh_token"]

        # 3. 用 OAuth access_token 调用 MCP initialize -> tools/list -> get_decision_dossier & search_raw_filings
        st_init, init_hdrs, init_resp = self._mcp_rpc(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            token=access_token,
        )
        self.assertEqual(st_init, 200)
        sid = init_hdrs["mcp-session-id"]
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "harness-investment-db")

        st_dos, _, dos_resp = self._mcp_rpc(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "get_decision_dossier", "arguments": {"tickers": ["MU"]}},
            },
            token=access_token,
            session_id=sid,
        )
        self.assertEqual(st_dos, 200)
        self.assertFalse(dos_resp["result"]["isError"])
        sc = dos_resp["result"]["structuredContent"]
        self.assertEqual(sc["dossiers"][0]["latest_annual"]["rpo_backlog"], 134000000000)

        # search_raw_filings 直接搜出 43.1% Taiwan & CHIPS Act
        _, _, srch_resp = self._mcp_rpc(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "search_raw_filings", "arguments": {"ticker": "MU", "keywords": ["Taiwan", "CHIPS"]}},
            },
            token=access_token,
            session_id=sid,
        )
        self.assertGreaterEqual(srch_resp["result"]["structuredContent"]["hits_count"], 1)

        # 4. 测试 refresh_token 刷新（30天有效期 + 120s 轮换幂等宽限期 + 超出宽限期作废）& 动态客户端注册 (DCR)
        self.assertEqual(tok_json["expires_in"], 86400 * 30)
        ref_body = urllib.parse.urlencode(
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": "gemini_web_cid",
                "client_secret": "gemini_web_csec",
            }
        ).encode("utf-8")
        st_ref, _, ref_raw = _http_call(f"{self.base}/oauth/token", method="POST", body=ref_body)
        self.assertEqual(st_ref, 200)
        self.assertTrue(json.loads(ref_raw.decode("utf-8"))["access_token"].startswith("mcp_at_"))
        # 宽限期内立即重试/并发刷新应返回 200，避免网页端重试误报 400
        st_ref_grace, _, ref_grace_raw = _http_call(f"{self.base}/oauth/token", method="POST", body=ref_body)
        self.assertEqual(st_ref_grace, 200)
        self.assertTrue(json.loads(ref_grace_raw.decode("utf-8"))["access_token"].startswith("mcp_at_"))
        # 模拟超过 120s 宽限期后再次重放旧 refresh_token，必须返回 400 作废
        store_path = self.mcp_cfg.state_dir / "oauth_store.json"
        store_data = json.loads(store_path.read_text(encoding="utf-8"))
        for rec in (store_data.get("refresh_tokens") or {}).values():
            if rec.get("rotated_at") is not None:
                rec["rotated_at"] = time.time() - 300
        store_path.write_text(json.dumps(store_data), encoding="utf-8")
        # 使用一个独立 OAuthManager 校验磁盘持久化后超宽限期重放立即被拒
        from modules.mcp_server.oauth import OAuthError, OAuthManager

        mgr_reload = OAuthManager(self.mcp_cfg)
        with self.assertRaises(OAuthError) as ctx_rot:
            mgr_reload.exchange_token(
                {
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": "gemini_web_cid",
                    "client_secret": "gemini_web_csec",
                }
            )
        self.assertEqual(ctx_rot.exception.status_code, 400)
        # 彻底无效的 refresh_token 也必须返回 400
        bad_ref_body = urllib.parse.urlencode(
            {
                "grant_type": "refresh_token",
                "refresh_token": "mcp_rt_nonexistent_invalid",
                "client_id": "gemini_web_cid",
                "client_secret": "gemini_web_csec",
            }
        ).encode("utf-8")
        st_ref_bad, _, _ = _http_call(f"{self.base}/oauth/token", method="POST", body=bad_ref_body)
        self.assertEqual(st_ref_bad, 400)

        st_dcr, _, dcr_raw = _http_call(
            f"{self.base}/oauth/register",
            method="POST",
            body=json.dumps({"client_name": "AutoClient", "redirect_uris": ["https://example.com/cb"]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_dcr, 201)
        self.assertTrue(json.loads(dcr_raw.decode("utf-8"))["client_id"].startswith("dyn_"))

    def test_two_phase_owner_notes_commit_and_rollback(self) -> None:
        token = "static_test_token_123"
        orig_text = (self.app_cfg.owner_notes_dir / "MU.md").read_text(encoding="utf-8")

        # 第一阶段：propose（不改正式文件）
        _, _, r1 = self._mcp_rpc(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "propose_owner_note_update",
                    "arguments": {
                        "ticker": "MU",
                        "action_type": "overturn",
                        "reason_summary": "行业扩产超预期，推翻原长期看多前提改为谨慎观察",
                        "cycle_horizon_judgment": "- 暂时缩短为 3-6 月战术观察，等待 CapEx 纪律信号",
                    },
                },
            },
            token=token,
        )
        self.assertFalse(r1["result"]["isError"])
        pid = r1["result"]["structuredContent"]["proposal_id"]
        self.assertEqual(
            (self.app_cfg.owner_notes_dir / "MU.md").read_text(encoding="utf-8"),
            orig_text,
        )

        # 未确认强行 commit（confirmed=false）必须被拒绝
        _, _, r_deny = self._mcp_rpc(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "commit_owner_note_update", "arguments": {"proposal_id": pid, "confirmed": False}},
            },
            token=token,
        )
        self.assertTrue(r_deny["result"]["isError"])

        # 确认落盘（confirmed=true）：更新正式文件 + 生成 _history 快照 + Append-Only 推翻记录
        _, _, r_ok = self._mcp_rpc(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {"name": "commit_owner_note_update", "arguments": {"proposal_id": pid, "confirmed": True}},
            },
            token=token,
        )
        self.assertFalse(r_ok["result"]["isError"])
        new_text = (self.app_cfg.owner_notes_dir / "MU.md").read_text(encoding="utf-8")
        self.assertIn("[推翻原判断]", new_text)
        self.assertIn("暂时缩短为 3-6 月战术观察", new_text)
        self.assertIsNotNone(r_ok["result"]["structuredContent"]["backup_snapshot"])

        # 后悔药：rollback_owner_note(confirmed=true) 恢复原状
        _, _, r_rb = self._mcp_rpc(
            {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": {"name": "rollback_owner_note", "arguments": {"ticker": "MU", "confirmed": True}},
            },
            token=token,
        )
        self.assertFalse(r_rb["result"]["isError"])
        self.assertEqual(
            (self.app_cfg.owner_notes_dir / "MU.md").read_text(encoding="utf-8"),
            orig_text,
        )

    def test_serial_job_queue_and_stdio_cli(self) -> None:
        # 1. 验证 JobManager 严格单并发串行
        jm = JobManager(self.mcp_cfg.state_dir)
        active = 0
        max_active = 0

        def work(_cb: Any) -> dict[str, Any]:
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            time.sleep(0.05)
            active -= 1
            return {"ok": True}

        j1 = jm.submit("t", {}, work)
        j2 = jm.submit("t", {}, work)
        jm.wait_idle(timeout=5.0)
        self.assertEqual(max_active, 1)
        self.assertEqual(jm.get_job(j1["job_id"])["status"], "succeeded")  # type: ignore[index]
        self.assertEqual(jm.get_job(j2["job_id"])["status"], "succeeded")  # type: ignore[index]

        # 2. 验证真实 stdio 子进程 JSON-RPC 往返（零日志污染 stdout）
        repo_root = Path(__file__).resolve().parents[3]
        msgs = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {"name": "list_companies", "arguments": {}},
                    }
                ),
            ]
        ) + "\n"
        proc = subprocess.run(
            [sys.executable, "-m", "modules.mcp_server", "--project-root", str(self.root), "stdio"],
            input=msgs,
            text=True,
            capture_output=True,
            cwd=str(repo_root),
            encoding="utf-8",
            timeout=10,
            check=True,
        )
        lines = [json.loads(line) for line in proc.stdout.strip().splitlines()]
        self.assertEqual(len(lines), 3)
        self.assertEqual(len(lines[1]["result"]["tools"]), 34)
        stdio_tool_names = {t["name"] for t in lines[1]["result"]["tools"]}
        self.assertIn("get_api_cost_summary", stdio_tool_names)
        self.assertIn("get_owner_notes", stdio_tool_names)
        self.assertEqual(lines[2]["result"]["structuredContent"]["count"], 1)
        self.assertEqual(lines[2]["result"]["structuredContent"]["companies"][0]["ticker"], "MU")

    def test_http_keepalive_after_401_and_chunked_post_and_2025_11_25(self) -> None:
        # 复现 Gemini/cloudflared 真实长连接现场：同一条 TCP 连接上先发未鉴权 POST(initialize 2025-11-25)->401，再发 GET /.well-known
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            init_body = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": "initialize",
                    "id": "4120401c-0",
                    "params": {"protocolVersion": "2025-11-25", "clientInfo": {"name": "mcp", "version": "0.1.0"}},
                }
            ).encode("utf-8")
            conn.request("POST", "/mcp", body=init_body, headers={"Content-Type": "application/json"})
            r1 = conn.getresponse()
            r1.read()
            self.assertEqual(r1.status, 401)

            # 紧接着在同一 Keep-Alive 连接上发起 GET（绝不能出现 501 方法名拼接错误）
            conn.request("GET", "/.well-known/oauth-protected-resource")
            r2 = conn.getresponse()
            raw2 = r2.read()
            self.assertEqual(r2.status, 200)
            self.assertTrue(json.loads(raw2.decode("utf-8"))["resource"].endswith("/mcp"))

            # 测试 Transfer-Encoding: chunked POST /mcp（携带 2025-11-25）
            chunk_hex = f"{len(init_body):x}\r\n".encode("ascii")
            chunked_payload = chunk_hex + init_body + b"\r\n0\r\n\r\n"
            conn.request(
                "POST",
                "/mcp",
                body=chunked_payload,
                headers={
                    "Authorization": "Bearer static_test_token_123",
                    "Content-Type": "application/json",
                    "Transfer-Encoding": "chunked",
                },
            )
            r3 = conn.getresponse()
            raw3 = r3.read()
            self.assertEqual(r3.status, 200)
            resp3 = json.loads(raw3.decode("utf-8"))
            self.assertEqual(resp3["result"]["protocolVersion"], "2025-11-25")
        finally:
            conn.close()

    def test_search_raw_filings_word_boundary_glossary_skip_and_compact_dossier(self) -> None:
        # 在 fixture 10-K 前面塞入 35KB 文本含文首 Glossary + chipsets + memory chips + 后文 Note 22 表格
        f10k = self.app_cfg.raw_vault_dir / "MU" / "sec" / "10-K" / "2026-10-15_mu_10k.txt"
        front_glossary = "| CHIPS Act | U.S. CHIPS and Science Act definition table |\n"
        noise_pad = ("We sell memory chips and chipsets across markets. " * 700) + "\n"
        note22 = (
            "Note 22. Geographic Information\n\n"
            "Long-lived assets by geographic area:\n"
            "Taiwan | $ | 27,613 | (43.1% of PP&E).\n"
            + ("Additional geographic footnote detail. " * 18)
            + "\nAlso CHIPS funding restrictions apply in this note.\n"
        )
        f10k.write_text(front_glossary + noise_pad + note22, encoding="utf-8")

        token = "static_test_token_123"
        # 1. CHIPS 必须跳过文首 Glossary，且不匹配 chipsets / memory chips，直接命中正文 Note 22
        _, _, r_srch = self._mcp_rpc(
            {
                "jsonrpc": "2.0",
                "id": 91,
                "method": "tools/call",
                "params": {
                    "name": "search_raw_filings",
                    "arguments": {
                        "ticker": "MU",
                        "keywords": ["CHIPS", "Taiwan"],
                        "section_filter": "Geographic",
                        "max_hits_per_doc": 5,
                    },
                },
            },
            token=token,
        )
        sc = r_srch["result"]["structuredContent"]
        self.assertEqual(sc["hits_count"], 2)
        self.assertEqual(sc["doc_summaries"][0]["total_hits_in_doc"], 3)
        self.assertIn("Note 22. Geographic Information", sc["hits"][0]["section_hint"])
        self.assertIn("43.1%", sc["hits"][0]["snippet"])

        # 2. match_mode='all'（AND 共现）+ window_chars 扩大窗口 + 小写词单复数互通（restriction 命中 restrictions）+ 过滤 0 命中文档
        _, _, r_and = self._mcp_rpc(
            {
                "jsonrpc": "2.0",
                "id": 910,
                "method": "tools/call",
                "params": {
                    "name": "search_raw_filings",
                    "arguments": {
                        "ticker": "MU",
                        "keywords": ["CHIPS", "restriction"],
                        "match_mode": "all",
                        "window_chars": 1500,
                        "max_hits_per_doc": 3,
                    },
                },
            },
            token=token,
        )
        sc_and = r_and["result"]["structuredContent"]
        self.assertEqual(sc_and["hits_count"], 1)
        self.assertEqual(set(sc_and["hits"][0]["matched_keywords_in_window"]), {"CHIPS", "restriction"})
        self.assertEqual(sc_and["search_options"]["window_chars"], 1500)
        self.assertTrue(all(d["filtered_hits_in_doc"] > 0 for d in sc_and["doc_summaries"]))

        # 3. 注入拆单 Form 4 与非市场行权/扣税噪音，验证 standard 聚合与折叠
        conn = get_db_connection(self.app_cfg)
        try:
            conn.executemany(
                """
                INSERT INTO insider_trades (
                    trade_uid, ticker, filing_date, transaction_date, insider_name,
                    insider_title, transaction_type, is_10b5_1, shares, price, total_value, source, updated_at
                ) VALUES (?, 'MU', '2026-10-15', '2026-10-14', ?, 'SVP', ?, ?, ?, ?, ?, 'sec_form4', '2026-10-15T00:00:00Z')
                """,
                [
                    ("t_split_1", "RAY MICHAEL", "S-Sale", 1, 160.0, 900.0, 144000.0),
                    ("t_split_2", "RAY MICHAEL", "S-Sale", 1, 240.0, 950.0, 228000.0),
                    ("t_noise_1", "RAY MICHAEL", "M-Exercise", 0, 500.0, 0.0, 0.0),
                    ("t_noise_2", "RAY MICHAEL", "F-TaxWithhold", 0, 200.0, 900.0, 180000.0),
                ],
            )
            conn.commit()
        finally:
            conn.close()

        _, _, r_std = self._mcp_rpc(
            {
                "jsonrpc": "2.0",
                "id": 911,
                "method": "tools/call",
                "params": {
                    "name": "get_decision_dossier",
                    "arguments": {"tickers": ["MU"], "detail_level": "standard"},
                },
            },
            token=token,
        )
        dos_std = r_std["result"]["structuredContent"]["dossiers"][0]
        agg = dos_std["insider_trades_aggregated"]
        self.assertEqual(len(agg["market_trades_aggregated"]), 1)
        self.assertEqual(agg["market_trades_aggregated"][0]["fill_count"], 2)
        self.assertEqual(agg["market_trades_aggregated"][0]["total_shares"], 400.0)
        self.assertEqual(agg["market_trades_aggregated"][0]["weighted_avg_price"], 930.0)
        self.assertEqual(agg["non_market_folded_counts"], {"M-Exercise": 1, "F-TaxWithhold": 1})

        # 4. compact 模式应省略 Form 4 明细，且 evidence_links 去重为 list
        _, _, r_dos = self._mcp_rpc(
            {
                "jsonrpc": "2.0",
                "id": 92,
                "method": "tools/call",
                "params": {
                    "name": "get_decision_dossier",
                    "arguments": {"tickers": ["MU"], "detail_level": "compact"},
                },
            },
            token=token,
        )
        dos_mu = r_dos["result"]["structuredContent"]["dossiers"][0]
        self.assertNotIn("recent_insider_trades_raw", dos_mu)
        self.assertNotIn("insider_trades_aggregated", dos_mu)
        self.assertIsInstance(dos_mu["evidence_links"], list)

    def test_job_manager_persists_live_progress_and_dispatch_curate_isolates_errors(self) -> None:
        from modules.mcp_server.tools import McpToolRegistry

        jm = JobManager(self.mcp_cfg.state_dir / "unit_jobs")
        mid_stage_seen = threading.Event()
        release_job = threading.Event()

        def slow_job(cb: Any) -> dict[str, Any]:
            cb("FTNT:tier1_fast", "[FTNT] 调用 Tier 1 模型")
            mid_stage_seen.set()
            release_job.wait(timeout=5.0)
            return {"ok": True}

        submitted = jm.submit("curate", {"tickers": ["FTNT"]}, slow_job)
        self.assertTrue(mid_stage_seen.wait(timeout=3.0))
        persisted = json.loads((self.mcp_cfg.state_dir / "unit_jobs" / "jobs.json").read_text(encoding="utf-8"))
        self.assertEqual(persisted[0]["job_id"], submitted["job_id"])
        self.assertEqual(persisted[0]["stage"], "FTNT:tier1_fast")
        self.assertEqual(persisted[0]["progress_message"], "[FTNT] 调用 Tier 1 模型")
        release_job.set()
        jm.wait_idle(timeout=5.0)

        registry = McpToolRegistry(self.app_cfg, jm)

        def fake_curate(config: Any, ticker: str, **kwargs: Any) -> dict[str, Any]:
            cb = kwargs.get("progress_cb")
            if cb is not None:
                cb("tier2_curator", "抽取中")
            if ticker == "BAD":
                raise RuntimeError("simulated gate failure")
            return {
                "status": "success",
                "extracted_by_model": "google:gemini-4-hydrogen",
                "fast_tier_model": "google:gemini-3.5-flash-lite",
                "verified_citations_count": 7,
                "timeline_entries": 2,
                "promises_tracked": 1,
                "repair_attempted": False,
            }

        with mock.patch("modules.mcp_server.tools.curate_ticker", side_effect=fake_curate):
            job = registry.call_tool("dispatch_curate", {"tickers": ["FTNT", "BAD"]})
            jm.wait_idle(timeout=5.0)

        final_job = jm.get_job(job["job_id"])
        self.assertIsNotNone(final_job)
        assert final_job is not None
        self.assertEqual(final_job["status"], "succeeded")
        res = final_job["result"]
        self.assertEqual(res["overall_status"], "partial")
        self.assertEqual(res["failed_tickers"], ["BAD"])
        self.assertEqual(res["results"]["FTNT"]["model"], "google:gemini-4-hydrogen")
        self.assertEqual(res["results"]["FTNT"]["verified_citations"], 7)
        self.assertEqual(res["results"]["BAD"]["status"], "failed")
        self.assertIn("simulated gate failure", res["results"]["BAD"]["error"])

    def test_mcp_dynamic_tracking_policy_and_event_ingest(self) -> None:
        from modules.mcp_server.jobs import JobManager
        from modules.mcp_server.tools import McpToolRegistry

        jobs = JobManager(self.app_cfg.data_dir / "_mcp_state" / "jobs_dynamic_test.json")
        reg = McpToolRegistry(self.app_cfg, jobs)
        tool_names = {t["name"] for t in reg.list_tools()}
        self.assertIn("manage_tracking_policy", tool_names)
        self.assertIn("ingest_market_event", tool_names)
        self.assertIn("dispatch_tracking_cycle", tool_names)

        # 同步并调整 MU 跟踪级别
        sync_out = reg.call_tool("manage_tracking_policy", {"action": "sync"})
        self.assertIn("MU", sync_out["tickers"])
        self.assertEqual(sync_out["tickers"]["MU"]["tier"], "watchlist")

        set_out = reg.call_tool(
            "manage_tracking_policy",
            {"action": "set", "ticker": "MU", "tier": "core", "notes": "核心周期跟踪"},
        )
        self.assertEqual(set_out["policy"]["tier"], "core")
        self.assertTrue(set_out["policy"]["auto_escalate"])

        # 投喂一条市场事件（不调 AI，0 Token 幂等入箱）
        ev1 = reg.call_tool(
            "ingest_market_event",
            {
                "ticker": "MU",
                "title": "HBM3E Qualification Completed At Major Hyperscaler",
                "summary": "Micron confirmed volume ramp for HBM3E.",
                "triage_now": False,
            },
        )
        self.assertEqual(ev1["ingest"]["added_pending_count"], 1)
        ev2 = reg.call_tool(
            "ingest_market_event",
            {
                "ticker": "MU",
                "title": "HBM3E Qualification Completed At Major Hyperscaler",
                "summary": "Duplicate submission",
                "triage_now": False,
            },
        )
        self.assertEqual(ev2["ingest"]["added_pending_count"], 0)
        self.assertEqual(ev2["ingest"]["duplicates_skipped"], 1)

    def test_three_tier_owner_notes_macro_theme_ticker_and_dossier_inheritance(self) -> None:
        from modules.mcp_server.jobs import JobManager
        from modules.mcp_server.tools import McpToolRegistry

        jobs = JobManager(self.app_cfg.data_dir / "_mcp_state" / "jobs_layered_notes_test.json")
        reg = McpToolRegistry(self.app_cfg, jobs)

        # 1. 全市场宏观（scope='macro'）：propose -> commit -> 二次修改 -> rollback
        p_macro = reg.call_tool(
            "propose_owner_note_update",
            {
                "scope": "macro",
                "action_type": "add",
                "reason_summary": "建立全市场宏观基线：高利率延续与信用利差偏紧",
                "investment_thesis_and_horizon": "- 美联储降息节奏偏慢，无风险利率维持高位。",
                "valuation_anchor_and_kill_criteria": "- 严控高杠杆再融资风险；若10Y美债显著跌破3.5%再重估久期约束。",
            },
        )
        self.assertEqual(p_macro["scope"], "macro")
        self.assertIn("MU", p_macro["affected_tickers"])
        self.assertFalse((self.app_cfg.owner_notes_dir / "_macro" / "MARKET.md").exists())

        c_macro = reg.call_tool(
            "commit_owner_note_update",
            {"proposal_id": p_macro["proposal_id"], "confirmed": True},
        )
        self.assertEqual(c_macro["status"], "committed")
        self.assertEqual(c_macro["scope"], "macro")
        macro_file = self.app_cfg.owner_notes_dir / "_macro" / "MARKET.md"
        self.assertTrue(macro_file.is_file())
        orig_macro = macro_file.read_text(encoding="utf-8")
        self.assertIn("美联储降息节奏偏慢", orig_macro)

        # 修改一次宏观并回退，验证 macro 也有 _history 后悔药
        p_macro2 = reg.call_tool(
            "propose_owner_note_update",
            {
                "scope": "macro",
                "action_type": "revise",
                "reason_summary": "测试宏观回退",
                "investment_thesis_and_horizon": "- 临时修改内容",
            },
        )
        reg.call_tool("commit_owner_note_update", {"proposal_id": p_macro2["proposal_id"], "confirmed": True})
        self.assertIn("临时修改内容", macro_file.read_text(encoding="utf-8"))
        rb_macro = reg.call_tool("rollback_owner_note", {"scope": "macro", "confirmed": True})
        self.assertEqual(rb_macro["status"], "rolled_back")
        self.assertEqual(macro_file.read_text(encoding="utf-8"), orig_macro)

        # 2. 行业/Theme 中观（scope='theme'，新建自定义 Theme）
        p_theme = reg.call_tool(
            "propose_owner_note_update",
            {
                "scope": "theme",
                "theme_id": "Theme:Memory_Supply_Discipline",
                "action_type": "add",
                "reason_summary": "记录存储芯片供给纪律中观判断",
                "investment_thesis_and_horizon": "- HBM 挤占传统 DRAM 产能，行业处于供给偏紧上行中段。",
                "valuation_anchor_and_kill_criteria": "- 盯紧三大原厂季度 CapEx/折旧比是否突破 2.0x。",
            },
        )
        self.assertEqual(p_theme["scope"], "theme")
        self.assertEqual(p_theme["theme_id"], "Theme:Memory_Supply_Discipline")
        reg.call_tool("commit_owner_note_update", {"proposal_id": p_theme["proposal_id"], "confirmed": True})

        # 新建一个完全自定义的 Theme，检验动态合并进 theme_hub_catalog
        p_custom = reg.call_tool(
            "propose_owner_note_update",
            {
                "scope": "theme",
                "theme_id": "Custom_AI_Edge_Cycle",
                "action_type": "add",
                "reason_summary": "新增端侧 AI 换机周期主题",
                "core_positioning": "端侧 AI 终端换机与内存扩容周期",
                "investment_thesis_and_horizon": "- 端侧推理内存门槛抬升。",
            },
        )
        reg.call_tool("commit_owner_note_update", {"proposal_id": p_custom["proposal_id"], "confirmed": True})

        # 3. 单标的微观（scope='ticker'）显式挂载 linked_themes，不再重复写宏观
        p_mu = reg.call_tool(
            "propose_owner_note_update",
            {
                "scope": "ticker",
                "ticker": "MU",
                "action_type": "revise",
                "reason_summary": "收窄 MU 个人笔记为公司微观逻辑并挂载存储主题",
                "linked_themes": ["Theme:Memory_Supply_Discipline", "Custom_AI_Edge_Cycle"],
                "investment_thesis_and_horizon": "- 1-3年持有期，核心看公司 HBM4 良率与 take-or-pay 长约兑现。",
            },
        )
        reg.call_tool("commit_owner_note_update", {"proposal_id": p_mu["proposal_id"], "confirmed": True})

        # 再修改 Theme 时，affected_tickers 应自动反查出挂载了它的 MU
        p_theme2 = reg.call_tool(
            "propose_owner_note_update",
            {
                "scope": "theme",
                "theme_id": "Theme:Memory_Supply_Discipline",
                "action_type": "revise",
                "reason_summary": "验证反查受影响标的",
                "investment_thesis_and_horizon": "- 供给纪律边际略有松动，提高警惕。",
            },
        )
        self.assertIn("MU", p_theme2["affected_tickers"])
        c_theme2 = reg.call_tool("commit_owner_note_update", {"proposal_id": p_theme2["proposal_id"], "confirmed": True})
        self.assertIn("MU", c_theme2["affected_tickers"])

        # 4. get_decision_dossier 应自动在顶层继承全市场宏观 + 仅关联到的 Theme 笔记，并识别自定义 Theme 枢纽
        dossier_resp = reg.call_tool("get_decision_dossier", {"tickers": ["MU"], "detail_level": "compact"})
        self.assertIn("美联储降息节奏偏慢", dossier_resp["owner_macro_context_L2"])
        self.assertIn("Theme:Memory_Supply_Discipline", dossier_resp["owner_theme_notes_L2"])
        self.assertIn("Theme:Custom_AI_Edge_Cycle", dossier_resp["owner_theme_notes_L2"])
        self.assertIn("Theme:Custom_AI_Edge_Cycle", dossier_resp["theme_hub_catalog"])
        self.assertEqual(
            dossier_resp["theme_hub_catalog"]["Theme:Custom_AI_Edge_Cycle"]["label"],
            "端侧 AI 终端换机与内存扩容周期",
        )
        mu_entry = dossier_resp["dossiers"][0]
        self.assertIn("Theme:Memory_Supply_Discipline", mu_entry["linked_themes"])
        self.assertIn("Theme:Custom_AI_Edge_Cycle", mu_entry["linked_themes"])

        # 5. list_companies 应汇总宏观与主题笔记存在状态
        listed = reg.call_tool("list_companies", {})
        self.assertTrue(listed["owner_context_summary"]["has_market_macro"])
        self.assertIn("Theme:Custom_AI_Edge_Cycle", listed["owner_context_summary"]["theme_notes_available"])

    def test_cost_pricing_and_peak_offpeak_cache_calculation(self) -> None:
        from modules.qualitative_curator.llm_client import LlmResponse, summarize_llm_responses
        from modules.qualitative_curator.pricing import calculate_usage_cost

        resps = [
            LlmResponse(
                tier="reasoner",
                provider="google",
                model="gemini-4-neon",
                content="ok",
                prompt_tokens=1_000_000,
                completion_tokens=100_000,
                created_at="2026-12-14T02:00:00Z",  # 周一 10:00 CST (高峰)
            ),
            LlmResponse(
                tier="extractor",
                provider="deepseek",
                model="deepseek-flash",
                content="ok",
                prompt_tokens=1_000_000,
                cached_tokens=500_000,
                completion_tokens=100_000,
                created_at="2026-12-13T08:00:00Z",  # 周日 16:00 CST (空闲半价)
            ),
            LlmResponse(
                tier="extractor",
                provider="deepseek",
                model="deepseek-flash",
                content="ok",
                prompt_tokens=1_000_000,
                cached_tokens=0,
                completion_tokens=100_000,
                created_at="2026-12-14T02:00:00Z",  # 周一 10:00 CST (高峰原价)
            ),
        ]
        usage = summarize_llm_responses(resps)
        cost = calculate_usage_cost(usage, usd_to_cny=7.25)
        self.assertTrue(cost["pricing_complete"])
        # Gemini 4 Neon: $3.00 + 0.1 * $15.00 = $4.50
        self.assertAlmostEqual(cost["by_model"]["google:gemini-4-neon"]["cost_usd"], 4.50, places=4)
        # DeepSeek Flash:
        #   offpeak: 0.5M*0.02 + 0.5M*1.00 + 0.1M*4.00 = 0.01 + 0.50 + 0.40 = 0.91 CNY
        #   peak:    1.0M*2.00 + 0.1M*8.00 = 2.80 CNY
        #   total:   3.71 CNY
        self.assertAlmostEqual(cost["by_model"]["deepseek:deepseek-flash"]["cost_cny"], 3.71, places=4)

        # 未录入单价表的自定义模型应显式标为 unpriced_models，绝不静默当 0
        unpriced_usage = summarize_llm_responses(
            [
                LlmResponse(
                    tier="fast",
                    provider="custom",
                    model="mystery-llm-9b",
                    content="ok",
                    prompt_tokens=5000,
                    completion_tokens=1000,
                )
            ]
        )
        unpriced_cost = calculate_usage_cost(unpriced_usage)
        self.assertFalse(unpriced_cost["pricing_complete"])
        self.assertEqual(unpriced_cost["unpriced_models"], ["custom:mystery-llm-9b"])

    def test_qq_email_notifications_eta_and_partial_failure_cost_ledger(self) -> None:
        from modules.mcp_server.config import SmtpConfig
        from modules.mcp_server.notifier import EmailNotifier
        from modules.mcp_server.tools import McpToolRegistry
        from modules.qualitative_curator.llm_client import LlmResponse, observe_llm_responses

        sent_emails: list[tuple[str, str]] = []

        def fake_transport(cfg: SmtpConfig, subject: str, body: str) -> None:
            sent_emails.append((subject, body))

        smtp_cfg = SmtpConfig(
            host="smtp.qq.com",
            port=465,
            user="user@example.com",
            password="super_secret_auth_code",
            to_emails=("user@example.com",),
            enabled=True,
            notify_on_job_start=True,
            notify_on_daily_tracker=True,
        )
        state_dir = self.app_cfg.data_dir / "_mcp_state_notify_test"
        notifier = EmailNotifier(smtp_cfg, state_dir, transport=fake_transport)
        jm = JobManager(state_dir, notifier=notifier)
        reg = McpToolRegistry(self.app_cfg, jm)

        # 场景 A：正常运行 curate，核验开始+完成两封 QQ 邮件、ETA、进度与 llm_usage 留存
        def fake_curate_ok(config: Any, ticker: str, **kwargs: Any) -> dict[str, Any]:
            cb = kwargs.get("progress_cb")
            if cb:
                cb("extractor", "抽取中")
            return {
                "status": "success",
                "extracted_by_model": "google:gemini-4-hydrogen",
                "fast_tier_model": "google:gemini-3.5-flash-lite",
                "verified_citations_count": 5,
                "timeline_entries": 2,
                "promises_tracked": 1,
                "repair_attempted": False,
                "llm_usage": {
                    "total_calls": 2,
                    "total_prompt_tokens": 100_000,
                    "total_cached_tokens": 0,
                    "total_completion_tokens": 10_000,
                    "by_model": {
                        "google:gemini-4-hydrogen": {
                            "calls": 1,
                            "prompt_tokens": 60_000,
                            "cached_tokens": 0,
                            "completion_tokens": 8_000,
                        },
                        "google:gemini-3.5-flash-lite": {
                            "calls": 1,
                            "prompt_tokens": 40_000,
                            "cached_tokens": 0,
                            "completion_tokens": 2_000,
                        },
                    },
                },
            }

        with mock.patch("modules.mcp_server.tools.curate_ticker", side_effect=fake_curate_ok):
            job_ok = reg.call_tool("dispatch_curate", {"tickers": ["MU"]})
            self.assertIn("estimated_total_sec", job_ok)
            self.assertIn("estimated_finish_at", job_ok)
            self.assertIn("estimated_finish_at_cst", job_ok)
            self.assertTrue(job_ok["notification_enabled"])
            jm.wait_idle(timeout=5.0)
            notifier.wait_idle(timeout=5.0)

        done_job = jm.get_job(job_ok["job_id"])
        assert done_job is not None
        self.assertEqual(done_job["progress_pct"], 100)
        self.assertEqual(done_job["llm_usage"]["total_calls"], 2)
        self.assertGreater(done_job["cost_summary"]["cost_usd"], 0.0)
        self.assertEqual(len(sent_emails), 2)
        self.assertIn("[Harness Started]", sent_emails[0][0])
        self.assertIn("[Harness Completed]", sent_emails[1][0])
        self.assertNotIn("QQ", sent_emails[0][1])
        self.assertNotIn("super_secret_auth_code", sent_emails[1][1])

        # 场景 B：任务中途失败（但前序 LLM 调用已被 observe_llm_responses 捕获），必须记入花费账本并发送失败邮件
        def failing_job(cb: Any) -> dict[str, Any]:
            # 模拟一次成功的 LlmClient 调用后第二次超时失败
            from modules.qualitative_curator.llm_client import _USAGE_LOCAL

            for obs in list(getattr(_USAGE_LOCAL, "observers", ())):
                obs(
                    LlmResponse(
                        tier="reasoner",
                        provider="google",
                        model="gemini-4-neon",
                        content="partial",
                        prompt_tokens=200_000,
                        completion_tokens=20_000,
                        created_at="2026-12-13T10:00:00Z",
                    )
                )
            raise TimeoutError("simulated timeout on second call")

        sent_emails.clear()
        job_fail = jm.submit("briefing", {"mandate_id": "m_fail", "tickers": ["MU"]}, failing_job)
        jm.wait_idle(timeout=5.0)
        notifier.wait_idle(timeout=5.0)

        failed_rec = jm.get_job(job_fail["job_id"])
        assert failed_rec is not None
        self.assertEqual(failed_rec["status"], "failed")
        self.assertEqual(failed_rec["llm_usage"]["total_calls"], 1)
        self.assertAlmostEqual(failed_rec["cost_summary"]["cost_usd"], 0.90, places=4)
        self.assertEqual(len(sent_emails), 2)
        self.assertIn("[Harness Failed]", sent_emails[1][0])
        self.assertIn("$0.9000", sent_emails[1][1])

        # 场景 C：get_api_cost_summary 应汇总上述两笔（含失败那笔）花费
        ledger_out = reg.call_tool("get_api_cost_summary", {"days": 7, "limit": 5})
        self.assertEqual(ledger_out["today"]["runs"], 2)
        self.assertEqual(ledger_out["today"]["calls"], 3)
        self.assertGreater(ledger_out["today"]["cost_usd"], 0.9)

        # 场景 D：每日巡检报告格式化与 SMTP 故障隔离（SMTP 抛错绝不影响主任务）
        def broken_transport(cfg: SmtpConfig, subject: str, body: str) -> None:
            raise OSError("SMTP server down super_secret_auth_code")

        broken_notifier = EmailNotifier(smtp_cfg, state_dir, transport=broken_transport)
        err_ret = broken_notifier.send_daily_tracker_report(
            {
                "tickers": ["MU", "V"],
                "triaged_events_total": 3,
                "filtered_noise_total": 5,
                "challenged_tickers": ["MU"],
                "escalated_tickers": [],
                "theme_ripples_count": 1,
                "refresh_issues_count": 0,
            },
            cost_summary=failed_rec["cost_summary"],
            duration_sec=18.5,
        )
        self.assertIsNotNone(err_ret)
        self.assertNotIn("super_secret_auth_code", err_ret or "")

        # 场景 E：验证 language="zh" + timezone="Asia/Shanghai" 可输出中文邮件模板（且无 QQ 硬编码）
        zh_emails: list[tuple[str, str]] = []
        zh_cfg = SmtpConfig(
            host="smtp.example.com",
            port=465,
            user="user@example.com",
            password="secret",
            to_emails=("user@example.com",),
            enabled=True,
            notify_on_job_start=True,
            notify_on_daily_tracker=True,
            language="zh",
            timezone="Asia/Shanghai",
        )
        zh_notifier = EmailNotifier(zh_cfg, state_dir, transport=lambda _c, s, b: zh_emails.append((s, b)))
        zh_notifier.notify_job_started(done_job)
        zh_notifier.notify_job_finished(done_job)
        zh_notifier.wait_idle(timeout=5.0)
        self.assertEqual(len(zh_emails), 2)
        self.assertIn("已接单", zh_emails[0][0])
        self.assertIn("✅完成", zh_emails[1][0])
        self.assertNotIn("QQ", zh_emails[0][1])

    def test_active_job_deduplication_and_stream_progress_heartbeat(self) -> None:
        from modules.mcp_server.config import SmtpConfig
        from modules.mcp_server.notifier import EmailNotifier
        from modules.mcp_server.tools import McpToolRegistry
        from modules.qualitative_curator.llm_client import _USAGE_LOCAL

        sent_emails: list[tuple[str, str]] = []
        smtp_cfg = SmtpConfig(
            host="smtp.qq.com",
            port=465,
            user="user@example.com",
            password="secret",
            to_emails=("user@example.com",),
            enabled=True,
            notify_on_job_start=True,
            notify_on_daily_tracker=True,
        )
        state_dir = self.app_cfg.data_dir / "_mcp_state_dedup_test"
        notifier = EmailNotifier(
            smtp_cfg, state_dir, transport=lambda _c, s, b: sent_emails.append((s, b))
        )
        jm = JobManager(state_dir, notifier=notifier)
        reg = McpToolRegistry(self.app_cfg, jm)

        started_ev = threading.Event()
        release_ev = threading.Event()
        run_count = 0

        def slow_curate(config: Any, ticker: str, **kwargs: Any) -> dict[str, Any]:
            nonlocal run_count
            run_count += 1
            for obs in list(getattr(_USAGE_LOCAL, "stream_observers", ())):
                obs(
                    {
                        "tier": "auditor",
                        "model": "google:gemini-4-hydrogen",
                        "content_chars": 3456,
                        "reasoning_chars": 1200,
                        "elapsed_sec": 24.0,
                    }
                )
            started_ev.set()
            release_ev.wait(timeout=5.0)
            return {
                "status": "success",
                "extracted_by_model": "google:gemini-4-hydrogen",
                "fast_tier_model": "google:gemini-3.5-flash-lite",
                "verified_citations_count": 3,
                "timeline_entries": 1,
                "promises_tracked": 1,
                "repair_attempted": False,
            }

        with mock.patch("modules.mcp_server.tools.curate_ticker", side_effect=slow_curate):
            j1 = reg.call_tool("dispatch_curate", {"tickers": ["MU", "V"]})
            self.assertTrue(started_ev.wait(timeout=3.0))

            # 运行期间应看到流式生成实时字数心跳
            live = jm.get_job(j1["job_id"])
            assert live is not None
            self.assertIn("Streaming: 3,456 chars received", live["progress_message"])
            self.assertIn("1,200 reasoning chars", live["progress_message"])

            # 外部 AI 重复派发同参任务（即使标的顺序调换），应命中去重直接复用原 job_id，不重复发接单邮件
            j2 = reg.call_tool("dispatch_curate", {"tickers": ["V", "MU"]})
            self.assertEqual(j2["job_id"], j1["job_id"])
            self.assertTrue(j2.get("deduplicated"))
            self.assertIn("Do not resubmit", j2["assistant_hint"])

            release_ev.set()
            jm.wait_idle(timeout=5.0)
            notifier.wait_idle(timeout=5.0)

        # 两家标的仅各执行 1 次（总计 2 次），且仅发送 1 封接单 + 1 封完成邮件
        self.assertEqual(run_count, 2)
        self.assertEqual(len(sent_emails), 2)
        self.assertNotIn("_dedup_key", j1)
        self.assertEqual(j1.get("assistant_action"), "STOP_POLLING_AND_REPLY_TO_OWNER")

    def test_stop_polling_force_sec_eta_split_and_tool_audit_log(self) -> None:
        from modules.mcp_server.server import McpProtocolHandler
        from modules.mcp_server.tools import McpToolRegistry

        jm = JobManager(self.app_cfg.data_dir / "_mcp_state_eta_split_test")
        reg = McpToolRegistry(self.app_cfg, jm)
        proto = McpProtocolHandler(reg)

        # 1. force_sec=True 与 False 的冷启动 ETA 应明显区分，避免 4 倍低估
        with jm._lock:
            est_inc, _ = jm._estimate_duration_locked(
                "ingest_and_metrics", {"tickers": ["ORCL", "MU", "PANW"], "force_sec": False}
            )
            est_force, _ = jm._estimate_duration_locked(
                "ingest_and_metrics", {"tickers": ["ORCL", "MU", "PANW"], "force_sec": True}
            )
        self.assertLess(est_inc, 90)
        self.assertGreaterEqual(est_force, 200)

        # 2. running 状态的 get_job_status 必须附带 STOP_POLLING 指令且不泄露 _dedup_key
        started = threading.Event()
        release = threading.Event()

        def hold_job(_cb: Any) -> dict[str, Any]:
            started.set()
            release.wait(timeout=5.0)
            return {"ok": True}

        j = jm.submit("ingest_and_metrics", {"tickers": ["MU"], "force_sec": False}, hold_job, deduplicate_active=True)
        self.assertTrue(started.wait(timeout=3.0))
        running_view = reg.call_tool("get_job_status", {"job_id": j["job_id"]})
        self.assertEqual(running_view.get("assistant_action"), "STOP_POLLING_AND_REPLY_TO_OWNER")
        self.assertIn("Do not poll", running_view.get("assistant_hint", ""))
        self.assertNotIn("_dedup_key", running_view)
        release.set()
        jm.wait_idle(timeout=5.0)

        # 3. tools/call 应写入包含工具名、安全参数与耗时的审计日志
        with self.assertLogs("mcp_server", level="INFO") as cm:
            proto.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 99,
                    "method": "tools/call",
                    "params": {"name": "get_job_status", "arguments": {"job_id": j["job_id"]}},
                }
            )
        joined = "\n".join(cm.output)
        self.assertIn("tool_call name=get_job_status", joined)
        self.assertIn(f"job_id={j['job_id']}", joined)
        self.assertIn("elapsed_ms=", joined)

    def test_english_control_plane_and_mcp_prompts_capability(self) -> None:
        import re
        from modules.mcp_server.prompts import McpPromptRegistry
        from modules.mcp_server.server import McpProtocolHandler
        from modules.mcp_server.tools import McpToolRegistry

        jm = JobManager(self.app_cfg.data_dir / "_mcp_state_prompts_test")
        reg = McpToolRegistry(self.app_cfg, jm)
        proto = McpProtocolHandler(reg, McpPromptRegistry())

        init_resp = proto.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25"},
            }
        )
        assert init_resp is not None
        init_res = init_resp["result"]
        self.assertIn("prompts", init_res["capabilities"])
        instructions = init_res["instructions"]
        self.assertIsNone(re.search(r"[\u4e00-\u9fff]", instructions))
        self.assertNotIn("QQ", instructions)
        self.assertIn("neutral", instructions.lower())
        self.assertIn("Division of responsibilities", instructions)
        self.assertIn("Open-universe", instructions)

        tools_resp = proto.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        assert tools_resp is not None
        tools = tools_resp["result"]["tools"]
        self.assertEqual(len(tools), 34)
        read_only_names = {
            "list_companies",
            "get_decision_dossier",
            "get_owner_notes",
            "search_raw_filings",
            "get_evidence_links",
            "get_latest_briefing",
            "get_job_status",
            "get_api_cost_summary",
            "get_logic_history",
            "diff_logic_commits",
            "time_travel_logic",
            "get_logic_health_tick",
            "list_logic_claims",
            "evaluate_entity_rules",
            "get_forward_ledger_report",
            "get_live_card_schema",
            "get_live_cards",
        }
        for tool_def in tools:
            ann = tool_def.get("annotations")
            self.assertIsInstance(ann, dict, f"Missing annotations on {tool_def['name']}")
            for key in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                self.assertIsInstance(ann[key], bool, f"{tool_def['name']} annotation {key} must be bool")
            if tool_def["name"] in read_only_names:
                self.assertTrue(ann["readOnlyHint"], f"{tool_def['name']} should be readOnlyHint=True")
                self.assertFalse(ann["destructiveHint"], f"{tool_def['name']} should be destructiveHint=False")
            else:
                self.assertFalse(ann["readOnlyHint"], f"{tool_def['name']} should be readOnlyHint=False")
        tools_blob = json.dumps(tools, ensure_ascii=False)
        self.assertIsNone(re.search(r"[\u4e00-\u9fff]", tools_blob))
        for bad in ("QQ", "CHIPS", "Taiwan", "ORCL", "MU"):
            self.assertNotIn(bad, tools_blob)

        plist_resp = proto.handle_message({"jsonrpc": "2.0", "id": 3, "method": "prompts/list", "params": {}})
        assert plist_resp is not None
        prompts = plist_resp["result"]["prompts"]
        prompt_names = {p["name"] for p in prompts}
        self.assertEqual(
            prompt_names,
            {
                "deep-dive-ticker",
                "peer-comparison",
                "red-team-audit",
                "update-research-note",
                "opportunity-scout",
            },
        )

        pget_resp = proto.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "prompts/get",
                "params": {"name": "deep-dive-ticker", "arguments": {"ticker": "AAPL", "holding_horizon": "long"}},
            }
        )
        assert pget_resp is not None
        self.assertIn("AAPL", pget_resp["result"]["messages"][0]["content"]["text"])
        self.assertIn("get_decision_dossier", pget_resp["result"]["messages"][0]["content"]["text"])

        peer_resp = proto.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "prompts/get",
                "params": {"name": "peer-comparison", "arguments": {"tickers": "AAPL,MSFT"}},
            }
        )
        assert peer_resp is not None
        self.assertIn("AAPL", peer_resp["result"]["messages"][0]["content"]["text"])

        rt_resp = proto.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "prompts/get",
                "params": {"name": "red-team-audit", "arguments": {"ticker": "AAPL"}},
            }
        )
        assert rt_resp is not None
        self.assertIn("search_raw_filings", rt_resp["result"]["messages"][0]["content"]["text"])

        note_resp = proto.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "prompts/get",
                "params": {"name": "update-research-note", "arguments": {"scope": "macro"}},
            }
        )
        assert note_resp is not None
        note_prompt_text = note_resp["result"]["messages"][0]["content"]["text"]
        self.assertIn("get_owner_notes", note_prompt_text)
        self.assertIn("propose_owner_note_update", note_prompt_text)
        self.assertIn("diff_preview", note_prompt_text)

        scout_default = proto.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 71,
                "method": "prompts/get",
                "params": {"name": "opportunity-scout"},
            }
        )
        assert scout_default is not None
        scout_txt = scout_default["result"]["messages"][0]["content"]["text"]
        self.assertIn("get_owner_notes", scout_txt)
        self.assertIn("dispatch_ingest_and_metrics", scout_txt)

        scout_themed = proto.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 72,
                "method": "prompts/get",
                "params": {
                    "name": "opportunity-scout",
                    "arguments": {
                        "focus_theme": "Theme:Real_Asset_Pricing_Power",
                        "holding_horizon": "long",
                    },
                },
            }
        )
        assert scout_themed is not None
        scout_themed_txt = scout_themed["result"]["messages"][0]["content"]["text"]
        self.assertIn("Theme:Real_Asset_Pricing_Power", scout_themed_txt)
        self.assertIn("long horizon", scout_themed_txt)

        bad_name = proto.handle_message(
            {"jsonrpc": "2.0", "id": 8, "method": "prompts/get", "params": {"name": "nonexistent"}}
        )
        assert bad_name is not None
        self.assertEqual(bad_name["error"]["code"], -32602)

        missing_arg = proto.handle_message(
            {"jsonrpc": "2.0", "id": 9, "method": "prompts/get", "params": {"name": "deep-dive-ticker", "arguments": {}}}
        )
        assert missing_arg is not None
        self.assertEqual(missing_arg["error"]["code"], -32602)

    def test_role_boundary_instructions_note_only_tickers_and_archetype_sync(self) -> None:
        import re
        from modules.mcp_server.prompts import McpPromptRegistry
        from modules.mcp_server.server import McpProtocolHandler
        from modules.mcp_server.tools import McpToolRegistry

        jm = JobManager(self.app_cfg.data_dir / "_mcp_state_role_test")
        reg = McpToolRegistry(self.app_cfg, jm)
        proto = McpProtocolHandler(reg, McpPromptRegistry())

        # 1. Role boundary in initialize instructions (pure English)
        init_resp = proto.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25"},
            }
        )
        assert init_resp is not None
        instructions = init_resp["result"]["instructions"]
        self.assertIn("Role boundary", instructions)
        self.assertIn("debugger", instructions)
        self.assertIsNone(re.search(r"[\u4e00-\u9fff]", instructions))

        # 2. Note-only ticker (ANT.md) surfaced in list_companies without altering count/companies
        (self.app_cfg.owner_notes_dir / "ANT.md").write_text(
            "# Owner Notes: ANT\n\n- **已确认原型（Archetype）**：`待确认`\n",
            encoding="utf-8",
        )
        (self.app_cfg.owner_notes_dir / "_helper.md").write_text("# ignored\n", encoding="utf-8")
        listed = reg.call_tool("list_companies", {})
        self.assertEqual(listed["count"], 1)
        self.assertEqual([c["ticker"] for c in listed["companies"]], ["MU"])
        self.assertEqual(listed["owner_context_summary"]["note_only_tickers"], ["ANT"])

        # 3. Committing a ticker owner note syncs companies.archetype_confirmed_by_owner = 1
        conn = get_db_connection(self.app_cfg)
        try:
            before_row = conn.execute(
                "SELECT archetype, archetype_confirmed_by_owner FROM companies WHERE ticker='MU'"
            ).fetchone()
            self.assertEqual(before_row["archetype_confirmed_by_owner"], 0)
        finally:
            conn.close()

        prop_mu = reg.call_tool(
            "propose_owner_note_update",
            {
                "scope": "ticker",
                "ticker": "MU",
                "action_type": "revise",
                "reason_summary": "Confirm cyclical archetype on commit",
                "investment_thesis_and_horizon": "- Keep cyclical horizon",
            },
        )
        reg.call_tool(
            "commit_owner_note_update",
            {"proposal_id": prop_mu["proposal_id"], "confirmed": True},
        )
        conn = get_db_connection(self.app_cfg)
        try:
            after_row = conn.execute(
                "SELECT archetype, archetype_confirmed_by_owner FROM companies WHERE ticker='MU'"
            ).fetchone()
            self.assertEqual(after_row["archetype"], "cyclical")
            self.assertEqual(after_row["archetype_confirmed_by_owner"], 1)
        finally:
            conn.close()

        # 4. Committing a note-only ticker (ANT) succeeds cleanly even with 0 DB rows
        prop_ant = reg.call_tool(
            "propose_owner_note_update",
            {
                "scope": "ticker",
                "ticker": "ANT",
                "action_type": "add",
                "reason_summary": "Update note-only anchor",
                "investment_thesis_and_horizon": "- Watch IPO lockup and compute commitments",
            },
        )
        res_ant = reg.call_tool(
            "commit_owner_note_update",
            {"proposal_id": prop_ant["proposal_id"], "confirmed": True},
        )
        self.assertEqual(res_ant["status"], "committed")

    def test_get_owner_notes_incremental_diff_and_theme_event_fanout(self) -> None:
        from modules.mcp_server.jobs import JobManager
        from modules.mcp_server.owner_notes import OwnerNotesError
        from modules.mcp_server.tools import McpToolRegistry, ToolExecutionError

        jm = JobManager(self.app_cfg.data_dir / "_mcp_state" / "jobs_opt_test.json")
        reg = McpToolRegistry(self.app_cfg, jm)

        # 1. Setup macro, theme, DB ticker (MU), and note-only ticker (ANT)
        p_macro = reg.call_tool(
            "propose_owner_note_update",
            {
                "scope": "macro",
                "action_type": "add",
                "reason_summary": "Initial macro baseline",
                "investment_thesis_and_horizon": "- Rates remain restrictive in 2027.",
                "valuation_anchor_and_kill_criteria": "- Red line 1: Core PCE drops below 2.3%.",
            },
        )
        reg.call_tool("commit_owner_note_update", {"proposal_id": p_macro["proposal_id"], "confirmed": True})

        p_theme = reg.call_tool(
            "propose_owner_note_update",
            {
                "scope": "theme",
                "theme_id": "Theme:Real_Asset_Pricing_Power",
                "action_type": "add",
                "reason_summary": "Initial theme baseline",
                "core_positioning": "Asset-light real asset tollbooths",
                "investment_thesis_and_horizon": "- Inflation pass-through remains resilient.",
                "valuation_anchor_and_kill_criteria": "- Watch water/gas pricing stability.",
            },
        )
        reg.call_tool("commit_owner_note_update", {"proposal_id": p_theme["proposal_id"], "confirmed": True})

        p_mu = reg.call_tool(
            "propose_owner_note_update",
            {
                "scope": "ticker",
                "ticker": "MU",
                "action_type": "add",
                "reason_summary": "Attach MU to Real_Asset_Pricing_Power for fan-out test",
                "linked_themes": ["Theme:Real_Asset_Pricing_Power"],
                "investment_thesis_and_horizon": "- Memory supply discipline check.",
            },
        )
        reg.call_tool("commit_owner_note_update", {"proposal_id": p_mu["proposal_id"], "confirmed": True})

        (self.app_cfg.owner_notes_dir / "ANT.md").write_text(
            "# Owner Notes: ANT\n\n"
            "- **已确认原型（Archetype）**：`待确认`\n"
            "- **挂载的行业/宏观主题（Themes）**：`Theme:Real_Asset_Pricing_Power`\n\n"
            "## 我的投资逻辑、持有期与宏观/行业敞口\n- Note-only frontier model anchor.\n",
            encoding="utf-8",
        )

        # 2. get_owner_notes across all scopes (including note-only ANT without DB error)
        macro_read = reg.call_tool("get_owner_notes", {"scope": "macro"})
        self.assertTrue(macro_read["exists"])
        self.assertIn("Rates remain restrictive in 2027.", macro_read["content"])
        self.assertIn("MU", macro_read["affected_tickers"])
        self.assertEqual(len(macro_read["theme_notes_summary"]), 1)
        self.assertEqual(macro_read["theme_notes_summary"][0]["theme_id"], "Theme:Real_Asset_Pricing_Power")

        ant_read = reg.call_tool("get_owner_notes", {"scope": "ticker", "ticker": "ANT"})
        self.assertTrue(ant_read["exists"])
        self.assertFalse(ant_read["in_database"])
        self.assertIn("Note-only frontier model anchor.", ant_read["content"])
        self.assertEqual(ant_read["linked_themes"], ["Theme:Real_Asset_Pricing_Power"])
        self.assertIn("Theme:Real_Asset_Pricing_Power", ant_read["linked_theme_notes"])

        all_read = reg.call_tool("get_owner_notes", {"scope": "all"})
        self.assertTrue(all_read["macro"]["exists"])
        self.assertEqual(all_read["note_only_tickers"], ["ANT"])

        theme_all = reg.call_tool("get_owner_notes", {"scope": "theme"})
        self.assertIn("Theme:Real_Asset_Pricing_Power", theme_all["themes"])

        theme_one = reg.call_tool(
            "get_owner_notes",
            {"scope": "theme", "theme_id": "Theme:Real_Asset_Pricing_Power"},
        )
        self.assertEqual(sorted(theme_one["affected_tickers"]), ["ANT", "MU"])

        ticker_idx = reg.call_tool("get_owner_notes", {"scope": "ticker"})
        self.assertEqual(ticker_idx["count"], 2)
        self.assertEqual(ticker_idx["note_only_tickers"], ["ANT"])

        with self.assertRaises(OwnerNotesError):
            reg.call_tool("get_owner_notes", {"scope": "invalid_scope"})

        # 3. Incremental patch_mode='append' + diff_preview + include_pending_proposals
        p_append = reg.call_tool(
            "propose_owner_note_update",
            {
                "scope": "macro",
                "action_type": "revise",
                "patch_mode": "append",
                "reason_summary": "Add SPR depletion tail risk",
                "investment_thesis_and_horizon": "- US SPR dropped to 263.1M bbl.",
                "valuation_anchor_and_kill_criteria": "- Red line 2: Brent spikes above $95/bbl.",
            },
        )
        self.assertEqual(p_append["patch_mode"], "append")
        self.assertIn("--- a/MARKET.md", p_append["diff_preview"])
        self.assertIn("+- US SPR dropped to 263.1M bbl.", p_append["diff_preview"])
        self.assertIn("+- Red line 2: Brent spikes above $95/bbl.", p_append["diff_preview"])
        self.assertGreaterEqual(p_append["diff_stats"]["added_lines"], 3)
        self.assertIn("Rates remain restrictive in 2027.", p_append["proposed_content"])
        self.assertIn("theme_notes_summary", p_append)

        pending_check = reg.call_tool(
            "get_owner_notes",
            {"scope": "macro", "include_pending_proposals": True},
        )
        self.assertEqual(len(pending_check["pending_proposals"]), 1)
        self.assertEqual(pending_check["pending_proposals"][0]["proposal_id"], p_append["proposal_id"])

        c_append = reg.call_tool(
            "commit_owner_note_update",
            {"proposal_id": p_append["proposal_id"], "confirmed": True},
        )
        self.assertIn("theme_notes_summary", c_append)

        pending_after = reg.call_tool(
            "get_owner_notes",
            {"scope": "macro", "include_pending_proposals": True},
        )
        self.assertEqual(pending_after["pending_proposals"], [])

        # patch_mode='append' unions linked_themes on ticker notes
        p_mu_append = reg.call_tool(
            "propose_owner_note_update",
            {
                "scope": "ticker",
                "ticker": "MU",
                "action_type": "revise",
                "patch_mode": "append",
                "reason_summary": "Union linked theme without dropping existing theme",
                "linked_themes": ["Theme:Memory_Supply_Discipline"],
            },
        )
        self.assertIn("Theme:Real_Asset_Pricing_Power", p_mu_append["proposed_content"])
        self.assertIn("Theme:Memory_Supply_Discipline", p_mu_append["proposed_content"])

        # 4. Exact section_edits + error boundary checks
        p_edit = reg.call_tool(
            "propose_owner_note_update",
            {
                "scope": "macro",
                "action_type": "revise",
                "reason_summary": "Refine SPR figure phrasing in place",
                "section_edits": [
                    {
                        "target": "- US SPR dropped to 263.1M bbl.",
                        "replacement": "- US SPR dropped to 263.1M bbl (40-year low).",
                    }
                ],
            },
        )
        self.assertIn("40-year low", p_edit["proposed_content"])
        self.assertIn("-- US SPR dropped to 263.1M bbl.", p_edit["diff_preview"])

        with self.assertRaises(OwnerNotesError):
            reg.call_tool(
                "propose_owner_note_update",
                {
                    "scope": "macro",
                    "action_type": "revise",
                    "reason_summary": "Missing target",
                    "section_edits": [{"target": "NONEXISTENT_STRING", "replacement": "X"}],
                },
            )
        with self.assertRaises(OwnerNotesError):
            reg.call_tool(
                "propose_owner_note_update",
                {
                    "scope": "macro",
                    "action_type": "revise",
                    "reason_summary": "Ambiguous target",
                    "section_edits": [{"target": "-", "replacement": "*"}],
                },
            )
        with self.assertRaises(OwnerNotesError):
            reg.call_tool(
                "propose_owner_note_update",
                {
                    "scope": "ticker",
                    "ticker": "ZZZ",
                    "action_type": "revise",
                    "reason_summary": "No existing file",
                    "section_edits": [{"target": "foo", "replacement": "bar"}],
                },
            )

        # 5. ingest_market_event theme_id fan-out, note-only skipping, deduplication, and validation
        fan1 = reg.call_tool(
            "ingest_market_event",
            {
                "theme_id": "Theme:Real_Asset_Pricing_Power",
                "title": "US SPR Drops To 263.1M Barrels With 2027 Swap Repayments Pending",
                "summary": "Physical buffer depleted ahead of 2027 exchange returns.",
                "triage_now": False,
            },
        )
        self.assertEqual(fan1["mode"], "fanout")
        self.assertEqual(fan1["theme_id"], "Theme:Real_Asset_Pricing_Power")
        self.assertEqual(fan1["target_tickers"], ["MU"])
        self.assertEqual(fan1["skipped_note_only_tickers"], ["ANT"])
        self.assertEqual(fan1["total_added_pending"], 1)

        fan_dup = reg.call_tool(
            "ingest_market_event",
            {
                "theme_id": "Theme:Real_Asset_Pricing_Power",
                "title": "US SPR Drops To 263.1M Barrels With 2027 Swap Repayments Pending",
                "triage_now": False,
            },
        )
        self.assertEqual(fan_dup["total_added_pending"], 0)
        self.assertEqual(fan_dup["total_duplicates_skipped"], 1)

        fan_multi = reg.call_tool(
            "ingest_market_event",
            {
                "tickers": ["MU", "ANT"],
                "title": "Hyperscaler Memory Supply Tightens Further",
                "triage_now": False,
            },
        )
        self.assertEqual(fan_multi["mode"], "fanout")
        self.assertIsNone(fan_multi["theme_id"])
        self.assertEqual(fan_multi["target_tickers"], ["MU"])
        self.assertEqual(fan_multi["skipped_note_only_tickers"], ["ANT"])
        self.assertEqual(fan_multi["total_added_pending"], 1)

        with self.assertRaises(ToolExecutionError):
            reg.call_tool("ingest_market_event", {"title": "Missing target"})
        with self.assertRaises(ToolExecutionError):
            reg.call_tool(
                "ingest_market_event",
                {"theme_id": "Theme:Enterprise_IT_Spend", "title": "Unlinked theme"},
            )

    def test_doc_types_aliases_note_only_dossier_fallback_and_op_tool_guard(self) -> None:
        from modules.mcp_server.jobs import JobManager
        from modules.mcp_server.tools import McpToolRegistry, ToolExecutionError

        jm = JobManager(self.app_cfg.data_dir / "_mcp_state" / "jobs_aliases_test.json")
        reg = McpToolRegistry(self.app_cfg, jm)

        # 1. Operational tools explicitly warn against invoking during general reviews
        tools_by_name = {t["name"]: t for t in reg.list_tools()}
        self.assertTrue(tools_by_name["get_job_status"]["description"].startswith("Operational tool"))
        self.assertTrue(tools_by_name["get_api_cost_summary"]["description"].startswith("Operational tool"))

        # 2. search_raw_filings accepts human-readable doc_types aliases & rejects unknown ones
        tenk_hits = reg.call_tool(
            "search_raw_filings",
            {"ticker": "MU", "keywords": ["CHIPS", "Taiwan"], "doc_types": ["10-K"]},
        )
        self.assertGreaterEqual(tenk_hits["hits_count"], 1)
        self.assertEqual(tenk_hits["hits"][0]["doc_type"], "sec_10k")

        tenq_hits = reg.call_tool(
            "search_raw_filings",
            {"ticker": "MU", "keywords": ["CHIPS"], "doc_types": ["10-Q"]},
        )
        self.assertEqual(tenq_hits["hits_count"], 0)

        with self.assertRaises(ToolExecutionError):
            reg.call_tool(
                "search_raw_filings",
                {"ticker": "MU", "keywords": ["CHIPS"], "doc_types": ["UNKNOWN_FORM"]},
            )

        # 3. get_decision_dossier gracefully handles mixed note-only + DB tickers
        themes_dir = self.app_cfg.owner_notes_dir / "_themes"
        themes_dir.mkdir(parents=True, exist_ok=True)
        (themes_dir / "Enterprise_IT_Spend.md").write_text(
            "# Theme Owner Notes: Theme:Enterprise_IT_Spend\n- **主题定义**：Enterprise IT\n",
            encoding="utf-8",
        )
        (self.app_cfg.owner_notes_dir / "ANT.md").write_text(
            "# Owner Notes: ANT\n"
            "- **挂载的行业/宏观主题（Themes）**：`Theme:Enterprise_IT_Spend`\n"
            "## 我的投资逻辑、持有期与宏观/行业敞口\n- Frontier AI research anchor.\n",
            encoding="utf-8",
        )
        mixed = reg.call_tool(
            "get_decision_dossier",
            {"tickers": ["ANT", "MU"], "detail_level": "compact"},
        )
        self.assertEqual(len(mixed["dossiers"]), 2)
        ant_entry = mixed["dossiers"][0]
        mu_entry = mixed["dossiers"][1]
        self.assertEqual(ant_entry["ticker"], "ANT")
        self.assertFalse(ant_entry["in_database"])
        self.assertTrue(ant_entry["note_only"])
        self.assertEqual(ant_entry["linked_themes"], ["Theme:Enterprise_IT_Spend"])
        self.assertIn("Frontier AI research anchor.", ant_entry["owner_notes_L2"])
        self.assertIn("Theme:Enterprise_IT_Spend", mixed["owner_theme_notes_L2"])
        self.assertEqual(mu_entry["ticker"], "MU")
        self.assertIn("latest_annual", mu_entry)

        with self.assertRaises(ToolExecutionError):
            reg.call_tool("get_decision_dossier", {"tickers": ["ZZZ"]})

    def test_tracking_tier_in_list_companies_excluded_tier_risk_traits_and_40f_alias(self) -> None:
        from modules.mcp_server.jobs import JobManager
        from modules.mcp_server.owner_notes import OwnerNotesError
        from modules.mcp_server.tools import McpToolRegistry

        jm = JobManager(self.app_cfg.data_dir / "_mcp_state" / "jobs_tiers_traits_test.json")
        reg = McpToolRegistry(self.app_cfg, jm)

        # 1. manage_tracking_policy(tier='archived'/'excluded') + list_companies surfaces tracking_tier & counts
        set_ar = reg.call_tool(
            "manage_tracking_policy",
            {"action": "set", "ticker": "MU", "tier": "archived", "notes": "Cold-stored quality anchor"},
        )
        self.assertEqual(set_ar["policy"]["tier"], "archived")
        self.assertFalse(set_ar["policy"]["rss_enabled"])
        self.assertFalse(set_ar["policy"]["auto_escalate"])
        listed_ar = reg.call_tool("list_companies", {})
        self.assertEqual(listed_ar["companies"][0]["tracking_tier"], "archived")
        self.assertEqual(listed_ar["tracking_tier_counts"]["archived"], 1)
        self.assertEqual(listed_ar["tracking_tier_counts"]["excluded"], 0)

        set_ex = reg.call_tool(
            "manage_tracking_policy",
            {"action": "set", "ticker": "MU", "tier": "excluded", "notes": "Ruled out for cycle peak"},
        )
        self.assertEqual(set_ex["policy"]["tier"], "excluded")
        self.assertFalse(set_ex["policy"]["rss_enabled"])
        listed = reg.call_tool("list_companies", {})
        self.assertEqual(listed["companies"][0]["tracking_tier"], "excluded")
        self.assertEqual(listed["tracking_tier_counts"]["excluded"], 1)
        self.assertEqual(listed["tracking_tier_counts"]["archived"], 0)

        # 2. propose_owner_note_update(risk_traits=...) + get_owner_notes + get_decision_dossier
        prop_rt = reg.call_tool(
            "propose_owner_note_update",
            {
                "scope": "ticker",
                "ticker": "MU",
                "action_type": "revise",
                "patch_mode": "append",
                "reason_summary": "Attach secondary cyclical_demand and capex_surge risk traits",
                "risk_traits": ["cyclical_demand", "capex_surge"],
            },
        )
        reg.call_tool("commit_owner_note_update", {"proposal_id": prop_rt["proposal_id"], "confirmed": True})
        note_read = reg.call_tool("get_owner_notes", {"scope": "ticker", "ticker": "MU"})
        self.assertEqual(note_read["risk_traits"], ["capex_surge", "cyclical_demand"])
        dos = reg.call_tool("get_decision_dossier", {"tickers": ["MU"], "detail_level": "compact"})
        self.assertEqual(dos["dossiers"][0]["risk_traits"], ["capex_surge", "cyclical_demand"])

        with self.assertRaises(OwnerNotesError):
            reg.call_tool(
                "propose_owner_note_update",
                {
                    "scope": "ticker",
                    "ticker": "MU",
                    "action_type": "revise",
                    "reason_summary": "Invalid trait",
                    "risk_traits": ["invalid_trait"],
                },
            )

        # 3. search_raw_filings accepts '40-F' alias mapping to sec_10k
        f40_hits = reg.call_tool(
            "search_raw_filings",
            {"ticker": "MU", "keywords": ["CHIPS"], "doc_types": ["40-F"]},
        )
        self.assertGreaterEqual(f40_hits["hits_count"], 1)
        self.assertEqual(f40_hits["hits"][0]["doc_type"], "sec_10k")

        # 4. Plan B: 6 archetypes exposed in tool schemas + two-phase archetype stage transition
        tools_by_name = {t["name"]: t for t in reg.list_tools()}
        for t_name in ("propose_owner_note_update", "dispatch_ingest_and_metrics"):
            enum_vals = set(tools_by_name[t_name]["inputSchema"]["properties"]["archetype"]["enum"])
            self.assertEqual(
                enum_vals,
                {
                    "compounder",
                    "cyclical",
                    "transition_capex",
                    "deep_value",
                    "real_asset_royalty",
                    "cyclical_compounder",
                },
            )

        with self.assertRaises(OwnerNotesError):
            reg.call_tool(
                "propose_owner_note_update",
                {
                    "scope": "macro",
                    "action_type": "revise",
                    "reason_summary": "Macro cannot have ticker archetype",
                    "archetype": "real_asset_royalty",
                },
            )

        prop_stage = reg.call_tool(
            "propose_owner_note_update",
            {
                "scope": "ticker",
                "ticker": "MU",
                "action_type": "revise",
                "patch_mode": "append",
                "reason_summary": "Transition primary archetype to cyclical_compounder",
                "archetype": "cyclical_compounder",
            },
        )
        self.assertIn("cyclical_compounder", prop_stage["diff_preview"])
        reg.call_tool("commit_owner_note_update", {"proposal_id": prop_stage["proposal_id"], "confirmed": True})
        conn = get_db_connection(self.app_cfg)
        try:
            row = conn.execute(
                "SELECT archetype, archetype_confirmed_by_owner FROM companies WHERE ticker='MU'"
            ).fetchone()
            self.assertEqual(row["archetype"], "cyclical_compounder")
            self.assertEqual(row["archetype_confirmed_by_owner"], 1)
        finally:
            conn.close()

    def test_security_jobs_owner_notes_and_search_hardening(self) -> None:
        import socket
        from unittest import mock
        from modules.core_store import get_db_connection, record_artifact, upsert_company
        from modules.mcp_server.oauth import OAuthError, OAuthManager, _is_safe_redirect_uri
        from modules.mcp_server.owner_notes import (
            _extract_section_body,
            commit_owner_note_update,
            propose_owner_note_update,
            rollback_owner_note,
        )
        from modules.mcp_server.tools import McpToolRegistry, _search_raw_filings

        # 1. Redirect URI validation & public-client PKCE & password lockout & CSRF rejection
        self.assertTrue(_is_safe_redirect_uri("https://claude.ai/api/mcp/auth_callback"))
        self.assertTrue(_is_safe_redirect_uri("http://127.0.0.1:8765/callback"))
        self.assertFalse(_is_safe_redirect_uri("https://user@evil.com/cb"))
        self.assertFalse(_is_safe_redirect_uri("https://evil.com/cb#frag"))
        self.assertFalse(_is_safe_redirect_uri("https://evil.com/\r\ncb"))
        self.assertFalse(_is_safe_redirect_uri("http://evil.com/cb"))

        oauth_mgr = OAuthManager(self.mcp_cfg)
        pub_c = oauth_mgr.register_client(
            {
                "client_name": "PublicClient",
                "redirect_uris": ["http://localhost:9999/cb"],
                "token_endpoint_auth_method": "none",
            }
        )
        page_html = oauth_mgr.render_authorize_page(
            {"client_id": pub_c["client_id"], "redirect_uri": "http://localhost:9999/cb"}
        )
        csrf_pub = re.search(r'name="csrf_token"\s+value="([^"]+)"', page_html).group(1)

        with self.assertRaises(OAuthError) as ctx_csrf:
            oauth_mgr.handle_authorize_submit(
                {
                    "client_id": pub_c["client_id"],
                    "redirect_uri": "http://localhost:9999/cb",
                    "csrf_token": "bogus",
                    "owner_password": "owner_pin_999",
                }
            )
        self.assertEqual(ctx_csrf.exception.status_code, 403)

        # Public client without PKCE S256 rejected even with valid password
        with self.assertRaises(OAuthError) as ctx_pkce:
            oauth_mgr.handle_authorize_submit(
                {
                    "client_id": pub_c["client_id"],
                    "redirect_uri": "http://localhost:9999/cb",
                    "csrf_token": csrf_pub,
                    "owner_password": "owner_pin_999",
                }
            )
        self.assertIn("PKCE", ctx_pkce.exception.description)

        # Failed-password lockout after 5 attempts (429)
        with mock.patch("modules.mcp_server.oauth.time.sleep"):
            for _ in range(5):
                tok = re.search(
                    r'name="csrf_token"\s+value="([^"]+)"',
                    oauth_mgr.render_authorize_page(
                        {"client_id": pub_c["client_id"], "redirect_uri": "http://localhost:9999/cb"}
                    ),
                ).group(1)
                with self.assertRaises(OAuthError) as ctx_pw:
                    oauth_mgr.handle_authorize_submit(
                        {
                            "client_id": pub_c["client_id"],
                            "redirect_uri": "http://localhost:9999/cb",
                            "csrf_token": tok,
                            "owner_password": "bad",
                        }
                    )
                self.assertEqual(ctx_pw.exception.status_code, 401)
            tok6 = re.search(
                r'name="csrf_token"\s+value="([^"]+)"',
                oauth_mgr.render_authorize_page(
                    {"client_id": pub_c["client_id"], "redirect_uri": "http://localhost:9999/cb"}
                ),
            ).group(1)
            with self.assertRaises(OAuthError) as ctx_lock:
                oauth_mgr.handle_authorize_submit(
                    {
                        "client_id": pub_c["client_id"],
                        "redirect_uri": "http://localhost:9999/cb",
                        "csrf_token": tok6,
                        "owner_password": "owner_pin_999",
                    }
                )
            self.assertEqual(ctx_lock.exception.status_code, 429)

        # 2. Malformed chunked request returns 400 instead of 500
        host_p = urllib.parse.urlparse(self.base)
        with socket.create_connection((host_p.hostname, host_p.port), timeout=5) as sock:
            sock.sendall(
                b"POST /oauth/token HTTP/1.1\r\n"
                b"Host: localhost\r\n"
                b"Transfer-Encoding: chunked\r\n"
                b"Connection: close\r\n\r\n"
                b"-5\r\nhello\r\n0\r\n\r\n"
            )
            raw_resp = sock.recv(4096).decode("utf-8", errors="replace")
        self.assertTrue(raw_resp.startswith("HTTP/1.1 400"))

        # 3. JobManager marks overall_status=="failed" as job["status"]=="failed"
        jobs_dir = self.mcp_cfg.state_dir / "_sub_jobs"
        jm = JobManager(jobs_dir, notifier=None)
        snap = jm.submit("ingest_and_metrics", {"tickers": ["MU"]}, lambda cb: {"overall_status": "failed"})
        jm.wait_idle()
        finished = jm.get_job(snap["job_id"])
        self.assertEqual(finished["status"], "failed")

        # 4. Owner notes: plain text edit on unconfirmed note does NOT flip archetype_confirmed_by_owner=1;
        # THEME_AI_ vs THEME_AI_CapEx_ snapshot collision prevented; ## subheading preserved
        conn = get_db_connection(self.app_cfg)
        try:
            upsert_company(conn, self.app_cfg, "V", company_name="Visa Inc.", archetype="compounder")
            conn.commit()
        finally:
            conn.close()
        prop_txt = propose_owner_note_update(
            self.app_cfg,
            scope="ticker",
            ticker="V",
            action_type="add",
            patch_mode="replace",
            reason_summary="Text only note with nested ## subheading",
            investment_thesis_and_horizon="Core thesis\n\n## Subheading Detail\nPreserved body.",
        )
        commit_owner_note_update(self.app_cfg, proposal_id=prop_txt["proposal_id"], confirmed=True)
        conn = get_db_connection(self.app_cfg)
        try:
            conf_flag = conn.execute(
                "SELECT archetype_confirmed_by_owner FROM companies WHERE ticker = 'V'"
            ).fetchone()["archetype_confirmed_by_owner"]
            self.assertEqual(conf_flag, 0)
        finally:
            conn.close()
        v_note = (self.app_cfg.owner_notes_dir / "V.md").read_text(encoding="utf-8")
        self.assertIn("`待确认`", v_note)
        parsed_sec = _extract_section_body(v_note, "## 我的投资逻辑、持有期与宏观/行业敞口")
        self.assertIn("Subheading Detail", parsed_sec)
        self.assertIn("Preserved body.", parsed_sec)

        # Theme snapshot isolation between Theme:AI and Theme:AI_CapEx
        for tid in ("Theme:AI", "Theme:AI_CapEx"):
            p1 = propose_owner_note_update(
                self.app_cfg, scope="theme", theme_id=tid, action_type="add",
                reason_summary="init", investment_thesis_and_horizon=f"body {tid} v1",
            )
            commit_owner_note_update(self.app_cfg, proposal_id=p1["proposal_id"], confirmed=True)
            p2 = propose_owner_note_update(
                self.app_cfg, scope="theme", theme_id=tid, action_type="revise",
                reason_summary="v2", investment_thesis_and_horizon=f"body {tid} v2",
            )
            commit_owner_note_update(self.app_cfg, proposal_id=p2["proposal_id"], confirmed=True)
        dry_ai = rollback_owner_note(self.app_cfg, scope="theme", theme_id="Theme:AI", confirmed=False)
        self.assertTrue(all("THEME_AI_CapEx_" not in s["filename"] for s in dry_ai["available_snapshots"]))

        # 5. _search_raw_filings enforces path confinement and exposes truncated flag
        spacer = "\n" + ("filler text padding " * 30) + "\n"
        many_path = self.app_cfg.raw_vault_dir / "MU" / "sec" / "10-K" / "many_hits.txt"
        many_path.write_text(spacer.join(["CHIPS Act capacity line."] * 6), encoding="utf-8")
        record_artifact(
            self.app_cfg,
            "MU",
            {
                "artifact_id": "sec_10k_many",
                "source": "sec_edgar",
                "doc_type": "sec_10k",
                "period_end_date": "2026-09-01",
                "filing_date": "2026-10-15",
                "relative_path": "sec/10-K/many_hits.txt",
                "status": "ok",
            },
        )
        escape_res = _search_raw_filings(self.app_cfg, ticker="MU", keywords=["CHIPS"], max_hits_per_doc=2)
        self.assertIn("truncated", escape_res)
        self.assertTrue(escape_res["truncated"])
        self.assertEqual(len(McpToolRegistry(self.app_cfg, jm).list_tools()) > 0, True)

    def test_supersede_older_pending_proposals_and_framework_guidance(self) -> None:
        from modules.mcp_server.owner_notes import (
            OwnerNotesError,
            commit_owner_note_update,
            propose_owner_note_update,
            read_owner_notes,
        )

        # 1. Re-proposing the same target automatically supersedes earlier pending proposals
        # without touching pending proposals on unrelated targets.
        p_macro = propose_owner_note_update(
            self.app_cfg,
            scope="macro",
            action_type="add",
            reason_summary="Initial macro draft",
            investment_thesis_and_horizon="- Macro v1",
        )
        p_theme_v1 = propose_owner_note_update(
            self.app_cfg,
            scope="theme",
            theme_id="Theme:Hyperscaler_AI_CapEx",
            action_type="add",
            reason_summary="Theme draft v1 (stale)",
            investment_thesis_and_horizon="- Draft v1",
        )
        p_theme_v2 = propose_owner_note_update(
            self.app_cfg,
            scope="theme",
            theme_id="Theme:Hyperscaler_AI_CapEx",
            action_type="add",
            reason_summary="Theme draft v2 (corrected)",
            investment_thesis_and_horizon="- Draft v2",
        )
        self.assertEqual(p_theme_v2.get("superseded_proposals"), [p_theme_v1["proposal_id"]])

        # Only v2 remains pending for the theme; macro draft remains pending untouched.
        theme_pending = read_owner_notes(
            self.app_cfg,
            scope="theme",
            theme_id="Theme:Hyperscaler_AI_CapEx",
            include_pending_proposals=True,
        )["pending_proposals"]
        self.assertEqual([p["proposal_id"] for p in theme_pending], [p_theme_v2["proposal_id"]])

        macro_pending = read_owner_notes(
            self.app_cfg,
            scope="macro",
            include_pending_proposals=True,
        )["pending_proposals"]
        self.assertEqual([p["proposal_id"] for p in macro_pending], [p_macro["proposal_id"]])

        # Attempting to commit the superseded v1 proposal is blocked with clear pointer to v2.
        with self.assertRaises(OwnerNotesError) as ctx:
            commit_owner_note_update(
                self.app_cfg,
                proposal_id=p_theme_v1["proposal_id"],
                confirmed=True,
            )
        self.assertIn("superseded", str(ctx.exception))
        self.assertIn(p_theme_v2["proposal_id"], str(ctx.exception))

        # Committing v2 succeeds cleanly.
        committed = commit_owner_note_update(
            self.app_cfg,
            proposal_id=p_theme_v2["proposal_id"],
            confirmed=True,
        )
        self.assertEqual(committed["status"], "committed")
        self.assertIn(
            "Draft v2",
            read_owner_notes(
                self.app_cfg,
                scope="theme",
                theme_id="Theme:Hyperscaler_AI_CapEx",
            )["content"],
        )

        # 2. Server instructions and get_evidence_links tool description guide clean framework reads.
        from modules.mcp_server.jobs import JobManager
        from modules.mcp_server.server import McpProtocolHandler
        from modules.mcp_server.tools import McpToolRegistry

        jm = JobManager(self.mcp_cfg.state_dir / "_guide_jobs", notifier=None)
        reg = McpToolRegistry(self.app_cfg, jm)
        proto = McpProtocolHandler(reg)
        init_resp = proto.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert init_resp is not None
        instructions = init_resp["result"]["instructions"]
        self.assertIn("industry-paradigm", instructions)
        self.assertIn("unfiltered", instructions)
        self.assertIn("overriding earlier-turn assumptions", instructions)
        self.assertIn("two independent tracks", instructions)
        self.assertIn("second-order mechanisms", instructions)
        self.assertIn("`get_owner_notes(scope='all')` ONCE", instructions)
        self.assertIsNone(re.search(r"[\u4e00-\u9fff]", instructions))

        ev_tool = next(t for t in reg.list_tools() if t["name"] == "get_evidence_links")
        self.assertIn("out-of-database", ev_tool["description"])
        self.assertIsNone(re.search(r"[\u4e00-\u9fff]", ev_tool["description"]))

        # 3. scope='all' returns both theme summaries and full theme_contents in one call.
        p_paradigm = propose_owner_note_update(
            self.app_cfg,
            scope="theme",
            theme_id="Theme:AI_Open_Weight_And_Harness",
            action_type="add",
            reason_summary="Add paradigm theme for preview check",
            investment_thesis_and_horizon="- Open-weight parity + Harness engineering replaces brute-force compute.",
            valuation_anchor_and_kill_criteria="- Rejected narrative: high-latency orbital compute clusters.",
        )
        commit_owner_note_update(self.app_cfg, proposal_id=p_paradigm["proposal_id"], confirmed=True)
        all_notes = read_owner_notes(self.app_cfg, scope="all")
        self.assertIn("theme_contents", all_notes)
        self.assertIn("Theme:AI_Open_Weight_And_Harness", all_notes["theme_contents"])
        self.assertIn(
            "Open-weight parity + Harness engineering replaces brute-force compute.",
            all_notes["theme_contents"]["Theme:AI_Open_Weight_And_Harness"],
        )
        par_summary = next(
            t for t in all_notes["themes"] if t["theme_id"] == "Theme:AI_Open_Weight_And_Harness"
        )
        self.assertTrue(
            any("Open-weight parity" in line for line in par_summary["core_judgments_preview"])
        )
        self.assertTrue(
            any("orbital compute" in line for line in par_summary["kill_and_exclusion_preview"])
        )

    def test_web_ui_auth_policy_batch_and_dispatch(self) -> None:
        import http.cookiejar
        import urllib.error
        import urllib.parse
        import urllib.request
        from modules.mcp_server.config import McpServerConfig, SmtpConfig
        from modules.mcp_server.jobs import JobManager
        from modules.mcp_server.server import create_http_server
        from modules.mcp_server.tools import McpToolRegistry

        # 1. MCP 工具 manage_tracking_policy(action='set_batch') 与 patrol_enabled
        jm_tool = JobManager(self.mcp_cfg.state_dir / "_ui_tool_jobs", notifier=None)
        reg = McpToolRegistry(self.app_cfg, jm_tool)
        batch_out = reg.call_tool(
            "manage_tracking_policy",
            {"action": "set_batch", "tickers": ["MU"], "tier": "strike_zone", "patrol_enabled": False},
        )
        self.assertEqual(batch_out["updated_count"], 1)
        self.assertEqual(batch_out["policies"]["MU"]["tier"], "strike_zone")
        self.assertFalse(batch_out["policies"]["MU"]["patrol_enabled"])
        listed = reg.call_tool("list_companies", {})
        self.assertFalse(listed["companies"][0]["patrol_enabled"])
        reg.call_tool(
            "manage_tracking_policy",
            {"action": "set", "ticker": "MU", "tier": "watchlist", "patrol_enabled": True},
        )

        # 2. HTTP Web UI 完整流程（登录鉴权、CSRF 保护、单条/批量更新、触发巡检任务）
        ui_cfg = McpServerConfig(
            app=self.app_cfg,
            host="127.0.0.1",
            port=0,
            public_base_url=None,
            api_token=self.mcp_cfg.api_token,
            oauth_client_id=self.mcp_cfg.oauth_client_id,
            oauth_client_secret=self.mcp_cfg.oauth_client_secret,
            owner_password=self.mcp_cfg.owner_password,
            state_dir=self.mcp_cfg.state_dir,
            allow_insecure_local=False,
            smtp=SmtpConfig(),
        )
        ui_jobs = JobManager(self.mcp_cfg.state_dir / "_ui_http_jobs", notifier=None)
        srv = create_http_server(ui_cfg, job_manager=ui_jobs)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        port = srv.server_address[1]
        base = f"http://127.0.0.1:{port}"

        cj = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

        try:
            # 未登录访问 /ui 返回登录页；访问 /api/ui/dashboard 返回 401
            login_html = urllib.request.urlopen(f"{base}/ui", timeout=5).read().decode("utf-8")
            self.assertIn("验证 Owner 身份", login_html)
            csrf_m = re.search(r'name="csrf_token"\s+value="([^"]+)"', login_html)
            self.assertIsNotNone(csrf_m)
            login_csrf = csrf_m.group(1)

            with self.assertRaises(urllib.error.HTTPError) as ctx_401:
                urllib.request.urlopen(f"{base}/api/ui/dashboard", timeout=5)
            self.assertEqual(ctx_401.exception.code, 401)

            # 正确密码登录 /ui/login -> 重定向至控制台主界面并种下 Cookie
            form_data = urllib.parse.urlencode(
                {"csrf_token": login_csrf, "owner_password": self.mcp_cfg.owner_password}
            ).encode("utf-8")
            app_html = opener.open(
                urllib.request.Request(f"{base}/ui/login", data=form_data, method="POST"),
                timeout=5,
            ).read().decode("utf-8")
            self.assertIn("美股投研数据库 · 巡检与标的控制台", app_html)
            app_csrf_m = re.search(r'const CSRF_SECRET = "([^"]+)";', app_html)
            self.assertIsNotNone(app_csrf_m)
            app_csrf = app_csrf_m.group(1)

            # GET /api/ui/dashboard
            dash = json.loads(
                opener.open(f"{base}/api/ui/dashboard", timeout=5).read().decode("utf-8")
            )
            self.assertGreaterEqual(dash["summary"]["total_tickers"], 1)
            mu_row = next(r for r in dash["tickers"] if r["ticker"] == "MU")
            self.assertEqual(mu_row["tier"], "watchlist")
            self.assertTrue(mu_row["patrol_enabled"])

            # POST 缺少 X-CSRF-Token 必须被 403 拦截
            bad_req = urllib.request.Request(
                f"{base}/api/ui/policy/update",
                data=json.dumps({"ticker": "MU", "patrol_enabled": False}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_403:
                opener.open(bad_req, timeout=5)
            self.assertEqual(ctx_403.exception.code, 403)

            # 带有效 X-CSRF-Token 批量切换分类并关闭每日巡检
            batch_req = urllib.request.Request(
                f"{base}/api/ui/policy/batch",
                data=json.dumps(
                    {"tickers": ["MU"], "tier": "core", "patrol_enabled": False}
                ).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-CSRF-Token": app_csrf},
                method="POST",
            )
            batch_resp = json.loads(opener.open(batch_req, timeout=5).read().decode("utf-8"))
            self.assertEqual(batch_resp["updated_count"], 1)
            self.assertEqual(batch_resp["policies"]["MU"]["tier"], "core")
            self.assertFalse(batch_resp["policies"]["MU"]["patrol_enabled"])

            # 手动触发精选标的巡检（纯离线 0 Token 参数）并查询任务列表
            run_req = urllib.request.Request(
                f"{base}/api/ui/tracking/run",
                data=json.dumps(
                    {
                        "tickers": ["MU"],
                        "refresh_market": False,
                        "refresh_sec": False,
                        "refresh_rss": False,
                        "with_ai": False,
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-CSRF-Token": app_csrf},
                method="POST",
            )
            job_snap = json.loads(opener.open(run_req, timeout=5).read().decode("utf-8"))
            self.assertIn("job_id", job_snap)
            ui_jobs.wait_idle(timeout=10.0)
            jobs_resp = json.loads(
                opener.open(f"{base}/api/ui/jobs", timeout=5).read().decode("utf-8")
            )
            self.assertTrue(any(j["job_id"] == job_snap["job_id"] for j in jobs_resp["jobs"]))

            # 验证方案 A 巡检简报归档与 /api/ui/briefing 切换读取（含路径穿越拦截）
            dash_after = json.loads(
                opener.open(f"{base}/api/ui/dashboard", timeout=5).read().decode("utf-8")
            )
            avail = dash_after["latest_tracker"]["available_briefings"]
            scheme_a_names = [
                b["name"] for b in avail if b["name"] != "dynamic_tracker_latest.md"
            ]
            self.assertTrue(len(scheme_a_names) >= 1)
            brief_resp = json.loads(
                opener.open(
                    f"{base}/api/ui/briefing?name={urllib.parse.quote(scheme_a_names[0])}",
                    timeout=5,
                )
                .read()
                .decode("utf-8")
            )
            self.assertEqual(brief_resp["name"], scheme_a_names[0])
            self.assertTrue(
                "Dynamic Market Tracking" in brief_resp["markdown"]
                or "动态市场跟踪与假设验证简报" in brief_resp["markdown"]
            )

            with self.assertRaises(urllib.error.HTTPError) as ctx_bad_brief:
                opener.open(f"{base}/api/ui/briefing?name=../etc/passwd", timeout=5)
            self.assertEqual(ctx_bad_brief.exception.code, 400)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
