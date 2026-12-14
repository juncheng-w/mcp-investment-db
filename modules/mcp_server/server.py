"""MCP Server 核心协议调度器（支持远程 Streamable HTTP / OAuth 2.1 与本地 stdio 模式）。"""

from __future__ import annotations

import base64
import json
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
from .oauth import OAuthError, OAuthManager
from .tools import McpToolRegistry

SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-03-26", "2024-11-05")

_SERVER_INSTRUCTIONS = (
    "你是接入美股价值投资与周期私有数据库的战略助手（L3 外部大脑）。\n"
    "【铁律】：\n"
    "1. 严禁给出买卖建议、仓位建议或目标价；你的任务是压缩事实、对撞管理层言行、审查持仓周期一致性并执行红队反证。\n"
    "2. 严禁编造数据库或原文中不存在的数字或引文；如需核实细节请调用 get_decision_dossier 或 search_raw_filings。\n"
    "3. 更新 04_owner_notes 驾驶舱时，必须严格遵守两段式提交：先调用 propose_owner_note_update 生成预览并原文展示给 Owner，"
    "只有在 Owner 明确口头同意后才允许调用 commit_owner_note_update(confirmed=true)。\n"
    "4. 后台异步任务调度铁律：调用任何 dispatch_* 派发任务后，或调用 get_job_status 看到任务仍为 queued/running 时，"
    "请立刻向 Owner 汇报 job_id、当前进度与预计完成时间并结束本轮回复！"
    "严禁在同一回合内循环轮询 get_job_status、严禁穿插无意义的重复检索消磨时间、严禁在入库/算账任务完成前抢跑调用 check_deltas。"
    "后台任务接单与完成/失败时系统都会自动推送 QQ 邮件通知 Owner，等 Owner 收到邮件回来后再读取结果继续分析。"
)

_SAFE_LOG_ARG_KEYS = (
    "ticker",
    "tickers",
    "keywords",
    "job_id",
    "mandate_id",
    "scope",
    "theme_id",
    "force_sec",
    "action",
    "detail_level",
    "days",
    "limit",
    "with_ai",
    "refresh_sec",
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
    if tool_name == "list_companies":
        return f"companies={len(result.get('companies') or [])}"
    return f"keys={len(result)}"


class McpProtocolHandler:
    """无状态/会话感知的 JSON-RPC 2.0 MCP 核心分发器（HTTP 与 stdio 共用）。"""

    def __init__(self, registry: McpToolRegistry) -> None:
        self.registry = registry
        self._lock = threading.Lock()
        self._sessions: dict[str, dict[str, Any]] = {}

    def create_session(self) -> str:
        sid = f"mcp_{uuid.uuid4().hex}"
        with self._lock:
            self._sessions[sid] = {"created_at": time.time(), "initialized": True}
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
    proto = McpProtocolHandler(registry)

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
    proto = McpProtocolHandler(registry)
    oauth = OAuthManager(config)
    logger = get_logger("mcp_server")

    class McpHttpHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            logger.info("http %s - %s", self.address_string(), format % args)

        def _base_url(self) -> str:
            if config.public_base_url:
                return config.public_base_url
            scheme = self.headers.get("X-Forwarded-Proto") or "http"
            host = (
                self.headers.get("X-Forwarded-Host")
                or self.headers.get("Host")
                or f"{config.host}:{config.port}"
            )
            return f"{scheme}://{host}".rstrip("/")

        def _read_body(self, max_bytes: int = 2 * 1024 * 1024) -> bytes:
            te = (self.headers.get("Transfer-Encoding") or "").lower()
            if "chunked" in te:
                chunks: list[bytes] = []
                total = 0
                while True:
                    size_line = self.rfile.readline(64)
                    if not size_line:
                        break
                    chunk_size = int(size_line.strip().split(b";", 1)[0], 16)
                    if chunk_size == 0:
                        while True:
                            trailer = self.rfile.readline(1024)
                            if not trailer or trailer in (b"\r\n", b"\n"):
                                break
                        break
                    total += chunk_size
                    if total > max_bytes:
                        self.close_connection = True
                        raise ValueError(f"Chunked 请求体大小超限: >{max_bytes}")
                    chunks.append(self.rfile.read(chunk_size))
                    self.rfile.readline(4)
                return b"".join(chunks)

            raw_len = self.headers.get("Content-Length")
            if not raw_len:
                return b""
            length = int(raw_len)
            if length > max_bytes or length < 0:
                self.close_connection = True
                raise ValueError(f"请求体大小超限: {length}")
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
        ) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if self.close_connection:
                self.send_header("Connection", "close")
            self._write_cors_headers()
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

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
                {"error": "unauthorized", "error_description": "需要有效的 Bearer Token 或 OAuth 授权"},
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

            if path == "/oauth/register":
                try:
                    body = json.loads(self._read_body().decode("utf-8") or "{}")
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
                raw = self._read_body().decode("utf-8", errors="replace")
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
                raw = self._read_body().decode("utf-8", errors="replace")
                ct = (self.headers.get("Content-Type") or "").lower()
                if "application/json" in ct:
                    parsed_json = json.loads(raw or "{}")
                    form = {str(k): str(v) for k, v in parsed_json.items()}
                else:
                    form = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
                basic = _parse_basic_auth(self.headers.get("Authorization"))
                try:
                    tok = oauth.exchange_token(form, basic_auth=basic)
                    self._send_json(HTTPStatus.OK, tok)
                except OAuthError as exc:
                    self._send_json(
                        exc.status_code,
                        {"error": exc.code, "error_description": exc.description},
                    )
                return

            if path == "/mcp":
                self._drain_request_body_safely() if not oauth.verify_bearer_header(
                    self.headers.get("Authorization")
                ) else None
                if not self._require_auth():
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
