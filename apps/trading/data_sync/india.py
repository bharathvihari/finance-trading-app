"""Indian stocks and indices into the Nautilus catalog (ADR-020).

    cd apps/trading
    python -m data_sync.india history [--symbols RELIANCE,TCS] [--from 2015-01-01] [--to 2015-12-31]
    python -m data_sync.india daily   [--symbols RELIANCE]
    python -m data_sync.india status

history  NSE's public archive of daily price files (data_sync.nse_archive), from `india.history_start`
         to today. Each day's file is downloaded once and kept in `india.archive_dir`, so a stock added to
         the list later is filled from the kept files without downloading again. Renamed stocks are
         followed through NSE's symbol change list (ZOMATO -> ETERNAL). Indices come from NSE's daily index
         files (from about 2012) and, for the years before, from Yahoo. Restartable: a stopped run picks up
         where it left off.
daily    The newest days from Yahoo ("RELIANCE.NS", "^NSEI") for every Indian stock and index, run by the
         nightly scheduler after the US sync. The last few stored days are compared with Yahoo's; a
         difference (usually a split or bonus issue Yahoo has already applied) is recorded, never overwritten.
status   What is stored per instrument.

Bars are stored as traded, like the IB bars: "RELIANCE.NSE-1-DAY-LAST-EXTERNAL", "^NIFTY50.NSE-...", with
ts_event = the trading date 00:00 UTC. Charts adjust for splits and bonus issues when they read them
(ADR-017), from the events `jobs.fetch_events` loads from Yahoo, which lists bonus issues as splits.

Run state (history progress, overlap mismatches, errors) is kept in <catalog>/india_state.json; the data
health widget reads it next to sync_state.json.

Exit codes: 0 success, 1 some instruments failed, 2 NSE refused downloads, 3 bad usage.
"""
from __future__ import annotations

import argparse
import json
import sys
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

import pandas as pd
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.objects import Price, Quantity

from .catalog_store import CatalogStore
from .config import IndiaConfig, SyncConfig, default_config_path, load_sync_config, repo_root, resolve_path
from .jsonl_logger import JsonlLogger
from .nse_archive import Archive, DayBar, NseRefused, candidate_days, parse_equity_file, parse_index_file, symbol_on
from .state import utc_now_iso

DAY_NS = 86_400_000_000_000
PRICE_PRECISION = 2
SIZE_PRECISION = 0
KOLKATA = ZoneInfo("Asia/Kolkata")
# Yahoo's bar for today counts only after the close (15:30 IST) has settled.
CLOSE_SETTLED = (16, 30)
YAHOO_HISTORY_START = date(1990, 1, 1)

YahooFetcher = Callable[[str, date, date], pd.DataFrame]


# --------------------------------------------------------------------------- instruments

def catalog_symbol(symbol: str) -> str:
    """Name in the catalog: "&" becomes "_" ("M&M" -> "M_M"), because the catalog's queries cannot take "&".

    NSE symbols never contain "_", so the label can turn it back.
    """
    return symbol.replace("&", "_")


@dataclass(frozen=True)
class IndiaInstrument:
    symbol: str          # NSE symbol today ("RELIANCE", "M&M") or index name in the catalog ("NIFTY50")
    exchange: str        # "NSE"
    asset_class: str     # "equity" | "index"
    priority: bool
    yahoo: str           # "RELIANCE.NS", "^NSEI"
    nse_name: str = ""   # index name in NSE's index file ("NIFTY 50", upper case); "" = Yahoo only

    @property
    def instrument_id(self) -> str:
        return f"{'^' if self.asset_class == 'index' else ''}{catalog_symbol(self.symbol)}.{self.exchange}"

    def bar_type(self, bar_spec: str = "1-DAY-LAST") -> BarType:
        return BarType.from_str(f"{self.instrument_id}-{bar_spec}-EXTERNAL")


def india_instruments(india: IndiaConfig) -> list[IndiaInstrument]:
    """Priority first, config order kept, duplicates dropped."""
    items: list[IndiaInstrument] = []
    for symbols, priority in ((india.equities.priority_symbols, True), (india.equities.symbols, False)):
        for symbol in symbols:
            sym = str(symbol).strip().upper()
            if sym:
                items.append(IndiaInstrument(sym, "NSE", "equity", priority, f"{sym}.NS"))
    for entry in india.indices:
        items.append(IndiaInstrument(entry.symbol.strip().upper().replace(" ", ""), entry.exchange.strip().upper(),
                                     "index", entry.priority, entry.yahoo.strip(), entry.nse_name.strip().upper()))
    ordered = [i for i in items if i.priority] + [i for i in items if not i.priority]
    seen: dict[str, IndiaInstrument] = {}
    for item in ordered:
        seen.setdefault(item.instrument_id, item)
    return list(seen.values())


