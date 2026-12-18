"""The money ledger's command line (jobs/ledger.py): account names and arguments (no database needed)."""
import pytest

from jobs import ledger as cli

from app.lib import ledger as lg

ACCOUNTS = {a.id: a for a in [
    lg.Account("1", "Me", "Me:Bank:ADCB", "bank", "AED"),
    lg.Account("2", "Me", "Me:IBKR:Cash USD", "cash", "USD", "IBKR"),
    lg.Account("3", "Me", "Me:eToro:Cash USD", "cash", "USD", "eToro"),
    lg.Account("4", "Wife", "Wife:Bank:HDFC", "bank", "INR"),
]}


def test_find_account_by_full_or_partial_name() -> None:
    assert cli.find_account(ACCOUNTS, "me:bank:adcb").id == "1"
    assert cli.find_account(ACCOUNTS, "ADCB").id == "1"
    assert cli.find_account(ACCOUNTS, "IBKR:Cash USD").id == "2"
    with pytest.raises(lg.LedgerError, match="several accounts"):
        cli.find_account(ACCOUNTS, "Cash USD")
    with pytest.raises(lg.LedgerError, match="No account"):
        cli.find_account(ACCOUNTS, "Sarwa")


def test_arguments() -> None:
    parser = cli.build_parser()
    args = parser.parse_args(["transfer", "--from", "ADCB", "--sent", "36725", "--to", "IBKR:Cash USD",
                              "--received", "9990", "--date", "2024-01-03"])
    assert (args.source, args.sent, args.target, args.received) == ("ADCB", 36725.0, "IBKR:Cash USD", 9990.0)
    args = parser.parse_args(["broker", "add", "--person", "Me", "--name", "IBKR", "--currency", "USD",
                              "--date", "2024-01-01"])
    assert args.currency == ["USD"] and args.opening == 0.0
    args = parser.parse_args(["cash", "--account", "IBKR:Cash USD", "--kind", "tax", "--amount", "-3",
                              "--date", "2024-06-01", "--symbol", "AAPL:NASDAQ"])
    assert args.kind == "tax" and args.amount == -3.0
    with pytest.raises(SystemExit):
        parser.parse_args(["bank", "add", "--person", "Me", "--name", "ADCB", "--currency", "EUR", "--date", "2024-01-01"])
