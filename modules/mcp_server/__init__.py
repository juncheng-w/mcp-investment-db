"""mcp_server: Stage 7 零第三方依赖远程/本地 MCP Server 封装（Streamable HTTP + OAuth 2.1 + stdio）。"""

from .config import (
    McpConfigError,
    McpServerConfig,
    SmtpConfig,
    apply_proxy_env_from_dotenv,
    load_mcp_config,
    load_smtp_config,
)
from .jobs import JobManager
from .notifier import EmailNotifier
from .owner_notes import (
    OwnerNotesError,
    commit_owner_note_update,
    propose_owner_note_update,
    read_owner_notes,
    rollback_owner_note,
)
from .prompts import McpPromptRegistry, PromptError

__all__ = [
    "EmailNotifier",
    "JobManager",
    "McpConfigError",
    "McpPromptRegistry",
    "McpServerConfig",
    "OwnerNotesError",
    "PromptError",
    "SmtpConfig",
    "apply_proxy_env_from_dotenv",
    "commit_owner_note_update",
    "load_mcp_config",
    "load_smtp_config",
    "propose_owner_note_update",
    "read_owner_notes",
    "rollback_owner_note",
]