def filter_items(items: list[IndiaInstrument], symbols: list[str] | None) -> list[IndiaInstrument]:
    if not symbols:
        return items
    wanted = {s.strip().upper() for s in symbols if s.strip()}
    return [i for i in items if {i.symbol, i.instrument_id.upper(), i.yahoo.upper()} & wanted]


# --------------------------------------------------------------------------- bars

def make_bar(bar_type: BarType, day: date, bar: DayBar) -> Bar:
    o, h, l, c = (round(x, PRICE_PRECISION) for x in (bar.open, bar.high, bar.low, bar.close))
    ts_event = pd.Timestamp(day, tz="UTC").value
    return Bar(
        bar_type,
        Price(o, PRICE_PRECISION), Price(max(h, o, c, l), PRICE_PRECISION),
        Price(min(l, o, c, h), PRICE_PRECISION), Price(c, PRICE_PRECISION),
        Quantity(round(bar.volume, SIZE_PRECISION), SIZE_PRECISION),
        ts_event, ts_event + DAY_NS - 1,
    )


def frame_day_bars(frame: pd.DataFrame, allow_zero_volume: bool) -> dict[date, DayBar]:
    """Yahoo frame (index = date; open/high/low/close/volume) -> {day: bar}, rows without a price dropped."""
    out: dict[date, DayBar] = {}
    for day, row in frame.iterrows():
        try:
            o, h, l, c, v = (float(row[k]) for k in ("open", "high", "low", "close", "volume"))
        except (TypeError, ValueError):
            continue
        if not (c > 0) or c != c:   # NaN check
            continue
        v = 0.0 if v != v else v
        if v <= 0 and not allow_zero_volume:
            continue
        out[day if isinstance(day, date) else pd.Timestamp(day).date()] = DayBar(
            o if o > 0 else c, h if h > 0 else c, l if l > 0 else c, c, max(v, 0.0))
    return out


def last_settled_day(now_utc: datetime | None = None) -> date:
    """Newest day whose close can be stored: today once 16:30 IST has passed, otherwise yesterday."""
    local = (now_utc or datetime.now(timezone.utc)).astimezone(KOLKATA)
    if (local.hour, local.minute) >= CLOSE_SETTLED:
        return local.date()
    return local.date() - timedelta(days=1)


def stored_last_day(store: CatalogStore, bar_type: BarType) -> date | None:
    ts = store.last_bar_ts(bar_type)
    return None if ts is None else pd.Timestamp(ts).tz_convert("UTC").date()


def stored_first_day(store: CatalogStore, bar_type: BarType) -> date | None:
    ts = store.first_bar_ts(bar_type)
    return None if ts is None else ts.date()


# --------------------------------------------------------------------------- state

