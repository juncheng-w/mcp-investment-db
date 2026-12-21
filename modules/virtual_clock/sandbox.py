"""L0 physically isolated simulation sandbox runtime (zero LLM, zero 04_owner_notes/ access).

Sandbox sessions live under `<runs_dir>/_sim_sandboxes/<YYYYMMDD_HHMMSS>_<session_id>/`:
  - `raw_vault` & `metrics.sqlite`: read-only references to production data (never mutated!)
  - `curated_kb`: isolated writable copy for synthetic_sim events & replay baselines
  - `clock_state.json`: persisted mode, initial_as_of, current_as_of, step_history, pot_rules
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, validate_ticker
from modules.core_store.manifest import atomic_write_text

from .clock import ResearchClock, format_utc_iso, parse_as_of_utc
from .pit_reader import POT_RULES

_SANDBOX_ROOT_NAME = "_sim_sandboxes"
_SAFE_SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,48}$")


class VirtualSession:
    """Isolated virtual-clock simulation session with step-forward `advance_to()`."""

    def __init__(
        self,
        *,
        prod_config: AppConfig,
        session_id: str,
        sandbox_dir: Path,
        clock: ResearchClock,
        state: dict[str, Any],
    ) -> None:
        self.prod_config = prod_config
        self.session_id = session_id
        self.sandbox_dir = sandbox_dir.resolve()
        self.clock = clock
        self.state = state
        self.state_path = self.sandbox_dir / "clock_state.json"

    @property
    def sandbox_curated_kb_dir(self) -> Path:
        return self.sandbox_dir / "03_curated_kb"

    @property
    def sandbox_runs_dir(self) -> Path:
        return self.sandbox_dir / "runs"

    def build_sandbox_config(
        self,
        *,
        override_dirs: dict[str, Path] | None = None,
    ) -> AppConfig:
        """Return an AppConfig pointing reads to prod raw/metrics (read-only) & writes to sandbox.

        Note: L0 sandbox does NOT inspect or copy private L2 user notes directories; L2 callers
        (such as logic_vcs CLI/tests) may pass explicit `override_dirs` when needed.
        """
        overrides: dict[str, Path] = {
            "curated_kb_dir": self.sandbox_curated_kb_dir,
            "runs_dir": self.sandbox_runs_dir,
        }
        if override_dirs:
            overrides.update(override_dirs)
        return self.prod_config.__class__(**{**self.prod_config.__dict__, **overrides})

    def assert_write_allowed(self, target_path: Path) -> None:
        self.clock.assert_write_target_allowed(target_path, self.prod_config.data_dir)

    def advance_to(self, new_as_of: str, *, note: str | None = None) -> ResearchClock:
        """Step the virtual clock forward to `new_as_of` and persist clock_state.json."""
        prev_iso = format_utc_iso(self.clock.now_utc())
        new_dt = parse_as_of_utc(new_as_of)
        if new_dt < self.clock.now_utc():
            raise ValueError(
                f"VirtualSession.advance_to requires new_as_of >= current_as_of "
                f"({format_utc_iso(new_dt)} < {prev_iso})"
            )
        new_clock = ResearchClock.virtual(new_dt, sandbox_id=self.session_id)
        recorded = format_utc_iso(new_clock.wall_now_utc())
        self.clock = new_clock
        self.state["mode"] = new_clock.mode
        self.state["current_as_of"] = format_utc_iso(new_dt)
        self.state["step_history"].append(
            {
                "from_as_of": prev_iso,
                "to_as_of": format_utc_iso(new_dt),
                "recorded_at": recorded,
                "note": note,
            }
        )
        atomic_write_text(
            self.state_path, json.dumps(self.state, ensure_ascii=False, indent=2) + "\n"
        )
        return self.clock

    def inject_synthetic_event(
        self,
        ticker: str,
        *,
        title: str,
        summary: str = "",
        published_at: str | None = None,
    ) -> Path:
        """Append a synthetic_sim future event strictly inside the sandbox event_inbox.jsonl."""
        norm_t = validate_ticker(ticker)
        target_dir = self.sandbox_curated_kb_dir / norm_t
        self.assert_write_allowed(target_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        inbox = target_dir / "event_inbox.jsonl"
        pub = published_at or format_utc_iso(self.clock.now_utc())
        digest = hashlib.sha256(f"{norm_t}|{pub}|{title.strip()}".encode("utf-8")).hexdigest()[:12]
        rec = {
            "event_id": f"sim_{norm_t.lower()}_{len(self.state['step_history'])}_{digest}",
            "ticker": norm_t,
            "source": "synthetic_sim",
            "title": title.strip(),
            "summary": summary.strip(),
            "published_at": pub,
            "ingested_at": format_utc_iso(self.clock.wall_now_utc()),
            "status": "pending",
            "noise_reason": None,
        }
        existing = inbox.read_text(encoding="utf-8") if inbox.is_file() else ""
        atomic_write_text(inbox, existing + json.dumps(rec, ensure_ascii=False) + "\n")
        return inbox

    def cleanup(self) -> None:
        resolved = self.sandbox_dir.resolve()
        if _SANDBOX_ROOT_NAME not in resolved.parts:
            raise ValueError(
                f"Refusing to remove directory outside {_SANDBOX_ROOT_NAME}: {resolved}"
            )
        if resolved.is_dir():
            shutil.rmtree(resolved)


def create_virtual_session(
    prod_config: AppConfig,
    as_of: str,
    *,
    session_id: str | None = None,
    tickers: list[str] | None = None,
    sandbox_root: Path | None = None,
) -> VirtualSession:
    """Create a physically isolated sandbox session under `<runs_dir>/_sim_sandboxes/`."""
    clk_probe = ResearchClock.live()
    stamp = clk_probe.wall_now_utc().strftime("%Y%m%d_%H%M%S")
    raw_sid = (session_id or f"sim_{stamp}").strip()
    if not _SAFE_SESSION_RE.fullmatch(raw_sid):
        raise ValueError(f"Invalid sandbox session_id: {raw_sid!r}")

    root = (sandbox_root or (prod_config.runs_dir / _SANDBOX_ROOT_NAME)).resolve()
    uniq = uuid.uuid4().hex[:6]
    sandbox_dir = root / f"{stamp}_{raw_sid}_{uniq}"
    clock = ResearchClock.virtual(as_of, sandbox_id=raw_sid)
    clock.assert_write_target_allowed(sandbox_dir, prod_config.data_dir)
    if sandbox_dir.exists():
        raise FileExistsError(f"Sandbox directory already exists: {sandbox_dir}")
    sandbox_dir.mkdir(parents=True, exist_ok=False)
    kb_dst = sandbox_dir / "03_curated_kb"
    kb_dst.mkdir(parents=True, exist_ok=True)
    (sandbox_dir / "runs").mkdir(parents=True, exist_ok=True)

    # Copy tracking policy & per-ticker curated_kb metadata into isolated sandbox copy
    for shared_file in ("tracking_policy.json", "evidence_links.json"):
        src = prod_config.curated_kb_dir / shared_file
        if src.is_file():
            shutil.copy2(src, kb_dst / shared_file)

    if prod_config.curated_kb_dir.is_dir():
        target_set = {validate_ticker(t) for t in tickers} if tickers else None
        for child in sorted(prod_config.curated_kb_dir.iterdir()):
            if not child.is_dir():
                continue
            if target_set is not None and child.name.upper() not in target_set:
                continue
            shutil.copytree(child, kb_dst / child.name, dirs_exist_ok=True)

    as_of_iso = format_utc_iso(clock.now_utc())
    state: dict[str, Any] = {
        "schema_version": "1.0.0",
        "mode": clock.mode,
        "sandbox_id": raw_sid,
        "initial_as_of": as_of_iso,
        "current_as_of": as_of_iso,
        "step_history": [],
        "pot_rules": dict(POT_RULES),
        "isolation": {
            "live_network_blocked": True,
            "production_writes_blocked": True,
            "prod_data_dir": str(prod_config.data_dir.resolve()),
            "sandbox_dir": str(sandbox_dir.resolve()),
        },
    }
    atomic_write_text(
        sandbox_dir / "clock_state.json",
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
    )
    return VirtualSession(
        prod_config=prod_config,
        session_id=raw_sid,
        sandbox_dir=sandbox_dir,
        clock=clock,
        state=state,
    )


def cleanup_old_sandboxes(prod_config: AppConfig, *, keep_latest: int = 5) -> list[str]:
    """Delete older sandbox directories while keeping the most recent `keep_latest` sessions."""
    root = prod_config.runs_dir / _SANDBOX_ROOT_NAME
    if not root.is_dir():
        return []
    dirs = sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True)
    removed: list[str] = []
    for old in dirs[max(0, keep_latest) :]:
        shutil.rmtree(old)
        removed.append(old.name)
    return removed
