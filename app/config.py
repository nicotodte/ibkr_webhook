from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # Shared secret that TradingView must include in every alert payload.
    webhook_secret: str

    # IB Gateway connection (container name "ib-gateway" on the docker network).
    # The gnzsnz/ib-gateway image exposes its API via a socat proxy on
    # 4003 (live) / 4004 (paper) -- NOT the TWS-internal 4001/4002.
    ib_host: str = "ib-gateway"
    ib_port: int = 4004  # 4004 = paper trading, 4003 = live
    ib_client_id: int = 7

    # Order/contract defaults.
    default_exchange: str = "SMART"
    default_currency: str = "USD"
    default_sec_type: str = "STK"

    # Account base currency, used for cash checks and risk sizing.
    account_currency: str = "EUR"
    fx_pair: str = "EURUSD"

    # Sizing: start with a fixed share count while validating the wiring,
    # switch to fixed_risk once confidence is established.
    sizing_mode: Literal["fixed_shares", "fixed_risk"] = "fixed_risk"
    fixed_shares_qty: int = 1
    # Risk per trade in the traded instrument's currency: the loss if the stop
    # fills exactly at its trigger. Entry and stop arrive from TradingView in
    # USD, so the risk is USD too and needs no FX conversion.
    fixed_risk_usd: float = 100.0
    max_position_eur: float = 1000000.0

    # Entry guardrails.
    max_spread_pct: float = 0.05  # percent, e.g. 0.05 = 0.05%

    # An entry goes out the moment the quote passes every check. Only while it
    # doesn't, the bot keeps watching it for up to this many seconds to see
    # whether it settles (an odd first tick, a spread that closes again).
    # Waiting is only ever spent on entries that would otherwise be
    # rejected, so it can't delay one that is good. TradingView gives up on
    # a webhook after 3 seconds (the order is still processed, the alert
    # log just shows a failure).
    quote_max_wait_seconds: float = 2.0

    # The spread must also stay small next to what the trade risks per share
    # (entry - stop): a spread that is fine as a percentage of the price can
    # still eat most of a tight stop. 0 disables the check.
    max_spread_pct_of_risk: float = 25.0

    # Reject the entry if the ask has run above the TradingView entry price
    # by more than this share of the per-share risk -- the setup that fired
    # is no longer the one being bought. 0 disables the check.
    max_entry_slippage_pct_of_risk: float = 25.0

    # Paper-trading escape hatch. IBKR hands the shared real-time
    # entitlement to only one active session at a time, so the gateway is
    # left without live quotes whenever the live login is in use. With this
    # on, the bot asks for delayed quotes and trades on them -- prices are
    # then up to 15 minutes old, so keep it off for live trading.
    allow_delayed_market_data: bool = False

    # Trading window in US exchange time (DST handled by the timezone). The
    # regular session runs 09:30-16:00 ET; no new entries during the first
    # trading_skip_minutes_after_open minutes and none during the last
    # trading_stop_minutes_before_close minutes, i.e. 10:00-15:00 ET.
    trading_timezone: str = "America/New_York"
    trading_skip_minutes_after_open: int = 30
    trading_stop_minutes_before_close: int = 60

    # How long before the market close (16:00 ET) every bot-managed open
    # position gets force-closed at market, stop cancelled. Positions opened
    # late in the window keep being managed until then. Protects against a stop
    # that would otherwise sit through the close and reopen the position on
    # the next session's gap.
    flatten_before_close_minutes: int = 10

    # Doji trades from the "Fibonacci Longterm Achtung/HOLD" script (event
    # "doji"). Sized by the risk of their colour, not by sizing_mode: the
    # quarter exits need a real share count.
    doji_enabled: bool = True
    doji_risk_green_usd: float = 100.0
    doji_risk_yellow_usd: float = 25.0
    doji_risk_orange_usd: float = 50.0
    # "Rote Kerze" (tier "red", sent by the TF script): thick red candle with K at
    # 0, both Supertrends red, EMAs in order. Runs on the Doji engine (quarters at
    # 2/5/10 R, ladder stop, trail) but is sized and journaled on its own.
    doji_risk_red_usd: float = 50.0
    # TEST "Entdeckung 12.12." (tier "test", Hold Pine v63): a Doji whose 1m RSI low of
    # the last 30 minutes is 13-26 and whose close is 1-2.4 % below the 1m EMA 55.
    # Chart learning 12.12.2026 simulated it at +0.38 R per signal with ONE exit at
    # 2 R and no breakeven stop; the same signals traded with the normal exits made
    # -0.35 R. So the test trades like the simulation: all but one share at 2 R,
    # stop never moved to the entry. Paper only, to collect data.
    doji_risk_test_usd: float = 50.0
    doji_test_breakeven_r: float = 0.0  # 0 = never move the stop to the entry
    # Entry window for Doji trades. Many good orange Dojis come in the first
    # minutes after the open, so unlike the TF entries they are not skipped.
    # The alert comes a few seconds after the Doji candle closed, often into
    # a fast bounce, and Doji risk per share is small -- the TF limit of 25 %
    # of R would turn away many good ones. 0 disables the check.
    doji_max_entry_slippage_pct_of_risk: float = 50.0
    # Test phase: buy a Doji whatever the spread or how far the ask has run,
    # as long as the ask is still above the stop. The position is then sized
    # off the ask, so the dollar risk stays at the colour's budget. Turns the
    # spread %, spread-of-risk and slippage checks off for Dojis only.
    doji_skip_spread_checks: bool = True
    doji_skip_minutes_after_open: int = 0
    doji_stop_minutes_before_close: int = 15
    # Stop ladder: breakeven at this R, trailing distance (in R) once 10 R is
    # reached, per colour.
    doji_breakeven_r: float = 1.5
    doji_trail_r_green: float = 5.0
    doji_trail_r_yellow: float = 5.0
    doji_trail_r_orange: float = 3.0
    doji_trail_r_red: float = 5.0
    doji_trail_r_test: float = 3.0
    # Orange sells this share of the position at 2 R (instead of a quarter at
    # 2, 5 and 10 R); the rest trails. 0.25 = quarters like green and yellow.
    doji_orange_first_target_share: float = 0.25
    # Doji buy: a limit at most this share of the risk (entry - stop) above
    # the alert price. The size is computed from that limit, so the dollar
    # risk never exceeds the budget; is the ask already above it, there is no
    # trade. 13./17.11.: all 6 buys filled more than 50 % of R above the alert
    # lost (-8.6 R). 0 = market order like before.
    doji_entry_cap_pct_of_risk: float = 50.0
    doji_entry_fill_timeout_seconds: float = 10.0
    # 11.12.2026: an IBIT buy was given up 2 s after its cancel while still
    # "Submitted", filled later and sat as 277 CFDs without a stop. After a cancel
    # the bot now waits this long for IBKR's final status; an order still open
    # after that is watched (and re-cancelled) for up to LATE_FILL_WATCH_HOURS,
    # and a late fill gets its stop like a normal entry.
    entry_settle_seconds: float = 15.0
    late_fill_watch_hours: float = 8.0
    # Stock/CFD positions in the account that neither the bot nor K=0 knows are
    # reported once by Telegram (never sold). 0 = off.
    reconcile_interval_seconds: float = 900.0
    # The buy limit sits this share of the risk above the ask (never above the
    # cap above); the size is computed from it.
    doji_entry_above_ask_pct_of_risk: float = 10.0
    # No buy when the bid is already at or below the stop: the trade would be
    # stopped out at once, with slippage far beyond the risk (BLK 20.11.: bid
    # 1105.22 under the stop 1105.81, -233 instead of -50 USD; also SKHY and
    # IBB 20.11., AMAT 17.11. -- all four lost 2-5x the planned risk).
    doji_reject_bid_at_stop: bool = True
    # Risk by breadth: with at least DOJI_BREADTH_MIN_SIGNALS Doji alerts of
    # other symbols in the last DOJI_BREADTH_WINDOW_MINUTES the colour's risk
    # is multiplied by DOJI_BREADTH_HIGH_MULT, otherwise by DOJI_BREADTH_LOW_MULT.
    # Off since 05.12. (both 1.0 = always the colour's risk): doubling on clusters
    # cost -1217 USD on 20.11., -965 USD on 25.11. and -281 USD on the lost alerts of
    # 04.12.; worst variant in the weekly review's leave-one-day-out test. The first
    # 5 live days had suggested 2.0 / 0.5 (+1412 instead of +907 USD).
    doji_breadth_window_minutes: float = 10.0
    doji_breadth_min_signals: int = 6
    doji_breadth_high_mult: float = 1.0
    doji_breadth_low_mult: float = 1.0
    # Largest single Doji position (EUR), whatever the stop distance.
    doji_max_position_eur: float = 250000.0
    # US ETFs cannot be bought by EU retail accounts (no KID, IBKR error 201):
    # trade their CFD instead. CFD trades are always closed before the bell.
    doji_etf_as_cfd: bool = True
    # Positions already trailing (10 R reached) stay open through the close;
    # all other Doji positions are flattened with the rest. Outside regular
    # hours the bot watches the price itself and sells with a limit this far
    # below the bid once the stop is crossed (IBKR runs no stop orders there).
    doji_keep_trailing_overnight: bool = True
    doji_extended_exit_below_bid_pct: float = 0.5
    doji_monitor_interval_seconds: float = 2.0
    # true: check Doji entries against IBKR's AvailableFunds (buying power
    # incl. margin) instead of the cash balance, so several Dojis can be
    # bought at the same time. Off by default: cash only, like TF entries.
    doji_use_margin: bool = False
    # Trade journal: one row per Doji alert (signals) and one per closed Doji
    # trade (trades). JOURNAL_TOKEN unlocks /doji/stats and the CSV downloads;
    # empty keeps them switched off.
    doji_signals_file: str = "/data/doji_signals.csv"
    doji_trades_file: str = "/data/doji_trades.csv"
    # The same for the red-candle tactic, kept apart from the Doji numbers.
    red_signals_file: str = "/data/red_signals.csv"
    red_trades_file: str = "/data/red_trades.csv"
    journal_token: str = ""
    # Same for the TF trades: every TF alert, and every closed TF trade.
    tf_signals_file: str = "/data/tf_signals.csv"
    tf_trades_file: str = "/data/tf_trades.csv"
    tf_ladder_file: str = "/data/tf_ladder.csv"
    # Ladder alerts (stop to entry, level sells, exit) that reach the bot
    # before their entry has been bought -- TradingView often delivers the
    # 0.843 alert a few seconds before the entry -- are kept this long and
    # applied right after the buy. 0 switches it off.
    # OFF since 10.12.: the alerts that arrive before the entry come from the
    # signal candle itself (its high lies above the ladder levels, reached
    # BEFORE the buy). Applying them sold VZ right after buying it.
    tf_ladder_buffer_seconds: float = 0.0
    # Before applying them, wait at most this long for IBKR to show the new
    # (or, after a sell, the reduced) position, so nothing is sold twice.
    tf_ladder_position_wait_seconds: float = 10.0
    # Every version of the bot (code + settings) with what changed, and the
    # alert texts the bot ignores. Kept so results can be compared over time.
    versions_file: str = "/data/versions.csv"
    other_alerts_file: str = "/data/other_alerts.csv"

    # Index mean reversion ("MR"), SIGNAL LOGGING ONLY -- never sends an order.
    # A few minutes before the close the bot checks MR_SYMBOLS against the
    # RSI(2) rule (mr_logic.py) and books what it would have done at the real
    # bid/ask, with the commission IBKR quotes in a what-if preview (never
    # executed). Results: /mr/stats, /mr/trades.csv, /mr/signals.csv.
    mr_shadow_enabled: bool = True
    mr_symbols: str = "SPY,QQQ,IWM,DIA"
    mr_instrument: Literal["CFD", "STK"] = "CFD"
    mr_notional_usd: float = 25000.0
    mr_minutes_before_close: int = 5
    # Pre-check this many minutes before the close: is the gateway connected and does
    # SPY get a live quote? If not, connect and send a Telegram note, so the real check
    # at mr_minutes_before_close has a working line (08.12.: gateway down at the close,
    # 10.12.: connected but no quotes for 5 minutes -> both days missed). 0 = off.
    mr_precheck_minutes_before_close: int = 15
    mr_use_whatif: bool = True
    # CFD financing per year on the position value, for each night held
    # (IBKR: benchmark rate + spread; an estimate, check IBKR's CFD page).
    mr_cfd_financing_pct_year: float = 5.0
    mr_signals_file: str = "/data/mr_signals.csv"
    mr_trades_file: str = "/data/mr_trades.csv"
    mr_state_file: str = "/data/mr_shadow.json"

    # K=0 long-term test (k0.py; user 07.12.2026). The Hold script sends K=0 on
    # Monat/3M/6M (event "k0") and the TP K=100 after it (event "k0_tp"). The bot
    # buys k0_pct of a virtual test account of k0_account_eur per signal (one
    # position per symbol and timeframe, no adding, no stop) and sells all of it
    # at the TP. Held for months to years: never flattened at the close, and the
    # other strategies don't see these shares. Monthly report by mail.
    k0_enabled: bool = True
    k0_account_eur: float = 100000.0
    k0_pct: str = "M:3,3M:4,6M:5"
    # No buy when the ask has run more than this far above the alert price.
    k0_max_ask_above_pct: float = 5.0
    # A buy/sell order that has not filled after this many days is cancelled.
    k0_pending_days: int = 5
    # US ETFs can't be bought as shares from an EU account (no KID) and a CFD
    # costs financing every night, so the test buys a UCITS twin instead:
    # "SMH=VVSM@EUR,QQQM=EQQQ@EUR" (US symbol = IBKR symbol @ currency). Not
    # listed -> no buy (journal: us_etf_no_ucits).
    # Checked 07.12.2026 on Xetra (name + price via Yahoo). Same index where one
    # exists, else the closest sector fund (SOXX/PSI, RSPT, SPMO, PICK, ITA,
    # HACK/CIBR, NASA, RFG/RFV, JEPI = global). No twin: ARKG, SLV, PALL, USO,
    # NLR, EIDO, EWT, EWY, XLC, MAGS, DTCR, WGMI, BDRY, BWET, IUSB, UAE, IGV;
    # SOXL (3x leveraged) on purpose not held long.
    k0_ucits_map: str = "SMH=VVSM@EUR,PSI=VVSM@EUR,SOXX=SEC0@EUR,QQQ=SXRV@EUR,QQQM=SXRV@EUR,SPY=SXR8@EUR,VONE=SXR8@EUR,DIA=EXI3@EUR,XLK=QDVE@EUR,RSPT=QDVE@EUR,MTUM=QDVA@EUR,SPMO=QDVA@EUR,ARKK=ARXK@EUR,IBB=2B70@EUR,IBIT=IB1T@EUR,ETHA=ETHA@EUR,GLD=4GLD@EUR,URNM=URNU@EUR,COPX=4COP@EUR,GDXJ=G2XJ@EUR,PICK=WMIN@EUR,EEM=IQQE@EUR,INDA=QDV5@EUR,VPL=VGEJ@EUR,ITA=DFEN@EUR,TAN=S0LR@EUR,HACK=USPY@EUR,CIBR=USPY@EUR,JEPI=JEGA@EUR,BATT=BATE@EUR,NASA=JEDI@EUR,RFG=SPY4@EUR,RFV=SPY4@EUR"
    k0_positions_file: str = "/data/k0_positions.json"
    k0_trades_file: str = "/data/k0_trades.csv"
    k0_signals_file: str = "/data/k0_signals.csv"

    # Where open-position state (symbol -> trade_id/qty/stop order) is
    # persisted so it survives a webhook container restart.
    state_file: str = "/data/positions.json"

    # Phone warnings via Telegram (notify.py, watchdog.py). Off unless
    # TELEGRAM_BOT_TOKEN is set; TELEGRAM_CHAT_ID may stay empty, the chat
    # that last wrote to the Telegram bot is used and kept in telegram_chat_file.
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_chat_file: str = "/data/telegram_chat.txt"
    # Warn when IBKR has been disconnected this long (weekdays 09:00-16:00
    # New York time), repeat every alert_repeat_minutes while it stays down.
    alert_disconnect_minutes: float = 5.0
    alert_repeat_minutes: float = 60.0
    # Also send "wieder verbunden" after a warning. Off: messages only when
    # something is wrong.
    alert_all_clear: bool = False

    # Signals for phone and mailbox from the Longterm script's text alerts
    # (alert_mail.py): "[Handy]" texts go to Telegram at once; these kinds go out
    # as a mail at once, these as one collected mail per burst. Mail is off until
    # MAIL_USER and MAIL_PASSWORD are set (GMX: allow POP3/IMAP access, then
    # SMTP mail.gmx.net:587). MAIL_TO defaults to MAIL_USER.
    mail_host: str = "mail.gmx.net"
    mail_port: int = 587
    mail_user: str = ""
    mail_password: str = ""
    mail_to: str = ""
    mail_immediate: str = "ema,hold,dojig,flush"
    mail_digest: str = "k0,tp"
    alert_digest_seconds: float = 30.0

    # If true, alerts are validated/sized/checked but no order is sent to IBKR.
    dry_run: bool = False


settings = Settings()