class IndiaState:
    """<catalog>/india_state.json: {"instruments": {id: {...}}, "runs": {"india_history": {...}, ...}}."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}
        self.data.setdefault("instruments", {})
        self.data.setdefault("runs", {})

    def instrument(self, instrument_id: str) -> dict:
        return self.data["instruments"].setdefault(instrument_id, {})

    def run_start(self, mode: str) -> None:
        run = self.data["runs"].setdefault(mode, {})
        run.update(last_status="running", last_run_utc=utc_now_iso())
        self.save()

    def run_end(self, mode: str, summary: dict) -> None:
        run = self.data["runs"].setdefault(mode, {})
        ok = not summary.get("errors")
        run.update(last_status="success" if ok else "failed", last_summary=summary)
        if ok:
            run["last_success_utc"] = utc_now_iso()
        self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1, default=str), encoding="utf-8")
        tmp.replace(self.path)


# --------------------------------------------------------------------------- history (NSE files)

def run_history(india: IndiaConfig, store: CatalogStore, archive: Archive, state: IndiaState,
                items: list[IndiaInstrument], log: Callable, start: date | None = None,
                end: date | None = None, yahoo: YahooFetcher | None = None,
                bar_spec: str = "1-DAY-LAST", force: bool = False) -> dict:
    """Fill each instrument's history from the NSE files (downloaded once, kept on disk)."""
    end = min(end or last_settled_day(), last_settled_day())
    summary: dict = {"written": {}, "errors": [], "downloads": 0}
    equities = [i for i in items if i.asset_class == "equity"]
    indices = [i for i in items if i.asset_class == "index"]

    def through(item: IndiaInstrument) -> date | None:
        if force or start is not None:
            return None
        value = state.instrument(item.instrument_id).get("history_through")
        return date.fromisoformat(value) if value else None

    collected: dict[str, dict[date, DayBar]] = {i.instrument_id: {} for i in items}
    changes = archive.symbol_changes() if equities else []

    def walk(kind: str, group: list[IndiaInstrument], first: date, parse, name_on) -> None:
        if not group:
            return
        done = {i.instrument_id: through(i) for i in group}
        days = candidate_days(first, end)
        log("india_history_walk", kind=kind, first=first.isoformat(), last=end.isoformat(), days=len(days))
        for n, day in enumerate(days, start=1):
            todo = [i for i in group if done[i.instrument_id] is None or day > done[i.instrument_id]]
            if not todo:
                continue
            text = archive.day_text(kind, day)
            if text is not None:
                rows = parse(text)
                for item in todo:
                    bar = rows.get(name_on(item, day))
                    if bar is not None:
                        collected[item.instrument_id][day] = bar
            if n % 250 == 0:
                archive.save_missing()
                log("india_history_progress", kind=kind, day=day.isoformat(), done=n, of=len(days),
                    downloads=archive.downloads)

    walk("equities", equities, max(start or india.history_start, india.history_start), parse_equity_file,
         lambda item, day: symbol_on(item.symbol, day, changes))
    walk("indices", [i for i in indices if i.nse_name],
         max(start or india.index_history_start, india.index_history_start), parse_index_file,
         lambda item, day: item.nse_name)
    archive.save_missing()
    summary["downloads"] = archive.downloads

    for item in items:
        bar_type = item.bar_type(bar_spec)
        st = state.instrument(item.instrument_id)
        bars_by_day = collected[item.instrument_id]
        try:
            if item.asset_class == "index" and yahoo is not None:
                # Before NSE's index files start (and for Yahoo-only indices): Yahoo. Indices have no splits.
                first_nse = min(bars_by_day) if bars_by_day else stored_first_day(store, bar_type)
                yahoo_end = (first_nse - timedelta(days=1)) if first_nse else end
                if not st.get("yahoo_history_done") or force:
                    frame = yahoo(item.yahoo, YAHOO_HISTORY_START, yahoo_end)
                    for day, bar in frame_day_bars(frame, allow_zero_volume=True).items():
                        bars_by_day.setdefault(day, bar)
                    st["yahoo_history_done"] = True
            bars = [make_bar(bar_type, day, bar) for day, bar in sorted(bars_by_day.items())]
            written = store.write_bars(bars) if bars else 0
            if written:
                store.consolidate_bars(bar_type)
            summary["written"][item.instrument_id] = written
            first, last = stored_first_day(store, bar_type), stored_last_day(store, bar_type)
            if start is None:   # a run limited with --from does not count as the full history
                st.update(history_through=end.isoformat(), history_complete=True)
            st.update(first_day=first.isoformat() if first else None,
                      last_day=last.isoformat() if last else None, last_error=None)
            if last is None:
                st["last_error"] = (f"no rows for {item.symbol} in NSE's files"
                                    + ("" if item.asset_class == "equity" else f" or Yahoo ({item.yahoo})")
                                    + "; check the symbol")
                summary["errors"].append(item.instrument_id)
            log("india_history_stored", instrument=item.instrument_id, written=written,
                first=st["first_day"], last=st["last_day"])
        except Exception as exc:  # noqa: BLE001 - one instrument must not stop the others
            st["last_error"] = str(exc)
            summary["errors"].append(item.instrument_id)
            log("india_history_error", instrument=item.instrument_id, error=str(exc))
    state.save()
    return summary


# --------------------------------------------------------------------------- daily (Yahoo)

def run_daily(india: IndiaConfig, store: CatalogStore, state: IndiaState, items: list[IndiaInstrument],
              yahoo: YahooFetcher, log: Callable, now_utc: datetime | None = None,
              bar_spec: str = "1-DAY-LAST") -> dict:
    """Store the newest days from Yahoo; compare re-read days with what is stored."""
    end = last_settled_day(now_utc)
    summary: dict = {"written": {}, "errors": [], "mismatches": []}
    for item in items:
        bar_type = item.bar_type(bar_spec)
        st = state.instrument(item.instrument_id)
        try:
            last = stored_last_day(store, bar_type)
            begin = (last - timedelta(days=india.daily_overlap_days)) if last else \
                (end - timedelta(days=india.daily_new_stock_days))

            got = frame_day_bars(yahoo(item.yahoo, begin, end), allow_zero_volume=item.asset_class == "index")
            got = {d: b for d, b in got.items() if d <= end}
            stored = {pd.Timestamp(b.ts_event, tz="UTC").date(): b.close.as_double()
                      for b in store.read_bars(bar_type, pd.Timestamp(begin, tz="UTC"), None)} if last else {}
            differ = []
            for day, bar in sorted(got.items()):
                old = stored.get(day)
                if old and abs(bar.close / old - 1) * 100 > india.mismatch_tolerance_pct:
                    differ.append({"day": day.isoformat(), "stored": old, "yahoo": round(bar.close, 4)})
            if differ:
                st.update(overlap_mismatch=differ, overlap_mismatch_utc=utc_now_iso())
                summary["mismatches"].append(item.instrument_id)
                log("india_overlap_mismatch", instrument=item.instrument_id, days=differ)
            new = [make_bar(bar_type, d, b) for d, b in sorted(got.items()) if d not in stored]
            written = store.write_bars(new) if new else 0
            if written:
                store.consolidate_bars(bar_type)
            newest = stored_last_day(store, bar_type)
            st.update(last_day=newest.isoformat() if newest else None, last_error=None,
                      last_daily_utc=utc_now_iso())
            summary["written"][item.instrument_id] = written
            log("india_daily_stored", instrument=item.instrument_id, written=written, last=st["last_day"])
        except Exception as exc:  # noqa: BLE001
            st["last_error"] = str(exc)
            summary["errors"].append(item.instrument_id)
            log("india_daily_error", instrument=item.instrument_id, error=str(exc))
    state.save()
    return summary


