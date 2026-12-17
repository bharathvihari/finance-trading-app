"""
Split and dividend adjustment of stored daily bars, done when bars are read.

What IB stores
--------------
The sync stores IB "TRADES" bars (Nautilus LAST). IB adjusts TRADES history for
splits, but not for dividends, as of the moment the history is downloaded. So:
  - history downloaded in one go after a split is already split-adjusted;
  - a split that happens after the download leaves the older stored days on the
    old scale and the new days on the new scale (the sync's overlap check flags
    this and does not overwrite stored bars, ADR-015).

Splits are therefore adjusted only where the stored prices really jump by the
split ratio on the split date. A split already reflected in the data is skipped.

Dividends are never in TRADES bars. "total" mode scales every price before an
ex-dividend date by (1 - dividend / previous close), the usual total-return
adjustment. Yahoo's dividend amounts are per current share, which matches
split-adjusted prices.

Modes: "none" (as stored), "splits", "total" (splits + dividends).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

import pandas as pd

MODES = ("none", "splits", "total")
PRICE_COLUMNS = ["open", "high", "low", "close"]


@dataclass
class Adjustment:
    mode: str
    splits_applied: list[tuple[date, float]] = field(default_factory=list)
    splits_skipped: list[tuple[date, float]] = field(default_factory=list)   # already in the data
    dividends_applied: int = 0
    events_available: bool = True

    @property
    def note(self) -> str:
        if self.mode == "none":
            return "Prices as stored (IB adjusts splits up to the download date; no dividends)"
        if not self.events_available:
            return "No corporate events available (Postgres off or empty): prices as stored"
        parts = []
        if self.splits_applied:
            parts.append("splits adjusted: " + ", ".join(f"{d:%Y-%m-%d} {r:g}:1" for d, r in self.splits_applied))
        if self.mode == "total":
            parts.append(f"{self.dividends_applied} dividends reinvested")
        return "; ".join(parts) or "No adjustment needed"


def _jump_matches_split(frame: pd.DataFrame, split_day: pd.Timestamp, ratio: float) -> bool:
    """True if the stored prices jump by about `ratio` from the day before the split to the split day."""
    before = frame[frame["timestamp"] < split_day]
    after = frame[frame["timestamp"] >= split_day]
    if before.empty or after.empty:
        return False
    prev_close = float(before["close"].iloc[-1])
    first_open = float(after["open"].iloc[0]) or float(after["close"].iloc[0])
    if prev_close <= 0 or first_open <= 0:
        return False
    jump = math.log(prev_close / first_open)
    # The jump must be closer to the split ratio than to "no change".
    return abs(jump - math.log(ratio)) < abs(jump)


def adjust(frame: pd.DataFrame, splits: list[tuple[date, float]],
           dividends: list[tuple[date, float]], mode: str,
           events_available: bool = True) -> tuple[pd.DataFrame, Adjustment]:
    """Return an adjusted copy of `frame` (timestamp/open/high/low/close/volume) and what was done."""
    info = Adjustment(mode=mode, events_available=events_available)
    if mode == "none" or frame.empty:
        return frame, info
    out = frame.copy()

    for when, ratio in sorted(splits):
        if not ratio or ratio <= 0 or ratio == 1:
            continue
        day = pd.Timestamp(when, tz="UTC")
        if _jump_matches_split(out, day, ratio):
            mask = out["timestamp"] < day
            out.loc[mask, PRICE_COLUMNS] = out.loc[mask, PRICE_COLUMNS] / ratio
            out.loc[mask, "volume"] = out.loc[mask, "volume"] * ratio
            info.splits_applied.append((when, ratio))
        else:
            info.splits_skipped.append((when, ratio))

    if mode == "total":
        factor = pd.Series(1.0, index=out.index)
        for when, amount in sorted(dividends):
            if not amount or amount <= 0:
                continue
            day = pd.Timestamp(when, tz="UTC")
            before = out["timestamp"] < day
            if not before.any() or before.all():
                continue
            prev_close = float(out.loc[before, "close"].iloc[-1])
            if prev_close <= amount:
                continue
            factor[before] *= 1.0 - amount / prev_close
            info.dividends_applied += 1
        out[PRICE_COLUMNS] = out[PRICE_COLUMNS].mul(factor, axis=0)

    return out, info
