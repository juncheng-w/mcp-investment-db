"""Backward-compatible thin shim re-exporting modules.web_console (RFC-003, clears TD-004)."""

from modules.web_console import (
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
    render_ui_app_page,
    render_ui_login_page,
    serve_static_asset,
)

__all__ = [
    "WebUiError",
    "WebUiNotFoundError",
    "build_dashboard_payload",
    "dispatch_ui_get_api",
    "dispatch_ui_post_api",
    "handle_dispatch_tracking",
    "handle_get_briefing",
    "handle_policy_batch",
    "handle_policy_sync",
    "handle_policy_update",
    "render_ui_app_page",
    "render_ui_login_page",
    "serve_static_asset",
]
