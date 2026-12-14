from typing import Dict, Literal, Optional

from pydantic import BaseModel, field_validator


class BotAlert(BaseModel):
    """Unified JSON shape for every alert the Pine script fires.

    - event="entry": symbol, trade_id, entry, stop are required. Opens a
      new bot-managed position.
    - event="stop_to_breakeven": trade_id must match the open position.
      The bot looks up the actual IBKR fill price itself (not a value from
      TradingView) and moves the stop there.
    - event="level": trade_id must match. Sells ~50% of the current live
      position and moves the stop to new_stop (a price computed by Pine).
    - event="exit_all": trade_id must match. Closes the entire remaining
      position at market and cancels the stop.
    - event="doji": symbol, trade_id, entry, stop and tier are required.
      Opens a Doji trade that the bot then manages on its own (quarter
      exits, stop ladder, trail) -- no further alerts follow.
    - event="k0" / "k0_tp": K=0 long-term test (k0.py). level = timeframe
      (M, 3M, 6M), entry = alert price, info = "type|currency|exchange".
    """

    secret: str
    event: Literal["entry", "stop_to_breakeven", "level", "exit_all", "doji", "k0", "k0_tp"]
    symbol: str
    trade_id: str
    entry: Optional[float] = None
    stop: Optional[float] = None
    level: Optional[str] = None
    new_stop: Optional[float] = None
    tier: Optional[Literal["green", "yellow", "orange", "red", "test"]] = None
    # Doji only, for the journal: the level the Doji was at and the values the
    # Pine script judged it by (K, volume, fall, VWAP, RSI, ...), as plain text.
    info: Optional[str] = None
    # Doji only, for the journal: the Doji candle and its surroundings as numbers
    # (o, h, l, c, atr, vr, st1, st3, e8, e8m15, ft) -- journal.candle_columns
    # turns them into wick/body/size columns. Recorded only, never a filter.
    candle: Optional[Dict[str, Optional[float]]] = None

    @field_validator("symbol")
    @classmethod
    def uppercase_symbol(cls, v: str) -> str:
        return v.strip().upper()
