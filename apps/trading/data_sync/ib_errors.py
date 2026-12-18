"""Capture IB error codes per request from the Nautilus IB client.

Nautilus resolves a failed historical request to an empty list, which makes
"IB has no data for this year" indistinguishable from "IB rejected the request
for pacing". This recorder wraps the client's ``process_error`` coroutine and
keeps the error events raised while a request is in flight, so the sync can
tell the two apart and retry only what should be retried.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class IbErrorKind(str, Enum):
    PACING = "pacing"
    NO_DATA = "no_data"
    NO_PERMISSION = "no_permission"
    NO_SECURITY_DEFINITION = "no_security_definition"
    CONNECTIVITY = "connectivity"
    INVALID_REQUEST = "invalid_request"
    INFO = "info"
    OTHER = "other"


# Informational "data farm connection is OK/broken" style codes.
_INFO_CODES = {2100, 2103, 2104, 2105, 2106, 2107, 2108, 2119, 2137, 2150, 2158, 2168, 2169}
_CONNECTIVITY_CODES = {1100, 10182, 504, 502, 10197}
# 1101/1102: "Connectivity between IB and TWS has been restored". Good news, not a failure.
_RESTORED_CODES = {1101, 1102}


@dataclass(frozen=True)
class IbError:
    req_id: int
    code: int
    message: str

    @property
    def kind(self) -> IbErrorKind:
        return classify(self.code, self.message)


def classify(code: int, message: str) -> IbErrorKind:
    text = (message or "").lower()
    if code in _INFO_CODES or code in _RESTORED_CODES or 2100 <= code < 2200:
        return IbErrorKind.INFO
    if code in _CONNECTIVITY_CODES:
        return IbErrorKind.CONNECTIVITY
    if code == 200:
        return IbErrorKind.NO_SECURITY_DEFINITION
    if code == 321:
        # "Error validating request": the request itself is malformed (for example a
        # duration over 365 days given in days). Sending it again fails the same way.
        return IbErrorKind.INVALID_REQUEST
    if code == 162:
        if "pacing" in text:
            return IbErrorKind.PACING
        if "permission" in text or "not allowed" in text or "subscription" in text or "not subscribed" in text:
            return IbErrorKind.NO_PERMISSION
        if "no data" in text or "returned no data" in text or "no historical data" in text:
            return IbErrorKind.NO_DATA
        if "invalid end time" in text:
            # IB rejects end dates before the contract's first data point: nothing older exists.
            return IbErrorKind.NO_DATA
        if "no head time stamp" in text:
            return IbErrorKind.NO_DATA
        return IbErrorKind.OTHER
    if code == 10314:
        return IbErrorKind.OTHER
    if code == 366:
        # "No historical data query found for ticker id" - stale cancel, harmless.
        return IbErrorKind.INFO
    return IbErrorKind.OTHER


class IbErrorRecorder:
    """Install on a Nautilus ``InteractiveBrokersClient`` to collect error events."""

    def __init__(self, ib_client) -> None:
        self._client = ib_client
        self._events: list[IbError] = []
        self._installed = False

    def install(self) -> bool:
        original = getattr(self._client, "process_error", None)
        if original is None or self._installed:
            return self._installed

        async def wrapped(*, req_id: int, error_code: int, error_string: str, advanced_order_reject_json: str = ""):
            self._events.append(IbError(req_id=req_id, code=int(error_code), message=str(error_string)))
            return await original(
                req_id=req_id,
                error_code=error_code,
                error_string=error_string,
                advanced_order_reject_json=advanced_order_reject_json,
            )

        # Instance attribute shadows the class method; Nautilus calls self.process_error(...)
        self._client.process_error = wrapped
        self._installed = True
        return True

    def drain(self) -> list[IbError]:
        events, self._events = self._events, []
        return [event for event in events if event.kind is not IbErrorKind.INFO]

    def peek(self) -> list[IbError]:
        """Errors recorded so far for the request in flight, without clearing them."""
        return [event for event in self._events if event.kind is not IbErrorKind.INFO]

    def peek_connectivity_lost(self) -> bool:
        return any(event.kind is IbErrorKind.CONNECTIVITY for event in self._events)
