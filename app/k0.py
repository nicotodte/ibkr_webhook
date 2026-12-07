"""K=0 long-term test (user 07.12.2026).

The Hold script sends K=0 on Monat/3M/6M (event "k0") and the TP K=100 after it
(event "k0_tp"). Backtest 2016-2026 (bot_journal/analyse/k0): buy 3/4/5 % of the
account per signal, sell everything at the TP, the rest in the Nasdaq 100 -
better than the Nasdaq in both halves of the period. This module buys and sells
for real in the paper account; the "rest in the Nasdaq" part is only computed
in the monthly report.

- One position per symbol and timeframe, no adding, no stop.
- Held for months to years: not part of position_store, so the close flatten,
  the Doji/TF monitors and the deploy guard don't touch it; ibkr_client
  subtracts these shares from what the other strategies see.
- Orders are GTC limits; one that has not filled after k0_pending_days is
  cancelled. Every signal goes to k0_signals.csv, every closed trade to
  k0_trades.csv.
"""
import asyncio
import json
import logging
import math
import os
from datetime import datetime, timedelta, timezone

import journal
from config import settings
from ibkr_client import ibkr_client
from models import BotAlert

logger = logging.getLogger(__name__)

SIGNAL_FIELDS = ["time_utc", "event", "symbol", "tf", "alert_price", "info", "status", "reason",
                 "qty", "limit", "bid", "ask", "sec_type", "currency", "stand"]
TRADE_FIELDS = ["closed_utc", "opened_utc", "symbol", "tf", "sec_type", "currency", "qty",
                "entry_alert", "entry_fill", "exit_alert", "exit_fill", "fx_open", "fx_close",
                "amount_eur", "pnl", "pnl_eur", "ret_pct", "days", "reason", "stand"]
NOT_TRADABLE = ("crypto", "futures", "index", "forex", "economic", "spread")

_lock = asyncio.Lock()


def pct_for(tf: str) -> float:
    for part in settings.k0_pct.split(","):
        k, _, v = part.partition(":")
        if k.strip().upper() == tf.upper():
            return float(v)
    return 0.0


# ── state ────────────────────────────────────────────────────────────────

def _load() -> dict:
    try:
        with open(settings.k0_positions_file, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return {}
    except Exception:
        logger.exception("K=0: could not read %s", settings.k0_positions_file)
        return {}


def _save(data: dict) -> None:
    path = settings.k0_positions_file
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1)
    os.replace(tmp, path)


def key(symbol: str, tf: str) -> str:
    return f"{symbol.upper()}|{tf.upper()}"


def reserved(symbol: str, sec_type: str) -> float:
    """Shares held for the K=0 test (bought, not yet sold)."""
    total = 0.0
    for p in _load().values():
        if p["symbol"] == symbol and p.get("sec_type") == sec_type and p["status"] in ("open", "closing"):
            total += float(p.get("qty") or 0)
    return total


ibkr_client.reserved_qty = reserved


def positions() -> list:
    return list(_load().values())


def _signal(alert: BotAlert, result: dict) -> None:
    try:
        journal.append_row(settings.k0_signals_file, SIGNAL_FIELDS, {
            "time_utc": journal.now_utc(), "event": alert.event, "symbol": alert.symbol, "tf": alert.level,
            "alert_price": alert.entry, "info": alert.info or "", **{k: result.get(k, "") for k in
            ("status", "reason", "qty", "limit", "bid", "ask", "sec_type", "currency")},
        })
    except Exception:
        logger.exception("K=0: could not write the signal journal")


def parse_info(info: str):
    parts = (info or "").split("|")
    typ = parts[0].strip().lower() if parts else ""
    cur = parts[1].strip().upper() if len(parts) > 1 and parts[1].strip() else "USD"
    exch = parts[2].strip().upper() if len(parts) > 2 else ""
    return typ, cur, exch


# ── contracts and quotes ────────────────────────────────────────────────

def _ucits(symbol: str):
    """US ETF -> (symbol, currency) of its UCITS twin from k0_ucits_map, else None."""
    for part in settings.k0_ucits_map.split(","):
        us, _, rest = part.partition("=")
        if us.strip().upper() == symbol.upper() and rest:
            sym, _, cur = rest.partition("@")
            return sym.strip().upper(), (cur.strip().upper() or "EUR")
    return None


