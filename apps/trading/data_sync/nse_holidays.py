"""NSE's list of trading holidays, read about once a year and kept in the repo (config/calendars/nse_holidays.csv).

    cd apps/trading
    python -m data_sync.nse_holidays update [--force]
    python -m data_sync.nse_holidays show

NSE publishes the coming year's holidays (stock segment, "CM") on its website, usually in December. The list
is public; this reads it the way a person would copy it into a diary, with an honest User-Agent, and stops at
once if NSE refuses. Nothing else is read from nseindia.com. When it asks:
- next year's list: on five December dates (DECEMBER_DAYS: the 1st, 8th, 15th, 22nd and 29th) until it is
  there, so one bad day at NSE does not lose the year; a night the job did not run is caught up the next night;
- the current year's list, only if the kept file lacks it (a new install): at most once a week.

The free Bombay calendar (exchange_calendars "XBOM") stays the base; this list adds holidays NSE announces at
short notice (an election day, for example) before the free calendar catches up.

Diwali "Muhurat" trading: on Diwali (a holiday in the list) NSE holds a short evening session of about an hour,
which has its own daily prices, sometimes on a weekend. NSE's list does not give its time (NSE announces it in
a circular shortly before); `diwali_days` picks out the Diwali dates so the price download also tries them.

The nightly scheduler runs `update` as an after-sync step (after_sync.nse_holidays); it does nothing on all
other nights.
Exit codes: 0 up to date or updated, 1 the list could not be read, 3 bad usage.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable

from .config import default_config_path, load_sync_config, repo_root, resolve_path

HOLIDAY_URL = "https://www.nseindia.com/api/holiday-master?type=trading"
USER_AGENT = "finance-trading-app/1.0 (yearly trading-holiday list, personal use)"
SEGMENT = "CM"                         # capital market (stocks)
RETRY_DAYS = 7                         # current year missing: ask again at most once a week
DECEMBER_DAYS = (1, 8, 15, 22, 29)     # next year's list: asked on (or the first night after) these dates
HOLIDAY_FILE = Path("config") / "calendars" / "nse_holidays.csv"
CHECK_FILE = "nse_holidays_check.json"   # in the catalog folder: when NSE was last asked (not in git)
# Laxmi Pujan is the Diwali day with the Muhurat session; NSE marks it with "*" in its list.
DIWALI_WORDS = ("laxmi", "lakshmi", "muhurat")


class NseRefusedHolidays(RuntimeError):
    pass


def holiday_file() -> Path:
    return repo_root() / HOLIDAY_FILE


def load_holidays(path: Path | None = None) -> dict[date, str]:
    """{day: description} from the kept file; {} if there is none."""
    path = path or holiday_file()
    try:
        with open(path, encoding="utf-8", newline="") as handle:
            return {date.fromisoformat(row["date"]): row.get("description", "") for row in csv.DictReader(handle)}
    except (OSError, KeyError, ValueError):
        return {}


def save_holidays(holidays: dict[date, str], path: Path | None = None) -> None:
    path = path or holiday_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["date", "weekday", "description"])
    for day in sorted(holidays):
        writer.writerow([day.isoformat(), day.strftime("%A"), holidays[day]])
    path.write_text(buffer.getvalue(), encoding="utf-8")


def diwali_days(holidays: dict[date, str]) -> list[date]:
    """Diwali dates in the list: a short "Muhurat" session may trade on them, weekends included."""
    return sorted(d for d, text in holidays.items()
                  if any(w in text.lower() for w in DIWALI_WORDS) or text.rstrip().endswith("*"))


def parse_nse(body: dict) -> dict[date, str]:
    """NSE's answer {"CM": [{"tradingDate": "26-Jan-2026", "description": "Republic Day", ...}], ...}.

    If NSE ever fills a special session time ("morning_session" / "evening_session"), it is kept in the
    description, e.g. "Diwali Laxmi Pujan (evening session 18:00-19:00)".
    """
    out: dict[date, str] = {}
    for row in body.get(SEGMENT) or []:
        text = str(row.get("description") or "").strip()
        sessions = [f"{k.split('_')[0]} session {row[k]}" for k in ("morning_session", "evening_session") if row.get(k)]
        if sessions:
            text += f" ({'; '.join(sessions)})"
        out[datetime.strptime(row["tradingDate"].strip(), "%d-%b-%Y").date()] = text
    return out


def fetch_nse(http=None) -> dict[date, str]:
    import requests

    http = http or requests
    response = http.get(HOLIDAY_URL, timeout=30, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    if response.status_code in (401, 403, 429):
        raise NseRefusedHolidays(f"NSE refused the holiday list (HTTP {response.status_code}); not retried")
    response.raise_for_status()
    return parse_nse(response.json())


def due(today: date, holidays: dict[date, str], last_asked: date | None) -> str | None:
    """Why NSE should be asked today, or None."""
    have = {d.year for d in holidays}
    if today.year not in have and (last_asked is None or (today - last_asked).days >= RETRY_DAYS):
        return f"no list for {today.year}"
    if today.month == 12 and today.year + 1 not in have:
        slots = [date(today.year, 12, d) for d in DECEMBER_DAYS if d <= today.day]
        if slots and (last_asked is None or last_asked < slots[-1]):
            return f"December check for {today.year + 1} (slot {slots[-1].isoformat()})"
    return None


def update(today: date, check_path: Path, fetch: Callable[[], dict[date, str]], path: Path | None = None,
           force: bool = False, log: Callable = print) -> dict:
    """Ask NSE only when `due` says so (or with force). Returns what happened."""
    holidays = load_holidays(path)
    try:
        last = date.fromisoformat(json.loads(check_path.read_text(encoding="utf-8"))["last_asked"])
    except (OSError, ValueError, KeyError):
        last = None
    reason = "forced" if force else due(today, holidays, last)
    if reason is None:
        return {"asked": False, "years": sorted({d.year for d in holidays}), "last_asked": last}
    check_path.parent.mkdir(parents=True, exist_ok=True)
    check_path.write_text(json.dumps({"last_asked": today.isoformat()}), encoding="utf-8")
    got = fetch()
    changed = {d: t for d, t in got.items() if holidays.get(d) != t}
    if changed:
        holidays.update(got)
        save_holidays(holidays, path)
    log(f"NSE holiday list ({reason}): {len(got)} days for {sorted({d.year for d in got})}, "
        f"{len(changed)} new or changed")
    return {"asked": True, "reason": reason, "changed": len(changed), "years": sorted({d.year for d in holidays})}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="data_sync.nse_holidays", description="NSE's trading holidays")
    parser.add_argument("--config", default=str(default_config_path()))
    sub = parser.add_subparsers(dest="command", required=True)
    p_update = sub.add_parser("update", help="Read NSE's list when it is due (December dates, or a missing year)")
    p_update.add_argument("--force", action="store_true", help="Ask NSE now")
    sub.add_parser("show", help="Print the kept list")
    args = parser.parse_args(argv)

    if args.command == "show":
        holidays = load_holidays()
        diwali = set(diwali_days(holidays))
        for day, text in sorted(holidays.items()):
            print(day.isoformat(), day.strftime("%a"), text, "  <- Muhurat session possible" if day in diwali else "")
        return 0
    cfg = load_sync_config(args.config)
    check_path = resolve_path(repo_root(), cfg.catalog.path) / CHECK_FILE
    try:
        result = update(datetime.now(timezone.utc).date(), check_path, fetch_nse, force=args.force)
    except Exception as exc:  # noqa: BLE001 - the free calendar still covers the year
        print(f"NSE holiday list not read: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
