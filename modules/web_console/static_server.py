"""Safe static asset serving and HTML shell rendering for modules/web_console."""

from __future__ import annotations

import hashlib
import html
import json
import re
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
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
}

_ASSET_URL_RE = re.compile(r"""((?:href|src)="/ui/assets/[^"?]+\.(?:js|css))(")""")
_ES_REL_IMPORT_RE = re.compile(r"""(\bfrom\s+['"])(\.[^'"?]+\.js)(['"])""")


def compute_asset_version() -> str:
    """Compute a short deterministic content hash across static JS/CSS assets for cache busting."""
    h = hashlib.sha256()
    for p in sorted(STATIC_DIR.rglob("*")):
        if p.is_file() and p.suffix.lower() in (".js", ".css") and not p.is_symlink():
            h.update(p.relative_to(STATIC_DIR).as_posix().encode("utf-8"))
            h.update(b"\0")
            h.update(p.read_bytes())
            h.update(b"\0")
    return h.hexdigest()[:10]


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

    hdrs = dict(_STATIC_HEADERS)
    if ext == ".svg":
        hdrs["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'"
    raw = resolved.read_bytes()
    # Never rewrite minified third-party vendor bundles (preserves SHA-256 byte integrity)
    if ext == ".js" and not decoded.startswith("vendor/"):
        ver = compute_asset_version()
        txt = raw.decode("utf-8")
        txt = _ES_REL_IMPORT_RE.sub(rf"\1\2?v={ver}\3", txt)
        raw = txt.encode("utf-8")
    return 200, mime, raw, hdrs


def _safe_replace(template: str, mapping: dict[str, str]) -> str:
    """Single-pass placeholder replacement preventing cross-placeholder injection."""
    pat = re.compile("|".join(re.escape(k) for k in mapping))
    return pat.sub(lambda m: mapping[m.group(0)], template)


def render_ui_login_page(csrf_token: str, *, error_msg: str | None = None) -> str:
    """Render Owner login HTML page from static/login.html."""
    tpl = (STATIC_DIR / "login.html").read_text(encoding="utf-8")
    err_html = f'<div class="err">{html.escape(error_msg)}</div>' if error_msg else ""
    return _safe_replace(
        tpl,
        {
            "__ERROR_HTML__": err_html,
            "__CSRF_TOKEN__": html.escape(csrf_token),
        },
    )


def render_ui_app_page(*, csrf_secret: str, auth_required: bool) -> str:
    """Render modular ES-module web console shell from static/index.html."""
    tpl = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    csrf_json = (
        json.dumps(csrf_secret)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    auth_req_json = "true" if auth_required else "false"
    ver = compute_asset_version()
    versioned_tpl = _ASSET_URL_RE.sub(rf"\1?v={ver}\2", tpl)
    return _safe_replace(
        versioned_tpl,
        {
            "__CSRF_JSON__": csrf_json,
            "__AUTH_REQ_JSON__": auth_req_json,
            "__CSRF_ATTR__": html.escape(csrf_secret),
        },
    )
