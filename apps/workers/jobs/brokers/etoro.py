"""
eToro account statement (.xlsx) -> trades.

Download: eToro > Settings > Account > Account statement, choose the period
**from the day the account was opened** to today, and export as XLSX
(docs/portfolio-import.md). The file has, among others, the sheets
"Account Activity" (each position opened/closed, with the ticker in "Details",
e.g. "AAPL/USD") and "Closed Positions" (open/close dates and rates per position).

How rows become trades:
  - every position is one buy (its "Open Position" activity row: amount / units = price);
  - every closed position is one sell (Closed Positions: units at the close rate on the close date);
  - a closed position whose opening is before the statement period gets its buy from Closed Positions;
  - short positions, leveraged positions and CFDs are skipped (the trade history is long-only);
  - ids are "<position id>-open" / "<position id>-close", so importing an overlapping statement
    again adds nothing twice.

eToro shows amounts in USD; non-US stocks are therefore recorded in USD (their stored
prices are in the local currency, so their value is not comparable yet).

eToro has changed column names over the years, so columns are found by name
with a few spellings each. Check the first import against eToro's portfolio page;
the importer prints the units held per stock for that.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

import pandas as pd

from jobs.brokers import normalize_symbol

COLUMNS = {
    "position_id": ("positionid",),
    "type": ("type",),
    "details": ("details",),
    "amount": ("amount",),
    "units": ("units", "unitsunitsofcontracts", "units/contracts"),
    "date": ("date",),
    "asset_type": ("assettype",),
    "action": ("action",),
    "long_short": ("longshort", "long/short"),
    "open_date": ("opendate",),
    "close_date": ("closedate",),
    "open_rate": ("openrate",),
    "close_rate": ("closerate",),
    "leverage": ("leverage",),
    "isin": ("isin",),
}
SKIP_ASSETS = {"cfd", "cfds"}


def _norm(text) -> str:
    return re.sub(r"[^a-z/]", "", str(text).lower())


def _sheet(book: dict[str, pd.DataFrame], *names: str) -> pd.DataFrame | None:
    for name, frame in book.items():
        if any(n in name.lower() for n in names):
            return _with_header(frame)
    return None


def _with_header(frame: pd.DataFrame) -> pd.DataFrame:
    """Sheets read with header=None: use the first row that has a 'Position ID' cell as the header."""
    for i in range(min(len(frame), 15)):
        cells = [_norm(c) for c in frame.iloc[i].tolist()]
        if "positionid" in cells:
            out = frame.iloc[i + 1:].copy()
            out.columns = cells
            return out.reset_index(drop=True)
    return pd.DataFrame()


def _col(frame: pd.DataFrame, name: str) -> str | None:
    for alias in COLUMNS[name]:
        if _norm(alias) in frame.columns:
            return _norm(alias)
    return None


def _get(row: pd.Series, frame: pd.DataFrame, name: str):
    col = _col(frame, name)
    if col is None:
        return None
    value = row[col]
    return None if (value is None or (isinstance(value, float) and pd.isna(value)) or str(value).strip() in ("", "-")) \
        else value


def _num(value) -> float | None:
    if value is None:
        return None
    try:
        return float(str(value).replace(",", "").strip())
    except ValueError:
        return None


def _when(value) -> datetime | None:
    if value is None:
        return None
    ts = value if isinstance(value, (pd.Timestamp, datetime)) else pd.to_datetime(str(value), dayfirst=True,
                                                                                 errors="coerce")
    if ts is None or pd.isna(ts):
        return None
    ts = pd.Timestamp(ts)
    return (ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")).to_pydatetime()


def _pid(value) -> str | None:
    num = _num(value)
    if num is not None and num == int(num):
        return str(int(num))
    return str(value).strip() if value is not None else None


def _ticker(details) -> tuple[str, str] | None:
    """'AAPL/USD' -> ('AAPL', 'USD')."""
    if not details or "/" not in str(details):
        return None
    sym, _, cur = str(details).partition("/")
    return normalize_symbol(sym), (cur.strip().upper() or "USD")


def read_workbook(path: str) -> dict[str, pd.DataFrame]:
    return pd.read_excel(path, sheet_name=None, header=None, engine="openpyxl")


def parse_statement(book: dict[str, pd.DataFrame], exchanges: dict[str, str],
                    account_ref: str = "") -> tuple[list[dict], list[str]]:
    """(trades, warnings) from the sheets of an eToro account statement."""
    activity = _sheet(book, "account activity")
    closed = _sheet(book, "closed positions")
    warnings: list[str] = []
    if activity is None or activity.empty:
        warnings.append("No 'Account Activity' sheet found: only closed positions can be imported.")
        activity = pd.DataFrame()
    if closed is None:
        closed = pd.DataFrame()

    tickers: dict[str, tuple[str, str]] = {}
    opens: dict[str, dict] = {}
    skipped_pids: set[str] = set()
    for _, row in activity.iterrows():
        pid = _pid(_get(row, activity, "position_id"))
        found = _ticker(_get(row, activity, "details"))
        if not pid or not found:
            continue
        tickers[pid] = found
        kind = str(_get(row, activity, "type") or "").lower()
        if (str(_get(row, activity, "asset_type") or "").lower() in SKIP_ASSETS):
            skipped_pids.add(pid)
            continue
        if "open position" in kind:
            amount, units, when = _num(_get(row, activity, "amount")), _num(_get(row, activity, "units")), \
                _when(_get(row, activity, "date"))
            if amount and units and when:
                opens[pid] = {"units": abs(units), "price": abs(amount) / abs(units), "when": when}

    trades: list[dict] = []
    nameless = 0

    def add(pid: str, side: str, units: float, price: float, when: datetime, fallback: str | None) -> None:
        nonlocal nameless
        symbol, currency = tickers.get(pid, (None, "USD"))
        if symbol is None:
            nameless += 1
            symbol = normalize_symbol(re.sub(r"^(buy|sell)\s+", "", fallback or f"ETORO-{pid}", flags=re.I))
        trades.append({"source": "etoro", "external_id": f"{pid}-{'open' if side == 'BUY' else 'close'}",
                       "account_ref": account_ref, "symbol": symbol, "exchange": exchanges.get(symbol, ""),
                       "asset_class": "equity", "currency": currency, "side": side, "quantity": units,
                       "price": price, "fees": 0.0, "traded_at": when, "notes": None})

    for _, row in closed.iterrows():
        pid = _pid(_get(row, closed, "position_id"))
        if not pid:
            continue
        side_text = str(_get(row, closed, "long_short") or _get(row, closed, "action") or "").lower()
        leverage = _num(_get(row, closed, "leverage")) or 1.0
        asset = str(_get(row, closed, "type") or "").lower()
        if side_text.startswith(("short", "sell")) or leverage > 1 or asset in SKIP_ASSETS or pid in skipped_pids:
            skipped_pids.add(pid)
            opens.pop(pid, None)
            continue
        units = abs(_num(_get(row, closed, "units")) or 0.0)
        close_rate, close_when = _num(_get(row, closed, "close_rate")), _when(_get(row, closed, "close_date"))
        if not units or close_rate is None or close_when is None:
            continue
        action = _get(row, closed, "action")
        if pid not in opens:
            open_rate, open_when = _num(_get(row, closed, "open_rate")), _when(_get(row, closed, "open_date"))
            if open_rate is not None and open_when is not None:
                opens[pid] = {"units": units, "price": open_rate, "when": open_when, "action": action}
        if pid in opens:
            opens[pid].setdefault("action", action)
        add(pid, "SELL", units, close_rate, close_when, str(action) if action else None)

    for pid, o in opens.items():
        if pid not in skipped_pids:
            add(pid, "BUY", o["units"], o["price"], o["when"], str(o.get("action")) if o.get("action") else None)

    if skipped_pids:
        warnings.append(f"{len(skipped_pids)} short, leveraged or CFD position(s) skipped.")
    if nameless:
        warnings.append(f"{nameless} trade(s) had no ticker in Account Activity; named from the 'Action' text.")
    trades.sort(key=lambda t: t["traded_at"])
    return trades, warnings


def units_held(trades: list[dict]) -> dict[str, float]:
    """Units per stock after all trades, to compare with eToro's portfolio page."""
    held: dict[str, float] = {}
    for t in trades:
        held[t["symbol"]] = held.get(t["symbol"], 0.0) + (t["quantity"] if t["side"] == "BUY" else -t["quantity"])
    return {k: round(v, 6) for k, v in sorted(held.items()) if abs(v) > 1e-9}


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
