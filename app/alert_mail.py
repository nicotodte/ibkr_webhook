"""Signals for the user's phone and mailbox, from the Longterm script's text alerts.

TradingView allows the user only two watchlist alerts, so the Longterm script
has one, with all phone notifications off: every text reaches the bot through
the webhook, and the bot decides what the user gets.

- Texts ending in "[Handy]" (the script's selection: EMA, HOLD, green Doji,
  Achtung for the bigger names) go to Telegram at once.
- EMA, HOLD and green Doji also go out as a mail at once.
- K=0 and TP come in bursts 20 minutes before a candle closes. They are
  collected for a few seconds and sent as ONE mail (plus a short Telegram
  note), ETFs first, the biggest names on top. Anything arriving after that
  starts a new collection, so nothing is dropped.

The script appends "| Typ ETF|Aktie MK <market cap> DV <$ volume per day>" to
every text; that is what the lists are sorted by. Mail needs MAIL_USER and
MAIL_PASSWORD (GMX: SMTP via mail.gmx.net:587). Never raises: a failed
message must not get in the way of trading.
"""
import asyncio
import logging
import re
import smtplib
from email.message import EmailMessage
from email.utils import formatdate
from typing import Optional

import notify
from config import settings

logger = logging.getLogger("ibkr_webhook.alert_mail")

_TAIL = re.compile(r"\s*\|\s*Typ\s+(ETF|Aktie)\s+MK\s+(\S+)\s+DV\s+(\S+)")
_HANDY = "[Handy]"


def big_number(text: str) -> Optional[float]:
    """'1.23T' / '34.5B' / '43M' -> dollars; '-' or garbage -> None."""
    m = re.fullmatch(r"([\d.]+)([TBM])", (text or "").strip())
    if not m:
        return None
    return float(m.group(1)) * {"T": 1e12, "B": 1e9, "M": 1e6}[m.group(2)]


# Kind = the word(s) right after "SYMBOL  ". Only the head counts: the Doji
# details contain "  EMA 1m fallend", which once sent every orange Doji by mail.
_KINDS = (
    ("EMA ", "ema"),
    ("HOLD  ", "hold"),
    ("K=0  ", "k0"),
    ("TP  K=100", "tp"),
    ("ACHTUNG  ", "ach"),
    ("DOJI GRUEN", "dojig"),
    ("DOJI GELB", "doji"),
    ("DOJI ORANGE", "doji"),
    ("DOJI TEST", "doji"),
    ("ABVERKAUF-UMKEHR", "flush"),   # 1m, 5m, 10m, 15m, 30m
)


def category(text: str) -> str:
    parts = text.strip().split("  ", 1)
    rest = parts[1].lstrip() if len(parts) == 2 else ""
    for prefix, kind in _KINDS:
        if rest.startswith(prefix):
            return kind
    return "other"


def parse(text: str) -> dict:
    """One alert text -> symbol, kind, [Handy] flag, ETF or stock, market cap,
    $ volume per day, and the message itself without the machine parts."""
    raw = text.strip()
    handy = raw.endswith(_HANDY)
    body = raw[: -len(_HANDY)].rstrip() if handy else raw
    etf, mk, dv = False, None, None
    m = _TAIL.search(body)
    if m:
        etf, mk, dv = m.group(1) == "ETF", big_number(m.group(2)), big_number(m.group(3))
        body = (body[: m.start()] + body[m.end():]).rstrip()
    short = body.split("  ||  ")[0].strip()        # Doji texts carry long details after "||"
    return {"symbol": short.split(" ")[0] if short else "", "cat": category(raw), "handy": handy,
            "etf": etf, "mk": mk, "dv": dv, "text": short, "full": body}


def _cats(csv_text: str) -> set:
    return {c.strip() for c in (csv_text or "").split(",") if c.strip()}


def size_label(item: dict) -> str:
    def fmt(x):
        if x is None:
            return "-"
        return f"{x / 1e12:.2f} Bio" if x >= 1e12 else f"{x / 1e9:.1f} Mrd" if x >= 1e9 else f"{x / 1e6:.0f} Mio"
    return f"{'ETF' if item['etf'] else 'Aktie'}, Marktkap. {fmt(item['mk'])} $, Umsatz {fmt(item['dv'])} $/Tag"


def sort_key(item: dict):
    """ETFs first (the user prefers them for adding), then by market cap, then by
    $ volume; names without either go last."""
    return (0 if item["etf"] else 1, -(item["mk"] or 0.0), -(item["dv"] or 0.0))


# ---- mail -------------------------------------------------------------------

def mail_enabled() -> bool:
    return bool(settings.mail_user and settings.mail_password)


def _user() -> str:
    return settings.mail_user.strip().strip('"\'')


def _password() -> str:
    # spaces, line breaks or quotes around the value are typing slips in the panel;
    # Google shows app passwords in groups of four ("abcd efgh ..."): no spaces
    p = settings.mail_password.strip().strip('"\'')
    return p.replace(" ", "") if _is_google() else p


