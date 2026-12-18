"""Small JSON sync-state file kept next to the catalog.

The catalog itself is the source of truth for which bars exist. This file only
remembers what the catalog cannot: that a symbol's history is exhausted (IB has
nothing older), that IB does not know a symbol, and when the last runs happened.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


@dataclass
class InstrumentState:
    history_complete: bool = False
    earliest_year_checked: int | None = None
    head_timestamp: str | None = None  # earliest date IB has data for (reqHeadTimeStamp)
    consecutive_empty_years: int = 0
    unresolved: bool = False
    unresolved_reason: str | None = None
    last_error: str | None = None
    last_backfill_utc: str | None = None
    last_daily_utc: str | None = None
    # Latest overlap-check failure (stored bars differ from IB's re-sent bars).
    overlap_mismatch: str | None = None
    overlap_mismatch_utc: str | None = None
    # Trading days IB was re-asked for and still did not send (not re-asked each run).
    ib_missing_days: list[str] = field(default_factory=list)
    gaps_checked_utc: str | None = None
    # Days filled from Yahoo (details in supplemental_bars.csv), and days left blank with the reason.
    yahoo_filled_days: list[str] = field(default_factory=list)
    blank_days: dict[str, str] = field(default_factory=dict)


@dataclass
class RunState:
    last_run_utc: str | None = None
    last_success_utc: str | None = None
    last_status: str | None = None
    last_summary: dict = field(default_factory=dict)


@dataclass
class SyncState:
    instruments: dict[str, InstrumentState] = field(default_factory=dict)
    runs: dict[str, RunState] = field(default_factory=dict)

    def instrument(self, instrument_id: str) -> InstrumentState:
        return self.instruments.setdefault(instrument_id, InstrumentState())

    def run(self, mode: str) -> RunState:
        return self.runs.setdefault(mode, RunState())

    def mark_run_started(self, mode: str) -> None:
        run = self.run(mode)
        run.last_run_utc = utc_now_iso()
        run.last_status = "running"

    def mark_run_finished(self, mode: str, ok: bool, summary: dict) -> None:
        run = self.run(mode)
        run.last_status = "success" if ok else "failed"
        run.last_summary = summary
        if ok:
            run.last_success_utc = utc_now_iso()


# On Windows a file cannot be replaced while another process has it open, and the
# dashboard's data health widget reads sync_state.json. Retry briefly instead of failing.
REPLACE_ATTEMPTS = 40
REPLACE_WAIT_SECONDS = 0.25


def _replace_with_retry(src: str, dst) -> None:
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(REPLACE_WAIT_SECONDS)


class SyncStateStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def load(self) -> SyncState:
        if not self.path.exists():
            return SyncState()
        raw = json.loads(self.path.read_text(encoding="utf-8") or "{}")
        instruments = {
            key: InstrumentState(**{k: v for k, v in value.items() if k in InstrumentState.__dataclass_fields__})
            for key, value in (raw.get("instruments") or {}).items()
        }
        runs = {
            key: RunState(**{k: v for k, v in value.items() if k in RunState.__dataclass_fields__})
            for key, value in (raw.get("runs") or {}).items()
        }
        return SyncState(instruments=instruments, runs=runs)

    def save(self, state: SyncState) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "instruments": {key: asdict(value) for key, value in sorted(state.instruments.items())},
            "runs": {key: asdict(value) for key, value in state.runs.items()},
            "updated_utc": utc_now_iso(),
        }
        fd, tmp_name = tempfile.mkstemp(dir=self.path.parent, prefix=".sync_state-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2, sort_keys=False)
            _replace_with_retry(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
