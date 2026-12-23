import asyncio
import hmac
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse

from config import settings
from handlers import (
    flatten_all_before_close,
    handle_doji,
    handle_entry,
    handle_exit_all,
    handle_level,
    handle_stop_to_breakeven,
    log_tf_signal,
    manage_doji_positions,
    manage_tf_positions,
)
import journal
import k0
import market_mood
import mr_shadow
import reconcile
import notify
import alert_mail
import watchdog
import stand
import tf_report
from ibkr_client import ibkr_client
from models import BotAlert
from state import position_store
from trading_hours import is_within_closing_flatten_window

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("ibkr_webhook.main")

FLATTEN_POLL_INTERVAL_SECONDS = 30
FX_REFRESH_INTERVAL_SECONDS = 300
TF_MONITOR_INTERVAL_SECONDS = 5
MR_POLL_INTERVAL_SECONDS = 20


async def _flatten_before_close_loop():
    # Guards against re-flattening on every poll tick while the window is
    # open: only fires once per calendar day, then waits for the window to
    # pass before it can arm again the following day.
    last_flattened_date = None
    while True:
        try:
            now = datetime.now(timezone.utc)
            if is_within_closing_flatten_window(now) and last_flattened_date != now.date():
                logger.info("Flatten window reached, closing all open bot positions")
                await flatten_all_before_close()
                last_flattened_date = now.date()
        except Exception:
            logger.exception("Error while checking/executing pre-close flatten")
        await asyncio.sleep(FLATTEN_POLL_INTERVAL_SECONDS)


async def _fx_refresh_loop():
    # Keeps the EUR/USD rate warm so an entry never waits on a live request
    # for it. Only refreshes while connected: a reconnect here could race the
    # one a webhook request or health check is already making.
    while True:
        try:
            if ibkr_client.ib.isConnected():
                await ibkr_client.refresh_fx_rate(settings.fx_pair)
        except Exception as exc:
            logger.warning("Could not refresh %s rate: %s", settings.fx_pair, exc)
        await asyncio.sleep(FX_REFRESH_INTERVAL_SECONDS)


async def _doji_monitor_loop():
    # Drives every open Doji trade: stop ladder, trail, target fills and the
    # exit outside regular hours. Skips passes while the gateway is down
    # rather than reconnecting here, like the FX loop.
    while True:
        try:
            if ibkr_client.ib.isConnected():
                await manage_doji_positions()
        except Exception:
            logger.exception("Error in the Doji monitor")
        await asyncio.sleep(settings.doji_monitor_interval_seconds)


async def _tf_monitor_loop():
    # Writes the journal row of finished TF trades (sold by an alert, or
    # stopped out at IBKR). Skips passes while the gateway is down.
    while True:
        try:
            if ibkr_client.ib.isConnected():
                await manage_tf_positions()
        except Exception:
            logger.exception("Error in the TF journal monitor")
        await asyncio.sleep(TF_MONITOR_INTERVAL_SECONDS)


async def _mr_shadow_loop():
    # Index mean reversion, signal logging only (no orders): checks once a
    # day shortly before the close. Skips passes while the gateway is down.
    while True:
        try:
            # Runs even while the gateway is down: near the close it connects
            # itself (mr_shadow._ensure_connected) instead of losing the day.
            await mr_shadow.run_if_due()
        except Exception:
            logger.exception("Error in the MR signal log")
        await asyncio.sleep(MR_POLL_INTERVAL_SECONDS)


WATCHDOG_INTERVAL_SECONDS = 60
# Hash of the program files (as in versions.csv): shows on /health which code runs.
CODE_HASH = stand.code_hash(os.path.dirname(os.path.abspath(__file__)))


