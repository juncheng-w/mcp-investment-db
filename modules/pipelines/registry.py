"""Declarative registry for packaged data-processing pipelines (L2 shared SSOT)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


class PipelineError(RuntimeError):
    """Base error for invalid pipeline IDs, params, or execution states."""


class PipelineNotFoundError(PipelineError):
    """Raised when a pipeline_id or report_id does not exist."""


@dataclass(frozen=True)
class PipelineSpec:
    """Declarative metadata shared by systemd daily_patrol, CLI, and web_console UI."""

    id: str
    name: str
    subtitle: str
    layer: str  # "combo" | "L0" | "L1" | "L2"
    privacy_scope: str  # "none" | "public" | "private"
    cost_badge: str
    write_policy: str  # "auto" | "dry_run_then_apply"
    schedule_label: str
    supports_apply: bool
    report_prefix: str
    options_schema: tuple[dict[str, Any], ...] = ()
    steps_label: tuple[str, ...] = ()


PIPELINE_SPECS: tuple[PipelineSpec, ...] = (
    PipelineSpec(
        id="daily_patrol",
        name="每日总巡检",
        subtitle="串行执行宏观同步、个股财报/行情/RSS 巡检与事件→规则灯号自动桥接。",
        layer="combo",
        privacy_scope="private",
        cost_badge="低 (DeepSeek)",
        write_policy="auto",
        schedule_label="每日 06:30 自动",
        supports_apply=False,
        report_prefix="daily_patrol_",
        options_schema=(
            {"key": "refresh_sec", "label": "增量刷新 SEC 公告/Form 4", "type": "bool", "default": True},
            {"key": "include_eia", "label": "强制尝试直连 EIA（服务器通常 403）", "type": "bool", "default": False},
            {"key": "with_ai", "label": "启用 AI 撞针与桥接", "type": "bool", "default": True},
            {"key": "include_intel", "label": "同步公共非标情报与滚动评级 (intel_daily)", "type": "bool", "default": True},
        ),
        steps_label=("macro_sync", "tracking_cycle", "event_bridge (自动应用)", "intel_daily"),
    ),
    PipelineSpec(
        id="macro_sync",
        name="宏观 / 信用 / 指数同步",
        subtitle="拉取 FRED / Treasury / Yahoo 免月费指标并重算衍生序列；EIA SPR 默认读取 Win11 推送库存。",
        layer="L0",
        privacy_scope="none",
        cost_badge="0 元",
        write_policy="auto",
        schedule_label="随每日总巡检",
        supports_apply=False,
        report_prefix="macro_sync_",
        options_schema=(
            {"key": "include_eia", "label": "强制尝试直连 EIA（否则保留外部推送源）", "type": "bool", "default": False},
        ),
    ),
    PipelineSpec(
        id="tracking_cycle",
        name="个股财报 / 行情 / RSS 巡检",
        subtitle="增量刷新 SEC 公告、行情、Yahoo RSS，完成 0-Token 滤噪 Diff 与轻量撞针复核。",
        layer="L1",
        privacy_scope="public",
        cost_badge="极低 (DeepSeek)",
        write_policy="auto",
        schedule_label="随每日总巡检",
        supports_apply=False,
        report_prefix="tracking_cycle_",
        options_schema=(
            {"key": "refresh_sec", "label": "增量刷新 SEC 公告/Form 4", "type": "bool", "default": True},
            {"key": "with_ai", "label": "启用 AI 撞针", "type": "bool", "default": True},
            {"key": "tickers", "label": "限定标的（逗号分隔，留空全量）", "type": "tickers", "default": ""},
        ),
    ),
    PipelineSpec(
        id="event_bridge",
        name="事件 → 规则灯号桥接",
        subtitle="扫描事件收件箱并与 active event_watch 规则匹配；手动默认先审阅再应用。",
        layer="L2",
        privacy_scope="private",
        cost_badge="极低 (DeepSeek)",
        write_policy="dry_run_then_apply",
        schedule_label="随每日总巡检(自动应用)",
        supports_apply=True,
        report_prefix="event_bridge_",
        options_schema=(
            {"key": "auto_apply", "label": "扫描后直接自动应用", "type": "bool", "default": False},
            {"key": "use_ai", "label": "启用 AI 语义桥接", "type": "bool", "default": True},
            {"key": "tickers", "label": "限定标的（逗号分隔，留空全量）", "type": "tickers", "default": ""},
        ),
    ),
    PipelineSpec(
        id="filing_backfill",
        name="本地 SEC 附注回填",
        subtitle="从本地 01_raw_vault 切片抽取 filing_fact 数值与原文锚点，门禁通过后一键 0-LLM 回填。",
        layer="L2",
        privacy_scope="private",
        cost_badge="极低 (DeepSeek)",
        write_policy="dry_run_then_apply",
        schedule_label="按需手动",
        supports_apply=True,
        report_prefix="filing_backfill_",
        options_schema=(
            {"key": "include_existing", "label": "重扫已有观测值的规则", "type": "bool", "default": False},
            {"key": "include_forecasts", "label": "包含前瞻预测类规则", "type": "bool", "default": False},
            {"key": "tickers", "label": "限定标的（逗号分隔，留空全量）", "type": "tickers", "default": ""},
        ),
    ),
    PipelineSpec(
        id="drift_review",
        name="上游漂移边分诊与对齐",
        subtitle="核查因上游笔记更新导致的漂移依赖边，仅允许对全部判定 NO_IMPACT 的目标一键对齐指针。",
        layer="L2",
        privacy_scope="private",
        cost_badge="极低 (DeepSeek)",
        write_policy="dry_run_then_apply",
        schedule_label="按需手动",
        supports_apply=True,
        report_prefix="drift_check_",
        options_schema=(
            {"key": "use_ai", "label": "启用 AI 分诊", "type": "bool", "default": True},
        ),
    ),
    PipelineSpec(
        id="intel_daily",
        name="公共非标情报日更",
        subtitle="增量采集 HN/科技媒体/联邦法规/Form D/OpenAlex 并更新 30 天评级与滚动动量（L1 盲审隔离）。",
        layer="L1",
        privacy_scope="public",
        cost_badge="极低 (DeepSeek)",
        write_policy="auto",
        schedule_label="随每日总巡检",
        supports_apply=False,
        report_prefix="intel_daily_",
        options_schema=(
            {"key": "with_ai", "label": "启用 AI 原子事实抽取", "type": "bool", "default": True},
            {"key": "include_sec_form_d", "label": "包含 SEC Form D 大额备案", "type": "bool", "default": True},
            {"key": "include_openalex", "label": "包含 OpenAlex 企业前沿论文", "type": "bool", "default": True},
        ),
    ),
    PipelineSpec(
        id="cycle_eval_8cp",
        name="V3.3 8 检查点双轨盲测",
        subtitle="在隔离 _cycle_lab 上运行原名 + 全匿名双轨 4 跳因果推演评估（仅用公开数据，零生产污染）。",
        layer="L1",
        privacy_scope="public",
        cost_badge="极低 (Public Free)",
        write_policy="auto",
        schedule_label="按需 / 时间表",
        supports_apply=False,
        report_prefix="cycle_eval_",
        options_schema=(
            {"key": "with_ai", "label": "启用 L1 公开路由 AI 综合器", "type": "bool", "default": True},
            {"key": "independent_blind", "label": "无基线锚定独立盲测（剥离确定性档位与分数）", "type": "bool", "default": False},
        ),
    ),
    PipelineSpec(
        id="live_cards_refresh",
        name="活卡片刷新与骨牌撞击",
        subtitle="确定性刷新全部活跃 Live Cards 指标/信号灯/日历，并可选启用私有路由骨牌语义撞击。",
        layer="L2",
        privacy_scope="private",
        cost_badge="0 / 低 (Private)",
        write_policy="dry_run_then_apply",
        schedule_label="按需 / 时间表",
        supports_apply=True,
        report_prefix="live_cards_refresh_",
        options_schema=(
            {"key": "with_ai", "label": "启用私有路由 AI 骨牌撞击", "type": "bool", "default": False},
        ),
    ),
)

PIPELINE_BY_ID: dict[str, PipelineSpec] = {spec.id: spec for spec in PIPELINE_SPECS}


def list_pipeline_specs() -> list[PipelineSpec]:
    return list(PIPELINE_SPECS)


def get_pipeline_spec(pipeline_id: str) -> PipelineSpec:
    spec = PIPELINE_BY_ID.get(str(pipeline_id or "").strip())
    if spec is None:
        raise PipelineNotFoundError(f"Unknown pipeline_id: {pipeline_id!r}")
    return spec


def infer_pipeline_spec_from_report_id(report_id: str) -> PipelineSpec:
    rid = str(report_id or "").strip()
    for spec in PIPELINE_SPECS:
        if rid.startswith(spec.report_prefix):
            return spec
    raise PipelineNotFoundError(f"Unrecognized report_id prefix: {report_id!r}")


def spec_to_dict(spec: PipelineSpec) -> dict[str, Any]:
    data = asdict(spec)
    data["options_schema"] = [dict(opt) for opt in spec.options_schema]
    data["steps_label"] = list(spec.steps_label)
    return data
