"""ADR-011/016 三层驾驶舱（04_owner_notes/）两段式确认提交、自动历史快照与 Append-Only 推翻日志。

三层作用域（Scope）分离职责：
  - macro  -> 04_owner_notes/_macro/MARKET.md（全市场宏观：利率/流动性、信用环境、风险偏好与全局约束）
  - theme  -> 04_owner_notes/_themes/<Slug>.md（行业/主题中观：行业供需格局、资本开支周期与行业证伪线）
  - ticker -> 04_owner_notes/<TICKER>.md（单标的微观：公司投资逻辑、持有期、挂载的 Theme 敞口与估值锚）
"""

from .common import (
    ALLOWED_ACTION_TYPES,
    ALLOWED_PATCH_MODES,
    ALLOWED_SCOPES,
    OwnerNotesError,
    _extract_existing_linked_themes,
    _extract_existing_risk_traits,
    _extract_section_body,
    _history_dir,
    _proposals_dir,
    _resolve_note_target,
)
from .lifecycle import (
    commit_owner_note_update,
    rollback_owner_note,
)
from .proposals import (
    propose_owner_note_update,
)
from .reader import (
    _find_affected_tickers_for_scope,
    _list_pending_proposals,
    build_theme_notes_summary,
    find_affected_tickers_for_scope,
    read_owner_notes,
)
from .render import (
    _render_macro_note_markdown,
    _render_theme_note_markdown,
    _render_ticker_note_markdown,
)

__all__ = [
    "ALLOWED_ACTION_TYPES",
    "ALLOWED_PATCH_MODES",
    "ALLOWED_SCOPES",
    "OwnerNotesError",
    "_extract_existing_linked_themes",
    "_extract_existing_risk_traits",
    "_extract_section_body",
    "_find_affected_tickers_for_scope",
    "_history_dir",
    "_list_pending_proposals",
    "_proposals_dir",
    "_render_macro_note_markdown",
    "_render_theme_note_markdown",
    "_render_ticker_note_markdown",
    "_resolve_note_target",
    "build_theme_notes_summary",
    "commit_owner_note_update",
    "find_affected_tickers_for_scope",
    "propose_owner_note_update",
    "read_owner_notes",
    "rollback_owner_note",
]