def _is_google() -> bool:
    return _user().lower().endswith(("@gmail.com", "@googlemail.com"))


def _host() -> str:
    """Gmail addresses use Google's server without an extra MAIL_HOST setting."""
    if _is_google() and settings.mail_host == "mail.gmx.net":
        return "smtp.gmail.com"
    return settings.mail_host


def diagnose() -> dict:
    """What the bot received, without the secret itself: enough to spot a
    typo in the panel (wrong domain, cut-off or padded value)."""
    u, p = settings.mail_user, settings.mail_password
    return {"user_domain": _user().split("@")[-1] if "@" in u else "(kein @)", "server": _host(),
            "password_length": len(_password()),
            "had_spaces_or_quotes": u != _user() or p != _password()}


def _send_mail_sync(subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = _user()
    msg["To"] = settings.mail_to.strip() or _user()
    msg["Date"] = formatdate(localtime=True)
    msg.set_content(body)
    try:
        with smtplib.SMTP(_host(), settings.mail_port, timeout=20) as smtp:
            smtp.starttls()
            smtp.login(_user(), _password())
            smtp.send_message(msg)
    except (OSError, smtplib.SMTPServerDisconnected) as exc:
        if isinstance(exc, smtplib.SMTPResponseException):
            raise                                   # GMX answered (e.g. wrong password): no retry
        # port 587 not reachable from the server: try the SSL port 465 once
        with smtplib.SMTP_SSL(_host(), 465, timeout=20) as smtp:
            smtp.login(_user(), _password())
            smtp.send_message(msg)


last_error = ""


async def send_mail(subject: str, body: str) -> bool:
    global last_error
    if not mail_enabled():
        return False
    try:
        await asyncio.to_thread(_send_mail_sync, subject, body)
        last_error = ""
        return True
    except Exception as exc:
        # e.g. (535, b'Authentication credentials invalid') or a timeout; never
        # contains the password
        last_error = f"{type(exc).__name__}: {exc}"[:300]
        logger.warning("Mail failed: %s", last_error)
        return False


# ---- K=0 / TP collection ------------------------------------------------------

class Digest:
    def __init__(self):
        self.items: list = []
        self.task: Optional[asyncio.Task] = None

    def add(self, item: dict) -> None:
        self.items.append(item)
        if self.task is None or self.task.done():
            self.task = asyncio.get_running_loop().create_task(self._flush_later())

    async def _flush_later(self) -> None:
        await asyncio.sleep(settings.alert_digest_seconds)
        items, self.items = self.items, []
        if items:
            await send_digest(items)


def digest_text(items: list) -> tuple:
    items = sorted(items, key=sort_key)
    k0 = [i for i in items if i["cat"] == "k0"]
    tp = [i for i in items if i["cat"] == "tp"]
    names = ", ".join(i["symbol"] for i in items[:5]) + (" ..." if len(items) > 5 else "")
    subject = f"K=0/TP: {len(items)} Werte - {names}"
    lines = []
    for title, group in (("K=0 (Einstieg pruefen)", k0), ("TP K=100 (Gewinn mitnehmen pruefen)", tp)):
        if not group:
            continue
        lines.append(f"{title}: {len(group)}")
        for n, i in enumerate(group, 1):
            lines.append(f"{n:2}. {i['text']}\n    {size_label(i)}")
        lines.append("")
    lines.append("Sortiert: ETFs zuerst, dann nach Marktkapitalisierung und Umsatz.")
    return subject, "\n".join(lines)


async def send_digest(items: list) -> None:
    subject, body = digest_text(items)
    mailed = await send_mail(subject, body)
    top = ", ".join(i["symbol"] for i in sorted(items, key=sort_key)[:3])
    if mailed:
        await notify.send(f"{subject.split(' - ')[0]} (oben {top}) - Mail pruefen")
    else:
        await notify.send(subject + "\n\n" + body)        # no mail set up: the whole list here


_digest = Digest()


async def handle_text(text: str) -> None:
    """Route one text alert. Called for every non-JSON webhook body."""
    try:
        item = parse(text)
        if item["cat"] in _cats(settings.mail_digest):
            _digest.add(item)
        if item["handy"]:
            await notify.send(f"{item['text']}\n{size_label(item)}")
        if item["cat"] in _cats(settings.mail_immediate):
            await send_mail(item["text"][:150], f"{item['full']}\n\n{size_label(item)}")
    except Exception:
        logger.exception("Could not route the alert text")


async def doji_result(symbol: str, tier: str, result: dict) -> None:
    """After a green Doji: did the bot buy it? Short note to phone and mailbox."""
    try:
        if tier != "green":
            return
        if result.get("status") == "submitted":
            msg = f"{symbol} gruener Doji: vom Bot gekauft ({result.get('detail', '')})".strip()
        else:
            msg = f"{symbol} gruener Doji: NICHT gekauft - {result.get('reason') or result.get('status')}"
        await notify.send(msg)
        await send_mail(msg[:150], msg)
    except Exception:
        logger.exception("Could not send the Doji result")