async def _contracts(symbol: str, typ: str, currency: str, sec_type: str = ""):
    """(trade contract, data contract, sec_type). Always real shares: a CFD costs
    financing interest every night, which eats a position held for years (user,
    07.12.2026). A US ETF (no KID for an EU account) is bought as its UCITS twin
    from k0_ucits_map, or not at all."""
    if sec_type == "CFD":   # only for positions bought before this rule
        stock = await ibkr_client.qualify_stock(symbol, settings.default_exchange, currency)
        return await ibkr_client.qualify_cfd(symbol, currency), stock, "CFD"
    stock = await ibkr_client.qualify_stock(symbol, settings.default_exchange, currency)
    if currency == "USD" and not sec_type:
        is_etf = typ == "fund"
        if not is_etf:
            try:
                is_etf = await ibkr_client.stock_type(stock) == "ETF"
            except Exception:
                is_etf = False
        if is_etf:
            raise UsEtf(symbol)
    return stock, stock, "STK"


class UsEtf(Exception):
    pass


async def _quote(contract):
    try:
        samples = await ibkr_client.get_quote_samples(contract, 1.0, lambda s: True, timeout=6.0)
        q = samples[-1]
        if q.bid > 0 and q.ask > 0:
            return q.bid, q.ask
    except Exception as exc:
        logger.info("K=0: no quote for %s (%s)", getattr(contract, "symbol", "?"), exc)
    return None, None


async def _fx(currency: str) -> float:
    """Units of `currency` per EUR."""
    if currency == "EUR":
        return 1.0
    if currency == "USD":
        return await ibkr_client.get_fx_rate(settings.fx_pair)
    raise RuntimeError(f"currency {currency} not supported")


# ── buy ──────────────────────────────────────────────────────────────────

async def handle_k0(alert: BotAlert) -> dict:
    result = await _buy(alert)
    _signal(alert, result)
    logger.info("K=0 %s %s: %s", alert.symbol, alert.level, result)
    return result


async def _buy(alert: BotAlert) -> dict:
    tf = (alert.level or "").upper()
    if not settings.k0_enabled:
        return {"status": "ignored", "reason": "k0_disabled"}
    pct = pct_for(tf)
    if pct <= 0 or alert.entry is None:
        return {"status": "ignored", "reason": f"timeframe {tf} not traded"}
    typ, cur, _ = parse_info(alert.info or "")
    if typ in NOT_TRADABLE or alert.symbol.endswith("!"):
        return {"status": "ignored", "reason": f"not tradable ({typ or 'futures'})"}
    async with _lock:
        data = _load()
        if key(alert.symbol, tf) in data:
            return {"status": "ignored", "reason": "already_held"}
        trade_sym, check_price = alert.symbol, True
        try:
            try:
                contract, data_contract, sec_type = await _contracts(alert.symbol, typ, cur)
            except UsEtf:
                twin = _ucits(alert.symbol)
                if not twin:
                    return {"status": "rejected", "reason": "us_etf_no_ucits (CFD would cost interest)", "currency": cur}
                trade_sym, cur = twin
                contract, data_contract, sec_type = await _contracts(trade_sym, "fund", cur, "STK")
                check_price = False   # the twin has its own price
        except Exception as exc:
            return {"status": "rejected", "reason": "no_contract", "currency": cur, "detail": str(exc)[:200]}
        bid, ask = await _quote(data_contract)
        if ask and not check_price:
            limit = round(ask * 1.003, 2)
        elif not ask and not check_price:
            return {"status": "rejected", "reason": "ucits_twin_no_quote", "sec_type": sec_type, "currency": cur}
        elif ask:
            mid = (bid + ask) / 2
            if abs(mid / alert.entry - 1) > 0.10:
                return {"status": "rejected", "reason": "price_mismatch", "bid": bid, "ask": ask,
                        "sec_type": sec_type, "currency": cur}
            if ask > alert.entry * (1 + settings.k0_max_ask_above_pct / 100):
                return {"status": "rejected", "reason": "price_ran_away", "bid": bid, "ask": ask,
                        "sec_type": sec_type, "currency": cur}
            limit = round(ask * 1.003, 2)
        else:
            # market closed (EU listing in the evening): rests until the next open
            limit = round(alert.entry * 1.01, 2)
        try:
            fx = await _fx(cur)
        except Exception as exc:
            return {"status": "rejected", "reason": "no_fx_rate", "detail": str(exc)[:200], "currency": cur}
        amount_eur = settings.k0_account_eur * pct / 100
        qty = math.floor(amount_eur * fx / limit)
        base = {"qty": qty, "limit": limit, "bid": bid or "", "ask": ask or "", "sec_type": sec_type, "currency": cur}
        if qty < 1:
            return {"status": "rejected", "reason": "quantity_below_one", **base}
        try:
            cash = await ibkr_client.get_available_cash_base_currency()
            if qty * limit / fx > cash:
                return {"status": "rejected", "reason": "insufficient_cash", **base}
        except Exception:
            logger.warning("K=0: cash balance unknown, buying anyway")
        if settings.dry_run:
            return {"status": "dry_run", **base}
        trade = await ibkr_client.place_limit_order(contract, "BUY", qty, limit, outside_rth=False, tif="GTC")
        try:
            filled = await ibkr_client.wait_for_fill(trade, timeout=15)
        except Exception:
            filled = 0
        pos = {"symbol": trade_sym, "signal_symbol": alert.symbol, "tf": tf, "sec_type": sec_type, "currency": cur, "typ": typ,
               "qty": float(filled or 0), "ordered": qty, "entry_alert": alert.entry,
               "entry_fill": float(trade.orderStatus.avgFillPrice or 0) or None, "fx_open": fx,
               "amount_eur": amount_eur, "opened_utc": journal.now_utc(), "order_id": trade.order.orderId,
               "status": "open" if filled and filled >= qty else "pending", "trade_id": alert.trade_id}
        data[key(alert.symbol, tf)] = pos
        _save(data)
        return {"status": "submitted" if pos["status"] == "open" else "pending", **base}


