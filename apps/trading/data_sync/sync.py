"""Backfill and daily incremental sync: IBKR TWS -> Nautilus ParquetDataCatalog.

Both modes use NautilusTrader's ``HistoricInteractiveBrokersClient``; nothing
here talks to the IB socket directly. Pacing is handled by sequential requests,
a configurable delay between requests, and backoff on IB pacing violations.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from zoneinfo import ZoneInfo

import pandas as pd
from nautilus_trader.model.data import Bar
from nautilus_trader.model.instruments import Instrument

from . import trading_calendar
from .catalog_store import CatalogStore
from .config import SyncConfig
from .head_timestamp import HeadTimestampRequester, parse_head_timestamp
from .ib_errors import IbErrorKind, IbErrorRecorder
from .jsonl_logger import JsonlLogger
from .priority import yield_to_widgets
from .state import SyncState, SyncStateStore, utc_now_iso
from .universe import UniverseInstrument
from .yahoo_fallback import SupplementalLog, build_fill_bars, fetch_yahoo, yahoo_ticker


class SyncError(RuntimeError):
    """Unrecoverable sync failure (connection lost, TWS unreachable)."""


class RequestTimedOut(SyncError):
    """IB never answered one request, even after retries. Other windows may still work."""


class RequestRejected(SyncError):
    """IB rejected the request as invalid (error 321). Retrying cannot help."""


class InstrumentUnavailable(RuntimeError):
    """IB cannot serve this instrument (unknown contract or no permissions)."""


# Longest span one gap-repair request may cover. IB rejects durations over 365 days
# given in days; repair requests add 3 days of margin, so clusters stop at 362.
MAX_REPAIR_SPAN_DAYS = 362
# When a one-year history window gets no answer, it is asked again in this many pieces.
QUARTER_PIECES = 4
QUARTER_DAYS = 92
# After IB Gateway loses its link to IBKR (error 1100) or the socket drops, keep trying to
# reconnect for this long before giving up. The gateway usually recovers within seconds.
RECONNECT_WAIT_SECONDS = 300
RECONNECT_POLL_SECONDS = 15
# Reconnects allowed for one stock before the run gives up (stops a flapping link looping).
RECONNECTS_PER_INSTRUMENT = 2


# Nautilus' logging can be set up only once per process: a second
# HistoricInteractiveBrokersClient (as a reconnect makes) calls init_logging again and the
# Rust core aborts the whole process ("attempted to set a logger after the logging system
# was already initialized"). Keep the first guard and hand it back to later clients.
_NAUTILUS_LOG_GUARD = None


def _new_historic_client(client_cls, **kwargs):
    global _NAUTILUS_LOG_GUARD
    import nautilus_trader.adapters.interactive_brokers.historical.client as hc

    if _NAUTILUS_LOG_GUARD is None:
        client = client_cls(**kwargs)
        _NAUTILUS_LOG_GUARD = getattr(client, "_log_guard", None)
        return client
    original = hc.init_logging
    hc.init_logging = lambda *args, **kw: _NAUTILUS_LOG_GUARD
    try:
        return client_cls(**kwargs)
    finally:
        hc.init_logging = original


def _is_connection_loss(exc: Exception) -> bool:
    text = str(exc)
    return "Connection" in text or "connect" in text.lower()


@dataclass
class RunSummary:
    mode: str
    started_utc: str = field(default_factory=utc_now_iso)
    instruments_total: int = 0
    instruments_ok: int = 0
    instruments_failed: int = 0
    instruments_skipped: int = 0
    instruments_unresolved: int = 0
    topped_up: int = 0
    history_walks: int = 0
    requests: int = 0
    bars_fetched: int = 0
    bars_written: int = 0
    overlap_checked_bars: int = 0
    overlap_mismatches: int = 0
    gap_days_found: int = 0
    gap_days_filled: int = 0
    yahoo_days_filled: int = 0
    blank_days: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        data = self.__dict__.copy()
        data["errors"] = data["errors"][:20]
        return data


SESSION_TZ = ZoneInfo("America/New_York")
# A US daily bar is final once the session is over; IB settles it shortly after 16:00 ET.
SESSION_FINAL_HOUR = 17


def last_final_session_date(now_utc: pd.Timestamp) -> "datetime.date":
    """Latest session date whose daily bar is complete (US market hours)."""
    now_local = pd.Timestamp(now_utc).tz_convert(SESSION_TZ)
    if now_local.hour >= SESSION_FINAL_HOUR:
        return now_local.date()
    return (now_local - pd.Timedelta(days=1)).date()


def drop_unfinished_bars(bars: list[Bar], now_utc: pd.Timestamp) -> list[Bar]:
    """Remove the still-forming bar of a session that has not closed yet."""
    cutoff = last_final_session_date(now_utc)
    return [bar for bar in bars if pd.Timestamp(bar.ts_event, tz="UTC").date() <= cutoff]


def compare_overlap(
    fetched: list[Bar],
    stored: dict[int, Bar],
    price_tolerance: float,
    volume_tolerance_pct: float,
) -> tuple[int, list[str]]:
    """Compare re-fetched bars with stored bars of the same day.

    Returns (number of days compared, list of human-readable differences).
    Prices must agree within ``price_tolerance``; volume within ``volume_tolerance_pct`` percent.
    """
    compared = 0
    problems: list[str] = []
    for bar in fetched:
        old = stored.get(bar.ts_init)
        if old is None:
            continue
        compared += 1
        day = pd.Timestamp(bar.ts_event, tz="UTC").date().isoformat()
        diffs = []
        for field_name in ("open", "high", "low", "close"):
            new_v = getattr(bar, field_name).as_double()
            old_v = getattr(old, field_name).as_double()
            if abs(new_v - old_v) > price_tolerance:
                diffs.append(f"{field_name} stored={old_v} ib={new_v}")
        new_vol = bar.volume.as_double()
        old_vol = old.volume.as_double()
        base = max(abs(old_vol), 1.0)
        if abs(new_vol - old_vol) / base * 100.0 > volume_tolerance_pct:
            diffs.append(f"volume stored={old_vol:.0f} ib={new_vol:.0f}")
        if diffs:
            problems.append(f"{day}: " + ", ".join(diffs))
    return compared, problems


def _naive_utc(ts: pd.Timestamp) -> datetime:
    """Nautilus's request_bars wants a tz-naive datetime plus tz_name='UTC'."""
    ts = pd.Timestamp(ts)
    if ts.tzinfo is not None:
        ts = ts.tz_convert("UTC").tz_localize(None)
    return ts.to_pydatetime()