# --------------------------------------------------------------------------- command line

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="data_sync.india", description="Indian stocks: NSE history, Yahoo daily")
    parser.add_argument("--config", default=str(default_config_path()))
    parser.add_argument("--catalog", help="Catalog folder (default: catalog.path from the config)")
    parser.add_argument("--archive", help="Folder for NSE's files (default: india.archive_dir)")
    parser.add_argument("--quiet", action="store_true", help="Do not echo JSON log lines")
    sub = parser.add_subparsers(dest="command", required=True)
    p_hist = sub.add_parser("history", help="Fill history from NSE's daily files (restartable)")
    p_hist.add_argument("--symbols", help="Comma-separated subset, e.g. RELIANCE,TCS,NIFTY50")
    p_hist.add_argument("--from", dest="start", help="First day, YYYY-MM-DD (default: india.history_start)")
    p_hist.add_argument("--to", dest="end", help="Last day, YYYY-MM-DD (default: today)")
    p_hist.add_argument("--force", action="store_true", help="Re-read every day, even ones already done")
    p_daily = sub.add_parser("daily", help="Newest days from Yahoo (nightly)")
    p_daily.add_argument("--symbols", help="Comma-separated subset")
    sub.add_parser("status", help="What is stored per instrument")
    return parser


def _symbols(value: str | None) -> list[str] | None:
    return [s for s in value.split(",") if s.strip()] if value else None


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg: SyncConfig = load_sync_config(args.config)
    root = repo_root()
    if not cfg.india.enabled:
        print("india.enabled is false in the config: nothing to do.", file=sys.stderr)
        return 0 if args.command == "daily" else 3
    catalog_path = Path(args.catalog) if args.catalog else resolve_path(root, cfg.catalog.path)
    store = CatalogStore(catalog_path)
    state = IndiaState(catalog_path / "india_state.json")
    items = filter_items(india_instruments(cfg.india), _symbols(getattr(args, "symbols", None)))
    bar_spec = cfg.bars.bar_spec

    if args.command == "status":
        for item in items:
            st = state.instrument(item.instrument_id)
            bar_type = item.bar_type(bar_spec)
            first, last = stored_first_day(store, bar_type), stored_last_day(store, bar_type)
            print(f"{item.instrument_id:22} {first or '-'} .. {last or '-'}"
                  + (f"  ERROR: {st['last_error']}" if st.get("last_error") else "")
                  + ("  overlap mismatch" if st.get("overlap_mismatch") else ""))
        return 0

    logger = JsonlLogger("india_sync", resolve_path(root, cfg.logging.log_dir), echo=not args.quiet)
    logger.run_id = uuid.uuid4().hex[:12]
    from .yahoo_fallback import fetch_yahoo
    mode = f"india_{args.command}"
    state.run_start(mode)
    try:
        if args.command == "history":
            archive = Archive(Path(args.archive) if args.archive else resolve_path(root, cfg.india.archive_dir),
                              cfg.india.user_agent, cfg.india.request_delay_seconds, log=logger.log)
            try:
                summary = run_history(
                    cfg.india, store, archive, state, items, logger.log,
                    start=date.fromisoformat(args.start) if args.start else None,
                    end=date.fromisoformat(args.end) if args.end else None,
                    yahoo=fetch_yahoo, bar_spec=bar_spec, force=args.force)
            except NseRefused as exc:
                archive.save_missing()
                state.run_end(mode, {"errors": [str(exc)]})
                logger.log("india_nse_refused", error=str(exc))
                print(str(exc), file=sys.stderr)
                return 2
        else:
            summary = run_daily(cfg.india, store, state, items, fetch_yahoo, logger.log, bar_spec=bar_spec)
        state.run_end(mode, summary)
        logger.log("india_run_end", mode=mode, errors=summary.get("errors"),
                   written=sum((summary.get("written") or {}).values()))
        return 1 if summary.get("errors") else 0
    finally:
        logger.close()


if __name__ == "__main__":
    sys.exit(main())