# ── sell ─────────────────────────────────────────────────────────────────

async def handle_k0_tp(alert: BotAlert) -> dict:
    result = await _sell(alert, "tp")
    _signal(alert, result)
    logger.info("K=0 TP %s %s: %s", alert.symbol, alert.level, result)
    return result


async def _sell(alert: BotAlert, reason: str) -> dict:
    tf = (alert.level or "").upper()
    async with _lock:
        data = _load()
        k = key(alert.symbol, tf)
        pos = data.get(k)
        if not pos:
            return {"status": "ignored", "reason": "not_held"}
        if pos["status"] == "pending":
            # bought nothing yet: cancel the buy, nothing to sell
            if pos.get("order_id"):
                await ibkr_client.cancel_order(pos["order_id"])
            await asyncio.sleep(1.0)
            await _sync_one(data, k, force_end=True)
            pos = data.get(k)
            if not pos or pos["status"] != "open":
                _save(data)
                return {"status": "ignored", "reason": "buy_never_filled"}
        if pos["status"] == "closing":
            return {"status": "ignored", "reason": "sell_already_working"}
        contract, data_contract, _ = await _contracts(pos["symbol"], pos.get("typ", ""), pos["currency"], pos["sec_type"])
        bid, ask = await _quote(data_contract)
        qty = int(pos["qty"])
        live = await ibkr_client.get_position_raw(pos["symbol"], pos["sec_type"])
        if live is not None:
            qty = min(qty, int(live.position))
        if qty < 1:
            data.pop(k)
            _save(data)
            _trade_row(pos, None, None, "position_gone")
            return {"status": "ignored", "reason": "position_gone"}
        limit = round((bid or alert.entry or pos["entry_fill"]) * (0.997 if bid else 0.99), 2)
        base = {"qty": qty, "limit": limit, "bid": bid or "", "ask": ask or "", "sec_type": pos["sec_type"],
                "currency": pos["currency"]}
        if settings.dry_run:
            return {"status": "dry_run", **base}
        trade = await ibkr_client.place_limit_order(contract, "SELL", qty, limit,
                                                    outside_rth=pos["sec_type"] != "CFD", tif="GTC")
        try:
            filled = await ibkr_client.wait_for_fill(trade, timeout=15)
        except Exception:
            filled = 0
        pos.update(status="closing", exit_alert=alert.entry, exit_order_id=trade.order.orderId,
                   closing_utc=journal.now_utc(), exit_reason=reason)
        if filled and filled >= qty:
            data.pop(k)
            try:
                fx = await _fx(pos["currency"])
            except Exception:
                fx = pos.get("fx_open") or 1.0
            _trade_row(pos, float(trade.orderStatus.avgFillPrice or limit), fx, reason)
            _save(data)
            return {"status": "closed", **base}
        _save(data)
        return {"status": "pending", **base}


