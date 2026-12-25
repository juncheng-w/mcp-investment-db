"""Shared L2 pipeline registry, runner, and report-review aggregator."""

from .history import build_pipelines_overview, load_pipeline_report_preview
from .registry import (
    PIPELINE_BY_ID,
    PIPELINE_SPECS,
    PipelineError,
    PipelineNotFoundError,
    PipelineSpec,
    get_pipeline_spec,
    infer_pipeline_spec_from_report_id,
    list_pipeline_specs,
    spec_to_dict,
)
from .runner import apply_pipeline_report, run_pipeline, safe_report_dir
from .scheduler import (
    build_schedule_overview,
    cancel_task,
    enqueue_task,
    pause_task,
    prioritize_task,
    reschedule_task,
    resume_task,
    seed_default_templates,
    set_template_enabled,
)
from .scheduler_tick import run_scheduler_tick

__all__ = [
    "PIPELINE_BY_ID",
    "PIPELINE_SPECS",
    "PipelineError",
    "PipelineNotFoundError",
    "PipelineSpec",
    "apply_pipeline_report",
    "build_pipelines_overview",
    "build_schedule_overview",
    "cancel_task",
    "enqueue_task",
    "get_pipeline_spec",
    "infer_pipeline_spec_from_report_id",
    "list_pipeline_specs",
    "load_pipeline_report_preview",
    "pause_task",
    "prioritize_task",
    "reschedule_task",
    "resume_task",
    "run_pipeline",
    "run_scheduler_tick",
    "safe_report_dir",
    "seed_default_templates",
    "set_template_enabled",
    "spec_to_dict",
]
