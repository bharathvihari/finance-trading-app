from pathlib import Path

import pytest

from data_sync.config import (
    ExchangeEquities,
    IndexEntry,
    ScheduleConfig,
    UniverseConfig,
    default_config_path,
    load_sync_config,
)
from data_sync.universe import build_universe, filter_universe, to_ib_symbol


def test_repo_config_loads_and_has_universe() -> None:
    cfg = load_sync_config(default_config_path())
    universe = build_universe(cfg.universe)
    assert cfg.bars.bar_spec == "1-DAY-LAST"
    assert cfg.tws.port in (7496, 7497, 4001, 4002)
    assert len(universe) > 100
    ids = {item.instrument_id.value for item in universe}
    assert {"AAPL.NASDAQ", "BRK-B.NYSE", "^SPX.CBOE", "^DJI.CME", "KHC.NYSE"} <= ids


def test_env_overrides_tws(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "cfg.yaml"
    path.write_text("tws:\n  port: 7497\n", encoding="utf-8")
    monkeypatch.setenv("TWS_PORT", "4002")
    monkeypatch.setenv("TWS_CLIENT_ID", "77")
    cfg = load_sync_config(path)
    assert cfg.tws.port == 4002
    assert cfg.tws.client_id == 77


def test_schedule_time_validation() -> None:
    assert ScheduleConfig(time="07:05").hour == 7
    with pytest.raises(ValueError):
        ScheduleConfig(time="25:00")


def test_to_ib_symbol_share_class() -> None:
    assert to_ib_symbol("brk.b") == "BRK B"
    assert to_ib_symbol(" AAPL ") == "AAPL"


def test_build_universe_priority_first_and_dedup() -> None:
    cfg = UniverseConfig(
        equities={
            "NASDAQ": ExchangeEquities(priority_symbols=["MSFT"], symbols=["AAPL", "MSFT", "aapl"]),
            "NYSE": ExchangeEquities(symbols=["BRK.B"]),
        },
        indices=[IndexEntry(symbol="SPX", exchange="CBOE", priority=True)],
    )
    universe = build_universe(cfg)
    ids = [item.instrument_id.value for item in universe]
    assert ids == ["MSFT.NASDAQ", "^SPX.CBOE", "AAPL.NASDAQ", "BRK-B.NYSE"]
    brk = universe[-1]
    contract = brk.to_ib_contract()
    assert (contract.secType, contract.symbol, contract.exchange, contract.primaryExchange) == ("STK", "BRK B", "SMART", "NYSE")
    spx = universe[1].to_ib_contract()
    assert (spx.secType, spx.exchange) == ("IND", "CBOE")
    assert str(brk.bar_type("1-DAY-LAST")) == "BRK-B.NYSE-1-DAY-LAST-EXTERNAL"


def test_filter_universe_accepts_config_or_nautilus_spelling() -> None:
    cfg = UniverseConfig(equities={"NYSE": ExchangeEquities(symbols=["BRK.B", "JPM"])})
    universe = build_universe(cfg)
    assert [i.symbol for i in filter_universe(universe, ["brk.b"])] == ["BRK.B"]
    assert [i.symbol for i in filter_universe(universe, ["BRK-B.NYSE"])] == ["BRK.B"]
    assert len(filter_universe(universe, None)) == 2


def test_index_local_symbol_gives_ib_name() -> None:
    cfg = UniverseConfig(indices=[IndexEntry(symbol="INDU", exchange="CME", local_symbol="DJI", priority=True)])
    dow = build_universe(cfg)[0]
    assert dow.instrument_id.value == "^DJI.CME"
    assert dow.to_ib_contract().localSymbol == "DJI"
    from data_sync.yahoo_fallback import yahoo_ticker
    assert yahoo_ticker(dow) == "^DJI"
