"""零依赖单用户 OAuth 2.1 鉴权中心与静态 Bearer 校验（适配 Gemini 网页版远程 MCP 与 Antigravity）。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

from modules.core_store import get_logger

from .config import McpServerConfig

ACCESS_TOKEN_TTL_SEC = 86400 * 30     # 30 天有效，支持 refresh_token 续期
REFRESH_TOKEN_TTL_SEC = 86400 * 90    # 90 天有效
REFRESH_TOKEN_GRACE_SEC = 120         # 轮换后旧 refresh_token 保留 120 秒幂等宽限期，防客户端并发/重试 400
AUTH_CODE_TTL_SEC = 300               # 授权码 5 分钟有效
CSRF_TOKEN_TTL_SEC = 600              # 表单一次性 CSRF Token 10 分钟有效
MAX_DYNAMIC_CLIENTS = 50
MAX_REDIRECT_URIS_PER_CLIENT = 10
MAX_REDIRECT_URI_LEN = 512
MAX_CLIENT_NAME_LEN = 128
PW_FAILURE_WINDOW_SEC = 300
PW_FAILURE_MAX_ATTEMPTS = 5
_CODE_VERIFIER_RE = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pkce_s256(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _is_safe_redirect_uri(uri: str) -> bool:
    if not isinstance(uri, str) or not uri or len(uri) > MAX_REDIRECT_URI_LEN:
        return False
    if uri != uri.strip() or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in uri):
        return False
    try:
        parsed = urlparse(uri)
    except ValueError:
        return False
    if parsed.fragment or parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return False
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if scheme == "https":
        return bool(host)
    if scheme == "http":
        return host in ("localhost", "127.0.0.1")
    return False


class OAuthError(ValueError):
    def __init__(self, code: str, description: str, status_code: int = 400) -> None:
        super().__init__(description)
        self.code = code
        self.description = description
        self.status_code = status_code


class OAuthManager:
    """单用户 OAuth 2.1 (PKCE S256 + DCR + 静态客户端 ID/密钥) 与静态 Bearer 校验。"""

    def __init__(self, config: McpServerConfig) -> None:
        self.config = config
        self._lock = threading.Lock()
        self._store_path = config.state_dir / "oauth_store.json"
        self._auth_codes: dict[str, dict[str, Any]] = {}
        self._csrf_tokens: dict[str, float] = {}
        self._pw_failures: list[float] = []
        self._store = self._load_store()

    def _backup_corrupt_store(self) -> None:
        try:
            bak = self._store_path.with_name(f"oauth_store.json.corrupt.{int(time.time())}")
            shutil.copy2(self._store_path, bak)
            get_logger("mcp_server").warning("Backed up corrupt OAuth store to %s", bak)
        except OSError as exc:
            get_logger("mcp_server").warning("Failed to back up corrupt OAuth store: %s", exc)

    def _load_store(self) -> dict[str, Any]:
        if not self._store_path.is_file():
            return {"clients": {}, "access_tokens": {}, "refresh_tokens": {}, "ui_sessions": {}}
        try:
            data = json.loads(self._store_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            get_logger("mcp_server").warning("Corrupt oauth_store.json (%s); resetting", exc)
            self._backup_corrupt_store()
            return {"clients": {}, "access_tokens": {}, "refresh_tokens": {}, "ui_sessions": {}}
        if not isinstance(data, dict):
            self._backup_corrupt_store()
            return {"clients": {}, "access_tokens": {}, "refresh_tokens": {}, "ui_sessions": {}}
        data.setdefault("clients", {})
        data.setdefault("access_tokens", {})
        data.setdefault("refresh_tokens", {})
        data.setdefault("ui_sessions", {})
        return data

    def _save_store_locked(self) -> None:
        self._store_path.parent.mkdir(parents=True, exist_ok=True)
        now = time.time()
        # 清理过期 token，控制状态文件体积，并以 0o600 权限原子落盘
        self._store["access_tokens"] = {
            k: v for k, v in self._store["access_tokens"].items() if v.get("expires_at", 0) > now
        }
        self._store["refresh_tokens"] = {
            k: v
            for k, v in self._store["refresh_tokens"].items()
            if v.get("expires_at", 0) > now
            and (
                v.get("rotated_at") is None
                or (now - float(v["rotated_at"])) <= REFRESH_TOKEN_GRACE_SEC
            )
        }
        self._store["ui_sessions"] = {
            k: v for k, v in (self._store.get("ui_sessions") or {}).items() if v.get("expires_at", 0) > now
        }
        content = json.dumps(self._store, ensure_ascii=False, indent=2) + "\n"
        tmp = self._store_path.with_name(f".{self._store_path.name}.{secrets.token_hex(6)}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self._store_path)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def protected_resource_metadata(self, base_url: str) -> dict[str, Any]:
        base = base_url.rstrip("/")
        return {
            "resource": f"{base}/mcp",
            "authorization_servers": [base],
            "bearer_methods_supported": ["header"],
            "scopes_supported": ["mcp:read", "mcp:write"],
        }

    def authorization_server_metadata(self, base_url: str) -> dict[str, Any]:
        base = base_url.rstrip("/")
        return {
            "issuer": base,
            "authorization_endpoint": f"{base}/oauth/authorize",
            "token_endpoint": f"{base}/oauth/token",
            "registration_endpoint": f"{base}/oauth/register",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": [
                "client_secret_post",
                "client_secret_basic",
                "none",
            ],
            "scopes_supported": ["mcp:read", "mcp:write"],
        }

    def register_client(self, payload: dict[str, Any]) -> dict[str, Any]:
        """RFC 7591 动态客户端注册（无静态 Client ID 时由客户端自动调用）。"""
        if not self.config.oauth_enabled:
            raise OAuthError("invalid_request", "OAuth is not enabled on this server (MCP_OWNER_PASSWORD not set)", 403)
        if not isinstance(payload, dict):
            raise OAuthError("invalid_client_metadata", "Registration payload must be a JSON object")
        redirect_uris = payload.get("redirect_uris")
        if not isinstance(redirect_uris, list) or not redirect_uris or len(redirect_uris) > MAX_REDIRECT_URIS_PER_CLIENT:
            raise OAuthError(
                "invalid_redirect_uri",
                f"redirect_uris must contain 1..{MAX_REDIRECT_URIS_PER_CLIENT} valid URLs",
            )
        clean_uris: list[str] = []
        for u in redirect_uris:
            if not isinstance(u, str) or not _is_safe_redirect_uri(u):
                raise OAuthError("invalid_redirect_uri", f"Unsupported redirect_uri: {u!r}")
            clean_uris.append(u)

        client_name_raw = str(payload.get("client_name") or "Remote MCP Client").strip() or "Remote MCP Client"
        client_name = client_name_raw[:MAX_CLIENT_NAME_LEN]
        client_id = "dyn_" + secrets.token_urlsafe(16)
        auth_method = str(payload.get("token_endpoint_auth_method") or "client_secret_post")
        if auth_method not in ("client_secret_post", "client_secret_basic", "none"):
            raise OAuthError("invalid_client_metadata", f"Unsupported token_endpoint_auth_method: {auth_method!r}")
        client_secret: str | None = None
        secret_hash: str | None = None
        if auth_method != "none":
            client_secret = "sec_" + secrets.token_urlsafe(24)
            secret_hash = _sha256_hex(client_secret)

        now = int(time.time())
        record = {
            "client_id": client_id,
            "client_name": client_name,
            "redirect_uris": clean_uris,
            "token_endpoint_auth_method": auth_method,
            "client_secret_hash": secret_hash,
            "created_at": now,
        }
        with self._lock:
            if len(self._store["clients"]) >= MAX_DYNAMIC_CLIENTS:
                raise OAuthError(
                    "invalid_request",
                    f"Dynamic client registration limit ({MAX_DYNAMIC_CLIENTS}) reached",
                    400,
                )
            self._store["clients"][client_id] = record
            self._save_store_locked()

        resp: dict[str, Any] = {
            "client_id": client_id,
            "client_id_issued_at": now,
            "client_name": record["client_name"],
            "redirect_uris": clean_uris,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": auth_method,
        }
        if client_secret is not None:
            resp["client_secret"] = client_secret
            resp["client_secret_expires_at"] = 0
        return resp

    def _resolve_client(self, client_id: str) -> dict[str, Any] | None:
        if (
            self.config.oauth_client_id
            and self.config.oauth_client_secret
            and hmac.compare_digest(client_id, self.config.oauth_client_id)
        ):
            return {
                "client_id": self.config.oauth_client_id,
                "client_name": "Pre-Configured Owner MCP Client",
                "is_static": True,
                "static_secret": self.config.oauth_client_secret,
                "redirect_uris": None,  # 校验 https/localhost 白名单
            }
        with self._lock:
            c = self._store["clients"].get(client_id)
            return dict(c) if c else None

    def _issue_csrf_token(self) -> str:
        tok = secrets.token_urlsafe(24)
        now = time.time()
        with self._lock:
            self._csrf_tokens = {k: exp for k, exp in self._csrf_tokens.items() if exp > now}
            if len(self._csrf_tokens) >= 200:
                oldest = sorted(self._csrf_tokens.items(), key=lambda kv: kv[1])[:50]
                for k, _ in oldest:
                    self._csrf_tokens.pop(k, None)
            self._csrf_tokens[tok] = now + CSRF_TOKEN_TTL_SEC
        return tok

    def render_authorize_page(
        self,
        params: dict[str, str],
        *,
        error_msg: str | None = None,
    ) -> str:
        client_id = params.get("client_id", "")
        redirect_uri = params.get("redirect_uri", "")
        client = self._resolve_client(client_id)
        if not self.config.oauth_enabled:
            raise OAuthError("access_denied", "OAuth is not enabled (MCP_OWNER_PASSWORD not set)", 403)
        if client is None:
            raise OAuthError("invalid_client", f"Unrecognized client_id: {client_id}")
        if not redirect_uri or not _is_safe_redirect_uri(redirect_uri):
            raise OAuthError("invalid_redirect_uri", "Missing or unsafe redirect_uri")
        if client.get("redirect_uris") is not None and redirect_uri not in client["redirect_uris"]:
            raise OAuthError("invalid_redirect_uri", "redirect_uri does not match registered client")

        csrf_tok = self._issue_csrf_token()
        hidden_inputs = "\n".join(
            [
                f'<input type="hidden" name="csrf_token" value="{html.escape(csrf_tok)}" />',
                *(
                    f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}" />'
                    for k, v in params.items()
                    if k in ("client_id", "redirect_uri", "response_type", "state", "scope", "code_challenge", "code_challenge_method", "resource")
                ),
            ]
        )
        err_html = (
            f'<div class="err">{html.escape(error_msg)}</div>' if error_msg else ""
        )
        return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Authorize MCP Access — US Equity Research DB</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; background:#0f172a; color:#e2e8f0; display:flex; align-items:center; justify-content:center; min-height:100vh; margin:0; }}
    .card {{ background:#1e293b; border:1px solid #334155; border-radius:12px; padding:28px; width:100%; max-width:420px; box-shadow:0 12px 32px rgba(0,0,0,.45); }}
    h1 {{ font-size:18px; margin:0 0 12px; color:#f8fafc; }}
    .meta {{ font-size:13px; color:#94a3b8; line-height:1.6; margin-bottom:18px; word-break:break-all; }}
    .err {{ background:#7f1d1d; color:#fecaca; padding:10px 12px; border-radius:8px; margin-bottom:14px; font-size:13px; }}
    label {{ display:block; font-size:13px; margin-bottom:6px; color:#cbd5e1; }}
    input[type=password] {{ width:100%; box-sizing:border-box; padding:10px 12px; border-radius:8px; border:1px solid #475569; background:#0f172a; color:#f8fafc; font-size:14px; margin-bottom:16px; }}
    button {{ width:100%; padding:11px; border:0; border-radius:8px; background:#2563eb; color:#fff; font-size:14px; font-weight:600; cursor:pointer; }}
    button:hover {{ background:#1d4ed8; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>Authorize MCP Client Access</h1>
    <div class="meta">
      <div><strong>Client:</strong> {html.escape(str(client.get('client_name')))} (<code>{html.escape(client_id)}</code>)</div>
      <div><strong>Redirect URI:</strong> <code>{html.escape(redirect_uri)}</code></div>
      <div><strong>Scope:</strong> <code>{html.escape(params.get('scope') or 'mcp:read mcp:write')}</code></div>
    </div>
    {err_html}
    <form method="post" action="/oauth/authorize">
      {hidden_inputs}
      <label for="owner_password">Owner Password (MCP_OWNER_PASSWORD from .env)</label>
      <input id="owner_password" name="owner_password" type="password" required autofocus />
      <button type="submit">Approve Connection</button>
    </form>
  </div>
</body>
</html>"""

    def handle_authorize_submit(self, form: dict[str, str]) -> str:
        """验证 CSRF、失败限流、Owner 密码与 PKCE 后签发一次性授权码，返回重定向 URL。"""
        if not self.config.oauth_enabled or not self.config.owner_password:
            raise OAuthError("access_denied", "OAuth is not enabled", 403)
        client_id = form.get("client_id", "")
        redirect_uri = form.get("redirect_uri", "")
        client = self._resolve_client(client_id)
        if client is None:
            raise OAuthError("invalid_client", "Unrecognized client_id")
        if not redirect_uri or not _is_safe_redirect_uri(redirect_uri):
            raise OAuthError("invalid_redirect_uri", "Invalid redirect_uri")
        if client.get("redirect_uris") is not None and redirect_uri not in client["redirect_uris"]:
            raise OAuthError("invalid_redirect_uri", "redirect_uri does not match registered client")

        now = time.time()
        csrf_tok = form.get("csrf_token", "")
        with self._lock:
            csrf_exp = self._csrf_tokens.pop(csrf_tok, None)
            self._pw_failures = [ts for ts in self._pw_failures if now - ts < PW_FAILURE_WINDOW_SEC]
            locked_out = len(self._pw_failures) >= PW_FAILURE_MAX_ATTEMPTS

        if csrf_exp is None or csrf_exp < now:
            raise OAuthError(
                "invalid_request",
                "Missing or expired CSRF token; please reload the authorization page",
                403,
            )
        if locked_out:
            raise OAuthError(
                "too_many_requests",
                "Too many failed password attempts; please try again later",
                429,
            )

        submitted_pw = form.get("owner_password", "")
        if not hmac.compare_digest(submitted_pw, self.config.owner_password):
            with self._lock:
                self._pw_failures.append(time.time())
            time.sleep(0.4)  # 温和延迟，防止暴力猜解
            raise OAuthError("invalid_password", "Invalid owner password, please try again", 401)

        with self._lock:
            self._pw_failures.clear()

        code_challenge = form.get("code_challenge", "")
        code_method = form.get("code_challenge_method", "")
        is_public_client = (not client.get("is_static")) and (not client.get("client_secret_hash"))
        if is_public_client and (not code_challenge or code_method != "S256"):
            raise OAuthError("invalid_request", "Public clients must use PKCE with S256")
        if code_challenge and code_method != "S256":
            raise OAuthError("invalid_request", "Only PKCE S256 is supported")

        code = "ac_" + secrets.token_urlsafe(24)
        with self._lock:
            self._auth_codes = {
                k: v for k, v in self._auth_codes.items() if v.get("expires_at", 0) > now
            }
            self._auth_codes[code] = {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_challenge": code_challenge or None,
                "scope": form.get("scope") or "mcp:read mcp:write",
                "resource": form.get("resource"),
                "expires_at": now + AUTH_CODE_TTL_SEC,
            }

        sep = "&" if "?" in redirect_uri else "?"
        qs: dict[str, str] = {"code": code}
        if form.get("state"):
            qs["state"] = form["state"]
        return f"{redirect_uri}{sep}{urlencode(qs)}"

    def exchange_token(
        self,
        form: dict[str, str],
        *,
        basic_auth: tuple[str, str] | None = None,
    ) -> dict[str, Any]:
        grant_type = form.get("grant_type", "")
        client_id = (basic_auth[0] if basic_auth else None) or form.get("client_id", "")
        client_secret = (basic_auth[1] if basic_auth else None) or form.get("client_secret", "")

        client = self._resolve_client(client_id)
        if client is None:
            raise OAuthError("invalid_client", "Unknown client_id", 401)

        # 若客户端配置了密钥，必须通过校验
        if client.get("is_static"):
            if not client_secret or not hmac.compare_digest(client_secret, client["static_secret"]):
                raise OAuthError("invalid_client", "Invalid OAuth client secret", 401)
        elif client.get("client_secret_hash"):
            if not client_secret or not hmac.compare_digest(_sha256_hex(client_secret), client["client_secret_hash"]):
                raise OAuthError("invalid_client", "Invalid dynamic client secret", 401)

        if grant_type == "authorization_code":
            code = form.get("code", "")
            redirect_uri = form.get("redirect_uri", "")
            code_verifier = form.get("code_verifier", "")
            now = time.time()
            with self._lock:
                rec = self._auth_codes.pop(code, None)
            if rec is None or rec["expires_at"] < now:
                raise OAuthError("invalid_grant", "Authorization code is invalid or expired")
            if rec["client_id"] != client_id:
                raise OAuthError("invalid_grant", "client_id does not match authorization code")
            if rec["redirect_uri"] != redirect_uri:
                raise OAuthError("invalid_grant", "redirect_uri does not match authorization request")
            if rec.get("code_challenge"):
                if not _CODE_VERIFIER_RE.fullmatch(code_verifier) or not hmac.compare_digest(
                    _pkce_s256(code_verifier), rec["code_challenge"]
                ):
                    raise OAuthError("invalid_grant", "PKCE code_verifier verification failed")
            scope = rec["scope"]
        elif grant_type == "refresh_token":
            rt = form.get("refresh_token", "")
            rt_hash = _sha256_hex(rt)
            now = time.time()
            with self._lock:
                rt_rec = self._store["refresh_tokens"].get(rt_hash)
                if rt_rec is None or rt_rec["expires_at"] < now or rt_rec["client_id"] != client_id:
                    raise OAuthError("invalid_grant", "refresh_token is invalid or expired")
                rotated_at = rt_rec.get("rotated_at")
                if rotated_at is not None and (now - float(rotated_at)) > REFRESH_TOKEN_GRACE_SEC:
                    del self._store["refresh_tokens"][rt_hash]
                    self._save_store_locked()
                    raise OAuthError("invalid_grant", "refresh_token has already been rotated")
                if rotated_at is None:
                    # 首次轮换保留 120s 宽限期，不重置原有 rotated_at，防无限续命也防客户端并发重试 400
                    rt_rec["rotated_at"] = now
                scope = rt_rec.get("scope") or "mcp:read mcp:write"
        else:
            raise OAuthError("unsupported_grant_type", f"Unsupported grant_type: {grant_type}")

        access_token = "mcp_at_" + secrets.token_urlsafe(32)
        refresh_token = "mcp_rt_" + secrets.token_urlsafe(32)
        now = time.time()
        with self._lock:
            self._store["access_tokens"][_sha256_hex(access_token)] = {
                "client_id": client_id,
                "scope": scope,
                "expires_at": now + ACCESS_TOKEN_TTL_SEC,
            }
            self._store["refresh_tokens"][_sha256_hex(refresh_token)] = {
                "client_id": client_id,
                "scope": scope,
                "expires_at": now + REFRESH_TOKEN_TTL_SEC,
            }
            self._save_store_locked()

        return {
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": ACCESS_TOKEN_TTL_SEC,
            "refresh_token": refresh_token,
            "scope": scope,
        }

    def verify_bearer_header(self, auth_header: str | None) -> bool:
        """校验 HTTP 请求头 Authorization: Bearer <token>（支持静态 Token 与 OAuth Token）。"""
        if self.config.allow_insecure_local:
            return True
        if not auth_header:
            return False
        parts = auth_header.strip().split(" ", 1)
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return False
        token = parts[1].strip()
        if not token:
            return False

        if self.config.api_token and hmac.compare_digest(token, self.config.api_token):
            return True

        tok_hash = _sha256_hex(token)
        now = time.time()
        with self._lock:
            rec = self._store["access_tokens"].get(tok_hash)
            if rec is not None and rec.get("expires_at", 0) > now:
                return True
        return False

    def issue_ui_csrf_token(self) -> str:
        """为 Web 控制台登录表单签发一次性 CSRF Token。"""
        return self._issue_csrf_token()

    def _check_ui_credential(self, submitted: str) -> bool:
        if not submitted:
            return False
        if self.config.owner_password and hmac.compare_digest(submitted, self.config.owner_password):
            return True
        if self.config.api_token and hmac.compare_digest(submitted, self.config.api_token):
            return True
        return False

    def create_ui_session(self, submitted_credential: str, csrf_token: str) -> tuple[str, str]:
        """校验登录表单 CSRF、防暴力限流与 Owner 密码后签发 Web 控制台会话 Cookie。"""
        if (
            not self.config.allow_insecure_local
            and not self.config.oauth_enabled
            and not self.config.static_bearer_enabled
        ):
            raise OAuthError("access_denied", "No authentication credential configured", 403)

        now = time.time()
        with self._lock:
            csrf_exp = self._csrf_tokens.pop(csrf_token, None)
            self._pw_failures = [ts for ts in self._pw_failures if now - ts < PW_FAILURE_WINDOW_SEC]
            locked_out = len(self._pw_failures) >= PW_FAILURE_MAX_ATTEMPTS

        if csrf_exp is None or csrf_exp < now:
            raise OAuthError(
                "invalid_request",
                "登录表单已过期，请刷新页面重试",
                403,
            )
        if locked_out:
            raise OAuthError(
                "too_many_requests",
                "密码错误次数过多，请 5 分钟后再试",
                429,
            )

        if not self.config.allow_insecure_local and not self._check_ui_credential(submitted_credential):
            with self._lock:
                self._pw_failures.append(time.time())
            time.sleep(0.4)
            raise OAuthError("invalid_password", "密码或令牌不正确，请重试", 401)

        with self._lock:
            self._pw_failures.clear()
            sid = "uis_" + secrets.token_urlsafe(32)
            csrf_secret = secrets.token_urlsafe(24)
            self._store.setdefault("ui_sessions", {})[_sha256_hex(sid)] = {
                "csrf_secret": csrf_secret,
                "expires_at": now + ACCESS_TOKEN_TTL_SEC,
            }
            self._save_store_locked()
        return sid, csrf_secret

    @staticmethod
    def _extract_cookie_sid(cookie_header: str | None) -> str | None:
        if not cookie_header:
            return None
        for part in cookie_header.split(";"):
            k, sep, v = part.strip().partition("=")
            if sep and k.strip() == "harness_ui_session":
                return v.strip() or None
        return None

    def verify_ui_session(self, cookie_header: str | None) -> dict[str, Any] | None:
        """校验 Web 控制台 Cookie 会话，返回会话元信息（含 csrf_secret）。"""
        sid = self._extract_cookie_sid(cookie_header)
        if not sid:
            return None
        sid_hash = _sha256_hex(sid)
        now = time.time()
        with self._lock:
            rec = (self._store.get("ui_sessions") or {}).get(sid_hash)
            if rec is not None and rec.get("expires_at", 0) > now:
                return dict(rec)
        return None

    def revoke_ui_session(self, cookie_header: str | None) -> None:
        sid = self._extract_cookie_sid(cookie_header)
        if not sid:
            return
        sid_hash = _sha256_hex(sid)
        with self._lock:
            sessions = self._store.get("ui_sessions")
            if isinstance(sessions, dict) and sid_hash in sessions:
                del sessions[sid_hash]
                self._save_store_locked()
