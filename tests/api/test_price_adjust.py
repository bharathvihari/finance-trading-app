"""Split/dividend adjustment at read time: only splits the stored data really jumps on."""
from datetime import date

import pandas as pd
import pytest

from app.lib.price_adjust import adjust


def frame(closes: list[float], first: str = "2024-01-01") -> pd.DataFrame:
    days = pd.bdate_range(first, periods=len(closes), tz="UTC")
    return pd.DataFrame({"timestamp": days, "open": closes, "high": closes, "low": closes,
                         "close": closes, "volume": [1000.0] * len(closes)})


def test_split_inside_stored_data_is_adjusted() -> None:
    # Stored before the split on the old scale (100), after it on the new scale (50): a 2:1 split.
    f = frame([100.0] * 5 + [50.0] * 5)
    split_day = f["timestamp"].iloc[5].date()
    out, info = adjust(f, [(split_day, 2.0)], [], "splits")
    assert out["close"].tolist() == [50.0] * 10
    assert out["volume"].iloc[0] == 2000.0 and out["volume"].iloc[-1] == 1000.0
    assert info.splits_applied == [(split_day, 2.0)] and not info.splits_skipped


def test_split_already_in_ib_history_is_skipped() -> None:
    f = frame([50.0] * 10)                       # IB had already adjusted it when downloaded
    out, info = adjust(f, [(f["timestamp"].iloc[5].date(), 2.0)], [], "splits")
    assert out["close"].tolist() == [50.0] * 10
    assert info.splits_skipped and not info.splits_applied


def test_total_return_scales_prices_before_each_dividend() -> None:
    f = frame([100.0] * 10)
    ex_day = f["timestamp"].iloc[5].date()
    out, info = adjust(f, [], [(ex_day, 1.0)], "total")
    assert out["close"].iloc[0] == pytest.approx(99.0)
    assert out["close"].iloc[5] == pytest.approx(100.0)
    assert info.dividends_applied == 1
    # "splits" mode ignores dividends; "none" changes nothing.
    assert adjust(f, [], [(ex_day, 1.0)], "splits")[0]["close"].iloc[0] == 100.0
    assert adjust(f, [(ex_day, 2.0)], [(ex_day, 1.0)], "none")[0]["close"].iloc[0] == 100.0


def test_reverse_split_and_events_outside_data() -> None:
    f = frame([10.0] * 5 + [100.0] * 5)          # 1:10 reverse split
    out, info = adjust(f, [(f["timestamp"].iloc[5].date(), 0.1), (date(2030, 1, 1), 2.0)], [], "splits")
    assert out["close"].tolist() == [100.0] * 10
    assert len(info.splits_applied) == 1 and len(info.splits_skipped) == 1


def test_note_explains_missing_events() -> None:
    _, info = adjust(frame([1.0, 1.0]), [], [], "splits", events_available=False)
    assert "No corporate events" in info.note
