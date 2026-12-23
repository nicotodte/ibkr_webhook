"""Account vs. bot: stock and CFD positions that neither the bot nor the K=0
test knows about. 23.12.2026: 277 IBIT CFDs from a Doji buy that filled after
the bot had given it up sat in the paper account for 12 days without a stop,
and nothing noticed. Reports such a position once by Telegram -- never sells.

Options (secType OPT) belong to the separate options program and are skipped.
A position must look unknown in two passes in a row, so a trade the bot is
just opening is not reported."""
import json
import logging
import os

import k0
import notify
from config import settings
from ibkr_client import ibkr_client
from state import position_store

logger = logging.getLogger(__name__)

CHECKED_TYPES = ("STK", "CFD")
_seen_once: set = set()


def _reported_file() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(settings.state_file)), "unknown_positions_reported.json")


def _load_reported() -> set:
    try:
        with open(_reported_file(), encoding="utf-8") as fh:
            return set(json.load(fh))
    except FileNotFoundError:
        return set()
    except Exception:
        logger.exception("Reconcile: could not read %s", _reported_file())
        return set()


def _save_reported(sigs: set) -> None:
    try:
        with open(_reported_file(), "w", encoding="utf-8") as fh:
            json.dump(sorted(sigs), fh)
    except Exception:
        logger.exception("Reconcile: could not write %s", _reported_file())


async def _known() -> set:
    """(symbol, secType) pairs the bot or K=0 holds; secType "" = any."""
    known = set()
    for t in await position_store.all_open():
        known.add((t.symbol, t.sec_type or ""))
    for p in k0.positions():
        if p.get("status") in ("open", "closing", "pending"):
            known.add((p.get("symbol", ""), p.get("sec_type", "") or ""))
    return known


def _sig(pos) -> str:
    c = pos.contract
    return f"{c.symbol}|{c.secType}|{float(pos.position):g}"


async def check_unknown_positions() -> list:
    """One pass. Returns the positions reported in this pass (as text)."""
    if not ibkr_client.ib.isConnected():
        return []
    known = await _known()
    unknown = []
    for pos in ibkr_client.ib.positions():
        c = pos.contract
        if c.secType not in CHECKED_TYPES or not pos.position:
            continue
        if (c.symbol, c.secType) in known or (c.symbol, "") in known:
            continue
        unknown.append(pos)

    global _seen_once
    now = {_sig(p) for p in unknown}
    confirmed = [p for p in unknown if _sig(p) in _seen_once]
    _seen_once = now

    reported = _load_reported()
    new = [p for p in confirmed if _sig(p) not in reported]
    # forget positions that are gone, so a new one with the same size is reported again
    reported &= now
    if not new:
        _save_reported(reported)
        return []
    lines = [f"{p.contract.symbol} {p.contract.secType} {float(p.position):g} Stk, Schnitt {float(p.avgCost or 0):.2f}"
             for p in new]
    text = ("Konto-Abgleich: Position(en) im Paperkonto, die weder der Bot noch K=0 kennt - der Bot hat "
            "dafuer KEINEN Stopp und verkauft sie nicht:\n" + "\n".join(lines) +
            "\nBitte in IBKR pruefen (Optionen sind ausgeklammert).")
    logger.warning(text.replace("\n", " | "))
    if await notify.send(text):
        reported |= {_sig(p) for p in new}
    _save_reported(reported)
    return lines
