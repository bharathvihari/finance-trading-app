"""Live price lookup: IBKR first, Yahoo as backup, 15-minute cache, widget priority marker."""
from datetime import datetime, timezone

import pandas as pd

from app.lib import live_prices as lp

Q = [lp.Quote("SPY.ARCA", "SPY", "ARCA", "equity"), lp.Quote("NVDA.NASDAQ", "NVDA", "NASDAQ", "equity"),
     lp.Quote("^DJI.CME", "INDU", "CME", "index", "DJI")]


def price(value: float, source: str) -> lp.LivePrice:
    return lp.LivePrice(value, datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc), pd.Timestamp("2026-12-17"), source)


def test_ib_first_yahoo_only_for_the_rest_and_cached(tmp_path):
    calls = {"ib": [], "yahoo": [], "marker_during_ib": None}

    def ib(quotes):
        calls["ib"].append([q.id for q in quotes])
        calls["marker_during_ib"] = (tmp_path / lp.PRIORITY_FILE).exists()
        return {"SPY.ARCA": price(700.0, "IBKR")}

    def yahoo(quotes):
        calls["yahoo"].append([q.id for q in quotes])
        return {"NVDA.NASDAQ": price(130.0, "Yahoo")}

    live = lp.LivePrices(str(tmp_path), None, ib=ib, yahoo=yahoo)
    got = live.get(Q)
    assert got["SPY.ARCA"].source == "IBKR" and got["NVDA.NASDAQ"].source == "Yahoo" and "^DJI.CME" not in got
    assert calls["ib"] == [["SPY.ARCA", "NVDA.NASDAQ", "^DJI.CME"]]
    assert calls["yahoo"] == [["NVDA.NASDAQ", "^DJI.CME"]]
    # The sync is told to wait while IB is asked, and released afterwards.
    assert calls["marker_during_ib"] is True and not (tmp_path / lp.PRIORITY_FILE).exists()

    # Within 15 minutes nothing is asked again, including the instrument nobody had a price for.
    assert live.get(Q).keys() == got.keys()
    assert len(calls["ib"]) == 1 and len(calls["yahoo"]) == 1


def test_ib_failure_falls_back_to_yahoo(tmp_path):
    def ib(quotes):
        raise ConnectionError("gateway down")

    live = lp.LivePrices(str(tmp_path), None, ib=ib, yahoo=lambda qs: {q.id: price(1.0, "Yahoo") for q in qs})
    assert {p.source for p in live.get(Q[:2]).values()} == {"Yahoo"}
    assert not (tmp_path / lp.PRIORITY_FILE).exists()


def test_cache_expires(tmp_path):
    n = {"ib": 0}

    def ib(quotes):
        n["ib"] += 1
        return {q.id: price(1.0, "IBKR") for q in quotes}

    live = lp.LivePrices(str(tmp_path), None, ib=ib, yahoo=lambda qs: {}, cache_seconds=0)
    live.get(Q[:1]); live.get(Q[:1])
    assert n["ib"] == 2


def test_merge_live_only_adds_a_newer_session():
    closes = pd.Series([10.0, 11.0], index=pd.to_datetime(["2026-12-15", "2026-12-16"]))
    today = pd.Timestamp("2026-12-17")
    merged, used = lp.merge_live(closes, price(12.0, "IBKR"), today)
    assert used and merged.index[-1] == today and merged.iloc[-1] == 12.0
    assert lp.merge_live(closes, price(12.0, "IBKR"), pd.Timestamp("2026-12-18"))[1] is False   # older session
    assert lp.merge_live(closes, None, today)[1] is False


def test_current_session():
    # Thursday 2026-12-17 18:00 UTC = 13:00 New York: open. Saturday: last session is Friday.
    assert lp.current_session(datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc)) == (pd.Timestamp("2026-12-17"), True)
    assert lp.current_session(datetime(2026, 12, 19, 18, 0, tzinfo=timezone.utc)) == (pd.Timestamp("2026-12-18"), False)
    # Before the open the prices still belong to yesterday's session.
    assert lp.current_session(datetime(2026, 12, 17, 13, 0, tzinfo=timezone.utc))[0] == pd.Timestamp("2026-12-16")


def test_tickers_and_ib_settings(tmp_path, monkeypatch):
    assert [lp.yahoo_ticker(q) for q in Q] == ["SPY", "NVDA", "^DJI"]
    assert lp.yahoo_ticker(lp.Quote("BRK-B.NYSE", "BRK.B", "NYSE", "equity")) == "BRK-B"
    cfg = tmp_path / "sync.yaml"
    cfg.write_text("tws:\n  host: 127.0.0.1\n  port: 4002\n  client_id: 1101\n", encoding="utf-8")
    monkeypatch.delenv("WORKSPACE_IB_CLIENT_ID", raising=False)
    monkeypatch.delenv("TWS_PORT", raising=False)
    assert lp.ib_settings(str(cfg)) == ("127.0.0.1", 4002, 1103)   # own client id, never the sync's
