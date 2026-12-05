"""Decides when to warn about a lost IBKR connection. No IBKR or config
imports, so it can be tested on its own.

The bot can only trade while IB Gateway is logged in. When the login is lost
(e.g. IBKR wants the login confirmed on the phone after a weekly restart) the
bot keeps answering webhooks but buys nothing -- in November that went
unnoticed for a week. This watch turns the connection state, checked once a
minute, into the messages to send:

  - a warning once the connection has been down for `alert_after_minutes`
    inside the watch window (weekdays, before and during US trading hours),
  - a reminder every `repeat_minutes` while it stays down,
  - an all-clear when it comes back after a warning, only if all_clear is on
    (off by default: the user wants a message only when something is wrong).
Outside the window nothing is sent (weekend restarts are normal), but the
time it went down is kept, so Monday morning still warns at once.
"""
from datetime import datetime, time
from typing import Optional
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
BERLIN = ZoneInfo("Europe/Berlin")
WINDOW_START = time(9, 0)   # New York: 30 min before the open, time to fix it
WINDOW_END = time(16, 0)


def in_watch_window(now: datetime) -> bool:
    local = now.astimezone(NY)
    return local.weekday() < 5 and WINDOW_START <= local.time() < WINDOW_END


def _berlin(t: datetime) -> str:
    return t.astimezone(BERLIN).strftime("%d.%m. %H:%M")


class ConnectionWatch:
    def __init__(self, alert_after_minutes: float = 5.0, repeat_minutes: float = 60.0, all_clear: bool = False):
        self.all_clear = all_clear
        self.alert_after = alert_after_minutes * 60
        self.repeat = repeat_minutes * 60
        self.down_since: Optional[datetime] = None
        self.last_alert: Optional[datetime] = None

    def update(self, now: datetime, connected: bool) -> list:
        if connected:
            msgs = []
            if self.all_clear and self.last_alert is not None and self.down_since is not None:
                msgs.append(
                    f"✅ IBKR wieder verbunden. Der Bot handelt wieder "
                    f"(war getrennt seit {_berlin(self.down_since)} Berliner Zeit)."
                )
            self.down_since = None
            self.last_alert = None
            return msgs

        if self.down_since is None:
            self.down_since = now
        if not in_watch_window(now):
            return []
        if (now - self.down_since).total_seconds() < self.alert_after:
            return []
        if self.last_alert is not None and (now - self.last_alert).total_seconds() < self.repeat:
            return []
        first = self.last_alert is None
        self.last_alert = now
        head = "⚠️ IBKR NICHT verbunden" if first else "⚠️ Immer noch keine IBKR-Verbindung"
        return [
            f"{head} seit {_berlin(self.down_since)} Berliner Zeit. Der Bot kauft und verkauft "
            f"nichts. Bitte: IBKR-App auf dem Handy auf eine Anmelde-Bestätigung prüfen, sonst "
            f"bei Hostinger das Projekt ibkr_webhook „Bereitstellen“. "
            f"Prüfen: https://srv1922478.hstgr.cloud/health"
        ]
