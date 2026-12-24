"""Login codes of one account: the messages Telegram itself (service chat 777000) sends to it.

When someone logs in to an account (Telegram app, Telegram Web, another tool), the code arrives in that
chat. Accounts run without Telegram's update stream (see follow.py), so nothing is pushed: the panel asks
for the latest messages of the chat when the account's management page is open, and shows the code there.
Everything here only READS; nothing is sent, marked as read or deleted.
"""
import asyncio
import re
import time

from telethon import errors

SERVICE_ID = 777000     # Telegram's official notification account
LIMIT = 10              # newest service messages that are looked at
CACHE = 3               # seconds: several open panels share one Telegram request per account
KEEP = 5                # items returned to the panel

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_CODE = re.compile(r"(?<!\d)(\d{5,6})(?!\d)")
_WORDS = ("code", "کد", "код", "código", "codigo", "codice", "kod", "code de")
_ALERT = ("new login", "detected a login", "ورود جدید", "новый вход", "nuevo inicio", "nouvelle connexion")

_cache = {}     # account id -> (monotonic time, client, result)
_locks = {}     # account id -> asyncio.Lock: one Telegram request at a time per account


def classify(text):
    """-> (kind, code): kind is 'code' (a login code), 'alert' (a new login was noticed) or 'other'."""
    plain = (text or "").translate(_DIGITS)
    low = plain.casefold()
    if any(p in low for p in _ALERT):
        return "alert", None
    found = _CODE.search(plain)
    if found and any(w in low for w in _WORDS):
        return "code", found.group(1)
    return "other", None


async def _peer(client):
    """The service chat as an input peer. A freshly opened session may not know it yet: read it from the dialogs."""
    try:
        return await client.get_input_entity(SERVICE_ID)
    except ValueError:
        pass
    async for dialog in client.iter_dialogs(limit=100):
        if dialog.id == SERVICE_ID:
            return dialog.input_entity
    raise ValueError("The Telegram service chat was not found for this account")


async def fetch(engine, aid):
    """-> {'now': epoch seconds, 'items': [{id, at, kind, code, text}, ...]} newest first. Raises ValueError."""
    client = engine.clients.get(aid)
    if client is None:
        raise ValueError("This account is offline; reconnect it first")
    lock = _locks.setdefault(aid, asyncio.Lock())
    async with lock:
        hit = _cache.get(aid)
        if hit and hit[1] is client and time.monotonic() - hit[0] < CACHE:
            return hit[2]
        try:
            messages = await client.get_messages(await _peer(client), limit=LIMIT)
        except errors.FloodWaitError as e:
            raise ValueError(f"Telegram asks to wait {e.seconds}s") from None
        items = []
        for m in messages:
            if m.out:
                continue
            text = " ".join((m.raw_text or "").split())
            kind, code = classify(text)
            if kind == "other":
                continue
            items.append({"id": m.id, "at": m.date.timestamp(), "kind": kind, "code": code, "text": text[:240]})
        result = {"now": time.time(), "items": items[:KEEP]}
        _cache[aid] = (time.monotonic(), client, result)
        return result


def forget(aid):
    """Call when an account is deleted (optional: the entries are tiny)."""
    _cache.pop(aid, None)
    _locks.pop(aid, None)
