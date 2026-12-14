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
        description="Stage 7 美股私有投研数据库 MCP Server（Streamable HTTP + OAuth 2.1 + stdio）",
    )
    parser.add_argument("--project-root", default=None, help="项目根目录（默认自动定位）")
    parser.add_argument("--env-file", default=None, help="自定义 .env 文件路径")

    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="启动远程 MCP Streamable HTTP 服务（含内置 OAuth 2.1）")
    p_serve.add_argument("--host", default=None, help="监听地址（默认读取 MCP_HOST 或 127.0.0.1）")
    p_serve.add_argument("--port", type=int, default=None, help="监听端口（默认读取 MCP_PORT 或 28080）")
    p_serve.add_argument(
        "--allow-insecure-local",
        action="store_true",
        help="仅限纯本机调试：跳过鉴权检查（严禁用于公网或反代）",
    )

    sub.add_parser("stdio", help="以本地 stdio 模式运行（供本机 Antigravity IDE / Gemini CLI 直接挂载）")
    sub.add_parser("init-auth", help="生成一组随机强密钥（可用于填入 .env 第 7 节）")
    sub.add_parser("test-email", help="向 ALERT_TO_EMAIL 发送一封 QQ/SMTP 连通性测试邮件")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "init-auth":
        creds = generate_auth_credentials()
        print("# 请将以下随机生成的新凭据粘贴进你的 .env 文件（切勿提交到 Git）：")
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
                        "reason": "SMTP 配置不完整，请检查 .env 中的 SMTP_HOST/SMTP_PORT/SMTP_USER/SMTP_PASSWORD/ALERT_TO_EMAIL",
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
                "[Harness 🔔测试邮件] QQ 邮箱推送通道连通性验证成功",
                "这是一封来自 US Equity Research Harness 的测试邮件。\n"
                "确认收到即代表 QQ 邮箱 SMTP_SSL (465) 通知通道已正常启用。",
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
