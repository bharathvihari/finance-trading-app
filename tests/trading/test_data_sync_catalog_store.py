from pathlib import Path

import pandas as pd
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.providers import TestInstrumentProvider

from data_sync.catalog_store import CatalogStore

BT = BarType.from_str("AAPL.NASDAQ-1-DAY-LAST-EXTERNAL")
DAY_NS = 86_400_000_000_000
BASE = pd.Timestamp("2024-01-01", tz="UTC").value


def make_bar(day_index: int, price: float = 100.0) -> Bar:
    """Daily bar the way the Nautilus IB adapter builds it: ts_event=00:00, ts_init=23:59:59.999999999."""
    ts_event = BASE + day_index * DAY_NS
    return Bar(
        BT,
        Price.from_str(f"{price:.2f}"),
        Price.from_str(f"{price + 1:.2f}"),
        Price.from_str(f"{price - 1:.2f}"),
        Price.from_str(f"{price:.2f}"),
        Quantity.from_str("1000"),
        ts_event,
        ts_event + DAY_NS - 1,
    )


def test_write_is_idempotent_and_splits_around_existing(tmp_path: Path) -> None:
    store = CatalogStore(tmp_path / "catalog")
    assert store.write_bars([make_bar(i) for i in range(10, 20)]) == 10
    assert store.first_bar_ts(BT).date().isoformat() == "2024-01-11"
    assert store.last_bar_ts(BT).date().isoformat() == "2024-01-20"

    groups = store.split_new_bars([make_bar(i) for i in range(5, 25)])
    assert [len(g) for g in groups] == [5, 5]
    assert store.write_bars([make_bar(i) for i in range(5, 25)]) == 10
    assert store.bar_count(BT) == 20
    assert len(store.intervals(BT)) == 3

    # Nothing new -> nothing written, nothing duplicated.
    assert store.write_bars([make_bar(i) for i in range(5, 25)]) == 0
    assert store.bar_count(BT) == 20


def test_consolidate_merges_files_and_keeps_rows(tmp_path: Path) -> None:
    store = CatalogStore(tmp_path / "catalog")
    store.write_bars([make_bar(i) for i in range(0, 5)])
    store.write_bars([make_bar(i) for i in range(5, 10)])
    store.write_bars([make_bar(i) for i in range(20, 25)])
    assert len(store.intervals(BT)) == 3
    store.consolidate_bars(BT)
    assert len(store.intervals(BT)) == 1
    frame = store.bars_to_frame(store.read_bars(BT))
    assert len(frame) == 15
    assert frame["timestamp"].is_monotonic_increasing
    assert store.list_bar_types() == [str(BT)]


def test_duplicate_ts_in_one_batch_collapses(tmp_path: Path) -> None:
    store = CatalogStore(tmp_path / "catalog")
    assert store.write_bars([make_bar(1, 100.0), make_bar(1, 101.0), make_bar(2)]) == 2
    frame = store.bars_to_frame(store.read_bars(BT))
    assert frame.loc[0, "close"] == 101.0  # last duplicate wins


def test_instruments_written_once(tmp_path: Path) -> None:
    store = CatalogStore(tmp_path / "catalog")
    equity = TestInstrumentProvider.equity("AAPL", "NASDAQ")
    assert store.write_instruments([equity]) == 1
    assert store.write_instruments([equity]) == 0
    assert store.has_instrument(equity.id)


def test_hole_inside_stored_file_is_filled(tmp_path: Path) -> None:
    store = CatalogStore(tmp_path / "catalog")
    # Stored file spans days 0..9 but days 4 and 5 are missing (IB didn't send them).
    store.write_bars([make_bar(i) for i in range(10) if i not in (4, 5)])
    assert len(store.intervals(BT)) == 1
    assert store.bar_count(BT) == 8

    # A later request returns days 3..6: only 4 and 5 are new, and they sit inside the file.
    gap_groups, fills = store.plan_new_bars([make_bar(i) for i in range(3, 7)])
    assert gap_groups == [] and sum(len(v) for v in fills.values()) == 2
    assert store.write_bars([make_bar(i) for i in range(3, 7)]) == 2

    assert store.bar_count(BT) == 10
    assert len(store.intervals(BT)) == 1  # same file, rewritten in place
    assert store.write_bars([make_bar(i) for i in range(10)]) == 0  # nothing left to add
