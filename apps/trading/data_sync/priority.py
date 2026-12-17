"""
Widgets go first: the sync holds its next IB request while a widget is asking IB for prices.

The widget backend (apps/api/app/lib/live_prices.py) writes PRIORITY_FILE into the catalog
folder before it asks IB Gateway for live prices and deletes it afterwards. The file holds the
unix time at which it expires, so a backend that crashed mid-request cannot block the sync:
the sync waits while the file exists and has not expired, and never longer than MAX_WAIT_SECONDS.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

PRIORITY_FILE = ".widget_priority"     # same name as apps/api/app/lib/live_prices.py
MAX_WAIT_SECONDS = 60.0
POLL_SECONDS = 0.5


def widget_request_active(catalog_path: str | Path, now: float | None = None) -> bool:
    marker = Path(catalog_path) / PRIORITY_FILE
    try:
        expires = float(marker.read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError):
        return False
    return expires > (time.time() if now is None else now)


async def yield_to_widgets(catalog_path: str | Path, max_wait: float = MAX_WAIT_SECONDS) -> float:
    """Wait while a widget request is running. Returns the seconds waited (0.0 when none was)."""
    started = time.monotonic()
    while widget_request_active(catalog_path) and time.monotonic() - started < max_wait:
        await asyncio.sleep(POLL_SECONDS)
    return time.monotonic() - started
