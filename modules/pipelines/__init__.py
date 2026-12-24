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

__all__ = [
    "PIPELINE_BY_ID",
    "PIPELINE_SPECS",
    "PipelineError",
    "PipelineNotFoundError",
    "PipelineSpec",
    "apply_pipeline_report",
    "build_pipelines_overview",
    "get_pipeline_spec",
    "infer_pipeline_spec_from_report_id",
    "list_pipeline_specs",
    "load_pipeline_report_preview",
    "run_pipeline",
    "safe_report_dir",
    "spec_to_dict",
]