def _trade_row(pos: dict, exit_fill, fx_close, reason: str) -> None:
    entry = pos.get("entry_fill") or pos.get("entry_alert")
    qty = float(pos.get("qty") or 0)
    pnl = (exit_fill - entry) * qty if exit_fill and entry else None
    opened = datetime.fromisoformat(pos["opened_utc"])
    try:
        journal.append_row(settings.k0_trades_file, TRADE_FIELDS, {
            "closed_utc": journal.now_utc(), "opened_utc": pos["opened_utc"], "symbol": pos["symbol"],
            "tf": pos["tf"], "sec_type": pos["sec_type"], "currency": pos["currency"], "qty": qty,
            "entry_alert": pos.get("entry_alert"), "entry_fill": entry, "exit_alert": pos.get("exit_alert", ""),
            "exit_fill": exit_fill or "", "fx_open": pos.get("fx_open"), "fx_close": fx_close or "",
            "amount_eur": round(qty * entry / (pos.get("fx_open") or 1), 2) if entry else "",
            "pnl": round(pnl, 2) if pnl is not None else "",
            "pnl_eur": round(pnl / (fx_close or pos.get("fx_open") or 1), 2) if pnl is not None else "",
            "ret_pct": round((exit_fill / entry - 1) * 100, 2) if exit_fill and entry else "",
            "days": (datetime.now(timezone.utc) - opened).days, "reason": reason,
        })
    except Exception:
        logger.exception("K=0: could not write the trade journal")


# ── order follow-up (every minute) ──────────────────────────────────────

async def _sync_one(data: dict, k: str, force_end: bool = False) -> None:
    pos = data[k]
    oid = pos.get("order_id") if pos["status"] == "pending" else pos.get("exit_order_id")
    st = ibkr_client.order_state(oid) if oid else None
    since = datetime.fromisoformat(pos["opened_utc"] if pos["status"] == "pending" else pos.get("closing_utc", pos["opened_utc"]))
    too_old = datetime.now(timezone.utc) - since > timedelta(days=settings.k0_pending_days)
    if st is None:
        # order not known this session (bot restarted): read the fills instead
        side = "BOT" if pos["status"] == "pending" else "SLD"
        fills = [f for f in ibkr_client.fills_for(pos["symbol"], since) if f["side"] == side]
        q = sum(f["qty"] for f in fills)
        px = sum(f["qty"] * f["price"] for f in fills) / q if q else 0
        status = "Filled" if q and q >= (pos["ordered"] if side == "BOT" else pos["qty"]) else ("Unknown" if not too_old else "Cancelled")
        st = (status, q, px)
    status, filled, avg = st
    done = status in ("Filled", "Cancelled", "ApiCancelled", "Inactive")
    if not done and (too_old or force_end):
        await ibkr_client.cancel_order(oid)
        return
    if pos["status"] == "pending":
        if filled:
            pos.update(qty=filled, entry_fill=avg or pos.get("entry_fill"))
        if status == "Filled" or (done and filled):
            pos["status"] = "open"
            logger.info("K=0: buy %s %s filled %s @ %s", pos["symbol"], pos["tf"], filled, avg)
        elif done:
            data.pop(k)
            journal.append_row(settings.k0_signals_file, SIGNAL_FIELDS, {
                "time_utc": journal.now_utc(), "event": "k0", "symbol": pos["symbol"], "tf": pos["tf"],
                "alert_price": pos["entry_alert"], "status": "cancelled", "reason": "buy_not_filled",
                "sec_type": pos["sec_type"], "currency": pos["currency"]})
    else:  # closing
        if status == "Filled":
            data.pop(k)
            try:
                fx = await _fx(pos["currency"])
            except Exception:
                fx = pos.get("fx_open") or 1.0
            _trade_row(pos, avg, fx, pos.get("exit_reason", "tp"))
        elif done:
            left = pos["qty"] - filled
            pos.update(status="open", qty=left)   # sell did not fill: still held, next TP sells
            logger.warning("K=0: sell %s %s not filled, still holding %s", pos["symbol"], pos["tf"], left)


async def sync_orders() -> None:
    if not os.path.exists(settings.k0_positions_file):
        return
    async with _lock:
        data = _load()
        changed = False
        for k in list(data):
            if data[k]["status"] in ("pending", "closing"):
                before = json.dumps(data[k], sort_keys=True)
                try:
                    await _sync_one(data, k)
                except Exception:
                    logger.exception("K=0: order follow-up failed for %s", k)
                changed = changed or k not in data or json.dumps(data.get(k), sort_keys=True) != before
        if changed:
            _save(data)
