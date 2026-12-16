"""One-JSON-object-per-line logger: data/logs/<job>/<YYYY-MM-DD>.jsonl (+ stdout echo)."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path


class JsonlLogger:
    def __init__(self, job_name: str, log_dir: Path, echo: bool = True) -> None:
        self.job_name = job_name
        self.log_dir = Path(log_dir) / job_name
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.echo = echo
        self.run_id = ""
        self._file = None
        self._current_date: str | None = None

    def _handle(self):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self._current_date:
            if self._file:
                self._file.close()
            self._file = open(self.log_dir / f"{today}.jsonl", "a", encoding="utf-8")
            self._current_date = today
        return self._file

    def log(self, event: str, **fields) -> None:
        entry = {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
            "job": self.job_name,
            "run_id": self.run_id,
            "event": event,
        }
        entry.update({k: v for k, v in fields.items() if v is not None})
        line = json.dumps(entry, default=str)
        handle = self._handle()
        handle.write(line + "\n")
        handle.flush()
        if self.echo:
            print(line, file=sys.stdout, flush=True)

    def close(self) -> None:
        if self._file:
            self._file.close()
            self._file = None