async def _watchdog_loop():
    # Checks the IBKR connection once a minute, reconnects if it is lost
    # (the other loops don't, to avoid racing each other) and warns on the
    # phone when it stays down during trading hours.
    watch = watchdog.ConnectionWatch(
        settings.alert_disconnect_minutes, settings.alert_repeat_minutes, settings.alert_all_clear
    )
    while True:
        try:
            if not ibkr_client.ib.isConnected():
                try:
                    await asyncio.wait_for(ibkr_client.connect(), timeout=30)
                except Exception as exc:
                    logger.warning("Watchdog: IB Gateway still unreachable (%s)", exc)
            for text in watch.update(datetime.now(timezone.utc), ibkr_client.ib.isConnected()):
                logger.warning("Watchdog message: %s", text)
                await notify.send(text)
        except Exception:
            logger.exception("Error in the connection watchdog")
        await asyncio.sleep(WATCHDOG_INTERVAL_SECONDS)


async def _k0_loop():
    # follows up the K=0 test's buy/sell orders (GTC limits, fills, cancels)
    while True:
        try:
            await k0.sync_orders()
        except Exception:
            logger.exception("Error in the K=0 order follow-up")
        await asyncio.sleep(60)


async def _reconcile_loop():
    # stock/CFD positions neither the bot nor K=0 knows -> one Telegram note each
    await asyncio.sleep(120)       # let the connection and the stores settle first
    while settings.reconcile_interval_seconds > 0:
        try:
            await reconcile.check_unknown_positions()
        except Exception:
            logger.exception("Error in the account reconcile")
        await asyncio.sleep(settings.reconcile_interval_seconds)


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        journal.set_stand(stand.register(
            settings.versions_file, os.path.dirname(os.path.abspath(__file__)), settings.model_dump()
        ))
        logger.info("Bot Stand %s (listed in %s)", journal.STAND, settings.versions_file)
    except Exception:
        logger.exception("Could not record the Stand of the bot")
    try:
        await ibkr_client.connect()
    except Exception:
        logger.exception("Could not connect to IB Gateway at startup, will retry on first request")
    flatten_task = asyncio.create_task(_flatten_before_close_loop())
    fx_task = asyncio.create_task(_fx_refresh_loop())
    doji_task = asyncio.create_task(_doji_monitor_loop())
    tf_task = asyncio.create_task(_tf_monitor_loop())
    mr_task = asyncio.create_task(_mr_shadow_loop())
    watchdog_task = asyncio.create_task(_watchdog_loop())
    k0_task = asyncio.create_task(_k0_loop())
    mood_task = asyncio.create_task(market_mood.refresh_loop())
    reconcile_task = asyncio.create_task(_reconcile_loop())
    yield
    reconcile_task.cancel()
    mood_task.cancel()
    k0_task.cancel()
    watchdog_task.cancel()
    mr_task.cancel()
    tf_task.cancel()
    flatten_task.cancel()
    fx_task.cancel()
    doji_task.cancel()
    await ibkr_client.disconnect()


app = FastAPI(title="TradingView -> IBKR Webhook", lifespan=lifespan)

EVENT_HANDLERS = {
    "entry": handle_entry,
    "stop_to_breakeven": handle_stop_to_breakeven,
    "level": handle_level,
    "exit_all": handle_exit_all,
    "doji": handle_doji,
}


@app.get("/health")
async def health():
    if not ibkr_client.ib.isConnected():
        try:
            await ibkr_client.connect()
        except Exception:
            logger.warning("Health check: IB Gateway still unreachable", exc_info=True)
    # options_ignored: the options scanner only trades in the paper account while
    # this is true (get_position and fills_for skip options, so its puts are not taken for ours).
    return {"status": "ok", "ib_connected": ibkr_client.ib.isConnected(), "stand": journal.STAND,
            "code": CODE_HASH, "options_ignored": True}


def journal_token() -> str:
    # JOURNAL_TOKEN if set. Otherwise one derived from WEBHOOK_SECRET, so the
    # journal pages work without another setting. It is not the secret itself
    # (it only reads results and ends up in browser history), and nobody can
    # get the secret back from it.
    if settings.journal_token:
        return settings.journal_token
    return hmac.new(settings.webhook_secret.encode(), b"journal", "sha256").hexdigest()[:24]


