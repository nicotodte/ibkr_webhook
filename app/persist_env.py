"""Keeps the deployment values (secret, IBKR login, tokens, ...) in a file in
the bot's permanent data folder, so deleting and re-adding the project in
Hostinger no longer needs them typed in again.

At every start the bot writes the values it was started with into
/data/bot.env (on the server: /opt/ibkr_webhook_data/bot.env). docker-compose
loads that file into both containers; values entered in Hostinger still win,
so changing one there (e.g. a new password) updates the file on the next start.
The file is never served over HTTP.

No IBKR imports, so it can be tested on its own.
"""
import os
from typing import Iterable

# Set by docker-compose itself, not by the user: never persisted.
_SKIP = {"IB_HOST", "IB_PORT", "STATE_FILE"}
_EXTRA = ("IB_USERID", "IB_PASSWORD", "DOMAIN", "TRADING_MODE", "TWS_USERID", "TWS_PASSWORD")


def _quote(value: str) -> str:
    # docker compose env_file: one KEY=VALUE per line, value taken literally
    # when single-quoted ($ and spaces need no escaping).
    return "'" + value.replace("'", "'\\''") + "'" if any(c in value for c in " $'\"#\\") else value


def read(path: str) -> dict:
    out = {}
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            if len(value) >= 2 and value[0] == value[-1] == "'":
                value = value[1:-1].replace("'\\''", "'")
            out[key] = value
    return out


def wanted(settings_fields: Iterable[str], environ: dict) -> dict:
    """The values worth keeping: every setting of the bot plus the gateway
    login, as far as they are set and not empty."""
    names = {f.upper() for f in settings_fields} | set(_EXTRA)
    vals = {k: v for k, v in environ.items() if k in names and k not in _SKIP and v not in (None, "")}
    # The gateway container reads its login as TWS_USERID / TWS_PASSWORD.
    if vals.get("IB_USERID"):
        vals["TWS_USERID"] = vals["IB_USERID"]
    if vals.get("IB_PASSWORD"):
        vals["TWS_PASSWORD"] = vals["IB_PASSWORD"]
    return vals


def save(path: str, settings_fields: Iterable[str], environ: dict) -> bool:
    """Merges the current values into the file. Returns True if it changed."""
    old = read(path)
    new = {**old, **wanted(settings_fields, environ)}
    if new == old:
        return False
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("# Written by the bot at start (persist_env.py). Values entered in Hostinger win.\n")
        for key in sorted(new):
            fh.write(f"{key}={_quote(new[key])}\n")
    os.replace(tmp, path)
    return True
