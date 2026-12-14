"""MCP Server 独立配置与出站代理环境变量加载（绝不修改已锁定的 core_store）。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from modules.core_store import AppConfig, load_config
from modules.core_store.config import _parse_dotenv


class McpConfigError(ValueError):
    """MCP 服务器配置或鉴权凭据缺失/不合法时抛出。"""


@dataclass(frozen=True)
class SmtpConfig:
    """QQ 邮箱 / SMTP 告警推送配置（密码绝不落日志）。"""

    host: str | None = None
    port: int = 465
    user: str | None = None
    password: str | None = None
    to_emails: tuple[str, ...] = ()
    enabled: bool = False
    notify_on_job_start: bool = True
    notify_on_daily_tracker: bool = True

    @property
    def is_configured(self) -> bool:
        return bool(self.host and self.port > 0 and self.user and self.password and self.to_emails)


@dataclass(frozen=True)
class McpServerConfig:
    app: AppConfig
    host: str
    port: int
    public_base_url: str | None
    api_token: str | None
    oauth_client_id: str | None
    oauth_client_secret: str | None
    owner_password: str | None
    state_dir: Path
    allow_insecure_local: bool = False
    smtp: SmtpConfig = SmtpConfig()

    @property
    def oauth_enabled(self) -> bool:
        return bool(self.owner_password)

    @property
    def static_bearer_enabled(self) -> bool:
        return bool(self.api_token)

    def validate_for_http(self) -> None:
        if self.port < 0 or self.port > 65535:
            raise McpConfigError(f"MCP_PORT 非法: {self.port}")
        if not self.allow_insecure_local and not self.oauth_enabled and not self.static_bearer_enabled:
            raise McpConfigError(
                "HTTP 模式必须至少配置一种鉴权方式（MCP_OWNER_PASSWORD 用于 OAuth 2.1，或 MCP_API_TOKEN 用于 Bearer Token）；"
                "可先运行 `python -m modules.mcp_server init-auth` 生成配置。"
            )
        if bool(self.oauth_client_id) ^ bool(self.oauth_client_secret):
            raise McpConfigError(
                "MCP_OAUTH_CLIENT_ID 与 MCP_OAUTH_CLIENT_SECRET 必须成对配置或同时留空（动态注册模式）"
            )
        if self.oauth_client_id and not self.owner_password:
            raise McpConfigError(
                "已配置静态 OAuth 客户端凭据，必须同时设置 MCP_OWNER_PASSWORD 作为浏览器授权页确认密码"
            )


def _locate_dotenv(app: AppConfig, env_file: str | Path | None) -> Path:
    if env_file is not None:
        return Path(env_file).resolve()
    return app.project_root / ".env"


def apply_proxy_env_from_dotenv(
    project_root: str | Path | None = None,
    env_file: str | Path | None = None,
) -> list[str]:
    """将 .env 中显式配置的 HTTP(S)_PROXY / NO_PROXY 注入当前进程环境（不覆盖系统已有设置）。"""
    app = load_config(project_root=project_root, env_file=env_file)
    dotenv_vals = _parse_dotenv(_locate_dotenv(app, env_file))
    injected: list[str] = []
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy"):
        val = dotenv_vals.get(key)
        if val and key not in os.environ:
            os.environ[key] = val
            injected.append(key)
    return injected


def _parse_bool_flag(val: str | None, default: bool) -> bool:
    if val is None:
        return default
    low = val.strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    return default


def load_smtp_config(
    *,
    project_root: str | Path | None = None,
    env_file: str | Path | None = None,
    app: AppConfig | None = None,
) -> SmtpConfig:
    """从环境变量与 .env 加载 SMTP 通知配置。"""
    resolved_app = app or load_config(project_root=project_root, env_file=env_file)
    dotenv_vals = _parse_dotenv(_locate_dotenv(resolved_app, env_file))

    def get(key: str) -> str | None:
        raw = os.environ.get(key)
        if raw is None:
            raw = dotenv_vals.get(key)
        if raw is None:
            return None
        s = raw.strip()
        return s or None

    host = get("SMTP_HOST")
    raw_port = get("SMTP_PORT") or "465"
    try:
        port = int(raw_port)
    except ValueError:
        port = 465
    user = get("SMTP_USER")
    password = get("SMTP_PASSWORD")
    raw_to = get("ALERT_TO_EMAIL") or ""
    to_emails = tuple(part.strip() for part in raw_to.split(",") if part.strip())

    configured = bool(host and port > 0 and user and password and to_emails)
    enabled = _parse_bool_flag(get("NOTIFY_EMAIL_ENABLED"), configured) and configured
    on_start = _parse_bool_flag(get("NOTIFY_ON_JOB_START"), True)
    on_daily = _parse_bool_flag(get("NOTIFY_ON_DAILY_TRACKER"), True)
    return SmtpConfig(
        host=host,
        port=port,
        user=user,
        password=password,
        to_emails=to_emails,
        enabled=enabled,
        notify_on_job_start=on_start,
        notify_on_daily_tracker=on_daily,
    )


def load_mcp_config(
    *,
    project_root: str | Path | None = None,
    env_file: str | Path | None = None,
    host_override: str | None = None,
    port_override: int | None = None,
    allow_insecure_local: bool = False,
) -> McpServerConfig:
    app = load_config(project_root=project_root, env_file=env_file)
    dotenv_vals = _parse_dotenv(_locate_dotenv(app, env_file))

    def get(key: str) -> str | None:
        raw = os.environ.get(key)
        if raw is None:
            raw = dotenv_vals.get(key)
        if raw is None:
            return None
        s = raw.strip()
        return s or None

    host = host_override or get("MCP_HOST") or "127.0.0.1"
    raw_port = str(port_override) if port_override is not None else (get("MCP_PORT") or "28080")
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise McpConfigError(f"MCP_PORT 必须为整数: {raw_port!r}") from exc

    pub = get("MCP_PUBLIC_BASE_URL")
    if pub:
        pub = pub.rstrip("/")

    smtp = load_smtp_config(project_root=project_root, env_file=env_file, app=app)

    return McpServerConfig(
        app=app,
        host=host,
        port=port,
        public_base_url=pub,
        api_token=get("MCP_API_TOKEN"),
        oauth_client_id=get("MCP_OAUTH_CLIENT_ID"),
        oauth_client_secret=get("MCP_OAUTH_CLIENT_SECRET"),
        owner_password=get("MCP_OWNER_PASSWORD"),
        state_dir=app.data_dir / "_mcp_state",
        allow_insecure_local=allow_insecure_local,
        smtp=smtp,
    )