def _check_journal_token(token: str):
    if not hmac.compare_digest(token or "", journal_token()):
        raise HTTPException(status_code=401, detail="Invalid token")


@app.get("/doji/stats")
async def doji_stats(token: str = ""):
    """Win rate, P&L and R of the closed Doji trades, per colour and total."""
    _check_journal_token(token)
    trades = journal.read_rows(settings.doji_trades_file)
    signals = journal.read_rows(settings.doji_signals_file)
    reasons: dict[str, int] = {}
    for row in signals:
        key = row.get("status", "") + (": " + row["reason"] if row.get("reason") else "")
        reasons[key] = reasons.get(key, 0) + 1
    open_trades = [
        {"symbol": t.symbol, "tier": t.tier, "entry": t.entry_price, "stop": t.stop_price,
         "high": t.high_water, "trailing": t.trailing}
        for t in await position_store.all_open() if t.strategy == "doji" and t.tier != "red"
    ]
    return {
        "closed_trades": journal.stats(trades),
        "by_stand": journal.stats_by_stand(journal.read_all(settings.doji_trades_file)),
        "signals": {"total": len(signals), "by_outcome": reasons},
        "open_trades": open_trades,
    }


@app.get("/doji/tv.txt")
async def doji_tv(token: str = ""):
    """Text for the "Doji Bot Trades" indicator in TradingView: copy it into
    the indicator's settings and every bot trade shows up on its chart."""
    _check_journal_token(token)
    open_trades = [
        {"symbol": t.symbol, "tier": t.tier, "trade_id": t.trade_id, "entry": t.entry_price, "stop": t.stop_price}
        for t in await position_store.all_open() if t.strategy == "doji" and t.tier != "red"
    ]
    text = journal.tv_export(
        journal.read_all(settings.doji_trades_file),
        journal.read_all(settings.doji_signals_file),
        open_trades,
    )
    return PlainTextResponse(text or "noch keine Doji-Signale")


@app.get("/red/stats")
async def red_stats(token: str = ""):
    """Win rate, P&L and R of the red-candle trades, and what happened to its signals."""
    _check_journal_token(token)
    trades = journal.read_all(settings.red_trades_file)
    signals = journal.read_all(settings.red_signals_file)
    reasons: dict[str, int] = {}
    for row in signals:
        key = row.get("status", "") + (": " + row["reason"] if row.get("reason") else "")
        reasons[key] = reasons.get(key, 0) + 1
    open_trades = [
        {"symbol": t.symbol, "entry": t.entry_price, "stop": t.stop_price, "high": t.high_water,
         "trailing": t.trailing}
        for t in await position_store.all_open() if t.strategy == "doji" and t.tier == "red"
    ]
    return {
        "closed_trades": journal.red_stats(trades),
        "by_stand": journal.stats_by_stand(trades),
        "signals": {"total": len(signals), "by_outcome": reasons},
        "open_trades": open_trades,
    }


@app.get("/red/trades.csv")
async def red_trades_csv(token: str = ""):
    _check_journal_token(token)
    if not os.path.exists(settings.red_trades_file):
        raise HTTPException(status_code=404, detail="No red-candle trades recorded yet")
    return FileResponse(settings.red_trades_file, media_type="text/csv", filename="red_trades.csv")


@app.get("/red/signals.csv")
async def red_signals_csv(token: str = ""):
    _check_journal_token(token)
    if not os.path.exists(settings.red_signals_file):
        raise HTTPException(status_code=404, detail="No red-candle signals recorded yet")
    return FileResponse(settings.red_signals_file, media_type="text/csv", filename="red_signals.csv")


