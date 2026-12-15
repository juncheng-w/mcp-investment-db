"""Layer 1 (Raw Vault) manifest.json 读写与契约校验。

严格对齐 contracts/raw_vault_manifest.schema.json，确保原始底稿可审计、可去重、不损坏。
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .config import AppConfig
from .logging_utils import utc_now_iso

MANIFEST_SCHEMA_VERSION = "1.0.0"
TICKER_RE = re.compile(r"^[A-Z0-9](?:[A-Z0-9.-]{0,18}[A-Z0-9])?$")

ALLOWED_SOURCES = frozenset({"fmp", "sec_edgar", "yahoo_finance", "manual"})
ALLOWED_STATUSES = frozenset({"ok", "empty", "error"})
ALLOWED_DOC_TYPES = frozenset(
    {
        "fmp_profile",
        "fmp_income_statement",
        "fmp_balance_sheet",
        "fmp_cash_flow",
        "fmp_quote_history",
        "fmp_transcript",
        "fmp_insider_trading",
        "sec_submissions",
        "sec_company_facts",
        "sec_10k",
        "sec_10q",
        "sec_8k",
        "sec_def14a",
        "sec_form4",
        "market_quote_history",
        "market_snapshot",
        "manual_transcript",
    }
)

_REQUIRED_TOP_KEYS = ("schema_version", "ticker", "updated_at", "artifacts")
_REQUIRED_ARTIFACT_KEYS = (
    "artifact_id",
    "source",
    "doc_type",
    "relative_path",
    "fetched_at",
    "sha256",
    "status",
)


class ManifestValidationError(ValueError):
    """Raw Vault manifest 不符合契约时抛出的显式异常。"""


def validate_ticker(ticker: str) -> str:
    """校验并标准化股票代码，防止路径穿越或非法字符。"""
    if not isinstance(ticker, str):
        raise ManifestValidationError("ticker 必须为字符串")
    normalized = ticker.strip().upper()
    if not normalized or not TICKER_RE.match(normalized) or ".." in normalized:
        raise ManifestValidationError(f"非法股票代码: {ticker!r}")
    return normalized


def compute_sha256(file_path: Path) -> str:
    """计算本地文件的 SHA-256 校验和，用于审计底稿完整性。"""
    if not file_path.is_file():
        raise ManifestValidationError(f"无法计算 sha256，文件不存在: {file_path}")
    digest = hashlib.sha256()
    with file_path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_artifact(artifact: Any) -> None:
    if not isinstance(artifact, dict):
        raise ManifestValidationError("artifact 条目必须为 JSON 对象")
    missing = [k for k in _REQUIRED_ARTIFACT_KEYS if k not in artifact or artifact[k] in (None, "")]
    if missing:
        raise ManifestValidationError(f"artifact 缺少必填字段: {', '.join(missing)}")

    if artifact["source"] not in ALLOWED_SOURCES:
        raise ManifestValidationError(f"非法 source: {artifact['source']!r}")
    if artifact["doc_type"] not in ALLOWED_DOC_TYPES:
        raise ManifestValidationError(f"非法 doc_type: {artifact['doc_type']!r}")
    if artifact["status"] not in ALLOWED_STATUSES:
        raise ManifestValidationError(f"非法 status: {artifact['status']!r}")

    rel_path = artifact["relative_path"]
    if (
        not isinstance(rel_path, str)
        or not rel_path.strip()
        or "\\" in rel_path
        or rel_path.strip() in (".", "./")
        or Path(rel_path).is_absolute()
        or ".." in Path(rel_path).parts
    ):
        raise ManifestValidationError(f"非法 relative_path（禁止绝对路径或目录穿越）: {rel_path!r}")


def validate_manifest(data: Any) -> None:
    """按 contracts/raw_vault_manifest.schema.json 校验 manifest 字典结构。"""
    if not isinstance(data, dict):
        raise ManifestValidationError("manifest 顶层必须为 JSON 对象")

    missing = [k for k in _REQUIRED_TOP_KEYS if k not in data]
    if missing:
        raise ManifestValidationError(f"manifest 缺少必填顶层字段: {', '.join(missing)}")

    if data["schema_version"] != MANIFEST_SCHEMA_VERSION:
        raise ManifestValidationError(
            f"不支持的 schema_version: {data['schema_version']!r}，期望 {MANIFEST_SCHEMA_VERSION!r}"
        )

    validate_ticker(data["ticker"])

    if not isinstance(data["artifacts"], list):
        raise ManifestValidationError("manifest.artifacts 必须为列表")

    seen_ids: set[str] = set()
    for item in data["artifacts"]:
        _validate_artifact(item)
        aid = item["artifact_id"]
        if aid in seen_ids:
            raise ManifestValidationError(f"manifest 中存在重复 artifact_id: {aid}")
        seen_ids.add(aid)


def manifest_path_for(config: AppConfig, ticker: str) -> Path:
    norm_ticker = validate_ticker(ticker)
    return config.raw_vault_dir / norm_ticker / "manifest.json"


def load_manifest(config: AppConfig, ticker: str) -> dict[str, Any]:
    """读取指定公司的 manifest；不存在时返回合规空结构，损坏时显式报错。"""
    norm_ticker = validate_ticker(ticker)
    path = manifest_path_for(config, norm_ticker)
    if not path.exists():
        return {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "ticker": norm_ticker,
            "cik": None,
            "updated_at": utc_now_iso(),
            "artifacts": [],
        }

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ManifestValidationError(f"manifest JSON 损坏 ({path}): {exc}") from exc

    validate_manifest(data)
    if data["ticker"] != norm_ticker:
        raise ManifestValidationError(
            f"manifest 中的 ticker ({data['ticker']}) 与目录 ({norm_ticker}) 不一致"
        )
    return data


@contextmanager
def file_lock(lock_path: Path) -> Iterator[None]:
    """跨进程/跨线程独占文件锁（基于 fcntl.flock，适用于 Linux 低并发场景）。"""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def atomic_write_bytes(path: Path, data: bytes, *, mode: int | None = None) -> None:
    """使用同目录唯一临时文件 + fsync + os.replace 原子写盘，杜绝并发临时文件踩踏。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write_text(
    path: Path, content: str, *, encoding: str = "utf-8", mode: int | None = None
) -> None:
    """使用唯一临时文件原子写入 UTF-8 文本。"""
    atomic_write_bytes(path, content.encode(encoding), mode=mode)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def record_artifact(
    config: AppConfig,
    ticker: str,
    artifact: dict[str, Any],
    *,
    cik: str | None = None,
    verify_file_exists: bool = True,
) -> dict[str, Any]:
    """向指定公司的 Raw Vault manifest 幂等写入/更新一条底稿索引并原子落盘。"""
    norm_ticker = validate_ticker(ticker)
    ticker_dir = (config.raw_vault_dir / norm_ticker).resolve()
    ticker_dir.mkdir(parents=True, exist_ok=True)

    entry = dict(artifact)
    entry.setdefault("fetched_at", utc_now_iso())
    entry.setdefault("fiscal_period", None)
    entry.setdefault("period_end_date", None)
    entry.setdefault("filing_date", None)
    entry.setdefault("source_url", None)
    entry.setdefault("error_message", None)

    rel_path = entry.get("relative_path")
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise ManifestValidationError("artifact 必须提供非空 relative_path")
    # 统一使用正斜杠存相对路径，保证跨平台一致
    entry["relative_path"] = rel_path.replace("\\", "/")

    target_file = (ticker_dir / entry["relative_path"]).resolve()
    try:
        target_file.relative_to(ticker_dir)
    except ValueError as exc:
        raise ManifestValidationError(
            f"relative_path 越界，必须位于 {ticker_dir} 内: {entry['relative_path']}"
        ) from exc
    if target_file == ticker_dir:
        raise ManifestValidationError(
            f"relative_path 不可指向股票根目录自身: {entry['relative_path']}"
        )

    if verify_file_exists and entry.get("status") == "ok":
        if not target_file.is_file():
            raise ManifestValidationError(
                f"status='ok' 但底稿文件不存在: {target_file}"
            )
        actual_sha = compute_sha256(target_file)
        if entry.get("sha256") and entry["sha256"] != actual_sha:
            raise ManifestValidationError(
                f"提供的 sha256 与磁盘文件不一致 ({entry['artifact_id']})"
            )
        entry["sha256"] = actual_sha

    _validate_artifact(entry)

    with file_lock(ticker_dir / ".manifest.lock"):
        manifest = load_manifest(config, norm_ticker)
        if cik is not None:
            manifest["cik"] = cik

        # 按 artifact_id 幂等替换，保留其他所有历史记录
        updated_artifacts = [
            item for item in manifest["artifacts"] if item["artifact_id"] != entry["artifact_id"]
        ]
        updated_artifacts.append(entry)
        manifest["artifacts"] = updated_artifacts
        manifest["updated_at"] = utc_now_iso()

        validate_manifest(manifest)
        _atomic_write_json(manifest_path_for(config, norm_ticker), manifest)
    return manifest
