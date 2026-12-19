"""NSE's public archive of daily price files: download, keep, and read them.

NSE (National Stock Exchange of India) publishes one file per trading day at
nsearchives.nseindia.com, with every stock's open, high, low, close and volume
("bhavcopy"), and one file per day with every NSE index. The archive is meant for
download: files are fetched one by one, at a gentle pace, with an honest User-Agent
that says what is asking. Nothing here imitates a browser or works around a refusal:
if NSE refuses (HTTP 403/429), the run stops and says so.

Files, by date:
  stocks, up to 2024-07-05  content/historical/EQUITIES/<YYYY>/<MON>/cm<DD><MON><YYYY>bhav.csv.zip
                            SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,...
  stocks, from 2024-07-08   content/cm/BhavCopy_NSE_CM_0_0_0_<YYYYMMDD>_F_0000.csv.zip
                            ("UDiFF": TradDt,...,FinInstrmTp,...,TckrSymb,SctySrs,...,OpnPric,HghPric,LwPric,ClsPric,...)
  indices (from about 2012) content/indices/ind_close_all_<DDMMYYYY>.csv
                            Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,...,Volume,...
  symbol changes            content/equities/symbolchange.csv  (company, old symbol, new symbol, effective date)

A day with no file (holiday) answers 404; it is remembered in `missing.json` so it is not
asked again, except for the last few days, whose file may still be on its way.

Prices in these files are as traded: not adjusted for later splits or bonus issues.
"""
from __future__ import annotations

import csv
import io
import json
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

BASE_URL = "https://nsearchives.nseindia.com/content"
UDIFF_FROM = date(2024, 7, 8)          # first day of the new stock file format
RECENT_DAYS_NOT_REMEMBERED = 7         # a missing file this recent may still appear
# Stock series in order of preference: EQ (normal), BE/BZ (trade-for-trade, when a stock is moved there)
SERIES_PREFERENCE = ("EQ", "BE", "BZ")
_MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")


# A file that times out is skipped (and asked again next run); this many in a row means NSE
# itself is down or blocking, and the run stops as before.
MAX_TIMEOUTS_IN_A_ROW = 5


class NseRefused(RuntimeError):
    """NSE answered with a refusal (403/429) or kept failing: stop, don't push on."""


class NseTimeout(NseRefused):
    """One NSE file did not arrive after 3 tries (time-outs or connection errors, not a refusal).

    A subclass of NseRefused, so callers that stop on any NSE trouble still do; the history
    walk catches it first and skips just that day."""


@dataclass(frozen=True)
class DayBar:
    open: float
    high: float
    low: float
    close: float
    volume: float


# --------------------------------------------------------------------------- URLs and file names

def equity_url(day: date) -> str:
    if day >= UDIFF_FROM:
        return f"{BASE_URL}/cm/BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"
    mon = _MONTHS[day.month - 1]
    return f"{BASE_URL}/historical/EQUITIES/{day.year}/{mon}/cm{day.day:02d}{mon}{day.year}bhav.csv.zip"


def equity_urls(day: date) -> list[str]:
    """Where to look for a day's stock file: its format's address, and near the format change the other one too."""
    urls = [equity_url(day)]
    if abs((day - UDIFF_FROM).days) <= 30:
        mon = _MONTHS[day.month - 1]
        old = f"{BASE_URL}/historical/EQUITIES/{day.year}/{mon}/cm{day.day:02d}{mon}{day.year}bhav.csv.zip"
        new = f"{BASE_URL}/cm/BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"
        urls.append(new if urls[0] == old else old)
    return urls


def index_url(day: date) -> str:
    return f"{BASE_URL}/indices/ind_close_all_{day:%d%m%Y}.csv"


SYMBOL_CHANGE_URL = f"{BASE_URL}/equities/symbolchange.csv"


# --------------------------------------------------------------------------- reading files

def _num(value) -> float | None:
    text = str(value or "").strip().replace(",", "")
    if not text or text == "-":
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _bar(o, h, l, c, v) -> DayBar | None:
    close = _num(c)
    if close is None or close <= 0:
        return None
    o, h, l = (_num(x) for x in (o, h, l))
    o = o if o and o > 0 else close
    h = max(x for x in (h, o, close) if x and x > 0)
    l = min(x for x in (l, o, close) if x and x > 0)
    return DayBar(o, h, l, close, max(_num(v) or 0.0, 0.0))