@app.get("/k0/positions")
async def k0_positions(token: str = ""):
    """K=0 long-term test: what is held (or still being bought/sold)."""
    _check_journal_token(token)
    return {"account_eur": settings.k0_account_eur, "pct": settings.k0_pct, "positions": k0.positions()}


@app.get("/k0/trades.csv")
async def k0_trades_csv(token: str = ""):
    _check_journal_token(token)
    if not os.path.exists(settings.k0_trades_file):
        raise HTTPException(status_code=404, detail="No K=0 trades closed yet")
    return FileResponse(settings.k0_trades_file, media_type="text/csv", filename="k0_trades.csv")


@app.get("/k0/signals.csv")
async def k0_signals_csv(token: str = ""):
    _check_journal_token(token)
    if not os.path.exists(settings.k0_signals_file):
        raise HTTPException(status_code=404, detail="No K=0 signals yet")
    return FileResponse(settings.k0_signals_file, media_type="text/csv", filename="k0_signals.csv")


@app.get("/doji/trades.csv")
async def doji_trades_csv(token: str = ""):
    _check_journal_token(token)
    if not os.path.exists(settings.doji_trades_file):
        raise HTTPException(status_code=404, detail="No Doji trades recorded yet")
    return FileResponse(settings.doji_trades_file, media_type="text/csv", filename="doji_trades.csv")


@app.get("/doji/signals.csv")
async def doji_signals_csv(token: str = ""):
    _check_journal_token(token)
    if not os.path.exists(settings.doji_signals_file):
        raise HTTPException(status_code=404, detail="No Doji signals recorded yet")
    return FileResponse(settings.doji_signals_file, media_type="text/csv", filename="doji_signals.csv")


@app.get("/versions.csv")
async def versions_csv(token: str = ""):
    """Every Stand of the bot (code + settings) with what changed."""
    _check_journal_token(token)
    if not os.path.exists(settings.versions_file):
        raise HTTPException(status_code=404, detail="No versions recorded yet")
    return FileResponse(settings.versions_file, media_type="text/csv", filename="versions.csv")


@app.get("/notify/test")
async def notify_test(token: str = ""):
    """Sends a test message to the phone (Telegram)."""
    _check_journal_token(token)
    if not notify.enabled():
        return {"sent": False, "reason": "TELEGRAM_BOT_TOKEN ist bei Hostinger nicht gesetzt"}
    sent = await notify.send("Test: Die Handy-Warnung des Bots funktioniert.")
    return {"sent": sent, "error": notify.last_error, "token_length": len(settings.telegram_bot_token.strip()),
            "reason": "" if sent else "Telegram-Bot noch keine Nachricht von dir bekommen? Schreib ihm 'hallo' und versuch es nochmal."}


@app.post("/notify/report")
async def notify_report(request: Request, token: str = ""):
    """Mails a report (JSON {"subject", "body"}) to the user and sends a short
    Telegram note - used by the monthly signal review running on the Mac."""
    _check_journal_token(token)
    data = await request.json()
    subject, body = str(data.get("subject", "Bericht"))[:200], str(data.get("body", ""))[:100000]
    mailed = await alert_mail.send_mail(subject, body)
    await notify.send(subject + (" - Mail pruefen" if mailed else "\n\n" + body[:3500]))
    return {"mailed": mailed, "error": alert_mail.last_error}


@app.get("/other_alerts.csv")
async def other_alerts_csv(token: str = ""):
    """The Longterm script's text alerts (Achtung, HOLD, K=0, TP, EMA, ROT-GRUEN,
    ABVERKAUF-UMKEHR ...) as received - source of the monthly signal review."""
    _check_journal_token(token)
    if not os.path.exists(settings.other_alerts_file):
        raise HTTPException(status_code=404, detail="No text alerts recorded yet")
    return FileResponse(settings.other_alerts_file, media_type="text/csv", filename="other_alerts.csv")


