"""Market mood at the moment of a signal: the VIX and how far it moved since
yesterday's close. Written into the signal journals (Doji, TF, ignored texts
like ABVERKAUF-UMKEHR) so the reviews can split the results by VIX.

A background loop keeps the value warm; the journal only reads the cache, so a
signal never waits on the internet. Source: Yahoo chart API (^VIX), the same
data the reviews use. No IBKR market-data subscription needed.
"""
import asyncio
import json
import logging
import time
import urllib.request
from typing import Optional

logger = logging.getLogger(__name__)

URL = "https://query1.finance.yahoo.com/v8/finance/chart/%5EVIX?interval=1m&range=1d"
REFRESH_SECONDS = 60
MAX_AGE_SECONDS = 15 * 60   # older than this -> leave the columns empty

_cache = {"vix": None, "prev": None, "at": 0.0}


def parse(payload: dict) -> tuple:
    """(last VIX, previous close) from a Yahoo chart answer."""
    meta = payload["chart"]["result"][0]["meta"]
    last = meta.get("regularMarketPrice")
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    return (float(last) if last else None, float(prev) if prev else None)


def _fetch() -> tuple:
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as fh:
        return parse(json.loads(fh.read()))


def update(vix: Optional[float], prev: Optional[float], at: Optional[float] = None) -> None:
    if vix:
        _cache.update(vix=vix, prev=prev, at=at if at is not None else time.time())


def columns(now: Optional[float] = None) -> dict:
    """Journal columns: vix and vix_chg_pct (vs. previous close), empty if unknown or stale."""
    now = time.time() if now is None else now
    vix, prev = _cache["vix"], _cache["prev"]
    if not vix or now - _cache["at"] > MAX_AGE_SECONDS:
        return {"vix": "", "vix_chg_pct": ""}
    chg = round((vix / prev - 1) * 100, 2) if prev else ""
    return {"vix": round(vix, 2), "vix_chg_pct": chg}


async def refresh_loop() -> None:
    while True:
        try:
            update(*(await asyncio.to_thread(_fetch)))
        except Exception as exc:
            logger.warning("Could not refresh the VIX: %s", exc)
        await asyncio.sleep(REFRESH_SECONDS)
