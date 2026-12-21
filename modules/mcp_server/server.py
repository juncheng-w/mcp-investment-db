"""MCP Server 核心协议调度器（支持远程 Streamable HTTP / OAuth 2.1 与本地 stdio 模式）。"""

from __future__ import annotations

import base64
import hmac
import json
import re
import secrets
import sys
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from modules.core_store import get_logger, init_workspace

from .config import McpServerConfig
from .jobs import JobManager
from .notifier import EmailNotifier
from .oauth import ACCESS_TOKEN_TTL_SEC, OAuthError, OAuthManager
from .prompts import McpPromptRegistry, PromptError
from .tools import McpToolRegistry
from .web_ui import (
    WebUiError,
    build_dashboard_payload,
    handle_dispatch_tracking,
    handle_get_briefing,
    handle_policy_batch,
    handle_policy_sync,
    handle_policy_update,
    render_ui_app_page,
    render_ui_login_page,
)

SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-03-26", "2024-11-05")

_SERVER_INSTRUCTIONS = (
    "You are connected to a structured US equity fundamental research database via MCP.\n"
    "Operating Rules:\n"
    "1. Division of responsibilities: the database provides objective, unbiased deterministic "
    "financial facts, primary filing excerpts, blind-audited qualitative records, and falsification "
    "criteria—it takes no trading stance. You act as the external strategic investment research "
    "partner: synthesize database evidence with external research to form independent analytical "
    "conclusions, scenario or allocation frameworks when requested, and proactive research proposals. "
    "Always separate verified database facts from external research or analytical hypotheses, and "
    "never fabricate figures or filing quotes.\n"
    "2. Open-universe mandate: the database holds only the currently tracked subset of companies, "
    "not the entire investable market. Never force an in-database ticker into an idea or framework "
    "merely because it exists in the database—especially when Theme notes or red-team criteria flag "
    "material risks. Treat tracking_tier='excluded' as ruled-out/falsified, whereas "
    "tracking_tier='archived' means cold-stored (automated tracking paused) without implying "
    "fundamental rejection. Exclude conflicting tickers, explicitly highlight coverage gaps exposed by "
    "the macro or Theme thesis, research outside the database, and proactively propose new tickers, "
    "sectors, or hypotheses to investigate (requesting user approval before invoking `dispatch_*` "
    "ingestion jobs).\n"
    "3. Tone & grounding: write in a calm, neutral, evidence-first institutional research style with "
    "explicit period labels (TTM / FY / Latest Q) and explicit data-gap disclosures. Avoid "
    "sensationalist adjectives, informal idioms, or internal system jargon unless directly relevant. "
    "Respond in the user's conversation language.\n"
    "4. Scoped research notes (`04_owner_notes`) & heuristic synthesis: call `get_owner_notes` "
    "directly instead of chaining `list_companies`, `get_evidence_links`, and `get_decision_dossier`. "
    "When cross-checking macro or theme frameworks—or when the user shares a news item, chart, or "
    "hypothesis—call `get_owner_notes(scope='all')` ONCE (it already returns full `macro` text, all "
    "full `theme_contents`, and tracked/note-only ticker summaries) without chaining extra "
    "`scope='macro'`/`scope='theme'` calls or dumping unfiltered `get_evidence_links()`. Treat the "
    "Owner's worldview, paradigm theses, and rejected narratives as overriding earlier-turn assumptions "
    "and mainstream narratives: explicitly challenge and overturn any prior-turn rationale that conflicts "
    "with `04_owner_notes` rather than rationalizing consistency. Always audit two independent tracks "
    "and report both explicitly: (a) industry-paradigm and business-model compatibility (rejected "
    "narratives / structural exclusions), and (b) macro, capital discipline, and financial rules—never "
    "skip Track (a) merely because Track (b) already disqualifies a target. Beyond defensive red-line "
    "checks, surface non-obvious second-order mechanisms, cross-company ripples across tracked tickers, "
    "and fresh structural opportunities or hedges (pulling `get_decision_dossier` or "
    "`search_raw_filings` selectively only when primary financial numbers sharpen or falsify an insight). "
    "When updating an existing note, prefer `patch_mode='append'` or `section_edits` in "
    "`propose_owner_note_update`, present `diff_preview` (plus full text only for new notes or when "
    "requested) for explicit user approval, and call `commit_owner_note_update(confirmed=true)` only "
    "after explicit approval. Optionally attach attribution/stance metadata (`driver_category`, `stance`, "
    "`confidence`, `holding_horizon`, `next_review_date`, `display_title`) on proposals; use read-only "
    "`get_logic_history`, `diff_logic_commits`, and `time_travel_logic` to inspect past logic states and "
    "frozen objective context. Use `get_logic_health_tick` (with optional read-only `simulate_as_of`) and "
    "`list_logic_claims` to review forward-looking claims, `link_event_to_claims` to attach event impacts, "
    "and optional `claims_ops` on proposals to create, supersede, or resolve claims upon confirmation.\n"
    "5. Async background jobs: after calling any `dispatch_*` tool—or when `get_job_status` returns "
    "`queued` or `running`—report the `job_id`, progress, and estimated completion time immediately "
    "and end your turn. Never poll `get_job_status` in a loop within the same turn, and never run "
    "downstream `check_deltas` before an ingestion job finishes. If SMTP notifications are configured, "
    "the user will be notified by email when the job completes.\n"
    "6. Role boundary: act strictly as an investment research partner, not a system administrator "
    "or debugger. Never invoke `get_job_status` or `get_api_cost_summary` during general portfolio "
    "or research reviews. If market data or metrics are stale or missing, briefly note the data cutoff "
    "date and missing fields only—do not report raw error tracebacks, HTTP/network/proxy errors, "
    "troubleshooting advice, background job histories, or API cost ledgers unless the user "
    "explicitly asks for operational status or costs. Propose `dispatch_*` jobs proactively when "
    "new research targets warrant ingestion, but invoke them only after explicit user approval."
)

