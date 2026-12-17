"""
IBKR Flex Query statements: the full trade history and the open positions.

Set up once in IBKR Client Portal (docs/portfolio-import.md):
  Performance & Reports > Flex Queries > Activity Flex Query, sections
    Trades (Executions)  and  Open Positions (Summary), format XML;
  Flex Web Service > generate a token.
Then IBKR_FLEX_TOKEN and IBKR_FLEX_QUERY_ID in .env let the nightly job fetch it.
A statement saved by hand (XML) can be imported too; older years that way.

The web service is two calls: SendRequest returns a reference code, GetStatement
returns the statement once IBKR has made it (it may answer "try again" first).
The token is never logged.
"""
from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import httpx

from jobs.brokers import normalize_symbol

SEND_URL = "https://ndcdyn.interactivebrokers.com/AccountManagement/FlexWebService/SendRequest"
STILL_WORKING = {"1001", "1003", "1004", "1005", "1006", "1007", "1008", "1009", "1018", "1019", "1021"}
STOCK_CATEGORIES = {"STK", "ETF", ""}


class FlexError(RuntimeError):
    pass


def fetch_statement(token: str, query_id: str, attempts: int = 10, wait_seconds: float = 6.0,
                    client: httpx.Client | None = None) -> str:
    """Statement XML from the Flex Web Service."""
    http = client or httpx.Client(timeout=60, headers={"User-Agent": "finance-trading-app/1.0"})
    try:
        sent = ET.fromstring(http.get(SEND_URL, params={"t": token, "q": query_id, "v": "3"}).text)
        if (sent.findtext("Status") or "").lower() != "success":
            raise FlexError(f"IBKR Flex request refused: {sent.findtext('ErrorCode')} {sent.findtext('ErrorMessage')}")
        reference, url = sent.findtext("ReferenceCode"), sent.findtext("Url")
        for _ in range(attempts):
            body = http.get(url, params={"t": token, "q": reference, "v": "3"}).text
            if "<FlexQueryResponse" in body:
                return body
            answer = ET.fromstring(body)
            code = answer.findtext("ErrorCode") or ""
            if code not in STILL_WORKING:
                raise FlexError(f"IBKR Flex statement failed: {code} {answer.findtext('ErrorMessage')}")
            time.sleep(wait_seconds)
        raise FlexError("IBKR did not finish the Flex statement in time; try again later.")
    finally:
        if client is None:
            http.close()


def _when(trade: ET.Element) -> datetime:
    """IBKR writes dateTime as 20241015;093012 or 2024-10-15;09:30:12, in the time zone chosen in the query
    (not stated in the file). Stored as if UTC: only the date is used for charts and history."""
    raw = (trade.get("dateTime") or trade.get("tradeDate") or "").replace("-", "").replace(":", "").replace(",", ";")
    day, _, clock = raw.partition(";")
    clock = (clock + "000000")[:6] if clock else "000000"
    return datetime.strptime(day[:8] + clock, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


def _float(value: str | None) -> float:
    try:
        return float((value or "0").replace(",", ""))
    except ValueError:
        return 0.0


def parse_statement(xml_text: str, exchanges: dict[str, str]) -> tuple[list[dict], list[dict], list[str]]:
    """
    (trades, open positions, warnings) from Flex XML. Stocks/ETFs only; options, futures, forex and cash
    lines are skipped (counted in warnings). When the query lists both executions and orders, executions are used.
    """
    root = ET.fromstring(xml_text)
    warnings: list[str] = []
    rows = [t for t in root.iter("Trade")]
    levels = {(t.get("levelOfDetail") or "").upper() for t in rows}
    keep = "EXECUTION" if "EXECUTION" in levels else ("ORDER" if "ORDER" in levels else "")
    trades, skipped = [], 0
    for t in rows:
        if keep and (t.get("levelOfDetail") or "").upper() != keep:
            continue
        if (t.get("assetCategory") or "").upper() not in STOCK_CATEGORIES:
            skipped += 1
            continue
        qty = _float(t.get("quantity"))
        side = (t.get("buySell") or ("BUY" if qty > 0 else "SELL")).upper()
        side = "BUY" if side.startswith("BUY") else "SELL"
        symbol = normalize_symbol(t.get("symbol") or "")
        if not symbol or not qty:
            continue
        external = t.get("tradeID") or t.get("ibExecID") or t.get("transactionID")
        if not external:
            external = f"{t.get('accountId')}-{t.get('dateTime')}-{symbol}-{qty}-{t.get('tradePrice')}"
        trades.append({
            "source": "ibkr", "external_id": external, "account_ref": t.get("accountId"),
            "symbol": symbol,
            "exchange": (exchanges.get(symbol) or t.get("listingExchange") or "").upper(),
            "asset_class": "equity", "currency": (t.get("currency") or "USD").upper(),
            "side": side, "quantity": abs(qty), "price": _float(t.get("tradePrice")),
            "fees": -_float(t.get("ibCommission")) + -_float(t.get("taxes")),
            "traded_at": _when(t), "notes": None,
        })
    if skipped:
        warnings.append(f"{skipped} non-stock trade line(s) skipped (options, futures, forex...).")

    positions = []
    open_rows = list(root.iter("OpenPosition"))
    levels = {(p.get("levelOfDetail") or "").upper() for p in open_rows}
    for p in open_rows:
        if "SUMMARY" in levels and (p.get("levelOfDetail") or "").upper() != "SUMMARY":
            continue
        if (p.get("assetCategory") or "").upper() not in STOCK_CATEGORIES:
            continue
        symbol = normalize_symbol(p.get("symbol") or "")
        qty = _float(p.get("position"))
        if not symbol or not qty:
            continue
        positions.append({"account_ref": p.get("accountId") or "", "symbol": symbol,
                          "exchange": (exchanges.get(symbol) or p.get("listingExchange") or "").upper(),
                          "currency": (p.get("currency") or "USD").upper(), "quantity": qty,
                          "avg_cost": _float(p.get("costBasisPrice")) or None})
    return trades, positions, warnings
