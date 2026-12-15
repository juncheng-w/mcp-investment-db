"""配置与环境变量加载模块（零第三方依赖，支持多 LLM 提供商分层路由与严格防密钥泄露）。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(ValueError):
    """配置缺失或格式不合法时抛出的显式异常。"""


_PLACEHOLDER_MARKERS = (
    "your_fmp_api_key_here",
    "your_llm_api_key_here",
    "your_deepseek_api_key_here",
    "your_google_gemini_api_key_here",
    "your_email@example.com",
)

DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEFAULT_GOOGLE_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"


def _parse_dotenv(dotenv_path: Path) -> dict[str, str]:
    """解析本地 .env 文件；不依赖 python-dotenv，避免额外依赖。"""
    values: dict[str, str] = {}
    if not dotenv_path.exists():
        return values

    for line_no, raw_line in enumerate(
        dotenv_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ConfigError(f".env 第 {line_no} 行格式无效（缺少 '='）")
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key:
            raise ConfigError(f".env 第 {line_no} 行键名为空")
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        values[key] = val
    return values


def _is_missing_or_placeholder(value: str | None) -> bool:
    if not value or not value.strip():
        return True
    return any(marker in value for marker in _PLACEHOLDER_MARKERS)


def _mask_secret(value: str | None) -> str:
    """将密钥脱敏，确保日志与控制台输出永不泄露明文。"""
    if not value:
        return "<NOT_SET>"
    if any(marker in value for marker in _PLACEHOLDER_MARKERS):
        return "<PLACEHOLDER>"
    if len(value) <= 6:
        return "***"
    return f"{value[:3]}***{value[-2:]}"


def _resolve_dir(project_root: Path, configured: str) -> Path:
    path = Path(configured)
    if path.is_absolute():
        return path
    return (project_root / path).resolve()


@dataclass(frozen=True)
class LlmEndpoint:
    """解析后的单个层级 LLM 调用目标（含提供商、模型名与独立密钥/URL）。"""

    tier: str
    provider: str
    model: str
    api_key: str = field(repr=False)
    base_url: str


@dataclass(frozen=True)
class AppConfig:
    """全项目统一只读配置对象。"""

    project_root: Path
    contracts_dir: Path
    data_dir: Path
    raw_vault_dir: Path
    metrics_db_dir: Path
    metrics_db_path: Path
    metrics_exports_dir: Path
    curated_kb_dir: Path
    owner_notes_dir: Path
    mandates_dir: Path
    runs_dir: Path

    fmp_api_key: str | None = field(repr=False)
    sec_user_agent: str | None

    # 多提供商密钥与地址
    deepseek_api_key: str | None = field(repr=False)
    deepseek_base_url: str | None
    google_api_key: str | None = field(repr=False)
    google_base_url: str | None
    llm_api_key: str | None = field(repr=False)
    llm_base_url: str | None

    # 运行时 3 级基础模型路由（支持 '<provider>:<model>' 或纯 '<model>'）
    llm_model_fast: str | None
    llm_model_curator: str | None
    llm_model_reasoner: str | None

    # 可选细粒度任务路由（未配置时自动回落：triage/extractor/repair -> fast，auditor -> curator）
    llm_model_triage: str | None = None
    llm_model_extractor: str | None = None
    llm_model_repair: str | None = None
    llm_model_auditor: str | None = None

    def _parse_model_spec(
        self, raw_spec: str | None, tier: str, *, fallback_base: str | None = None
    ) -> tuple[str, str]:
        if not raw_spec or not raw_spec.strip():
            if fallback_base:
                raise ConfigError(
                    f"未配置 {tier} 任务模型且基础层 {fallback_base} 也未配置"
                    f"（请检查 .env 中的 LLM_MODEL_{tier.upper()} 或 LLM_MODEL_{fallback_base.upper()}）"
                )
            raise ConfigError(f"未配置 {tier} 层模型（请检查 .env 中的 LLM_MODEL_{tier.upper()}）")
        spec = raw_spec.strip()
        if ":" in spec:
            provider, model = spec.split(":", 1)
            provider_l = provider.strip().lower()
            model_s = model.strip()
            if provider_l not in ("deepseek", "google", "custom"):
                raise ConfigError(
                    f"未知 LLM 提供商 {provider!r}（仅支持 deepseek / google / custom）: {spec}"
                )
            if not model_s:
                raise ConfigError(f"LLM 模型名称为空: {spec}")
            return provider_l, model_s

        # 兼容未写提供商前缀的写法：根据模型名或已配置的密钥自动推断
        low = spec.lower()
        if low.startswith("gemini"):
            return "google", spec
        if low.startswith("deepseek"):
            return "deepseek", spec
        if not _is_missing_or_placeholder(self.llm_api_key):
            return "custom", spec
        if not _is_missing_or_placeholder(self.deepseek_api_key):
            return "deepseek", spec
        if not _is_missing_or_placeholder(self.google_api_key):
            return "google", spec
        return "custom", spec

    def resolve_llm_tier(self, tier: str) -> LlmEndpoint:
        """
        解析指定层级或细粒度任务角色对应的真实 API 密钥、端点与模型名。
        支持基础 3 层（fast / curator / reasoner）与 4 个可选任务层：
          - triage / extractor / repair：未显式配置时自动回落到 fast
          - auditor：未显式配置时自动回落到 curator
        """
        tier_l = tier.strip().lower()
        spec_map: dict[str, tuple[str | None, str | None]] = {
            "fast": (self.llm_model_fast, None),
            "curator": (self.llm_model_curator, None),
            "reasoner": (self.llm_model_reasoner, None),
            "triage": (self.llm_model_triage or self.llm_model_fast, "fast"),
            "extractor": (self.llm_model_extractor or self.llm_model_fast, "fast"),
            "repair": (self.llm_model_repair or self.llm_model_fast, "fast"),
            "auditor": (self.llm_model_auditor or self.llm_model_curator, "curator"),
        }
        if tier_l not in spec_map:
            raise ConfigError(
                f"未知 LLM 层级: {tier!r}（可选 fast / curator / reasoner / triage / extractor / repair / auditor）"
            )

        raw_spec, fallback_base = spec_map[tier_l]
        provider, model = self._parse_model_spec(raw_spec, tier_l, fallback_base=fallback_base)
        if provider == "deepseek":
            key = self.deepseek_api_key
            base_url = self.deepseek_base_url or DEFAULT_DEEPSEEK_BASE_URL
            key_name = "DEEPSEEK_API_KEY"
        elif provider == "google":
            key = self.google_api_key
            base_url = self.google_base_url or DEFAULT_GOOGLE_BASE_URL
            key_name = "GOOGLE_API_KEY"
        else:
            key = self.llm_api_key
            base_url = self.llm_base_url
            key_name = "LLM_API_KEY"

        if _is_missing_or_placeholder(key):
            raise ConfigError(
                f"层级 {tier_l!r} 路由到 {provider}:{model}，但缺少有效 {key_name}（请检查 .env）"
            )
        if not base_url or not base_url.strip():
            raise ConfigError(f"层级 {tier_l!r} 缺少有效 Base URL（provider={provider}）")

        assert key is not None
        return LlmEndpoint(
            tier=tier_l,
            provider=provider,
            model=model,
            api_key=key,
            base_url=base_url.rstrip("/"),
        )

    def require_credentials(self, names: list[str]) -> None:
        """供需要联网的下游模块在启动前显式校验所需密钥，禁止静默失败。"""
        tier_aliases = {
            "LLM_FAST": "fast",
            "LLM_CURATOR": "curator",
            "LLM_REASONER": "reasoner",
            "LLM_TRIAGE": "triage",
            "LLM_EXTRACTOR": "extractor",
            "LLM_REPAIR": "repair",
            "LLM_AUDITOR": "auditor",
        }
        mapping = {
            "FMP_API_KEY": self.fmp_api_key,
            "SEC_USER_AGENT": self.sec_user_agent,
            "DEEPSEEK_API_KEY": self.deepseek_api_key,
            "DEEPSEEK_BASE_URL": self.deepseek_base_url,
            "GOOGLE_API_KEY": self.google_api_key,
            "GOOGLE_BASE_URL": self.google_base_url,
            "LLM_API_KEY": self.llm_api_key,
            "LLM_BASE_URL": self.llm_base_url,
            "LLM_MODEL_FAST": self.llm_model_fast,
            "LLM_MODEL_CURATOR": self.llm_model_curator,
            "LLM_MODEL_REASONER": self.llm_model_reasoner,
            "LLM_MODEL_TRIAGE": self.llm_model_triage,
            "LLM_MODEL_EXTRACTOR": self.llm_model_extractor,
            "LLM_MODEL_REPAIR": self.llm_model_repair,
            "LLM_MODEL_AUDITOR": self.llm_model_auditor,
        }
        missing: list[str] = []
        for name in names:
            if name in tier_aliases:
                # 触发按层级的完整密钥+URL校验
                self.resolve_llm_tier(tier_aliases[name])
                continue
            if name not in mapping:
                raise ConfigError(f"未知配置项: {name}")
            if _is_missing_or_placeholder(mapping[name]):
                missing.append(name)
        if missing:
            raise ConfigError(
                f"缺少有效配置项（请检查 .env 或环境变量）: {', '.join(missing)}"
            )

    def safe_summary(self) -> dict[str, str]:
        """返回可安全打印到终端或日志的配置摘要（密钥已脱敏）。"""
        return {
            "project_root": str(self.project_root),
            "data_dir": str(self.data_dir),
            "metrics_db_path": str(self.metrics_db_path),
            "runs_dir": str(self.runs_dir),
            "SEC_USER_AGENT": self.sec_user_agent or "<NOT_SET>",
            "FMP_API_KEY": _mask_secret(self.fmp_api_key),
            "DEEPSEEK_API_KEY": _mask_secret(self.deepseek_api_key),
            "DEEPSEEK_BASE_URL": self.deepseek_base_url or "<NOT_SET>",
            "GOOGLE_API_KEY": _mask_secret(self.google_api_key),
            "GOOGLE_BASE_URL": self.google_base_url or "<NOT_SET>",
            "LLM_API_KEY": _mask_secret(self.llm_api_key),
            "LLM_BASE_URL": self.llm_base_url or "<NOT_SET>",
            "LLM_MODEL_FAST": self.llm_model_fast or "<NOT_SET>",
            "LLM_MODEL_CURATOR": self.llm_model_curator or "<NOT_SET>",
            "LLM_MODEL_REASONER": self.llm_model_reasoner or "<NOT_SET>",
            "LLM_MODEL_TRIAGE": self.llm_model_triage
            or f"<fallback:fast={self.llm_model_fast or '<NOT_SET>'}>",
            "LLM_MODEL_EXTRACTOR": self.llm_model_extractor
            or f"<fallback:fast={self.llm_model_fast or '<NOT_SET>'}>",
            "LLM_MODEL_REPAIR": self.llm_model_repair
            or f"<fallback:fast={self.llm_model_fast or '<NOT_SET>'}>",
            "LLM_MODEL_AUDITOR": self.llm_model_auditor
            or f"<fallback:curator={self.llm_model_curator or '<NOT_SET>'}>",
        }


def load_config(
    project_root: str | Path | None = None,
    env_file: str | Path | None = None,
) -> AppConfig:
    """加载项目配置：系统环境变量优先级高于本地 .env 文件。"""
    if project_root is None:
        root = Path(__file__).resolve().parents[2]
    else:
        root = Path(project_root).resolve()

    dotenv_path = Path(env_file).resolve() if env_file is not None else root / ".env"
    dotenv_values = _parse_dotenv(dotenv_path)

    def get_val(key: str, default: str | None = None) -> str | None:
        if key in os.environ and os.environ[key].strip() != "":
            return os.environ[key].strip()
        val = dotenv_values.get(key)
        if val is not None and val.strip() != "":
            return val.strip()
        return default

    data_dir = _resolve_dir(root, get_val("DATA_DIR", "data") or "data")
    runs_dir = _resolve_dir(root, get_val("RUNS_DIR", "runs") or "runs")
    contracts_dir = root / "contracts"

    legacy_llm_key = get_val("LLM_API_KEY")
    legacy_llm_url = get_val("LLM_BASE_URL")

    # 若未单独配置 DEEPSEEK_API_KEY，但旧配置里填了 DeepSeek URL，则自动兼容继承
    deepseek_key = get_val("DEEPSEEK_API_KEY")
    if deepseek_key is None and legacy_llm_url and "deepseek" in legacy_llm_url.lower():
        deepseek_key = legacy_llm_key

    google_key = get_val("GOOGLE_API_KEY")
    if google_key is None and legacy_llm_url and "generativelanguage.googleapis.com" in legacy_llm_url.lower():
        google_key = legacy_llm_key

    legacy_model = get_val("LLM_MODEL")
    model_fast = get_val("LLM_MODEL_FAST", legacy_model)
    model_curator = get_val("LLM_MODEL_CURATOR", legacy_model)
    model_reasoner = get_val("LLM_MODEL_REASONER", legacy_model)
    model_triage = get_val("LLM_MODEL_TRIAGE")
    model_extractor = get_val("LLM_MODEL_EXTRACTOR")
    model_repair = get_val("LLM_MODEL_REPAIR")
    model_auditor = get_val("LLM_MODEL_AUDITOR")

    return AppConfig(
        project_root=root,
        contracts_dir=contracts_dir,
        data_dir=data_dir,
        raw_vault_dir=data_dir / "01_raw_vault",
        metrics_db_dir=data_dir / "02_metrics_db",
        metrics_db_path=data_dir / "02_metrics_db" / "metrics.sqlite",
        metrics_exports_dir=data_dir / "02_metrics_db" / "exports",
        curated_kb_dir=data_dir / "03_curated_kb",
        owner_notes_dir=data_dir / "04_owner_notes",
        mandates_dir=data_dir / "04_owner_notes" / "mandates",
        runs_dir=runs_dir,
        fmp_api_key=get_val("FMP_API_KEY"),
        sec_user_agent=get_val("SEC_USER_AGENT"),
        deepseek_api_key=deepseek_key,
        deepseek_base_url=get_val("DEEPSEEK_BASE_URL", DEFAULT_DEEPSEEK_BASE_URL),
        google_api_key=google_key,
        google_base_url=get_val("GOOGLE_BASE_URL", DEFAULT_GOOGLE_BASE_URL),
        llm_api_key=legacy_llm_key,
        llm_base_url=legacy_llm_url,
        llm_model_fast=model_fast,
        llm_model_curator=model_curator,
        llm_model_reasoner=model_reasoner,
        llm_model_triage=model_triage,
        llm_model_extractor=model_extractor,
        llm_model_repair=model_repair,
        llm_model_auditor=model_auditor,
    )


parse_dotenv = _parse_dotenv
