"""mcp_server CLI 入口：支持远程 Streamable HTTP 服务、本地 stdio 与一键生成鉴权密钥。"""

from __future__ import annotations

import argparse
import json
import sys

from .config import apply_proxy_env_from_dotenv, load_mcp_config
from .notifier import EmailNotifier
from .server import create_http_server, generate_auth_credentials, run_stdio_server


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m modules.mcp_server",
        description="US Equity Research DB MCP Server (Streamable HTTP + OAuth 2.1 + stdio)",
    )
    parser.add_argument("--project-root", default=None, help="Project root directory (auto-detected by default)")
    parser.add_argument("--env-file", default=None, help="Optional path to custom .env file")

    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Start remote MCP Streamable HTTP server (with built-in OAuth 2.1)")
    p_serve.add_argument("--host", default=None, help="Bind host (defaults to MCP_HOST or 127.0.0.1)")
    p_serve.add_argument("--port", type=int, default=None, help="Bind port (defaults to MCP_PORT or 28080)")
    p_serve.add_argument(
        "--allow-insecure-local",
        action="store_true",
        help="Local debugging only: disable auth checks (never use behind public proxies)",
    )

    sub.add_parser("stdio", help="Run in local stdio mode for IDE / CLI MCP clients")
    sub.add_parser("init-auth", help="Generate random bearer token and OAuth credentials for .env")
    sub.add_parser("test-email", help="Send an SMTP connectivity test email to ALERT_TO_EMAIL")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "init-auth":
        creds = generate_auth_credentials()
        print("# Append these generated credentials to your .env file (never commit .env to Git):")
        for k, v in creds.items():
            print(f"{k}={v}")
        return 0

    apply_proxy_env_from_dotenv(project_root=args.project_root, env_file=args.env_file)

    if args.command == "stdio":
        if hasattr(sys.stdin, "reconfigure"):
            sys.stdin.reconfigure(encoding="utf-8")
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        cfg = load_mcp_config(
            project_root=args.project_root,
            env_file=args.env_file,
            allow_insecure_local=True,
        )
        return run_stdio_server(cfg)

    if args.command == "serve":
        cfg = load_mcp_config(
            project_root=args.project_root,
            env_file=args.env_file,
            host_override=args.host,
            port_override=args.port,
            allow_insecure_local=args.allow_insecure_local,
        )
        server = create_http_server(cfg)
        info = {
            "status": "listening",
            "listen": f"http://{cfg.host}:{cfg.port}/mcp",
            "oauth_enabled": cfg.oauth_enabled,
            "static_bearer_enabled": cfg.static_bearer_enabled,
            "public_base_url": cfg.public_base_url,
        }
        print(json.dumps(info, ensure_ascii=False), flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0

    if args.command == "test-email":
        cfg = load_mcp_config(
            project_root=args.project_root,
            env_file=args.env_file,
            allow_insecure_local=True,
        )
        if not cfg.smtp.is_configured:
            print(
                json.dumps(
                    {
                        "status": "error",
                        "reason": "SMTP configuration incomplete; check SMTP_HOST/SMTP_PORT/SMTP_USER/SMTP_PASSWORD/ALERT_TO_EMAIL in .env",
                    },
                    ensure_ascii=False,
                ),
                file=sys.stderr,
            )
            return 1
        from .notifier import send_smtp_email_direct

        try:
            send_smtp_email_direct(
                cfg.smtp,
                "[Harness Test Email] SMTP Notification Connectivity Verified",
                "This is a test notification from US Equity Research Harness.\n"
                "Receiving this message confirms your SMTP settings are working.",
            )
            print(
                json.dumps(
                    {
                        "status": "sent",
                        "host": cfg.smtp.host,
                        "port": cfg.smtp.port,
                        "to": list(cfg.smtp.to_emails),
                        "notify_enabled": cfg.smtp.enabled,
                    },
                    ensure_ascii=False,
                )
            )
            return 0
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            if cfg.smtp.password:
                err_msg = err_msg.replace(cfg.smtp.password, "***")
            print(json.dumps({"status": "failed", "error": err_msg}, ensure_ascii=False), file=sys.stderr)
            return 1

    return 2


if __name__ == "__main__":
    sys.exit(main())
