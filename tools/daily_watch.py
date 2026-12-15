"""Daily bot watch without Claude, run by GitHub Actions (.github/workflows/watch.yml).

    python tools/daily_watch.py preopen     before the US open: is the bot up and logged in to IBKR?
    python tools/daily_watch.py close       after the US close: problems of the day

Silent when all is well. A problem is sent by mail + Telegram through the bot
(/notify/report). If the bot itself does not answer, it cannot send anything:
then the script fails, and GitHub mails the repository owner about the failed run.

Env: DOMAIN, JOURNAL_TOKEN (the same secrets the deploy workflow uses).
"""
import csv
import io
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone

BASE = "https://" + os.environ.get("DOMAIN", "srv1922478.hstgr.cloud")
TOKEN = os.environ.get("JOURNAL_TOKEN", "")


def get(path: str, timeout: int = 25) -> str:
    req = urllib.request.Request(BASE + path, headers={"User-Agent": "ibkr-webhook-watch"})
    with urllib.request.urlopen(req, timeout=timeout) as fh:
        return fh.read().decode("utf-8", "replace")


def rows(path: str) -> list:
    try:
        return list(csv.DictReader(io.StringIO(get(f"{path}?token={TOKEN}"))))
    except Exception:
        return []


# A network problem between GitHub and Hostinger is not a dead bot. 15.12.2026 twice
# "Network is unreachable" from a GitHub runner while the bot ran fine and other runners
# reached it (the deploy check 12 minutes earlier) - the fault sat on that one runner, so
# retrying on it for 6 minutes did not help. Now: the first runner tries for 2 minutes,
# then hands over to a second, fresh runner (job "watch2" in watch.yml), which tries for
# 6 minutes. Only if that fails too does the run fail and GitHub mails.
SECOND_RUNNER = bool(os.environ.get("SECOND_RUNNER"))
NET_RETRY_SECONDS = 360 if SECOND_RUNNER else 120
NET_PAUSE_SECONDS = 30


def health() -> dict:
    last = {}
    not_logged_in = 0
    deadline = time.monotonic() + NET_RETRY_SECONDS
    while True:
        try:
            last = json.loads(get("/health", timeout=15))
            if last.get("ib_connected"):
                return last
            not_logged_in += 1     # the first call may only start the IBKR connection
            if not_logged_in >= 3:
                return last
            time.sleep(20)
            continue
        except Exception as exc:
            last = {"error": str(exc)}
            print(f"health: no answer ({exc}), trying again in {NET_PAUSE_SECONDS} s")
        if time.monotonic() + NET_PAUSE_SECONDS > deadline:
            return last
        time.sleep(NET_PAUSE_SECONDS)


def diagnose() -> None:
    """Print which way fails (IPv4/IPv6, bot or the internet as a whole) for the run log."""
    import socket
    host = BASE.split("//", 1)[1].split("/", 1)[0].split(":")[0]
    for name in (host, "api.github.com"):
        for fam, label in ((socket.AF_INET, "IPv4"), (socket.AF_INET6, "IPv6")):
            try:
                addr = socket.getaddrinfo(name, 443, fam, socket.SOCK_STREAM)[0][4]
                with socket.create_connection(addr[:2], timeout=8):
                    print(f"diagnose: {name} {label} {addr[0]} ok")
            except Exception as exc:
                print(f"diagnose: {name} {label} failed: {exc}")


def report(subject: str, body: str) -> None:
    if os.environ.get("DRY"):
        print("WUERDE SENDEN:", subject, "\n", body); return
    req = urllib.request.Request(f"{BASE}/notify/report?token={TOKEN}",
                                 data=json.dumps({"subject": subject, "body": body}).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": "ibkr-webhook-watch"})
    with urllib.request.urlopen(req, timeout=30) as fh:
        print(fh.read().decode())


def problems_today(today: str) -> list:
    out = []
    pos = json.loads(get(f"/positions?token={TOKEN}")).get("open", [])
    if pos:
        out.append(f"Nach Börsenschluss noch offen: {len(pos)} Bot-Trade(s): "
                   + ", ".join(str(p.get("symbol", p)) for p in pos)[:400])
    for name, path in (("Doji", "/doji/signals.csv"), ("TF", "/tf/signals.csv"), ("Rote Kerze", "/red/signals.csv")):
        day = [r for r in rows(path) if r.get("time_utc", "").startswith(today)]
        err = [r for r in day if r.get("status") == "error"]
        if err:
            out.append(f"{name}: {len(err)} Signal(e) mit Fehler: " + "; ".join(
                f"{r.get('symbol')} {r.get('time_utc', '')[11:16]} UTC {r.get('reason')} {r.get('detail', '')[:120]}" for r in err[:8]))
        nf = [r for r in day if r.get("reason") in ("order_not_filled", "no_market_data")]
        if nf:
            out.append(f"{name}: {len(nf)} Kauf/Käufe nicht ausgeführt (" + ", ".join(
                f"{r.get('symbol')} {r.get('reason')}" for r in nf[:8]) + ")")
    return out


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "preopen"
    h = health()
    print("health:", h)
    if "error" in h or h.get("status") != "ok":
        diagnose()
        if not SECOND_RUNNER and os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as fh:
                fh.write("unreachable=true\n")
            print("Bot von diesem GitHub-Rechner nicht erreichbar - ein zweiter Rechner prüft noch einmal.")
            return 0
        print("Bot antwortet nicht - der Lauf schlägt fehl, GitHub schickt dir eine Mail.")
        return 1
    if not h.get("ib_connected"):
        report("IBKR-Bot: läuft, aber OHNE IBKR-Verbindung",
               "Der Bot antwortet, ist aber nicht bei IBKR angemeldet und kauft nichts.\n"
               "Hostinger Docker Manager: Projekt ibkr_webhook neu starten (vorher prüfen, ob ein Trade offen ist).\n"
               f"Test: {BASE}/health")
        return 0
    if mode == "close":
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        found = problems_today(today)
        if found:
            report(f"IBKR-Bot: {len(found)} Problem(e) am {today}", "\n\n".join(found) + f"\n\nStand: {h.get('stand')}")
        else:
            print("Keine Probleme.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
