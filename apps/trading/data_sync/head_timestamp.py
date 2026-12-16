"""IB's "head timestamp": the earliest date IB has data for a contract.

IB's standard call for this is ``reqHeadTimeStamp``. NautilusTrader 1.220 does
not expose it: its EWrapper receives the answer (``headTimestamp``) but only
logs it. This module hooks that one callback on the Nautilus client instance
and sends the request through the same EClient Nautilus uses, so pacing and
the connection stay Nautilus's.
"""
from __future__ import annotations

import asyncio
import itertools

import pandas as pd

# Request ids well above the ones Nautilus hands out, so answers never collide.
_REQ_IDS = itertools.count(9_000_000)


def parse_head_timestamp(raw: str) -> pd.Timestamp | None:
    """IB answers either epoch seconds (formatDate=2) or 'YYYYMMDD[-| ]HH:MM:SS'."""
    text = (raw or "").strip()
    if not text:
        return None
    if text.isdigit() and len(text) > 8:
        return pd.Timestamp(int(text), unit="s", tz="UTC")
    try:
        return pd.Timestamp(text.replace("-", " ")[:17]).tz_localize("UTC")
    except (ValueError, TypeError):
        return None


class HeadTimestampRequester:
    """Install once per connected Nautilus ``InteractiveBrokersClient``."""

    def __init__(self, ib_client) -> None:
        self._client = ib_client
        self._pending: dict[int, asyncio.Future] = {}
        self._installed = False

    def install(self) -> bool:
        eclient = getattr(self._client, "_eclient", None)
        wrapper = getattr(eclient, "wrapper", None)
        if wrapper is None:
            return False
        original = wrapper.headTimestamp

        def on_head_timestamp(reqId: int, headTimestamp: str) -> None:  # noqa: N803 (IB names)
            future = self._pending.get(reqId)
            if future is not None and not future.done():
                future.get_loop().call_soon_threadsafe(_set_result, future, headTimestamp)
            original(reqId, headTimestamp)

        wrapper.headTimestamp = on_head_timestamp
        self._installed = True
        return True

    async def request(self, contract, use_rth: bool, timeout: float, what_to_show: str = "TRADES") -> tuple[int, str | None]:
        """Send reqHeadTimeStamp; return (req_id, raw answer or None on timeout/error)."""
        if not self._installed:
            return -1, None
        req_id = next(_REQ_IDS)
        future = asyncio.get_running_loop().create_future()
        self._pending[req_id] = future
        try:
            self._client._eclient.reqHeadTimeStamp(req_id, contract, what_to_show, int(bool(use_rth)), 2)
            return req_id, await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            return req_id, None
        finally:
            self._pending.pop(req_id, None)
            try:
                self._client._eclient.cancelHeadTimeStamp(req_id)
            except Exception:  # noqa: BLE001 - cancelling a finished request is harmless
                pass


def _set_result(future: asyncio.Future, value: str) -> None:
    if not future.done():
        future.set_result(value)