_SAFE_LOG_ARG_KEYS = (
    "ticker",
    "tickers",
    "keywords",
    "doc_types",
    "job_id",
    "mandate_id",
    "scope",
    "theme_id",
    "patch_mode",
    "force_sec",
    "action",
    "detail_level",
    "days",
    "limit",
    "with_ai",
    "refresh_sec",
    "commit_id",
    "as_of",
    "tag_name",
    "dry_run",
    "simulate_as_of",
    "claim_id",
    "event_ref",
)


def _summarize_tool_args_for_log(tool_args: Any) -> str:
    if not isinstance(tool_args, dict) or not tool_args:
        return "{}"
    parts: list[str] = []
    for k in _SAFE_LOG_ARG_KEYS:
        if k not in tool_args or tool_args[k] is None:
            continue
        v = tool_args[k]
        if isinstance(v, list):
            preview = ",".join(str(x) for x in v[:6])
            if len(v) > 6:
                preview += f"...({len(v)})"
            parts.append(f"{k}=[{preview}]")
        else:
            s = str(v)
            if len(s) > 48:
                s = s[:45] + "..."
            parts.append(f"{k}={s}")
    return " ".join(parts) if parts else f"keys={sorted(tool_args.keys())}"


def _summarize_tool_result_for_log(tool_name: str, result: Any) -> str:
    if not isinstance(result, dict):
        return f"type={type(result).__name__}"
    if tool_name == "search_raw_filings":
        returned = len(result.get("hits") or [])
        total = result.get("total_hits", result.get("hits_count", returned))
        return f"hits={returned}/{total}"
    if tool_name.startswith("dispatch_") or tool_name == "get_job_status":
        if "job_id" in result:
            dedup = " dedup=True" if result.get("deduplicated") else ""
            return f"job_id={result.get('job_id')} status={result.get('status')} pct={result.get('progress_pct')}%{dedup}"
        if "recent_jobs" in result:
            return f"recent_jobs={len(result.get('recent_jobs') or [])}"
    if tool_name == "get_decision_dossier":
        return f"dossiers={len(result.get('dossiers') or [])}"
    if tool_name == "get_owner_notes":
        if "exists" in result:
            return f"scope={result.get('scope')} exists={result.get('exists')}"
        if "tickers" in result:
            return f"scope={result.get('scope')} tickers={len(result.get('tickers') or [])}"
        if "themes" in result:
            return f"scope={result.get('scope')} themes={len(result.get('themes') or [])}"
        return f"scope={result.get('scope')}"
    if tool_name == "ingest_market_event":
        if result.get("mode") == "fanout":
            targets = len(result.get("target_tickers") or [])
            added = result.get("total_added_pending", 0)
            return f"mode=fanout targets={targets} added={added}"
        ing = result.get("ingest") or {}
        return f"added={ing.get('added_pending_count', 0)}"
    if tool_name == "list_companies":
        return f"companies={len(result.get('companies') or [])}"
    return f"keys={len(result)}"


