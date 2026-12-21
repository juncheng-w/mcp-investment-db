"""L2 modular web console backend & static ES-module UI (RFC-003)."""

from .api import (
    WebUiError,
    WebUiNotFoundError,
    build_dashboard_payload,
    dispatch_ui_get_api,
    dispatch_ui_post_api,
    handle_dispatch_tracking,
    handle_get_briefing,
    handle_policy_batch,
    handle_policy_sync,
    handle_policy_update,
)
from .horizon_api import (
    handle_get_logic_claim,
    handle_get_logic_commit,
    handle_get_logic_horizon,
)
from .static_server import (
    ALLOWED_EXT_MIME,
    STATIC_DIR,
    render_ui_app_page,
    render_ui_login_page,
    serve_static_asset,
)

__all__ = [
    "ALLOWED_EXT_MIME",
    "STATIC_DIR",
    "WebUiError",
    "WebUiNotFoundError",
    "build_dashboard_payload",
    "dispatch_ui_get_api",
    "dispatch_ui_post_api",
    "handle_dispatch_tracking",
    "handle_get_briefing",
    "handle_get_logic_claim",
    "handle_get_logic_commit",
    "handle_get_logic_horizon",
    "handle_policy_batch",
    "handle_policy_sync",
    "handle_policy_update",
    "render_ui_app_page",
    "render_ui_login_page",
    "serve_static_asset",
]
