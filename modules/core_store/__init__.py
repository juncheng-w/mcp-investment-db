"""core_store: 基础存储层、配置加载、SQLite 初始化与 Raw Vault Manifest 管理。

本模块仅使用 Python 标准库，严禁包含网络请求或业务算账/AI 推理逻辑。
"""

from .config import AppConfig, ConfigError, LlmEndpoint, load_config
from .logging_utils import create_run_dir, get_logger
from .manifest import (
    ALLOWED_DOC_TYPES,
    ALLOWED_SOURCES,
    ALLOWED_STATUSES,
    ManifestValidationError,
    compute_sha256,
    load_manifest,
    record_artifact,
    validate_manifest,
    validate_ticker,
)
from .storage import (
    EXPECTED_TABLES,
    StorageError,
    finish_pipeline_run,
    get_db_connection,
    init_workspace,
    load_archetypes,
    seed_golden_samples,
    start_pipeline_run,
    upsert_company,
)

__all__ = [
    "ALLOWED_DOC_TYPES",
    "ALLOWED_SOURCES",
    "ALLOWED_STATUSES",
    "AppConfig",
    "ConfigError",
    "EXPECTED_TABLES",
    "LlmEndpoint",
    "ManifestValidationError",
    "StorageError",
    "compute_sha256",
    "create_run_dir",
    "finish_pipeline_run",
    "get_db_connection",
    "get_logger",
    "init_workspace",
    "load_archetypes",
    "load_config",
    "load_manifest",
    "record_artifact",
    "seed_golden_samples",
    "start_pipeline_run",
    "upsert_company",
    "validate_manifest",
    "validate_ticker",
]