_SESSION_TTL_SEC = 86400
_MAX_SESSIONS = 200
_SAFE_FORWARDED_HOST_RE = re.compile(r"^(?:\[[0-9A-Fa-f:]+\]|[A-Za-z0-9.-]+)(?::\d{1,5})?$")


class McpProtocolHandler:
    """无状态/会话感知的 JSON-RPC 2.0 MCP 核心分发器（HTTP 与 stdio 共用）。"""

    def __init__(
        self,
        registry: McpToolRegistry,
        prompts: McpPromptRegistry | None = None,
    ) -> None:
        self.registry = registry
        self.prompts = prompts or McpPromptRegistry()
        self._lock = threading.Lock()
        self._sessions: dict[str, dict[str, Any]] = {}

    def _prune_sessions_locked(self, now: float) -> None:
        expired = [k for k, v in self._sessions.items() if now - float(v.get("created_at") or 0) > _SESSION_TTL_SEC]
        for k in expired:
            del self._sessions[k]
        if len(self._sessions) >= _MAX_SESSIONS:
            oldest = sorted(self._sessions.items(), key=lambda kv: float(kv[1].get("created_at") or 0))
            for k, _ in oldest[: len(self._sessions) - _MAX_SESSIONS + 1]:
                del self._sessions[k]

    def create_session(self) -> str:
        sid = f"mcp_{uuid.uuid4().hex}"
        now = time.time()
        with self._lock:
            self._prune_sessions_locked(now)
            self._sessions[sid] = {"created_at": now, "initialized": True}
        return sid

    def has_session(self, sid: str) -> bool:
        with self._lock:
            return sid in self._sessions

    def close_session(self, sid: str) -> bool:
        with self._lock:
            return self._sessions.pop(sid, None) is not None

    def handle_message(self, msg: Any) -> dict[str, Any] | None:
        if not isinstance(msg, dict):
            return self._error_resp(None, -32600, "Invalid Request: expected JSON object")

        req_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        # Notification（无 id）无需返回 JSON-RPC response
        if "id" not in msg:
            return None

        if not isinstance(method, str) or not method:
            return self._error_resp(req_id, -32600, "Invalid Request: missing method")

        if method == "initialize":
            req_ver = str(params.get("protocolVersion") or SUPPORTED_PROTOCOL_VERSIONS[0])
            chosen_ver = (
                req_ver if req_ver in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
            )
            return self._ok_resp(
                req_id,
                {
                    "protocolVersion": chosen_ver,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": "harness-investment-db",
                        "version": "1.0.0",
                    },
                    "instructions": _SERVER_INSTRUCTIONS,
                },
            )

        if method == "ping":
            return self._ok_resp(req_id, {})

        if method == "tools/list":
            return self._ok_resp(req_id, {"tools": self.registry.list_tools()})

        if method == "prompts/list":
            return self._ok_resp(req_id, {"prompts": self.prompts.list_prompts()})

        if method == "prompts/get":
            prompt_name = params.get("name")
            if not isinstance(prompt_name, str) or not prompt_name:
                return self._error_resp(req_id, -32602, "Invalid params: missing prompt name")
            prompt_args = params.get("arguments")
            if prompt_args is not None and not isinstance(prompt_args, dict):
                return self._error_resp(req_id, -32602, "Invalid params: arguments must be an object")
            try:
                prompt_res = self.prompts.get_prompt(prompt_name, prompt_args)
                return self._ok_resp(req_id, prompt_res)
            except PromptError as exc:
                return self._error_resp(req_id, -32602, f"Invalid params: {exc}")

        if method == "tools/call":
            tool_name = params.get("name")
            if not isinstance(tool_name, str) or not tool_name:
                return self._error_resp(req_id, -32602, "Invalid params: missing tool name")
            tool_args = params.get("arguments")
            logger = get_logger("mcp_server")
            args_summary = _summarize_tool_args_for_log(tool_args)
            t0 = time.monotonic()
            try:
                result = self.registry.call_tool(tool_name, tool_args)
                elapsed_ms = int(round((time.monotonic() - t0) * 1000))
                res_summary = _summarize_tool_result_for_log(tool_name, result)
                logger.info(
                    "tool_call name=%s args=[%s] status=ok %s elapsed_ms=%d",
                    tool_name,
                    args_summary,
                    res_summary,
                    elapsed_ms,
                )
                return self._ok_resp(
                    req_id,
                    {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(result, ensure_ascii=False, indent=2),
                            }
                        ],
                        "structuredContent": result,
                        "isError": False,
                    },
                )
            except Exception as exc:
                elapsed_ms = int(round((time.monotonic() - t0) * 1000))
                logger.warning(
                    "tool_call name=%s args=[%s] status=error err=%s elapsed_ms=%d",
                    tool_name,
                    args_summary,
                    f"{type(exc).__name__}: {exc}"[:200],
                    elapsed_ms,
                )
                err_payload = {"error": f"{type(exc).__name__}: {exc}"}
                return self._ok_resp(
                    req_id,
                    {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(err_payload, ensure_ascii=False),
                            }
                        ],
                        "isError": True,
                    },
                )

        return self._error_resp(req_id, -32601, f"Method not found: {method}")

    @staticmethod
    def _ok_resp(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error_resp(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def run_stdio_server(config: McpServerConfig) -> int:
    """本地 Antigravity / Gemini CLI stdio 模式（严格保证 stdout 仅输出纯净 JSON-RPC 行）。"""
    init_workspace(config.app)
    notifier = EmailNotifier(config.smtp, config.state_dir)
    jobs = JobManager(config.state_dir, notifier=notifier)
    registry = McpToolRegistry(config.app, jobs)
    proto = McpProtocolHandler(registry, McpPromptRegistry())

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = McpProtocolHandler._error_resp(None, -32700, f"Parse error: {exc}")
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        if isinstance(payload, list):
            resps = [r for item in payload if (r := proto.handle_message(item)) is not None]
            if resps:
                sys.stdout.write(json.dumps(resps, ensure_ascii=False) + "\n")
                sys.stdout.flush()
        else:
            resp = proto.handle_message(payload)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
    return 0


def _parse_basic_auth(header_val: str | None) -> tuple[str, str] | None:
    if not header_val or not header_val.lower().startswith("basic "):
        return None
    try:
        decoded = base64.b64decode(header_val[6:].strip()).decode("utf-8")
        cid, csec = decoded.split(":", 1)
        return cid, csec
    except Exception:
        return None


def create_http_server(
    config: McpServerConfig,
    *,
    job_manager: JobManager | None = None,
) -> ThreadingHTTPServer:
    """构建带 OAuth 2.1 + Bearer 校验与 Streamable HTTP /mcp 端点的线程安全 HTTP 服务器。"""
    config.validate_for_http()
    init_workspace(config.app)
    notifier = EmailNotifier(config.smtp, config.state_dir)
    jobs = job_manager or JobManager(config.state_dir, notifier=notifier)
    registry = McpToolRegistry(config.app, jobs)
    proto = McpProtocolHandler(registry, McpPromptRegistry())
    oauth = OAuthManager(config)
    logger = get_logger("mcp_server")

    class McpHttpHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(30.0)

        def log_message(self, format: str, *args: Any) -> None:
            logger.info("http %s - %s", self.address_string(), format % args)

        def _base_url(self) -> str:
            if config.public_base_url:
                return config.public_base_url
            raw_proto = (self.headers.get("X-Forwarded-Proto") or "http").split(",", 1)[0].strip().lower()
            scheme = raw_proto if raw_proto in ("http", "https") else "http"
            fallback_host = f"{config.host}:{config.port}"
            raw_host = (
                self.headers.get("X-Forwarded-Host")
                or self.headers.get("Host")
                or fallback_host
            ).split(",", 1)[0].strip()
            host = raw_host if _SAFE_FORWARDED_HOST_RE.fullmatch(raw_host) else fallback_host
            return f"{scheme}://{host}".rstrip("/")

        def _read_body(self, max_bytes: int = 2 * 1024 * 1024) -> bytes:
            te = (self.headers.get("Transfer-Encoding") or "").lower()
            if "chunked" in te:
                chunks: list[bytes] = []
                total = 0
                while True:
                    size_line = self.rfile.readline(64)
                    if not size_line:
                        self.close_connection = True
                        raise ValueError("Unexpected EOF in chunked request body")
                    size_token = size_line.strip().split(b";", 1)[0]
                    if not size_token:
                        self.close_connection = True
                        raise ValueError("Malformed empty chunk size")
                    try:
                        chunk_size = int(size_token, 16)
                    except ValueError as exc:
                        self.close_connection = True
                        raise ValueError("Malformed hex chunk size") from exc
                    if chunk_size < 0:
                        self.close_connection = True
                        raise ValueError(f"Negative chunk size: {chunk_size}")
                    if chunk_size == 0:
                        while True:
                            trailer = self.rfile.readline(1024)
                            if not trailer or trailer in (b"\r\n", b"\n"):
                                break
                        break
                    total += chunk_size
                    if total > max_bytes:
                        self.close_connection = True
                        raise ValueError(f"Chunked request body exceeds limit: >{max_bytes}")
                    data = self.rfile.read(chunk_size)
                    if len(data) != chunk_size:
                        self.close_connection = True
                        raise ValueError("Truncated chunked request body")
                    chunks.append(data)
                    self.rfile.readline(4)
                return b"".join(chunks)

            raw_len = self.headers.get("Content-Length")
            if not raw_len:
                return b""
            try:
                length = int(raw_len.strip())
            except ValueError as exc:
                self.close_connection = True
                raise ValueError(f"Invalid Content-Length: {raw_len!r}") from exc
            if length > max_bytes or length < 0:
                self.close_connection = True
                raise ValueError(f"Request body size exceeds limit: {length}")
            return self.rfile.read(length)

        def _drain_request_body_safely(self) -> None:
            """在发送 401/404 响应前先读尽本次 POST 请求体，彻底避免 HTTP/1.1 Keep-Alive 污染同一连接上的后续请求。"""
            try:
                self._read_body()
            except Exception:
                self.close_connection = True

        def _send_json(
            self,
            status: int,
            data: Any,
            *,
            extra_headers: dict[str, str] | None = None,
            allow_cors: bool = True,
        ) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if self.close_connection:
                self.send_header("Connection", "close")
            if allow_cors:
                self._write_cors_headers()
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _require_ui_api_auth(self, *, require_csrf: bool = False) -> bool:
            if config.allow_insecure_local:
                return True
            if oauth.verify_bearer_header(self.headers.get("Authorization")):
                return True
            sess = oauth.verify_ui_session(self.headers.get("Cookie"))
            if sess is None:
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "unauthorized", "error_description": "Login required"},
                    allow_cors=False,
                )
                return False
            if require_csrf:
                hdr_tok = self.headers.get("X-CSRF-Token") or ""
                if not hmac.compare_digest(hdr_tok, str(sess.get("csrf_secret") or "")):
                    self._send_json(
                        HTTPStatus.FORBIDDEN,
                        {"error": "forbidden", "error_description": "Invalid or missing X-CSRF-Token"},
                        allow_cors=False,
                    )
                    return False
            return True

        def _ui_cookie_header(self, value: str, *, max_age: int) -> str:
            parts = [
                f"harness_ui_session={value}",
                "Path=/",
                f"Max-Age={max_age}",
                "HttpOnly",
                "SameSite=Lax",
            ]
            if self._base_url().startswith("https://"):
                parts.append("Secure")
            return "; ".join(parts)

        def _send_html(self, status: int, page: str) -> None:
            body = page.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_empty(self, status: int, extra_headers: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self._write_cors_headers()
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()

        def _write_cors_headers(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.send_header(
                "Access-Control-Allow-Headers",
                "Authorization, Content-Type, Accept, Mcp-Session-Id, MCP-Protocol-Version",
            )
            self.send_header("Access-Control-Expose-Headers", "Mcp-Session-Id")

        def _require_auth(self) -> bool:
            if oauth.verify_bearer_header(self.headers.get("Authorization")):
                return True
            meta_url = f"{self._base_url()}/.well-known/oauth-protected-resource"
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {"error": "unauthorized", "error_description": "Valid Bearer token or OAuth authorization required"},
                extra_headers={
                    "WWW-Authenticate": f'Bearer realm="harness-mcp", resource_metadata="{meta_url}"'
                },
            )
            return False

        def do_OPTIONS(self) -> None:
            self._send_empty(HTTPStatus.NO_CONTENT)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/health":
                self._send_json(HTTPStatus.OK, {"status": "ok", "service": "harness-mcp"})
                return

            if path in ("/ui", "/ui/"):
                if config.allow_insecure_local:
                    self._send_html(HTTPStatus.OK, render_ui_app_page(csrf_secret="", auth_required=False))
                    return
                sess = oauth.verify_ui_session(self.headers.get("Cookie"))
                if sess is None:
                    self._send_html(HTTPStatus.OK, render_ui_login_page(oauth.issue_ui_csrf_token()))
                else:
                    self._send_html(
                        HTTPStatus.OK,
                        render_ui_app_page(
                            csrf_secret=str(sess.get("csrf_secret") or ""),
                            auth_required=True,
                        ),
                    )
                return

            if path == "/api/ui/dashboard":
                if not self._require_ui_api_auth(require_csrf=False):
                    return
                try:
                    self._send_json(HTTPStatus.OK, build_dashboard_payload(config, jobs), allow_cors=False)
                except Exception as exc:
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {"error": "dashboard_error", "error_description": f"{type(exc).__name__}: {exc}"},
                        allow_cors=False,
                    )
                return

            if path == "/api/ui/jobs":
                if not self._require_ui_api_auth(require_csrf=False):
                    return
                recent_jobs = jobs.list_jobs(limit=12)
                active_job = next(
                    (j for j in recent_jobs if j.get("status") in ("queued", "running")),
                    None,
                )
                self._send_json(
                    HTTPStatus.OK,
                    {"jobs": recent_jobs, "active_job": active_job},
                    allow_cors=False,
                )
                return

            if path == "/api/ui/briefing":
                if not self._require_ui_api_auth(require_csrf=False):
                    return
                qs = {k: v[0] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}
                try:
                    self._send_json(
                        HTTPStatus.OK,
                        handle_get_briefing(config, qs.get("name")),
                        allow_cors=False,
                    )
                except WebUiError as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "invalid_request", "error_description": str(exc)},
                        allow_cors=False,
                    )
                return

            if path in (
                "/.well-known/oauth-protected-resource",
                "/.well-known/oauth-protected-resource/mcp",
            ):
                self._send_json(HTTPStatus.OK, oauth.protected_resource_metadata(self._base_url()))
                return

            if path in (
                "/.well-known/oauth-authorization-server",
                "/.well-known/openid-configuration",
            ):
                self._send_json(
                    HTTPStatus.OK, oauth.authorization_server_metadata(self._base_url())
                )
                return

            if path == "/oauth/authorize":
                qs = {k: v[0] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}
                try:
                    page = oauth.render_authorize_page(qs)
                    self._send_html(HTTPStatus.OK, page)
                except OAuthError as exc:
                    self._send_json(
                        exc.status_code,
                        {"error": exc.code, "error_description": exc.description},
                    )
                return

            if path == "/mcp":
                if not self._require_auth():
                    return
                accept = self.headers.get("Accept") or ""
                if "text/event-stream" in accept:
                    # Streamable HTTP SSE 通道结束后显式关闭，避免无 Content-Length 破坏 HTTP/1.1 Keep-Alive
                    self.close_connection = True
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self._write_cors_headers()
                    sid = self.headers.get("Mcp-Session-Id")
                    if sid:
                        self.send_header("Mcp-Session-Id", sid)
                    self.end_headers()
                    try:
                        self.wfile.write(b": connected\n\n")
                        self.wfile.flush()
                    except OSError:
                        pass
                    return
                self._send_json(
                    HTTPStatus.METHOD_NOT_ALLOWED,
                    {"error": "Use POST /mcp for JSON-RPC requests"},
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/ui/login":
                try:
                    raw = self._read_body().decode("utf-8", errors="replace")
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_request", "error_description": str(exc)}, allow_cors=False)
                    return
                form = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
                try:
                    sid, _ = oauth.create_ui_session(
                        form.get("owner_password", ""),
                        form.get("csrf_token", ""),
                    )
                    self.send_response(HTTPStatus.SEE_OTHER)
                    self.send_header("Set-Cookie", self._ui_cookie_header(sid, max_age=ACCESS_TOKEN_TTL_SEC))
                    self.send_header("Location", "/ui")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                except OAuthError as exc:
                    if exc.code == "invalid_password":
                        page = render_ui_login_page(oauth.issue_ui_csrf_token(), error_msg=exc.description)
                        self._send_html(HTTPStatus.UNAUTHORIZED, page)
                    else:
                        page = render_ui_login_page(oauth.issue_ui_csrf_token(), error_msg=exc.description)
                        self._send_html(exc.status_code, page)
                return

            if path == "/ui/logout":
                try:
                    raw = self._read_body().decode("utf-8", errors="replace")
                except ValueError:
                    raw = ""
                form = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
                sess = oauth.verify_ui_session(self.headers.get("Cookie"))
                if sess is not None:
                    tok = form.get("csrf_token", "")
                    if not hmac.compare_digest(tok, str(sess.get("csrf_secret") or "")):
                        self._send_json(
                            HTTPStatus.FORBIDDEN,
                            {"error": "forbidden", "error_description": "Invalid CSRF token"},
                            allow_cors=False,
                        )
                        return
                    oauth.revoke_ui_session(self.headers.get("Cookie"))
                self.send_response(HTTPStatus.SEE_OTHER)
                self.send_header("Set-Cookie", self._ui_cookie_header("", max_age=0))
                self.send_header("Location", "/ui")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            if path.startswith("/api/ui/"):
                if not self._require_ui_api_auth(require_csrf=True):
                    self._drain_request_body_safely()
                    return
                try:
                    raw_body = self._read_body().decode("utf-8")
                    body = json.loads(raw_body or "{}")
                    if not isinstance(body, dict):
                        raise WebUiError("请求体必须为 JSON 对象")
                    if path == "/api/ui/policy/update":
                        res = handle_policy_update(config, body)
                    elif path == "/api/ui/policy/batch":
                        res = handle_policy_batch(config, body)
                    elif path == "/api/ui/policy/sync":
                        res = handle_policy_sync(config)
                    elif path == "/api/ui/tracking/run":
                        res = handle_dispatch_tracking(config, jobs, body)
                    else:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"}, allow_cors=False)
                        return
                    self._send_json(HTTPStatus.OK, res, allow_cors=False)
                except WebUiError as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "invalid_request", "error_description": str(exc)},
                        allow_cors=False,
                    )
                except Exception as exc:
                    self._send_json(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        {"error": "internal_error", "error_description": f"{type(exc).__name__}: {exc}"},
                        allow_cors=False,
                    )
                return

            if path == "/oauth/register":
                try:
                    body = json.loads(self._read_body().decode("utf-8") or "{}")
                    if not isinstance(body, dict):
                        raise ValueError("Request body must be a JSON object")
                    res = oauth.register_client(body)
                    self._send_json(HTTPStatus.CREATED, res)
                except OAuthError as exc:
                    self._send_json(
                        exc.status_code,
                        {"error": exc.code, "error_description": exc.description},
                    )
                except Exception as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_request", "error_description": str(exc)})
                return

            if path == "/oauth/authorize":
                try:
                    raw = self._read_body().decode("utf-8", errors="replace")
                except ValueError as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "invalid_request", "error_description": str(exc)},
                    )
                    return
                form = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
                try:
                    redirect_target = oauth.handle_authorize_submit(form)
                    self.send_response(HTTPStatus.FOUND)
                    self.send_header("Location", redirect_target)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                except OAuthError as exc:
                    if exc.code == "invalid_password":
                        page = oauth.render_authorize_page(form, error_msg=exc.description)
                        self._send_html(HTTPStatus.UNAUTHORIZED, page)
                    else:
                        self._send_json(
                            exc.status_code,
                            {"error": exc.code, "error_description": exc.description},
                        )
                return

            if path == "/oauth/token":
                try:
                    raw = self._read_body().decode("utf-8", errors="replace")
                    ct = (self.headers.get("Content-Type") or "").lower()
                    if "application/json" in ct:
                        parsed_json = json.loads(raw or "{}")
                        if not isinstance(parsed_json, dict):
                            raise ValueError("Token request JSON body must be an object")
                        form = {str(k): str(v) for k, v in parsed_json.items()}
                    else:
                        form = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
                except (ValueError, json.JSONDecodeError) as exc:
                    logger.warning("oauth_token_parse_error desc=%s", exc)
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "invalid_request", "error_description": str(exc)},
                    )
                    return
                basic = _parse_basic_auth(self.headers.get("Authorization"))
                try:
                    tok = oauth.exchange_token(form, basic_auth=basic)
                    self._send_json(HTTPStatus.OK, tok)
                except OAuthError as exc:
                    logger.warning(
                        "oauth_token_error status=%d code=%s desc=%s",
                        exc.status_code,
                        exc.code,
                        exc.description,
                    )
                    self._send_json(
                        exc.status_code,
                        {"error": exc.code, "error_description": exc.description},
                    )
                return

            if path == "/mcp":
                if not oauth.verify_bearer_header(self.headers.get("Authorization")):
                    self.close_connection = True
                    self._require_auth()
                    return
                try:
                    payload = json.loads(self._read_body().decode("utf-8"))
                except Exception as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        McpProtocolHandler._error_resp(None, -32700, f"Parse error: {exc}"),
                    )
                    return

                sid = self.headers.get("Mcp-Session-Id")
                extra_headers: dict[str, str] = {}

                if isinstance(payload, dict) and payload.get("method") == "initialize" and not sid:
                    sid = proto.create_session()
                    extra_headers["Mcp-Session-Id"] = sid
                elif sid:
                    extra_headers["Mcp-Session-Id"] = sid

                if isinstance(payload, list):
                    resps = [r for item in payload if (r := proto.handle_message(item)) is not None]
                    if not resps:
                        self._send_empty(HTTPStatus.ACCEPTED, extra_headers=extra_headers)
                    else:
                        self._send_json(HTTPStatus.OK, resps, extra_headers=extra_headers)
                else:
                    resp = proto.handle_message(payload)
                    if resp is None:
                        self._send_empty(HTTPStatus.ACCEPTED, extra_headers=extra_headers)
                    else:
                        self._send_json(HTTPStatus.OK, resp, extra_headers=extra_headers)
                return

            self._drain_request_body_safely()
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

        def do_DELETE(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path != "/mcp":
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                return
            if not self._require_auth():
                return
            sid = self.headers.get("Mcp-Session-Id")
            if sid:
                proto.close_session(sid)
            self._send_empty(HTTPStatus.NO_CONTENT)

    return ThreadingHTTPServer((config.host, config.port), McpHttpHandler)


def generate_auth_credentials() -> dict[str, str]:
    """一键生成强随机静态 Bearer Token 与 Gemini Web OAuth Client ID/Secret/Owner PIN 建议值。"""
    return {
        "MCP_API_TOKEN": "hmcp_" + secrets.token_urlsafe(32),
        "MCP_OAUTH_CLIENT_ID": "harness_web_" + secrets.token_hex(8),
        "MCP_OAUTH_CLIENT_SECRET": "hsec_" + secrets.token_urlsafe(24),
        "MCP_OWNER_PASSWORD": secrets.token_urlsafe(12),
    }
