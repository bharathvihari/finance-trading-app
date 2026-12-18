"""Check every live-price source on its own: which ones answer, and with what.

Run from the repo root (reads .env):
    .venv\\Scripts\\python.exe scripts\\check_live_prices.py
    .venv\\Scripts\\python.exe scripts\\check_live_prices.py --quiet --save data/nautilus_catalog/live_sources_check.json

Asks a few US and Indian instruments, spot gold and the dollar-rupee rate from each source in turn (IBKR,
Alpaca, Finnhub, Yahoo, Google Sheet, gold-api.com), not as a chain, so a source that stopped working shows
up even while the others cover for it. Sources without keys in .env are listed as "not set up".

The nightly scheduler runs it with --save after the sync (after_sync.check_live_sources), so a broken
connection or an expired key shows in the data health widget ("Live prices: <source>" rows) before the
moment a widget needs that source. Markets are usually closed then: the sources answer with the last price,
which is enough to prove the connection works.

Exit code 1 if no source answered at all.

Google: current GOOGLEFINANCE prices are allowed through the Sheets API (historical ones are not and
show #N/A, which the lookup treats as "no price"): https://support.google.com/docs/answer/3093281
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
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
    lp.Quote("XAUUSD.SPOT", "XAUUSD", "SPOT", "commodity"),
    lp.Quote("USDINR.FX", "USDINR", "FX", "fx", yahoo="INR=X", google="CURRENCY:USDINR"),
]


def sources() -> list[tuple[str, object, callable]]:
    """(name, fetch or None when not set up, which samples it covers), in the live chain's order."""
    host, port, client_id = lp.ib_settings(settings.nautilus_sync_config)
    out = [("IBKR", lambda qs: lp.fetch_ib(qs, host, port, client_id),
            lambda q: not q.indian and q.asset_class != "fx")]
    set_up = {s.name: s for s in lp.free_sources(settings)}
    for name, label in (("Alpaca", "Alpaca"), ("Finnhub", "Finnhub")):
        s = set_up.get(name)
        out.append((label, s.fetch if s else None, s.covers if s else None))
    out.append(("Yahoo", lp.fetch_yahoo, lambda q: q.asset_class != "commodity"))
    for name, label in (("Google Finance", "Google Sheet"), ("gold-api.com", "gold-api.com")):
        s = set_up.get(name)
        out.append((label, s.fetch if s else None, s.covers if s else None))
    return out


def check() -> list[dict]:
    results = []
    for name, fetch, covers in sources():
        row: dict = {"source": name, "checked_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        if fetch is None:
            results.append({**row, "set_up": False})
            continue
        asked = [q for q in SAMPLES if covers(q)]
        started = time.monotonic()
        try:
            got, error = fetch(asked), ""
        except Exception as exc:  # noqa: BLE001 - report it, go on with the next source
            got, error = {}, f"{type(exc).__name__}: {exc}"
        results.append({**row, "set_up": True, "asked": len(asked), "answered": len(got),
                        "seconds": round(time.monotonic() - started, 1), "error": error[:300],
                        "prices": {q.id: ({"price": got[q.id].price, "day": str(got[q.id].session.date()),
                                           "source": got[q.id].source} if q.id in got else None) for q in asked}})
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check every live-price source on its own")
    parser.add_argument("--save", help="Write the results as JSON to this file (read by the data health widget)")
    parser.add_argument("--quiet", action="store_true", help="Print only one line per source")
    args = parser.parse_args(argv)

    results = check()
    for r in results:
        if not r["set_up"]:
            print(f"{r['source']:13} not set up (no keys in .env)")
            continue
        print(f"{r['source']:13} {r['answered']}/{r['asked']} answered in {r['seconds']:.1f}s"
              + (f"  ERROR {r['error'][:150]}" if r["error"] else ""))
        if not args.quiet:
            for qid, p in r["prices"].items():
                print(f"    {qid:16} " + (f"{p['price']:>12,.4f}  trading day {p['day']}  ({p['source']})" if p else "-"))
    if args.save:
        path = Path(args.save)
        path = path if path.is_absolute() else ROOT / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"checked_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                    "sources": results}, indent=1), encoding="utf-8")
    return 0 if any(r.get("answered") for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
