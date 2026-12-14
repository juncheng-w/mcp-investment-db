"""零依赖单用户 OAuth 2.1 鉴权中心与静态 Bearer 校验（适配 Gemini 网页版远程 MCP 与 Antigravity）。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from .config import McpServerConfig

ACCESS_TOKEN_TTL_SEC = 86400 * 7      # 7 天有效，支持 refresh_token 续期
REFRESH_TOKEN_TTL_SEC = 86400 * 30    # 30 天有效
AUTH_CODE_TTL_SEC = 300               # 授权码 5 分钟有效


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pkce_s256(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _is_safe_redirect_uri(uri: str) -> bool:
    low = uri.strip().lower()
    if low.startswith("https://"):
        return True
    if low.startswith(("http://localhost:", "http://localhost/", "http://127.0.0.1:", "http://127.0.0.1/")):
        return True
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
        self._store = self._load_store()

    def _load_store(self) -> dict[str, Any]:
        if not self._store_path.is_file():
            return {"clients": {}, "access_tokens": {}, "refresh_tokens": {}}
        try:
            data = json.loads(self._store_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {"clients": {}, "access_tokens": {}, "refresh_tokens": {}}
        if not isinstance(data, dict):
            return {"clients": {}, "access_tokens": {}, "refresh_tokens": {}}
        data.setdefault("clients", {})
        data.setdefault("access_tokens", {})
        data.setdefault("refresh_tokens", {})
        return data

    def _save_store_locked(self) -> None:
        self._store_path.parent.mkdir(parents=True, exist_ok=True)
        now = time.time()
        # 清理过期 token，控制状态文件体积
        self._store["access_tokens"] = {
            k: v for k, v in self._store["access_tokens"].items() if v.get("expires_at", 0) > now
        }
        self._store["refresh_tokens"] = {
            k: v for k, v in self._store["refresh_tokens"].items() if v.get("expires_at", 0) > now
        }
        tmp = self._store_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._store, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self._store_path)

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
        redirect_uris = payload.get("redirect_uris")
        if not isinstance(redirect_uris, list) or not redirect_uris:
            raise OAuthError("invalid_redirect_uri", "redirect_uris must be a non-empty list of URLs")
        for u in redirect_uris:
            if not isinstance(u, str) or not _is_safe_redirect_uri(u):
                raise OAuthError("invalid_redirect_uri", f"Unsupported redirect_uri: {u!r}")

        client_id = "dyn_" + secrets.token_urlsafe(16)
        auth_method = str(payload.get("token_endpoint_auth_method") or "client_secret_post")
        client_secret: str | None = None
        secret_hash: str | None = None
        if auth_method != "none":
            client_secret = "sec_" + secrets.token_urlsafe(24)
            secret_hash = _sha256_hex(client_secret)

        now = int(time.time())
        record = {
            "client_id": client_id,
            "client_name": str(payload.get("client_name") or "Remote MCP Client"),
            "redirect_uris": redirect_uris,
            "token_endpoint_auth_method": auth_method,
            "client_secret_hash": secret_hash,
            "created_at": now,
        }
        with self._lock:
            self._store["clients"][client_id] = record
            self._save_store_locked()

        resp: dict[str, Any] = {
            "client_id": client_id,
            "client_id_issued_at": now,
            "client_name": record["client_name"],
            "redirect_uris": redirect_uris,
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

        hidden_inputs = "\n".join(
            f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}" />'
            for k, v in params.items()
            if k in ("client_id", "redirect_uri", "response_type", "state", "scope", "code_challenge", "code_challenge_method", "resource")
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
        """验证 Owner 密码并签发一次性授权码，返回重定向 URL。"""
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

        submitted_pw = form.get("owner_password", "")
        if not hmac.compare_digest(submitted_pw, self.config.owner_password):
            time.sleep(0.4)  # 温和延迟，防止暴力猜解
            raise OAuthError("invalid_password", "Invalid owner password, please try again", 401)

        code_challenge = form.get("code_challenge", "")
        code_method = form.get("code_challenge_method", "")
        if code_challenge and code_method != "S256":
            raise OAuthError("invalid_request", "Only PKCE S256 is supported")

        code = "ac_" + secrets.token_urlsafe(24)
        with self._lock:
            self._auth_codes[code] = {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_challenge": code_challenge or None,
                "scope": form.get("scope") or "mcp:read mcp:write",
                "resource": form.get("resource"),
                "expires_at": time.time() + AUTH_CODE_TTL_SEC,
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
            with self._lock:
                rec = self._auth_codes.pop(code, None)
            if rec is None or rec["expires_at"] < time.time():
                raise OAuthError("invalid_grant", "Authorization code is invalid or expired")
            if rec["client_id"] != client_id:
                raise OAuthError("invalid_grant", "client_id does not match authorization code")
            if rec["redirect_uri"] != redirect_uri:
                raise OAuthError("invalid_grant", "redirect_uri does not match authorization request")
            if rec.get("code_challenge"):
                if not code_verifier or not hmac.compare_digest(_pkce_s256(code_verifier), rec["code_challenge"]):
                    raise OAuthError("invalid_grant", "PKCE code_verifier verification failed")
            scope = rec["scope"]
        elif grant_type == "refresh_token":
            rt = form.get("refresh_token", "")
            rt_hash = _sha256_hex(rt)
            with self._lock:
                rt_rec = self._store["refresh_tokens"].get(rt_hash)
                if rt_rec is None or rt_rec["expires_at"] < time.time() or rt_rec["client_id"] != client_id:
                    raise OAuthError("invalid_grant", "refresh_token is invalid or expired")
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
