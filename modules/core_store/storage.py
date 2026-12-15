"""Layer 1–4 目录初始化、SQLite 建库（严格读取契约 SQL）与基础表访问工具。"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from .config import AppConfig
from .logging_utils import utc_now_iso
from .manifest import atomic_write_text, validate_ticker

EXPECTED_TABLES = frozenset(
    {
        "companies",
        "financial_periods",
        "valuation_snapshots",
        "insider_trades",
        "pipeline_runs",
    }
)

# 依据 SPEC.md 第 7 节已敲定的三家黄金样本
GOLDEN_SAMPLES: tuple[dict[str, str], ...] = (
    {
        "ticker": "V",
        "company_name": "Visa Inc.",
        "archetype": "compounder",
        "notes_summary": "黄金测试样本：高质量轻资产支付网络复利型，重点盯扣 SBC 真实 FCF 与监管/替代轨道风险。",
    },
    {
        "ticker": "MU",
        "company_name": "Micron Technology, Inc.",
        "archetype": "cyclical",
        "notes_summary": "黄金测试样本：重资产存储芯片库存与资本开支周期股，重点盯 P/B、EV/Sales 分位、DIO 与行业 CapEx 纪律。",
    },
    {
        "ticker": "ORCL",
        "company_name": "Oracle Corporation",
        "archetype": "transition_capex",
        "notes_summary": "黄金测试样本：传统软件现金牛叠加 AI 算力重 CapEx 转型与高杠杆，重点盯 RPO、增量 ROIC 与利息覆盖。",
    },
)


class StorageError(RuntimeError):
    """存储层初始化或数据库操作异常。"""


def load_archetypes(config: AppConfig) -> dict[str, Any]:
    """读取 contracts/archetypes.json 作为唯一权威原型定义。"""
    path = config.contracts_dir / "archetypes.json"
    if not path.is_file():
        raise StorageError(f"缺少契约文件: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise StorageError(f"archetypes.json 解析失败: {exc}") from exc

    archetypes = data.get("archetypes")
    if not isinstance(archetypes, dict) or not archetypes:
        raise StorageError("archetypes.json 缺少有效的 'archetypes' 定义")
    return archetypes


_COMPANIES_DDL_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?companies\s*\((.*?)\)\s*;",
    re.IGNORECASE | re.DOTALL,
)
_ARCHETYPE_CHECK_IN_RE = re.compile(r"archetype\s+IN\s*\(([^)]+)\)", re.IGNORECASE)


def _ensure_companies_archetype_check(
    conn: sqlite3.Connection, config: AppConfig, ddl: str
) -> bool:
    """若存量 companies 表的 CHECK 约束滞后于 archetypes.json，则在关闭级联外键的事务内安全重建迁移。"""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='companies';"
    ).fetchone()
    if row is None or not row["sql"]:
        return False

    expected = set(load_archetypes(config).keys())
    in_match = _ARCHETYPE_CHECK_IN_RE.search(row["sql"])
    if in_match is not None:
        current = set(re.findall(r"'([^']+)'", in_match.group(1)))
        if expected.issubset(current):
            return False

    ddl_match = _COMPANIES_DDL_RE.search(ddl)
    if ddl_match is None:
        raise StorageError("contracts/metrics_tables.sql 中未找到 companies 建表定义")
    cols_body = ddl_match.group(1)

    ddl_in = _ARCHETYPE_CHECK_IN_RE.search(cols_body)
    if ddl_in is not None:
        ddl_archetypes = set(re.findall(r"'([^']+)'", ddl_in.group(1)))
        if not expected.issubset(ddl_archetypes):
            missing = sorted(expected - ddl_archetypes)
            raise StorageError(
                f"contracts/metrics_tables.sql 的 companies CHECK 约束缺少 archetypes.json 中的原型: {missing}"
            )

    existing_cols = [
        r["name"] for r in conn.execute("PRAGMA table_info(companies);").fetchall()
    ]
    if not existing_cols:
        raise StorageError("无法读取既有 companies 表列结构")
    col_list = ", ".join(existing_cols)

    # SQLite 必须在无活动事务时切换 PRAGMA foreign_keys，避免 DROP TABLE companies 触发子表 ON DELETE CASCADE
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF;")
    try:
        conn.execute("BEGIN IMMEDIATE;")
        conn.execute("DROP TABLE IF EXISTS companies_new;")
        conn.execute(f"CREATE TABLE companies_new ({cols_body});")
        conn.execute(
            f"INSERT INTO companies_new ({col_list}) SELECT {col_list} FROM companies;"
        )
        conn.execute("DROP TABLE companies;")
        conn.execute("ALTER TABLE companies_new RENAME TO companies;")
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON;")

    fk_errors = conn.execute("PRAGMA foreign_key_check;").fetchall()
    if fk_errors:
        raise StorageError(f"重建 companies 表后外键一致性校验失败: {fk_errors[0]}")
    return True


def get_db_connection(config: AppConfig) -> sqlite3.Connection:
    """获取启用外键约束、跨进程忙等待超时与按列名读取的 SQLite 连接。"""
    if not config.metrics_db_path.parent.exists():
        raise StorageError(
            f"Metrics DB 目录尚未初始化，请先运行 init_workspace: {config.metrics_db_path.parent}"
        )
    conn = sqlite3.connect(config.metrics_db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 30000;")
    return conn


def init_workspace(config: AppConfig) -> dict[str, Any]:
    """幂等初始化四层数据目录、运行目录及 Metrics DB SQLite 表结构。"""
    sql_path = config.contracts_dir / "metrics_tables.sql"
    if not sql_path.is_file():
        raise StorageError(f"缺少数据库契约 SQL 文件: {sql_path}")

    # 1. 创建全部基础目录
    required_dirs = (
        config.raw_vault_dir,
        config.metrics_db_dir,
        config.metrics_exports_dir,
        config.curated_kb_dir,
        config.owner_notes_dir,
        config.mandates_dir,
        config.runs_dir,
    )
    for directory in required_dirs:
        directory.mkdir(parents=True, exist_ok=True)

    # 2. 按 contracts/metrics_tables.sql 建表（单点权威来源），并在存量库上幂等同步 CHECK 约束
    ddl = sql_path.read_text(encoding="utf-8")
    conn = get_db_connection(config)
    try:
        try:
            conn.execute("PRAGMA journal_mode = WAL;")
        except sqlite3.OperationalError:
            # 只读或特定文件系统环境跳过 WAL 切换，保留既有模式
            pass
        conn.executescript(ddl)
        _ensure_companies_archetype_check(conn, config, ddl)
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
        ).fetchall()
        existing_tables = {row["name"] for row in rows}
    finally:
        conn.close()

    missing_tables = EXPECTED_TABLES - existing_tables
    if missing_tables:
        raise StorageError(f"建库后缺少预期数据表: {', '.join(sorted(missing_tables))}")

    return {
        "initialized_at": utc_now_iso(),
        "directories": [str(d) for d in required_dirs],
        "metrics_db_path": str(config.metrics_db_path),
        "tables": sorted(existing_tables),
    }


def upsert_company(
    conn: sqlite3.Connection,
    config: AppConfig,
    ticker: str,
    *,
    company_name: str | None = None,
    cik: str | None = None,
    sector: str | None = None,
    industry: str | None = None,
    exchange: str | None = None,
    archetype: str | None = None,
    archetype_confirmed_by_owner: int | None = None,
    notes_summary: str | None = None,
) -> None:
    """幂等写入或局部更新公司主表，严格校验 archetype 合法性且不静默清空既有字段。"""
    norm_ticker = validate_ticker(ticker)
    if archetype is not None:
        valid_archetypes = load_archetypes(config)
        if archetype not in valid_archetypes:
            raise StorageError(
                f"非法 archetype: {archetype!r}，允许值为: {', '.join(sorted(valid_archetypes))}"
            )
    if archetype_confirmed_by_owner is not None and archetype_confirmed_by_owner not in (0, 1):
        raise StorageError("archetype_confirmed_by_owner 只能为 0 或 1")

    now = utc_now_iso()
    conn.execute(
        """
        INSERT INTO companies (
            ticker, company_name, cik, sector, industry, exchange,
            archetype, archetype_confirmed_by_owner, notes_summary, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(ticker) DO UPDATE SET
            company_name = COALESCE(excluded.company_name, companies.company_name),
            cik = COALESCE(excluded.cik, companies.cik),
            sector = COALESCE(excluded.sector, companies.sector),
            industry = COALESCE(excluded.industry, companies.industry),
            exchange = COALESCE(excluded.exchange, companies.exchange),
            archetype = COALESCE(excluded.archetype, companies.archetype),
            archetype_confirmed_by_owner = COALESCE(?, companies.archetype_confirmed_by_owner),
            notes_summary = COALESCE(excluded.notes_summary, companies.notes_summary),
            updated_at = excluded.updated_at
        """,
        (
            norm_ticker,
            company_name,
            cik,
            sector,
            industry,
            exchange,
            archetype,
            0 if archetype_confirmed_by_owner is None else archetype_confirmed_by_owner,
            notes_summary,
            now,
            archetype_confirmed_by_owner,
        ),
    )
    conn.commit()


def seed_golden_samples(config: AppConfig) -> list[str]:
    """将 V / MU / ORCL 写入 companies 表，并为其生成只写一次的 Owner Notes 初始模板。"""
    conn = get_db_connection(config)
    seeded: list[str] = []
    try:
        for sample in GOLDEN_SAMPLES:
            upsert_company(
                conn,
                config,
                sample["ticker"],
                company_name=sample["company_name"],
                archetype=sample["archetype"],
                archetype_confirmed_by_owner=1,
                notes_summary=sample["notes_summary"],
            )
            # 保护 Layer 4：仅在文件不存在时创建初始空白笔记，绝不覆盖 Owner 已有记录
            note_path = config.owner_notes_dir / f"{sample['ticker']}.md"
            if not note_path.exists():
                atomic_write_text(
                    note_path,
                    (
                        f"# Owner Notes: {sample['ticker']} ({sample['company_name']})\n\n"
                        f"- **已确认原型（Archetype）**：`{sample['archetype']}`\n"
                        f"- **核心定位备注**：{sample['notes_summary']}\n\n"
                        "## 我的周期判断与持有期设定\n"
                        "- （仅由 Owner 人工维护，AI 只读不改）\n\n"
                        "## 我的估值心理锚与证伪红线\n"
                        "- （待补充）\n"
                    ),
                )
            seeded.append(sample["ticker"])
    finally:
        conn.close()
    return seeded


def start_pipeline_run(
    config: AppConfig, module_name: str, ticker: str | None = None
) -> str:
    """在 pipeline_runs 表中登记一条运行开始审计记录，返回 run_id。"""
    norm_ticker = validate_ticker(ticker) if ticker is not None else None
    run_id = f"{module_name}_{uuid.uuid4().hex[:12]}"
    conn = get_db_connection(config)
    try:
        conn.execute(
            """
            INSERT INTO pipeline_runs (run_id, module_name, ticker, status, records_written, started_at)
            VALUES (?, ?, ?, 'running', 0, ?)
            """,
            (run_id, module_name, norm_ticker, utc_now_iso()),
        )
        conn.commit()
    finally:
        conn.close()
    return run_id


def finish_pipeline_run(
    config: AppConfig,
    run_id: str,
    status: str,
    *,
    records_written: int = 0,
    message: str | None = None,
) -> None:
    """更新 pipeline_runs 审计记录状态。"""
    if status not in ("success", "partial", "failed"):
        raise StorageError(f"非法 pipeline 结束状态: {status!r}")
    conn = get_db_connection(config)
    try:
        cur = conn.execute(
            """
            UPDATE pipeline_runs
            SET status = ?, records_written = ?, message = ?, finished_at = ?
            WHERE run_id = ?
            """,
            (status, records_written, message, utc_now_iso(), run_id),
        )
        if cur.rowcount == 0:
            raise StorageError(f"未找到指定的 pipeline run_id: {run_id}")
        conn.commit()
    finally:
        conn.close()
