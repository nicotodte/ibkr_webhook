"""Messages to the user's phone via a Telegram bot. Off unless
TELEGRAM_BOT_TOKEN is set. The chat to write to is TELEGRAM_CHAT_ID, or, if
that is empty, the chat that last wrote to the Telegram bot (found once via
getUpdates and kept in /data, so the user only has to send it one message).
Never raises: a failed message must not get in the way of trading."""
import asyncio
import json
import logging
import os
import urllib.parse
import urllib.request

from config import settings

logger = logging.getLogger("ibkr_webhook.notify")

API = "https://api.telegram.org/bot{token}/{method}"


def _call(method: str, params: dict) -> dict:
    url = API.format(token=settings.telegram_bot_token, method=method)
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=15) as resp:
        return json.load(resp)


def _chat_id() -> str:
    if settings.telegram_chat_id:
        return settings.telegram_chat_id
    path = settings.telegram_chat_file
    if os.path.exists(path):
        with open(path) as fh:
            saved = fh.read().strip()
        if saved:
            return saved
    updates = _call("getUpdates", {}).get("result", [])
    for upd in reversed(updates):
        msg = upd.get("message") or upd.get("edited_message") or {}
        chat = msg.get("chat", {})
        if chat.get("id") is not None:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "w") as fh:
                fh.write(str(chat["id"]))
            return str(chat["id"])
    return ""


def enabled() -> bool:
    return bool(settings.telegram_bot_token)


def _send_sync(text: str) -> bool:
    chat = _chat_id()
    if not chat:
        logger.warning("Telegram: no chat yet -- send the Telegram bot a message first")
        return False
    return bool(_call("sendMessage", {"chat_id": chat, "text": text}).get("ok"))


last_error = ""


async def send(text: str) -> bool:
    global last_error
    if not enabled():
        return False
    try:
        ok = await asyncio.to_thread(_send_sync, text)
        last_error = "" if ok else "Telegram: no chat or not ok"
        return ok
    except Exception as exc:
        # e.g. "HTTP Error 401: Unauthorized" = wrong bot token; never contains the token
        last_error = f"{type(exc).__name__}: {exc}"[:200]
        logger.warning("Telegram message failed: %s", last_error)
        return False