@app.get("/positions")
async def open_positions(token: str = ""):
    """The bot's open trades (Doji, red candle, TF) - checked by the deploy
    workflow before a 'deploy now' during trading hours."""
    _check_journal_token(token)
    trades = await position_store.all_open()
    return {"open": [{"symbol": t.symbol, "strategy": t.strategy, "tier": t.tier} for t in trades]}


@app.get("/notify/test_mail")
async def notify_test_mail(token: str = ""):
    """Sends a test mail and an example of the K=0/TP collection mail."""
    _check_journal_token(token)
    if not alert_mail.mail_enabled():
        return {"sent": False, "reason": "MAIL_USER und MAIL_PASSWORD sind bei Hostinger nicht gesetzt"}
    sent = await alert_mail.send_mail("Test: Mails vom Bot funktionieren",
                                      "Diese Mail kommt vom Trading-Bot. EMA, HOLD und gruene Dojis kommen "
                                      "sofort, K=0 und TP als Sammel-Mail.")
    return {"sent": sent, "error": alert_mail.last_error, "received": alert_mail.diagnose(),
            "reason": "" if sent else "Versand fehlgeschlagen: POP3/IMAP-Zugriff in GMX erlaubt? Mail-Adresse "
                                      "und Passwort richtig? Siehe 'error'."}


@app.get("/tf/stats")
async def tf_stats(token: str = ""):
    """Win rate, P&L and R of the closed TF trades, per entry level and total."""
    _check_journal_token(token)
    trades = journal.read_all(settings.tf_trades_file)
    signals = journal.read_all(settings.tf_signals_file)
    reasons: dict[str, int] = {}
    for row in signals:
        if row.get("event") != "entry":
            continue
        key = row.get("status", "") + (": " + row["reason"] if row.get("reason") else "")
        reasons[key] = reasons.get(key, 0) + 1
    return {
        "stand": journal.STAND,
        "closed_trades": journal.tf_stats(trades),
        "by_stand": journal.stats_by_stand(trades),
        "entry_signals": reasons,
    }


@app.get("/tf/report", response_class=HTMLResponse)
async def tf_report_page(token: str = ""):
    """The TF trade journal as a readable page."""
    _check_journal_token(token)
    open_trades = [
        {"symbol": t.symbol, "opened_at": t.opened_at, "entry_level": t.entry_level,
         "quantity": t.quantity, "entry": t.entry_price, "stop": t.stop_price, "levels_hit": t.levels_hit}
        for t in await position_store.all_open() if t.strategy == "tf"
    ]
    return tf_report.render(
        journal.read_all(settings.tf_trades_file),
        journal.read_all(settings.tf_signals_file),
        open_trades,
        journal.read_rows(settings.versions_file),
        journal.STAND,
    )


@app.get("/tf/trades.csv")
async def tf_trades_csv(token: str = ""):
    _check_journal_token(token)
    if not os.path.exists(settings.tf_trades_file):
        raise HTTPException(status_code=404, detail="No TF trades recorded yet")
    return FileResponse(settings.tf_trades_file, media_type="text/csv", filename="tf_trades.csv")


@app.get("/tf/signals.csv")
async def tf_signals_csv(token: str = ""):
    _check_journal_token(token)
    if not os.path.exists(settings.tf_signals_file):
        raise HTTPException(status_code=404, detail="No TF signals recorded yet")
    return FileResponse(settings.tf_signals_file, media_type="text/csv", filename="tf_signals.csv")


@app.get("/tf/ladder.csv")
async def tf_ladder_csv(token: str = ""):
    _check_journal_token(token)
    if not os.path.exists(settings.tf_ladder_file):
        raise HTTPException(status_code=404, detail="No TF ladder alerts recorded yet")
    return FileResponse(settings.tf_ladder_file, media_type="text/csv", filename="tf_ladder.csv")


@app.get("/mr/stats")
async def mr_stats(token: str = ""):
    """Index mean reversion, signals only: what would have been invested and
    what came of it, after IBKR fees, spread and financing."""
    _check_journal_token(token)
    return mr_shadow.stats()


