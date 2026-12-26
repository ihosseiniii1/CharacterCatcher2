"""Forced-join messages of the helper bot, and resolving / joining chat links."""
import re

from telethon import errors, functions, types, utils

from parsing import normalize

MAX_TARGETS = 6     # upper limit of chats one message may ask for
_LINK = re.compile(r"(?:t\.me|telegram\.me)/(\+[\w-]+|joinchat/[\w-]+|[A-Za-z]\w{3,31})")
_NEEDS_JOIN = ("must join", "need to join", "have to join", "please join", "you should join",
               "join first",
               "join required",      # ad step: "Join first, then try again" + a link button
               "sponsor channel",    # game gate: "JOIN THE SPONSOR CHANNEL TO USE GIFT/TRADE!"
               "to use gift")
_MENTION = re.compile(r"(?<![\w/])@([A-Za-z]\w{3,31})")


def parse_ref(raw):
    """-> ('invite', hash) | ('user', username) | ('id', int) | None"""
    raw = raw.strip()
    if re.fullmatch(r"-?\d{5,20}", raw):
        return "id", int(raw)
    m = _LINK.search(raw)
    token = m.group(1) if m else raw.lstrip("@")
    if m and token.startswith(("+", "joinchat/")):
        return "invite", token.split("/")[-1].lstrip("+")
    if re.fullmatch(r"[A-Za-z]\w{3,31}", token):
        return "user", token.lower()
    return None


_BOT_START = re.compile(r"(?:t\.me|telegram\.me)/([A-Za-z]\w{1,28}bot)/?\?(?:\S*&)?start=([\w-]{1,64})", re.I)


def is_join_prompt(text):
    plain = normalize(text)     # also understands the stylised (small-caps) letters
    return any(k in plain for k in _NEEDS_JOIN)


def is_ad_step(text):
    """The short-lived ad variant; its links often expire."""
    return "join first" in normalize(text)


def required_joins(text, urls=(), ignore=()):
    """Chats demanded by a 'you must join' message; empty for any other message."""
    if not is_join_prompt(text):
        return []
    skip = {x.lower() for x in ignore} | {"share", "addstickers"}
    found = []
    candidates = ([m.group(0) for m in _LINK.finditer(text)]
                  + ["@" + m.group(1) for m in _MENTION.finditer(text)]
                  + [u for u in urls if u and _LINK.search(u)])
    for raw in candidates:
        bot = _BOT_START.search(raw)      # an ad that is a bot: pressing it means /start <code>
        ref = ("bot", bot.group(1).lower(), bot.group(2)) if bot else parse_ref(raw)
        if ref and not (ref[0] in ("user", "bot") and ref[1] in skip) and ref not in found:
            found.append(ref)
    return found[:MAX_TARGETS]


def button_texts(message):
    return [(getattr(b, "text", "") or "") for row in (getattr(message, "buttons", None) or []) for b in row]


def is_language_menu(message):
    buttons = " ".join(button_texts(message)).casefold()
    return "english" in buttons and ("select your language" in (message.raw_text or "").casefold()
                                     or "فارسی" in buttons)


def button_urls(message):
    return [getattr(b, "url", None) for row in (getattr(message, "buttons", None) or []) for b in row]


def check_result(result):
    """Newer Telegram layers wrap join results; the WebView variant means NOT joined."""
    if "WebView" in type(result).__name__:
        raise RuntimeError("Joining needs confirmation in a WebView; join manually")


async def invite_peer_id(client, invite_hash, result=None):
    # Old layers: result.chats. New layers: result.updates.chats, which may be absent.
    chats = getattr(getattr(result, "updates", result), "chats", None)
    if chats:
        return utils.get_peer_id(chats[0])
    info = await client(functions.messages.CheckChatInviteRequest(invite_hash))
    chat = getattr(info, "chat", None)
    return utils.get_peer_id(chat) if chat else None


async def join(client, ref):
    """Join a channel or group and return its marked peer id."""
    kind, value = ref[0], ref[1]
    if kind == "bot":
        entity = await client.get_entity(value)
        await client(functions.messages.StartBotRequest(bot=entity, peer=entity, start_param=ref[2]))
        return utils.get_peer_id(entity)
    if kind == "invite":
        try:
            result = await client(functions.messages.ImportChatInviteRequest(value))
        except errors.UserAlreadyParticipantError:
            result = None
        check_result(result)
        return await invite_peer_id(client, value, result)
    entity = await client.get_entity(value)
    if not isinstance(entity, types.Channel):
        return None     # a person or bot: nothing to join
    try:
        check_result(await client(functions.channels.JoinChannelRequest(entity)))
    except errors.UserAlreadyParticipantError:
        pass
    return utils.get_peer_id(entity)


async def lookup(client, ref):
    """Marked peer id of a reference without joining. None = not a member of that invite."""
    kind, value = ref[0], ref[1]
    if kind == "id":
        return value
    if kind == "invite":
        info = await client(functions.messages.CheckChatInviteRequest(value))
        chat = getattr(info, "chat", None)
        # ChatInvitePeek also carries a chat; keeping it is the safe choice.
        return utils.get_peer_id(chat) if chat else None
    return utils.get_peer_id(await client.get_entity(value))
