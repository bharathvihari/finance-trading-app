"""
Currency conversion for the ledger and the return figures (ADR-023).

Currencies: USD, AED and INR.
  AED: fixed at 3.6725 per US dollar (the UAE dirham has been pegged to the dollar at this rate since 1997).
  INR: the stored daily USDINR.FX series (rupees per dollar, ADR-022), the rate of the day or the last
       day before it. Days before the first stored rate have no rate (None).
"""
from __future__ import annotations

from datetime import date

import pandas as pd

AED_PER_USD = 3.6725
CURRENCIES = ("USD", "AED", "INR")


class Fx:
    def __init__(self, usdinr: pd.Series | None = None) -> None:
        series = usdinr if usdinr is not None else pd.Series(dtype=float)
        series = series.dropna()
        if not series.empty:
            series.index = pd.DatetimeIndex(series.index).tz_localize(None).normalize() \
                if pd.DatetimeIndex(series.index).tz is not None else pd.DatetimeIndex(series.index).normalize()
            series = series[~series.index.duplicated(keep="last")].sort_index()
        self._usdinr = series

    @property
    def has_inr(self) -> bool:
        return not self._usdinr.empty

    def per_usd(self, currency: str, day: date) -> float | None:
        """Units of `currency` per US dollar on `day` (None when not known)."""
        currency = currency.upper()
        if currency == "USD":
            return 1.0
        if currency == "AED":
            return AED_PER_USD
        if currency == "INR":
            if self._usdinr.empty:
                return None
            pos = self._usdinr.index.searchsorted(pd.Timestamp(day), side="right")
            return None if pos == 0 else float(self._usdinr.iloc[pos - 1])
        return None

    def convert(self, amount: float, from_currency: str, to_currency: str, day: date) -> float | None:
        if from_currency.upper() == to_currency.upper():
            return float(amount)
        source, target = self.per_usd(from_currency, day), self.per_usd(to_currency, day)
        if source is None or target is None:
            return None
        return float(amount) / source * target