@app.get("/mr/trades.csv")
async def mr_trades_csv(token: str = ""):
    _check_journal_token(token)
    if not os.path.exists(settings.mr_trades_file):
        raise HTTPException(status_code=404, detail="No MR trades recorded yet")
    return FileResponse(settings.mr_trades_file, media_type="text/csv", filename="mr_trades.csv")


@app.get("/mr/signals.csv")
async def mr_signals_csv(token: str = ""):
    _check_journal_token(token)
    if not os.path.exists(settings.mr_signals_file):
        raise HTTPException(status_code=404, detail="No MR checks recorded yet")
    return FileResponse(settings.mr_signals_file, media_type="text/csv", filename="mr_signals.csv")


_background: set = set()


async def _run_doji(alert: BotAlert):
    try:
        result = await handle_doji(alert)
        logger.info("Doji %s finished: %s", alert.symbol, result)
        await alert_mail.doji_result(alert.symbol, alert.tier or "", result)
    except Exception:
        logger.exception("Handling Doji alert failed: symbol=%s", alert.symbol)


@app.post("/webhook")
async def webhook(request: Request):
    raw_body = await request.body()
    if not raw_body.lstrip().startswith(b"{"):
        # The Longterm script's list alert sends its Achtung/HOLD/K=0 texts to
        # the same webhook as the Doji JSON. They are meant for the phone only.
        text = raw_body.decode("utf-8", "replace")
        logger.info("Ignoring non-JSON alert text: %.80s", text)
        try:
            journal.append_row(settings.other_alerts_file, journal.OTHER_ALERT_FIELDS, {
                "time_utc": journal.now_utc(), "text": text.strip()[:400].replace("\n", " | "),
                **market_mood.columns(),
            })
        except Exception:
            logger.exception("Could not write the ignored-alerts journal")
        task = asyncio.create_task(alert_mail.handle_text(text))
        _background.add(task)
        task.add_done_callback(_background.discard)
        return {"status": "ignored", "reason": "not_json"}
    try:
        alert = BotAlert.model_validate_json(raw_body)
    except Exception as exc:
        logger.warning("Rejected malformed alert payload: %s", exc)
        raise HTTPException(status_code=400, detail="Invalid alert payload") from exc

    if not hmac.compare_digest(alert.secret, settings.webhook_secret):
        logger.warning("Rejected alert with invalid secret for symbol=%s", alert.symbol)
        raise HTTPException(status_code=401, detail="Invalid secret")

    logger.info("Alert received: event=%s symbol=%s trade_id=%s", alert.event, alert.symbol, alert.trade_id)

    if alert.event in ("k0", "k0_tp"):
        # K=0 long-term test: answer at once, the order runs in the background
        task = asyncio.create_task(k0.handle_k0(alert) if alert.event == "k0" else k0.handle_k0_tp(alert))
        _background.add(task)
        task.add_done_callback(_background.discard)
        return {"status": "accepted", "symbol": alert.symbol, "event": alert.event}

    if alert.event == "doji":
        # TradingView gives up on a webhook after about 3 seconds and logs a
        # delivery error; a Doji entry (quote check, buy, waiting for the
        # fill, placing seven orders) takes longer. So answer at once and run
        # it in the background. The outcome is in the log and doji_signals.csv.
        task = asyncio.create_task(_run_doji(alert))
        _background.add(task)
        task.add_done_callback(_background.discard)
        return {"status": "accepted", "symbol": alert.symbol, "event": "doji"}

    try:
        result = await EVENT_HANDLERS[alert.event](alert)
        log_tf_signal(alert, result)
        return result
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Handling alert failed: event=%s symbol=%s", alert.event, alert.symbol)
        log_tf_signal(alert, {"status": "error", "detail": str(exc)[:300]})
        raise HTTPException(status_code=502, detail=f"Order handling failed: {exc}") from exc
