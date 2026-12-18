"""Thin wrapper over Nautilus ``ParquetDataCatalog`` with idempotent writes.

Nautilus names each parquet file ``<start_ts>-<end_ts>.parquet`` (by ``ts_init``)
and refuses overlapping files for one bar type. We therefore drop bars that fall
inside an interval the catalog already covers, split the remainder into groups
that fit between existing intervals, and write each group as its own file.
"""
from __future__ import annotations

import bisect
from pathlib import Path

import pandas as pd
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.instruments import Instrument
from nautilus_trader.persistence.catalog import ParquetDataCatalog


class CatalogStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)
        self.catalog = ParquetDataCatalog(str(self.path))

    # ------------------------------------------------------------------ bars

    def intervals(self, bar_type: BarType) -> list[tuple[int, int]]:
        return self.catalog.get_intervals(Bar, str(bar_type))

    def last_bar_ts(self, bar_type: BarType) -> pd.Timestamp | None:
        """``ts_init`` of the newest stored bar (end of its session day, UTC)."""
        return self.catalog.query_last_timestamp(Bar, str(bar_type))

    def first_bar_ts(self, bar_type: BarType) -> pd.Timestamp | None:
        """``ts_init`` of the oldest stored bar, UTC."""
        intervals = self.intervals(bar_type)
        if not intervals:
            return None
        return pd.Timestamp(intervals[0][0], tz="UTC")

    def bar_count(self, bar_type: BarType) -> int:
        bars = self.catalog.bars(bar_types=[str(bar_type)])
        return len(bars)

    def stored_ts(self, bar_type: BarType, start_ns: int, end_ns: int) -> set[int]:
        """ts_init of every bar actually stored in [start_ns, end_ns] (reads the data, not file names)."""
        bars = self.catalog.bars(
            bar_types=[str(bar_type)],
            start=pd.Timestamp(start_ns, tz="UTC"),
            end=pd.Timestamp(end_ns, tz="UTC"),
        )
        return {bar.ts_init for bar in bars}

    def plan_new_bars(self, bars: list[Bar]) -> tuple[list[list[Bar]], dict[tuple[int, int], list[Bar]]]:
        """Split incoming bars into what must be written.

        A bar counts as "already stored" only if that exact day is in the catalog.
        Returns:
          - gap groups: new bars outside every stored file, grouped so each group
            fits between existing files and can be written as its own file;
          - fills: new bars that fall inside an existing file's date range (holes),
            keyed by that file's (start, end) interval.
        Duplicate ts_init values in the input are collapsed (last one wins).
        """
        if not bars:
            return [], {}

        bar_type = bars[0].bar_type
        deduped: dict[int, Bar] = {}
        for bar in bars:
            deduped[bar.ts_init] = bar
        ordered = [deduped[key] for key in sorted(deduped)]

        stored = self.stored_ts(bar_type, ordered[0].ts_init, ordered[-1].ts_init)
        existing = self.intervals(bar_type)
        starts = [start for start, _ in existing]

        groups: dict[int, list[Bar]] = {}
        fills: dict[tuple[int, int], list[Bar]] = {}
        for bar in ordered:
            if bar.ts_init in stored:
                continue  # that exact day is already stored
            idx = bisect.bisect_right(starts, bar.ts_init) - 1
            if idx >= 0 and existing[idx][0] <= bar.ts_init <= existing[idx][1]:
                fills.setdefault(existing[idx], []).append(bar)
                continue
            gap_index = bisect.bisect_right(starts, bar.ts_init)
            groups.setdefault(gap_index, []).append(bar)

        return [groups[key] for key in sorted(groups)], fills

    def split_new_bars(self, bars: list[Bar]) -> list[list[Bar]]:
        """New bars that fall outside every stored file (see plan_new_bars)."""
        return self.plan_new_bars(bars)[0]

    def write_bars(self, bars: list[Bar]) -> int:
        """Write only days not already stored, including holes inside stored files.

        Returns the number of bars written.
        """
        if not bars:
            return 0
        bar_type = bars[0].bar_type
        gap_groups, fills = self.plan_new_bars(bars)
        written = 0

        for group in gap_groups:
            self.catalog.write_data(group)
            written += len(group)

        for (start, end), new_bars in fills.items():
            # Rewrite that one file with the missing days merged in. Writing with the
            # same start/end gives the same file name, so the file is replaced in place.
            current = self.read_bars(bar_type, pd.Timestamp(start, tz="UTC"), pd.Timestamp(end, tz="UTC"))
            merged = {bar.ts_init: bar for bar in current}
            for bar in new_bars:
                merged.setdefault(bar.ts_init, bar)
            self.catalog.write_data([merged[key] for key in sorted(merged)], start=start, end=end)
            written += len(new_bars)

        return written

    def replace_bars(self, bars: list[Bar]) -> int:
        """Write these bars, replacing any stored bar of the same day (unlike write_bars, which keeps the old one).

        Used for stand-in days (a backup source's close) once the main source has the real bar.
        Returns the number of bars written.
        """
        if not bars:
            return 0
        bar_type = bars[0].bar_type
        incoming = {bar.ts_init: bar for bar in bars}
        existing = self.intervals(bar_type)
        replaced: set[int] = set()
        for start, end in existing:
            inside = {ts: bar for ts, bar in incoming.items() if start <= ts <= end}
            if not inside:
                continue
            current = self.read_bars(bar_type, pd.Timestamp(start, tz="UTC"), pd.Timestamp(end, tz="UTC"))
            stored_ts = {bar.ts_init for bar in current}
            if not stored_ts & set(inside):
                continue   # only holes in this file: write_bars below fills them
            merged = {bar.ts_init: bar for bar in current}
            merged.update(inside)
            self.catalog.write_data([merged[key] for key in sorted(merged)], start=start, end=end)
            replaced.update(inside)
        rest = [bar for ts, bar in incoming.items() if ts not in replaced]
        return len(replaced) + (self.write_bars(rest) if rest else 0)

    def stored_days(self, bar_type: BarType) -> set:
        """Session dates (UTC date of ts_event) of every stored bar."""
        return {pd.Timestamp(bar.ts_event, tz="UTC").date() for bar in self.read_bars(bar_type)}

    def consolidate_bars(self, bar_type: BarType) -> None:
        if len(self.intervals(bar_type)) > 1:
            self.catalog.consolidate_data(Bar, str(bar_type), ensure_contiguous_files=False)

    def read_bars(
        self,
        bar_type: BarType,
        start: pd.Timestamp | None = None,
        end: pd.Timestamp | None = None,
    ) -> list[Bar]:
        return self.catalog.bars(bar_types=[str(bar_type)], start=start, end=end)

    def stored_bars_by_ts(self, bar_type: BarType, start_ns: int, end_ns: int) -> dict[int, Bar]:
        """Stored bars with ts_init in [start_ns, end_ns], keyed by ts_init."""
        bars = self.catalog.bars(
            bar_types=[str(bar_type)],
            start=pd.Timestamp(start_ns, tz="UTC"),
            end=pd.Timestamp(end_ns, tz="UTC"),
        )
        return {bar.ts_init: bar for bar in bars}

    def bars_to_frame(self, bars: list[Bar]) -> pd.DataFrame:
        if not bars:
            return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume"])
        frame = pd.DataFrame(
            {
                "timestamp": pd.to_datetime([bar.ts_event for bar in bars], utc=True),
                "open": [bar.open.as_double() for bar in bars],
                "high": [bar.high.as_double() for bar in bars],
                "low": [bar.low.as_double() for bar in bars],
                "close": [bar.close.as_double() for bar in bars],
                "volume": [bar.volume.as_double() for bar in bars],
            }
        )
        return frame.sort_values("timestamp").reset_index(drop=True)

    # ----------------------------------------------------------- instruments

    def has_instrument(self, instrument_id: InstrumentId) -> bool:
        return bool(self.catalog.instruments(instrument_ids=[instrument_id.value]))

    def write_instruments(self, instruments: list[Instrument]) -> int:
        """Write instruments missing from the catalog. Returns how many were written."""
        missing = [inst for inst in instruments if not self.has_instrument(inst.id)]
        if missing:
            self.catalog.write_data(missing)
        return len(missing)

    def list_bar_types(self) -> list[str]:
        directory = self.path / "data" / "bar"
        if not directory.exists():
            return []
        return sorted(p.name for p in directory.iterdir() if p.is_dir())
