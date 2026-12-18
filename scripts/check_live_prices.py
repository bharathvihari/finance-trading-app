"""Check every live-price source on its own: which ones answer, and with what.

Run from the repo root (reads .env):
    .venv\\Scripts\\python.exe scripts\\check_live_prices.py

Asks a few US and Indian instruments from each source in turn (IBKR, Alpaca, Finnhub, Yahoo, Google
Sheet), not as a chain, so a source that stopped working shows up even while the others cover for it.
Sources without keys in .env are listed as "not set up". Exit code 1 if no source answered at all.

Google: current GOOGLEFINANCE prices are allowed through the Sheets API (historical ones are not and
show #N/A, which the lookup treats as "no price"): https://support.google.com/docs/answer/3093281
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "api"))

from app.core.config import settings  # noqa: E402
from app.lib import live_prices as lp  # noqa: E402

SAMPLES = [
    lp.Quote("AAPL.NASDAQ", "AAPL", "NASDAQ", "equity"),
    lp.Quote("SPY.ARCA", "SPY", "ARCA", "equity"),
    lp.Quote("^NDX.NASDAQ", "NDX", "NASDAQ", "index"),
    lp.Quote("RELIANCE.NSE", "RELIANCE", "NSE", "equity"),
    lp.Quote("^NIFTY50.NSE", "NIFTY50", "NSE", "index", yahoo="^NSEI"),
    lp.Quote("^SENSEX.BSE", "SENSEX", "BSE", "index", yahoo="^BSESN"),
]


def sources() -> list[tuple[str, object, callable]]:
    host, port, client_id = lp.ib_settings(settings.nautilus_sync_config)
    out = [("IBKR", lambda qs: lp.fetch_ib(qs, host, port, client_id), lambda q: not q.indian)]
    set_up = {s.name: s for s in lp.free_sources(settings)}
    for name in ("Alpaca", "Finnhub"):
        s = set_up.get(name)
        out.append((name, s.fetch if s else None, s.covers if s else None))
    out.append(("Yahoo", lp.fetch_yahoo, lambda q: True))
    s = set_up.get("Google Finance")
    out.append(("Google Sheet", s.fetch if s else None, s.covers if s else None))
    return out


def main() -> int:
    any_price = False
    for name, fetch, covers in sources():
        if fetch is None:
            print(f"{name:13} not set up (no keys in .env)")
            continue
        asked = [q for q in SAMPLES if covers(q)]
        started = time.monotonic()
        try:
            got = fetch(asked)
            error = ""
        except Exception as exc:  # noqa: BLE001 - report it, go on with the next source
            got, error = {}, f"{type(exc).__name__}: {exc}"
        seconds = time.monotonic() - started
        any_price = any_price or bool(got)
        print(f"{name:13} {len(got)}/{len(asked)} answered in {seconds:.1f}s" + (f"  ERROR {error[:150]}" if error else ""))
        for q in asked:
            p = got.get(q.id)
            print(f"    {q.id:16} " + (f"{p.price:>12,.2f}  trading day {p.session.date()}  ({p.source})" if p else "-"))
    return 0 if any_price else 1


if __name__ == "__main__":
    sys.exit(main())