class NautilusIbSync:
    def __init__(
        self,
        config: SyncConfig,
        store: CatalogStore,
        state_store: SyncStateStore,
        logger: JsonlLogger,
        dry_run: bool = False,
    ) -> None:
        self.cfg = config
        self.store = store
        self.state_store = state_store
        self.state: SyncState = state_store.load()
        self.log = logger
        self.dry_run = dry_run
        self._client = None
        self._recorder: IbErrorRecorder | None = None
        self._head: HeadTimestampRequester | None = None
        self._resolved: dict[str, Instrument] = {}
        # Swappable for tests: (ticker, start, end) -> frame indexed by date.
        self.yahoo_fetcher = fetch_yahoo
        self.supplemental = SupplementalLog(store.path / "supplemental_bars.csv")

    # ------------------------------------------------------------ lifecycle

    async def connect(self) -> None:
        # Imported lazily so `status` and tests do not need the IB extra loaded.
        from ibapi.common import MarketDataTypeEnum
        from nautilus_trader.adapters.interactive_brokers.historical.client import (
            HistoricInteractiveBrokersClient,
        )

        tws = self.cfg.tws
        self.log.log("connecting", host=tws.host, port=tws.port, client_id=tws.client_id)
        self._client = _new_historic_client(
            HistoricInteractiveBrokersClient,
            host=tws.host,
            port=tws.port,
            client_id=tws.client_id,
            market_data_type=getattr(MarketDataTypeEnum, tws.market_data_type),
            log_level=tws.nautilus_log_level,
        )
        self._recorder = IbErrorRecorder(self._client._client)
        self._recorder.install()
        self._head = HeadTimestampRequester(self._client._client)
        if not self._head.install():
            self._head = None
        try:
            await asyncio.wait_for(self._client.connect(), timeout=tws.connect_timeout_seconds)
        except (asyncio.TimeoutError, TimeoutError) as exc:
            await self.close()
            raise SyncError(
                f"Could not connect to TWS at {tws.host}:{tws.port} within "
                f"{tws.connect_timeout_seconds:.0f}s. Is TWS running, logged in, with "
                f"'Enable ActiveX and Socket Clients' on and 127.0.0.1 trusted?"
            ) from exc
        self.log.log("connected", host=tws.host, port=tws.port)

    async def _backfill_with_reconnect(self, item: UniverseInstrument, now: pd.Timestamp, force: bool) -> None:
        """Back-fill one stock; if the IB connection drops, wait for it and try the stock again."""
        reconnects = 0
        while True:
            try:
                await self._backfill_instrument(item, now, force)
                return
            except SyncError as exc:
                if not _is_connection_loss(exc) or reconnects >= RECONNECTS_PER_INSTRUMENT:
                    raise
                reconnects += 1
                self.log.log("connection_lost", instrument_id=item.instrument_id.value, error=str(exc), attempt=reconnects)
                self.save_state()
                if not await self.wait_for_reconnect(item):
                    raise

    async def wait_for_reconnect(self, probe: UniverseInstrument) -> bool:
        """Reconnect to IB Gateway, retrying for up to RECONNECT_WAIT_SECONDS.

        A fresh socket is not enough: while the gateway has lost IBKR (error 1100) it still
        accepts API connections, so each attempt also asks IB for one contract and only
        counts as recovered when IB answers.
        """
        started = time.monotonic()
        attempt = 0
        while time.monotonic() - started < RECONNECT_WAIT_SECONDS:
            attempt += 1
            await self.close()
            await asyncio.sleep(RECONNECT_POLL_SECONDS)
            try:
                await self.connect()
                self._recorder.drain()
                found = await asyncio.wait_for(
                    self._client.request_instruments(contracts=[probe.to_ib_contract()]),
                    timeout=self.cfg.tws.connect_timeout_seconds,
                )
                if self._recorder.peek_connectivity_lost():
                    found = []
                self._recorder.drain()
            except Exception as exc:  # noqa: BLE001 - any failure means "not back yet"
                self.log.log("reconnect_attempt_failed", attempt=attempt, error=str(exc))
                continue
            if found:
                self.log.log("reconnected", attempts=attempt, waited_seconds=round(time.monotonic() - started))
                return True
            self.log.log("reconnect_attempt_failed", attempt=attempt, error="IB did not answer the probe")
        await self.close()
        self.log.log("reconnect_gave_up", waited_seconds=round(time.monotonic() - started))
        return False

    async def close(self) -> None:
        if self._client is None:
            return
        inner = getattr(self._client, "_client", None)
        try:
            if inner is not None and hasattr(inner, "stop"):
                inner.stop()
        except Exception as exc:  # pragma: no cover - best effort shutdown
            self.log.log("disconnect_warning", error=str(exc))
        await asyncio.sleep(0.5)
        self._client = None

    def save_state(self) -> None:
        if not self.dry_run:
            self.state_store.save(self.state)

    # ---------------------------------------------------------- instruments

    async def resolve_instruments(self, universe: list[UniverseInstrument], batch_size: int = 25) -> dict[str, Instrument]:
        """Ask IB for contract details, write instruments to the catalog, mark unknowns."""
        assert self._client is not None, "connect() first"
        resolved: dict[str, Instrument] = {}
        wanted = {item.instrument_id.value: item for item in universe}

        for i in range(0, len(universe), batch_size):
            batch = universe[i : i + batch_size]
            contracts = [item.to_ib_contract() for item in batch]
            await self._yield_to_widgets()
            self._recorder.drain()
            try:
                instruments = await self._client.request_instruments(contracts=contracts)
            except Exception as exc:
                self.log.log("instrument_batch_error", error=str(exc), batch=[c.symbol for c in contracts])
                instruments = []
            for inst in instruments:
                if inst.id.value in wanted:
                    resolved[inst.id.value] = inst
            await asyncio.sleep(self.cfg.pacing.request_delay_seconds)

        for item in universe:
            key = item.instrument_id.value
            st = self.state.instrument(key)
            if key in resolved:
                st.unresolved = False
                st.unresolved_reason = None
            else:
                st.unresolved = True
                st.unresolved_reason = "IB returned no contract details (error 200 or lookup failed)"
                self.log.log("instrument_unresolved", instrument_id=key, ib_symbol=item.ib_symbol, exchange=item.exchange)

        if resolved and not self.dry_run:
            written = self.store.write_instruments(list(resolved.values()))
            self.log.log("instruments_written", count=written, resolved=len(resolved), requested=len(universe))
        self._resolved = resolved
        return resolved

    # ------------------------------------------------------------ requests

    async def _request(
        self,
        item: UniverseInstrument,
        end: pd.Timestamp,
        duration: str | None = None,
        start: pd.Timestamp | None = None,
        max_retries: int | None = None,
    ) -> list[Bar]:
        """One guarded Nautilus request_bars call with pacing handling and retries.

        Returns the bars (possibly empty when IB genuinely has no data).
        Raises InstrumentUnavailable or SyncError when retrying cannot help.
        """
        assert self._client is not None and self._recorder is not None
        pacing = self.cfg.pacing
        bars_cfg = self.cfg.bars
        retries = pacing.max_retries if max_retries is None else max_retries
        attempt = 0
        while True:
            attempt += 1
            await self._yield_to_widgets()
            self._recorder.drain()
            started = time.monotonic()
            try:
                bars = await self._await_watching_errors(
                    self._client.request_bars(
                        bar_specifications=[bars_cfg.bar_spec],
                        end_date_time=_naive_utc(end),
                        tz_name="UTC",
                        start_date_time=_naive_utc(start) if start is not None else None,
                        duration=duration,
                        contracts=[item.to_ib_contract()],
                        use_rth=bars_cfg.use_rth,
                        timeout=bars_cfg.request_timeout_seconds,
                    ),
                    default=[],
                )
            except Exception as exc:  # adapter-level exception, not an IB error code
                bars = []
                self.log.log("request_exception", instrument_id=item.instrument_id.value, error=repr(exc))
            elapsed = time.monotonic() - started
            errors = self._recorder.drain()
            self._count_request()

            if bars:
                await asyncio.sleep(pacing.request_delay_seconds)
                return bars

            kinds = {err.kind for err in errors}
            if IbErrorKind.NO_SECURITY_DEFINITION in kinds or IbErrorKind.NO_PERMISSION in kinds:
                reason = "; ".join(f"{e.code}: {e.message}" for e in errors)
                raise InstrumentUnavailable(reason)
            if IbErrorKind.CONNECTIVITY in kinds:
                raise SyncError("Connection to TWS lost: " + "; ".join(f"{e.code}: {e.message}" for e in errors))
            if IbErrorKind.INVALID_REQUEST in kinds:
                raise RequestRejected(
                    "IB rejected the request: " + "; ".join(f"{e.code}: {e.message}" for e in errors)
                )
            if IbErrorKind.PACING in kinds:
                if attempt > pacing.max_retries:
                    raise SyncError("IB pacing violations persisted after retries")
                wait = pacing.pacing_backoff_seconds[min(attempt - 1, len(pacing.pacing_backoff_seconds) - 1)]
                self.log.log("pacing_backoff", instrument_id=item.instrument_id.value, attempt=attempt, sleep_seconds=wait)
                await asyncio.sleep(wait)
                continue
            if IbErrorKind.NO_DATA in kinds:
                await asyncio.sleep(pacing.request_delay_seconds)
                return []
            timed_out = elapsed >= bars_cfg.request_timeout_seconds - 1
            if (timed_out or IbErrorKind.OTHER in kinds) and attempt <= retries:
                wait = pacing.pacing_backoff_seconds[min(attempt - 1, len(pacing.pacing_backoff_seconds) - 1)]
                self.log.log(
                    "request_retry",
                    instrument_id=item.instrument_id.value,
                    attempt=attempt,
                    timed_out=timed_out,
                    errors=[f"{e.code}: {e.message}" for e in errors],
                    sleep_seconds=wait,
                )
                await asyncio.sleep(wait)
                continue
            if timed_out and not errors:
                raise RequestTimedOut("Request failed after retries: timeout")
            if timed_out or IbErrorKind.OTHER in kinds:
                raise SyncError(
                    "Request failed after retries: "
                    + ("; ".join(f"{e.code}: {e.message}" for e in errors) or "timeout")
                )
            # Empty with no error reported: IB simply had nothing for this window.
            await asyncio.sleep(pacing.request_delay_seconds)
            return []

    async def _await_watching_errors(self, coro, default):
        """Await an IB request, but stop waiting once IB reports a final error for it.

        Nautilus does not resolve a historical request when IB answers with an error
        such as 162 "no data" or "Invalid end time", so without this every such answer
        costs the full request timeout. Requests run one at a time, so any error
        recorded while waiting belongs to this request.
        """
        final = {
            IbErrorKind.NO_DATA,
            IbErrorKind.PACING,
            IbErrorKind.NO_PERMISSION,
            IbErrorKind.NO_SECURITY_DEFINITION,
            IbErrorKind.CONNECTIVITY,
            IbErrorKind.INVALID_REQUEST,
        }
        task = asyncio.ensure_future(coro)
        while True:
            done, _ = await asyncio.wait({task}, timeout=0.25)
            if done:
                return task.result()
            peek = getattr(self._recorder, "peek", None)
            if peek is not None and any(err.kind in final for err in peek()):
                await asyncio.sleep(0.5)  # let any trailing messages for the request arrive
                if task.done():
                    return task.result()
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
                return default

    async def _earliest_available(self, item: UniverseInstrument) -> pd.Timestamp | None:
        """Earliest date IB has data for this stock (IB head timestamp), cached in state."""
        st = self.state.instrument(item.instrument_id.value)
        if st.head_timestamp:
            return pd.Timestamp(st.head_timestamp)
        if self._head is None or self._recorder is None:
            return None
        await self._yield_to_widgets()
        self._recorder.drain()
        try:
            _, raw = await self._await_watching_errors(
                self._head.request(
                    item.to_ib_contract(),
                    use_rth=self.cfg.bars.use_rth,
                    timeout=min(60.0, float(self.cfg.bars.request_timeout_seconds)),
                ),
                default=(-1, None),
            )
        except Exception as exc:  # noqa: BLE001 - fall back to the empty-year walk
            raw = None
            self.log.log("head_timestamp_exception", instrument_id=item.instrument_id.value, error=repr(exc))
        errors = self._recorder.drain()
        self._count_request()
        head = parse_head_timestamp(raw) if raw else None
        self.log.log(
            "head_timestamp",
            instrument_id=item.instrument_id.value,
            earliest=head.date().isoformat() if head is not None else None,
            raw=raw,
            errors=[f"{e.code}: {e.message}" for e in errors],
        )
        if head is not None:
            st.head_timestamp = head.isoformat()
        await asyncio.sleep(self.cfg.pacing.request_delay_seconds)
        return head

    def _count_request(self) -> None:
        self._summary.requests += 1

    async def _yield_to_widgets(self) -> None:
        """Hold the next IB request while a dashboard widget is asking IB for live prices."""
        waited = await yield_to_widgets(self.store.path)
        if waited >= 0.5:
            self.log.log("yielded_to_widgets", seconds=round(waited, 1))

    def _check_overlap(self, item: UniverseInstrument, bars: list[Bar]) -> None:
        """Compare the overlap days IB re-sent with the stored bars; flag any difference."""
        daily = self.cfg.topup
        if not daily.overlap_check or not bars:
            return
        bar_type = item.bar_type(self.cfg.bars.bar_spec)
        stored = self.store.stored_bars_by_ts(bar_type, bars[0].ts_init, bars[-1].ts_init)
        compared, problems = compare_overlap(bars, stored, daily.price_tolerance, daily.volume_tolerance_pct)
        self._summary.overlap_checked_bars += compared
        key = item.instrument_id.value
        st = self.state.instrument(key)
        if problems:
            self._summary.overlap_mismatches += 1
            self._summary.errors.append(f"{key}: overlap mismatch: {problems[0]}")
            st.overlap_mismatch = "; ".join(problems)[:500]
            st.overlap_mismatch_utc = utc_now_iso()
            self.log.log("overlap_mismatch", instrument_id=key, days_compared=compared, differences=problems)
        else:
            self.log.log("overlap_ok", instrument_id=key, days_compared=compared)

    def _write(self, bars: list[Bar]) -> int:
        bars = drop_unfinished_bars(bars, pd.Timestamp.now(tz="UTC"))
        if self.dry_run or not bars:
            return 0
        return self.store.write_bars(bars)

    # ------------------------------------------------------------- backfill

    async def backfill(self, universe: list[UniverseInstrument], force: bool = False) -> RunSummary:
        self._summary = RunSummary(mode="backfill")
        summary = self._summary
        summary.instruments_total = len(universe)
        self.state.mark_run_started("backfill")
        self.save_state()

        resolved = await self.resolve_instruments(universe)
        now = pd.Timestamp.now(tz="UTC")

        for item in universe:
            key = item.instrument_id.value
            st = self.state.instrument(key)
            if key not in resolved:
                summary.instruments_unresolved += 1
                continue
            try:
                await self._backfill_with_reconnect(item, now, force)
                summary.instruments_ok += 1
            except InstrumentUnavailable as exc:
                st.unresolved = True
                st.unresolved_reason = str(exc)
                summary.instruments_unresolved += 1
                self.log.log("instrument_unavailable", instrument_id=key, reason=str(exc))
            except SyncError as exc:
                st.last_error = str(exc)
                summary.instruments_failed += 1
                summary.errors.append(f"{key}: {exc}")
                self.log.log("instrument_failed", instrument_id=key, error=str(exc))
                if "Connection" in str(exc) or "connect" in str(exc).lower():
                    self.save_state()
                    raise
            finally:
                self.save_state()

        if self.cfg.catalog.consolidate_after_run and not self.dry_run:
            self._consolidate(universe)

        ok = summary.instruments_failed == 0
        self.state.mark_run_finished("backfill", ok, summary.as_dict())
        self.save_state()
        self.log.log("run_finished", **summary.as_dict())
        return summary

    async def _backfill_instrument(self, item: UniverseInstrument, now: pd.Timestamp, force: bool) -> None:
        bar_type = item.bar_type(self.cfg.bars.bar_spec)
        key = item.instrument_id.value
        st = self.state.instrument(key)
        cfg = self.cfg.backfill

        first_ts = self.store.first_bar_ts(bar_type)
        last_ts = self.store.last_bar_ts(bar_type)

        # Step 1: top up the recent end. Runs for every stock that has data, on every run.
        if last_ts is not None:
            newest_day = (last_ts - pd.Timedelta(hours=12)).date()  # ts_init is 23:59:59 of the session day
            if newest_day >= last_final_session_date(now):
                self.log.log("chunk_skip", instrument_id=key, phase="recent", reason="already up to date",
                             newest_bar=newest_day.isoformat())
            else:
                start = last_ts.normalize() - pd.Timedelta(days=self.cfg.topup.overlap_days)
                span_days = (now - start).days + 1
                if span_days <= 365:
                    bars = await self._request(item, end=now, duration=f"{span_days} D")
                else:
                    bars = await self._request(item, end=now, start=start)  # Nautilus splits it into segments
                self._summary.bars_fetched += len(bars)
                self._check_overlap(item, bars)
                written = self._write(bars)
                self._summary.bars_written += written
                self._summary.topped_up += 1
                newest = max((bar.ts_event for bar in bars), default=None)
                self.log.log("chunk_ok", instrument_id=key, phase="recent", bars=len(bars), written=written,
                             newest_bar=pd.Timestamp(newest, tz="UTC").date().isoformat() if newest else None)

        # Steps 2-4 run only until the stock's history is finished (or with --force).
        if st.history_complete and not force:
            return
        self._summary.history_walks += 1

        # Step 2: walk backwards one year at a time from the oldest stored bar (or from now),
        # down to the earliest date IB has data for (its "head timestamp"). Without a head
        # timestamp, stop after `empty_years_to_stop` empty years instead.
        if force:
            st.head_timestamp = None
        head = await self._earliest_available(item)
        head_day = head.normalize() if head is not None else None
        cursor_end = first_ts.normalize() if first_ts is not None else now
        empty_streak = 0 if force else st.consecutive_empty_years
        if force:
            st.history_complete = False

        stop_reason = "start_year"
        while cursor_end.year >= cfg.start_year:
            if head_day is not None and cursor_end <= head_day:
                stop_reason = "reached_earliest_ib_date"
                break
            if empty_streak >= cfg.empty_years_to_stop:
                stop_reason = "empty_years"
                break
            window_start = None
            try:
                bars = await self._request(item, end=cursor_end, duration="1 Y")
            except RequestTimedOut:
                bars, window_start = await self._request_in_pieces(item, cursor_end)
            self._summary.bars_fetched += len(bars)
            written = self._write(bars)
            self._summary.bars_written += written
            year_checked = cursor_end.year - 1 if cursor_end.month == 1 and cursor_end.day == 1 else cursor_end.year
            self.log.log(
                "chunk_ok",
                instrument_id=key,
                phase="history",
                window_end=cursor_end.date().isoformat(),
                bars=len(bars),
                written=written,
            )
            if window_start is not None:
                # Asked in pieces: carry on from the start of the oldest piece, so a piece
                # IB never answers is stepped over instead of asked again.
                empty_streak = 0 if bars else empty_streak + 1
                cursor_end = window_start
            elif bars:
                empty_streak = 0
                oldest = min(bar.ts_event for bar in bars)
                next_end = pd.Timestamp(oldest, tz="UTC").normalize()
                if next_end >= cursor_end:  # safety: always move backwards
                    next_end = cursor_end - pd.Timedelta(days=365)
                cursor_end = next_end
            else:
                empty_streak += 1
                cursor_end = cursor_end - pd.Timedelta(days=365)
            st.consecutive_empty_years = empty_streak
            st.earliest_year_checked = min(st.earliest_year_checked or year_checked, year_checked)
            if not self.dry_run:
                self.state_store.save(self.state)

        if self.cfg.gaps.check_after_backfill:
            await self.repair_gaps(item, force=force)

        st.history_complete = True
        st.last_error = None
        st.last_backfill_utc = utc_now_iso()
        self.log.log(
            "instrument_backfilled",
            instrument_id=key,
            earliest_year_checked=st.earliest_year_checked,
            earliest_ib_date=head_day.date().isoformat() if head_day is not None else None,
            stopped=stop_reason,
        )

    # ----------------------------------------------------------------- gaps

    def find_missing_days(self, item: UniverseInstrument) -> list:
        """Trading days between the first stored bar and the newest final session with no bar."""
        bar_type = item.bar_type(self.cfg.bars.bar_spec)
        stored = self.store.stored_days(bar_type)
        if not stored:
            return []
        last = min(max(stored), last_final_session_date(pd.Timestamp.now(tz="UTC")))
        expected = trading_calendar.sessions_between(item.exchange, min(stored), last)
        return sorted(day for day in expected if day not in stored)

    async def _request_in_pieces(self, item: UniverseInstrument, end: pd.Timestamp) -> tuple[list[Bar], pd.Timestamp]:
        """Ask for one history year as 3-month pieces, after IB did not answer the whole year.

        Each piece is tried once (no retries). A piece IB still does not answer is logged
        and skipped; the gap check and the Yahoo fallback later deal with its days.
        Returns the bars received and the start of the oldest piece.
        """
        key = item.instrument_id.value
        bars: list[Bar] = []
        piece_end = end
        for _ in range(QUARTER_PIECES):
            try:
                got = await self._request(item, end=piece_end, duration=f"{QUARTER_DAYS} D", max_retries=0)
            except RequestTimedOut:
                got = []
                self.log.log(
                    "window_skipped",
                    instrument_id=key,
                    window_end=piece_end.date().isoformat(),
                    days=QUARTER_DAYS,
                    reason="IB did not answer",
                )
            bars.extend(got)
            piece_end = piece_end - pd.Timedelta(days=QUARTER_DAYS)
        self.log.log("year_split", instrument_id=key, window_end=end.date().isoformat(), bars=len(bars))
        return bars, piece_end

    def _clusters(self, days: list) -> list[list]:
        clusters: list[list] = []
        for day in days:
            if (
                clusters
                and (day - clusters[-1][-1]).days <= self.cfg.gaps.cluster_days
                and (day - clusters[-1][0]).days <= MAX_REPAIR_SPAN_DAYS - 3
            ):
                clusters[-1].append(day)
            else:
                clusters.append([day])
        return clusters

    async def repair_gaps(self, item: UniverseInstrument, force: bool = False) -> list:
        """Re-ask IB for missing trading days and save whatever it sends.

        Days IB already failed to send on an earlier run are skipped unless ``force``.
        Returns the days still missing afterwards.
        """
        key = item.instrument_id.value
        st = self.state.instrument(key)
        missing = self.find_missing_days(item)
        known = set(st.ib_missing_days)
        to_try = [d for d in missing if force or d.isoformat() not in known]
        self._summary.gap_days_found += len(missing)

        for cluster in self._clusters(to_try):
            # End at 00:00 UTC the day after the last missing day: that is the evening of
            # the missing day in New York, after its session closed, so it is included.
            end = pd.Timestamp(cluster[-1], tz="UTC") + pd.Timedelta(days=1)
            span = (cluster[-1] - cluster[0]).days + 3
            try:
                bars = await self._request(item, end=end, duration=f"{span} D")
            except (RequestTimedOut, RequestRejected) as exc:
                # One bad repair window must not fail the whole stock: its days stay
                # missing and go to the Yahoo fallback below.
                self.log.log(
                    "gap_request_failed",
                    instrument_id=key,
                    first=cluster[0].isoformat(),
                    last=cluster[-1].isoformat(),
                    error=str(exc),
                )
                continue
            self._summary.bars_fetched += len(bars)
            self._summary.bars_written += self._write(bars)

        still = self.find_missing_days(item)
        filled = len(missing) - len(still)
        self._summary.gap_days_filled += max(filled, 0)
        st.ib_missing_days = sorted(set(st.ib_missing_days) | {d.isoformat() for d in still})
        if self.cfg.gaps.yahoo_fallback and still:
            self._fill_from_yahoo(item, still, force=force)
            still = self.find_missing_days(item)
        st.gaps_checked_utc = utc_now_iso()
        self.log.log(
            "gap_check",
            instrument_id=key,
            missing_before=len(missing),
            asked_ib=len(to_try),
            filled=max(filled, 0),
            still_missing=len(still),
            still_missing_days=[d.isoformat() for d in still[:20]],
        )
        return still

    def _fill_from_yahoo(self, item: UniverseInstrument, days: list, force: bool = False) -> None:
        """Fill days IB doesn't have from Yahoo; record blanks with the reason."""
        key = item.instrument_id.value
        st = self.state.instrument(key)
        to_try = [d for d in days if force or d.isoformat() not in st.blank_days]
        if not to_try:
            return
        bar_type = item.bar_type(self.cfg.bars.bar_spec)
        window = self.cfg.gaps.factor_window_days
        start = min(to_try) - timedelta(days=window)
        end = max(to_try) + timedelta(days=window)
        try:
            yahoo = self.yahoo_fetcher(yahoo_ticker(item), start, end)
        except Exception as exc:  # Yahoo down or blocked: leave the days for a later run
            self.log.log("yahoo_error", instrument_id=key, error=repr(exc))
            return

        ib_frame = self.store.bars_to_frame(
            self.store.read_bars(
                bar_type,
                pd.Timestamp(start, tz="UTC"),
                pd.Timestamp(end, tz="UTC") + pd.Timedelta(days=1),
            )
        )
        sample = self.store.read_bars(bar_type)[:1]
        price_precision = sample[0].close.precision if sample else 2
        size_precision = sample[0].volume.precision if sample else 0
        result = build_fill_bars(
            item, bar_type, to_try, ib_frame, yahoo,
            price_precision, size_precision,
            window_days=window, max_factor_spread_pct=self.cfg.gaps.max_factor_spread_pct,
        )
        written = 0 if self.dry_run else self.store.write_bars(result.bars)
        if not self.dry_run:
            self.supplemental.append(result.records)
        filled_days = [r["date"] for r in result.records]
        st.yahoo_filled_days = sorted(set(st.yahoo_filled_days) | set(filled_days))
        for day in filled_days:
            st.blank_days.pop(day, None)
        st.blank_days.update(result.blank)
        self._summary.yahoo_days_filled += len(filled_days)
        self._summary.blank_days += len(result.blank)
        self.log.log(
            "yahoo_fill",
            instrument_id=key,
            filled=filled_days,
            written=written,
            blank=result.blank,
        )

    async def gaps(self, universe: list[UniverseInstrument], force: bool = False) -> RunSummary:
        """Gap check and repair for every stock that has data (the `gaps --repair` command)."""
        self._summary = RunSummary(mode="gaps")
        summary = self._summary
        summary.instruments_total = len(universe)
        for item in universe:
            if not self.store.intervals(item.bar_type(self.cfg.bars.bar_spec)):
                summary.instruments_skipped += 1
                continue
            try:
                await self.repair_gaps(item, force=force)
                summary.instruments_ok += 1
            except InstrumentUnavailable as exc:
                summary.instruments_unresolved += 1
                self.log.log("instrument_unavailable", instrument_id=item.instrument_id.value, reason=str(exc))
            except SyncError as exc:
                summary.instruments_failed += 1
                summary.errors.append(f"{item.instrument_id.value}: {exc}")
                if "Connection" in str(exc) or "connect" in str(exc).lower():
                    self.save_state()
                    raise
            finally:
                self.save_state()
        if self.cfg.catalog.consolidate_after_run and not self.dry_run:
            self._consolidate(universe)
        self.log.log("run_finished", **summary.as_dict())
        return summary

    # ------------------------------------------------------------- helpers

    def _consolidate(self, universe: list[UniverseInstrument]) -> None:
        for item in universe:
            bar_type = item.bar_type(self.cfg.bars.bar_spec)
            try:
                self.store.consolidate_bars(bar_type)
            except Exception as exc:  # consolidation is an optimisation, never fatal
                self.log.log("consolidate_warning", instrument_id=item.instrument_id.value, error=str(exc))

    def status_rows(self, universe: list[UniverseInstrument]) -> list[dict]:
        rows = []
        for item in universe:
            bar_type = item.bar_type(self.cfg.bars.bar_spec)
            st = self.state.instruments.get(item.instrument_id.value)
            first = self.store.first_bar_ts(bar_type)
            last = self.store.last_bar_ts(bar_type)
            rows.append(
                {
                    "instrument_id": item.instrument_id.value,
                    "priority": item.priority,
                    "first_bar": first.date().isoformat() if first is not None else None,
                    "last_bar": last.date().isoformat() if last is not None else None,
                    "files": len(self.store.intervals(bar_type)),
                    "history_complete": bool(st and st.history_complete),
                    "unresolved": bool(st and st.unresolved),
                    "ib_missing_days": len(st.blank_days) if st else 0,
                    "last_error": (st.last_error or (f"OVERLAP MISMATCH {st.overlap_mismatch}" if st.overlap_mismatch else None)) if st else None,
                }
            )
        return rows
