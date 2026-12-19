# Edit Log — 2026-12-19

**Topic:** S&P SmallCap 600 added to the IBKR sync list (1,007 → 1,595 instruments); reconnect fix confirmed against the real IB Gateway.

## Goal
Grow the US universe one more tier, as the user asked, and confirm that the reconnect fix from 2026-12-18 23:50 works with a real Nautilus client before the long backfill relies on it.

## Design (decisions)
- **SmallCap 600 as the next tier**, after the S&P 500 and the MidCap 400. Symbols come from Wikipedia's S&P 600 list on 2026-12-19.
- **Exchange groups from IB contract details** (same script as before, client id 1102). The result: NYSE 321, NASDAQ 264, and a new **AMEX** group (NYSE American: NHC, PRK, TMP).
- **10 symbols left out** because IB has no security definition for them (probably renamed, merged or delisted): DV, HLX, HZO, INDV, IRDM, ITGR, LXP, OGN, PCRX, RAMP.
- **All non-priority,** so the 109 priority instruments still go first.

## Changes
Modified:
- `config/nautilus_sync.yaml`: 588 symbols appended to the NASDAQ and NYSE lists, plus the new `AMEX` group.

## Verification
- ✅ Universe builds 1,595 instruments with no duplicates; `pytest tests/trading`: 88 passed.
- ✅ Live check: in one process, connect → resolve AAPL → close → connect again → resolve AAPL worked against IB Gateway (client id 1102). Before the fix, the second client aborted the process.
- ✅ US backfill restarted with the 1,595-instrument list.

## Notes / follow-ups
- The user switched IB Gateway to auto-restart on 2026-12-19. `launcher.log` still showed "Daily auto-restart is not enabled" at the 10:16 login, which was before the change. Check that the next login shows it enabled.


## Addendum: CON left out; downloaded gold files kept out of git
- **What happened:** the backfill stopped 10 minutes after starting with `NotADirectoryError: [WinError 267] ... data/equity/CON.NYSE`. Windows reserves CON (and PRN, AUX, NUL, COM1-9, LPT1-9) as device names, so the catalog can't create a folder for Concentra Group.
- **Fix:**
  - `config/nautilus_sync.yaml`: CON removed, with a comment giving the reason. The list now has 1,594 instruments.
  - New test `test_no_instrument_uses_a_windows_reserved_name`; `pytest tests/trading` gives 89 passed.
  - The backfill was restarted.
- **`.gitignore`:** added `data/manual/`. It holds files downloaded by hand: the Stooq gold CSV, the World Bank Pink Sheet, and a monthly Stooq vs World Bank comparison. These aren't ours to publish, and the handoff rules say downloaded data never goes in git.