def unzip_text(content: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        name = archive.namelist()[0]
        return archive.read(name).decode("latin-1")


def parse_equity_file(text: str) -> dict[str, DayBar]:
    """{NSE symbol: bar} for one day's stock file, old or new format. One row per symbol (preferred series)."""
    reader = csv.DictReader(io.StringIO(text))
    reader.fieldnames = [f.strip() for f in reader.fieldnames or []]
    new_format = "TckrSymb" in reader.fieldnames
    best: dict[str, tuple[int, DayBar]] = {}
    for row in reader:
        if new_format:
            if (row.get("FinInstrmTp") or "").strip() != "STK":
                continue
            symbol, series = row.get("TckrSymb"), row.get("SctySrs")
            bar = _bar(row.get("OpnPric"), row.get("HghPric"), row.get("LwPric"), row.get("ClsPric"),
                       row.get("TtlTradgVol"))
        else:
            symbol, series = row.get("SYMBOL"), row.get("SERIES")
            bar = _bar(row.get("OPEN"), row.get("HIGH"), row.get("LOW"), row.get("CLOSE"), row.get("TOTTRDQTY"))
        symbol, series = (symbol or "").strip().upper(), (series or "").strip().upper()
        if not symbol or bar is None or series not in SERIES_PREFERENCE:
            continue
        rank = SERIES_PREFERENCE.index(series)
        if symbol not in best or rank < best[symbol][0]:
            best[symbol] = (rank, bar)
    return {symbol: bar for symbol, (_, bar) in best.items()}


def parse_index_file(text: str) -> dict[str, DayBar]:
    """{index name as NSE writes it, upper case: bar} for one day's index file."""
    reader = csv.DictReader(io.StringIO(text))
    reader.fieldnames = [f.strip() for f in reader.fieldnames or []]
    out: dict[str, DayBar] = {}
    for row in reader:
        name = (row.get("Index Name") or "").strip().upper()
        bar = _bar(row.get("Open Index Value"), row.get("High Index Value"), row.get("Low Index Value"),
                   row.get("Closing Index Value"), row.get("Volume"))
        if name and bar is not None:
            out.setdefault(name, bar)
    return out


def parse_symbol_changes(text: str) -> list[tuple[str, str, date]]:
    """[(old symbol, new symbol, first day under the new symbol)], oldest first."""
    out = []
    for row in csv.reader(io.StringIO(text)):
        if len(row) < 4 or row[1].strip().upper() == "OLD SYMBOL":
            continue
        try:
            when = datetime.strptime(row[3].strip(), "%d-%b-%Y").date()
        except ValueError:
            continue
        out.append((row[1].strip().upper(), row[2].strip().upper(), when))
    return sorted(out, key=lambda r: r[2])


def symbol_on(symbol: str, day: date, changes: list[tuple[str, str, date]]) -> str:
    """The NSE symbol a stock (known today as `symbol`) had on `day`, following renames backwards."""
    name = symbol.upper()
    for old, new, when in reversed(changes):
        if new == name and day < when:
            name = old
    return name


# --------------------------------------------------------------------------- trading days

def candidate_days(start: date, end: date) -> list[date]:
    """Days NSE may have published a file: every weekday, plus weekend sessions in the Bombay calendar
    (budget-day Saturdays, from 1997), plus Diwali dates from NSE's holiday list (config/calendars).

    Weekday holidays are tried too: a Diwali "Muhurat" session (a one-hour evening session, e.g.
    2024-11-01) has a file although the calendar lists the day as a holiday. A day without a file is
    tried once and then remembered (missing.json), so holidays cost one request each.
    """
    days = {start + timedelta(days=n) for n in range((end - start).days + 1)}
    days = {d for d in days if d.weekday() < 5}
    calendar_start = date(1997, 1, 1)
    if end >= calendar_start:
        try:
            import exchange_calendars as xcals
            cal = xcals.get_calendar("XBOM", start=calendar_start.isoformat())
            first, last = max(start, calendar_start), min(end, cal.last_session.date())
            if first <= last:
                days |= {ts.date() for ts in cal.sessions_in_range(first.isoformat(), last.isoformat())}
        except Exception:  # noqa: BLE001 - no calendar: weekdays only
            pass
    # Diwali Muhurat sessions, which can fall on a weekend (2026-11-08 is a Sunday), from NSE's holiday list.
    from .nse_holidays import diwali_days, load_holidays
    days |= {d for d in diwali_days(load_holidays()) if start <= d <= end}
    return sorted(days)


# --------------------------------------------------------------------------- downloading and keeping

Fetcher = Callable[[str], bytes | None]   # url -> content, None for "no such file" (404)


class Archive:
    """Downloaded NSE files kept on disk; each file is downloaded once."""

    def __init__(self, root: Path, user_agent: str, delay_seconds: float = 1.5,
                 fetch: Fetcher | None = None, today: date | None = None, log=None) -> None:
        self.root = Path(root)
        self.user_agent = user_agent
        self.delay = delay_seconds
        self._fetch = fetch or self._http_get
        self._last_request = 0.0
        self.today = today or date.today()
        self.log = log or (lambda *a, **k: None)
        self.downloads = 0
        self.timeouts_in_a_row = 0
        self.skipped: dict[str, list[str]] = {"equities": [], "indices": []}
        self._missing_path = self.root / "missing.json"
        self.missing: dict[str, set[str]] = {"equities": set(), "indices": set()}
        if self._missing_path.exists():
            try:
                raw = json.loads(self._missing_path.read_text(encoding="utf-8"))
                self.missing = {k: set(raw.get(k) or []) for k in ("equities", "indices")}
            except (OSError, ValueError):
                pass

    # ---- network

    def _http_get(self, url: str) -> bytes | None:
        wait = self.delay - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        last_error: Exception | None = None
        for attempt in range(3):
            self._last_request = time.monotonic()
            request = urllib.request.Request(url, headers={"User-Agent": self.user_agent})
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    return response.read()
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    return None
                if exc.code in (403, 429):
                    raise NseRefused(f"NSE answered {exc.code} for {url}: stopping; try again later") from exc
                last_error = exc
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                last_error = exc
            time.sleep(10 * (attempt + 1))
        raise NseTimeout(f"NSE did not answer for {url} after 3 tries: {last_error}")


    # ---- files kept on disk

    def _path(self, kind: str, day: date) -> Path:
        suffix = ".csv.zip" if kind == "equities" else ".csv"
        return self.root / kind / str(day.year) / f"{day:%Y%m%d}{suffix}"

    def has(self, kind: str, day: date) -> bool:
        return self._path(kind, day).exists()

    def is_missing(self, kind: str, day: date) -> bool:
        return day.isoformat() in self.missing[kind]

    def day_text(self, kind: str, day: date, download: bool = True) -> str | None:
        """The day's file as text: from disk, else downloaded and kept. None if NSE has no file."""
        path = self._path(kind, day)
        if not path.exists():
            if not download or self.is_missing(kind, day):
                return None
            content = None
            try:
                for url in (equity_urls(day) if kind == "equities" else [index_url(day)]):
                    content = self._fetch(url)
                    self.downloads += 1
                    if content is not None:
                        break
            except NseTimeout as exc:
                # One file NSE never serves must not stop a run of thousands: skip the day
                # (not remembered as missing, so the next run asks again) unless NSE keeps
                # timing out, which means NSE itself is down.
                self.timeouts_in_a_row += 1
                if self.timeouts_in_a_row >= MAX_TIMEOUTS_IN_A_ROW:
                    raise NseRefused(f"{exc} ({self.timeouts_in_a_row} files in a row): stopping") from exc
                self.skipped[kind].append(day.isoformat())
                self.log("nse_file_skipped", kind=kind, day=day.isoformat(), error=str(exc))
                return None
            self.timeouts_in_a_row = 0
            if content is None:
                if (self.today - day).days > RECENT_DAYS_NOT_REMEMBERED:
                    self.missing[kind].add(day.isoformat())
                return None
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            self.log("nse_file_downloaded", kind=kind, day=day.isoformat(), bytes=len(content))
        content = path.read_bytes()
        try:
            return unzip_text(content) if kind == "equities" else content.decode("latin-1")
        except (zipfile.BadZipFile, IndexError):
            path.unlink(missing_ok=True)   # a broken download: fetch it again next run
            self.log("nse_file_broken", kind=kind, day=day.isoformat())
            return None

    def save_missing(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self._missing_path.write_text(
            json.dumps({k: sorted(v) for k, v in self.missing.items()}, indent=1), encoding="utf-8")

    def symbol_changes(self, max_age_days: int = 7) -> list[tuple[str, str, date]]:
        """NSE's list of symbol changes, refreshed when older than `max_age_days`."""
        path = self.root / "symbolchange.csv"
        fresh = path.exists() and (time.time() - path.stat().st_mtime) < max_age_days * 86400
        if not fresh:
            try:
                content = self._fetch(SYMBOL_CHANGE_URL)
                self.downloads += 1
                if content:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(content)
            except NseRefused:
                if not path.exists():
                    raise
        if not path.exists():
            return []
        return parse_symbol_changes(path.read_bytes().decode("latin-1"))
