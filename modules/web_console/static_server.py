"""Safe static asset serving and HTML shell rendering for modules/web_console."""

from __future__ import annotations

import html
import json
from pathlib import Path
from urllib.parse import unquote

STATIC_DIR = (Path(__file__).resolve().parent / "static").resolve()

ALLOWED_EXT_MIME: dict[str, str] = {
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".html": "text/html; charset=utf-8",
}

_STATIC_HEADERS: dict[str, str] = {
    "Cache-Control": "no-cache",
    "X-Content-Type-Options": "nosniff",
}


def _has_unsafe_segment(rel_path: str) -> bool:
    if not rel_path or "\x00" in rel_path or "\\" in rel_path:
        return True
    if rel_path.startswith("/"):
        return True
    for part in rel_path.split("/"):
        if part in ("", ".", "..") or part.startswith("."):
            return True
    return False


def serve_static_asset(rel_path: str) -> tuple[int, str, bytes, dict[str, str]]:
    """Serve a whitelisted static asset from STATIC_DIR with strict traversal/symlink blocking."""
    raw = str(rel_path or "")
    decoded = unquote(raw)
    if _has_unsafe_segment(raw) or _has_unsafe_segment(decoded):
        return 400, "application/json; charset=utf-8", b'{"error":"invalid_asset_path"}', dict(_STATIC_HEADERS)

    candidate = STATIC_DIR / decoded
    ext = candidate.suffix.lower()
    mime = ALLOWED_EXT_MIME.get(ext)
    if mime is None:
        return 400, "application/json; charset=utf-8", b'{"error":"unsupported_asset_type"}', dict(_STATIC_HEADERS)

    # Reject symlinks at target or any intermediate directory inside STATIC_DIR
    cur = STATIC_DIR
    for part in decoded.split("/"):
        cur = cur / part
        if cur.is_symlink():
            return 400, "application/json; charset=utf-8", b'{"error":"invalid_asset_path"}', dict(_STATIC_HEADERS)

    resolved = candidate.resolve()
    try:
        resolved.relative_to(STATIC_DIR)
    except ValueError:
        return 400, "application/json; charset=utf-8", b'{"error":"invalid_asset_path"}', dict(_STATIC_HEADERS)

    if not resolved.is_file():
        return 404, "application/json; charset=utf-8", b'{"error":"asset_not_found"}', dict(_STATIC_HEADERS)

    return 200, mime, resolved.read_bytes(), dict(_STATIC_HEADERS)


def render_ui_login_page(csrf_token: str, *, error_msg: str | None = None) -> str:
    """Render Owner login HTML page from static/login.html."""
    tpl = (STATIC_DIR / "login.html").read_text(encoding="utf-8")
    err_html = f'<div class="err">{html.escape(error_msg)}</div>' if error_msg else ""
    return tpl.replace("__ERROR_HTML__", err_html).replace("__CSRF_TOKEN__", html.escape(csrf_token))


def render_ui_app_page(*, csrf_secret: str, auth_required: bool) -> str:
    """Render modular ES-module web console shell from static/index.html."""
    tpl = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    csrf_json = json.dumps(csrf_secret)
    auth_req_json = "true" if auth_required else "false"
    return (
        tpl.replace("__CSRF_JSON__", csrf_json)
        .replace("__AUTH_REQ_JSON__", auth_req_json)
        .replace("__CSRF_ATTR__", html.escape(csrf_secret))
    )
