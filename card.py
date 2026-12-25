"""The look of an archive message.

With Telegram Premium on the owner account it is a rich message: the picture and a real table.
Without Premium (Telegram refuses rich messages then) it is a framed caption with the same lines.
Both are read back through text_of / catcher_of / media_of, so the rest of the panel does not care
which style (old or new) a message has."""
import asyncio
import weakref

from telethon import errors, types, utils
from telethon.tl import functions

import parsing

TITLE = "✦ CHARACTER CARD ✦"
_premium = weakref.WeakKeyDictionary()      # client -> may it send rich messages
_index = {}                                 # archive chat -> [newest id read, {char_id: {message ids}}]

_ICONS = (("legendary", "🏵"), ("divine", "⚜️"), ("mystical", "💮"), ("supreme", "❓"),
          ("cataphract", "🛡"), ("crossverse", "🌀"))


def u16(text):
    return len(text.encode("utf-16-le")) // 2


def icon(rarity):
    plain = parsing.normalize(rarity)
    return next((mark for word, mark in _ICONS if word in plain), "💠")


def lines_of(info):
    """info: name, char_id, rarity, anime, catcher, gifted (name of the new owner or None).
    -> [(label, value, who)] ; who is 'catcher' / 'gifted' for the rows that link to a profile."""
    rows = [("🫧 Name", info["name"] or "?", None)]
    if info["char_id"]:
        rows.append(("🆔 ID", str(info["char_id"]), "id"))
    rows.append((icon(info["rarity"]) + " Rarity", info["rarity"] or "?", None))
    if info["anime"]:
        rows.append(("🏖️ Anime", info["anime"], None))
    rows.append(("👤 Caught by", info["catcher"] or "Unknown", "catcher"))
    if info.get("gifted") is not None:
        rows.append(("🎁 Gifted to", info["gifted"] or "?", "gifted"))
    status = info.get("status") or ("SOLD" if info.get("gifted") is not None else "CATCHED")
    rows.append(({"GIFTED": "🟩", "SOLD": "🟥", "NOT FOUND": "⛔"}.get(status, "🟦") + " Status", status, None))
    return rows


def build_caption(info, catcher=None, gifted=None):
    """The framed caption. catcher / gifted: input users for the profile links. -> (text, entities)."""
    text, entities = "", []
    users = {"catcher": catcher, "gifted": gifted}

    users = {k: utils.get_input_user(u) if u else None for k, u in users.items()}

    def add(piece, make=None):
        nonlocal text
        if make and piece:
            entities.append(make(u16(text), u16(piece)))
        text += piece

    add(TITLE, types.MessageEntityBold)
    rows = lines_of(info)
    for n, (label, value, who) in enumerate(rows):
        add("\n" + ("┗ " if n == len(rows) - 1 else "┣ ") + label + ": ")
        if who == "id":
            add(value, types.MessageEntityCode)
        elif who and users.get(who):
            add(value, lambda o, l, u=users[who]: types.InputMessageEntityMentionName(o, l, u))
        else:
            add(value, types.MessageEntityBold if label.endswith("Name") else None)
    return text, entities


def input_media(media):
    """The picture of a message as something that may be put into a new one, or None."""
    if isinstance(media, types.MessageMediaPhoto):
        media = media.photo
    if isinstance(media, types.MessageMediaDocument):
        media = media.document
    if isinstance(media, (types.InputPhoto, types.Photo)):
        return types.InputPhoto(media.id, media.access_hash, media.file_reference)
    if isinstance(media, (types.InputDocument, types.Document)):
        return types.InputDocument(media.id, media.access_hash, media.file_reference)
    return None


def build_rich(info, media, catcher=None, gifted=None):
    """-> InputRichMessage: the picture above a two-column table."""
    plain = types.TextPlain
    users = {"catcher": catcher, "gifted": gifted}
    linked = []

    def value_text(value, who):
        if who == "id":
            return types.TextFixed(plain(value))
        if who and isinstance(users.get(who), int):
            return types.TextUrl(plain(value), f"tg://user?id={users[who]}", 0)
        if who and users.get(who):
            user = utils.get_input_user(users[who])
            linked.append(user)
            return types.TextMentionName(plain(value), getattr(user, "user_id", 0))
        return plain(value)

    rows = [types.PageTableRow([types.PageTableCell(text=types.TextBold(plain(label))),
                                types.PageTableCell(text=value_text(value, who))])
            for label, value, who in lines_of(info)]
    blocks, photos, documents = [], [], []
    inp = input_media(media)
    empty = types.PageCaption(types.TextEmpty(), types.TextEmpty())
    if isinstance(inp, types.InputPhoto):
        blocks.append(types.PageBlockPhoto(inp.id, empty))
        photos.append(inp)
    elif isinstance(inp, types.InputDocument):
        blocks.append(types.PageBlockVideo(inp.id, empty, autoplay=True, loop=True))
        documents.append(inp)
    blocks.append(types.PageBlockTable(types.TextBold(plain(TITLE)), rows, bordered=True, striped=True))
    return types.InputRichMessage(blocks, photos=photos or None, documents=documents or None,
                                  users=linked or None)


# ---------- reading ----------
def _walk(node):
    """(plain text, first mentioned user id) of a rich text tree."""
    if node is None:
        return "", None
    if isinstance(node, types.TextPlain):
        return node.text, None
    parts = getattr(node, "texts", None)
    if parts is None:
        inner = getattr(node, "text", None)
        parts = [inner] if inner is not None else []
    text, user = "", None
    for part in parts:
        piece, found = _walk(part)
        text, user = text + piece, user or found
    if isinstance(node, types.TextMentionName):
        user = node.user_id
    elif isinstance(node, types.TextUrl) and node.url.startswith("tg://user?id="):
        user = int(node.url.split("=", 1)[1])
    return text, user


def _rows(message):
    rich = getattr(message, "rich_message", None)
    for block in getattr(rich, "blocks", None) or []:
        if isinstance(block, types.PageBlockTable):
            for row in block.rows:
                cells = [_walk(c.text) for c in row.cells]
                if len(cells) == 2:
                    yield cells[0][0], cells[1][0], cells[1][1]


def text_of(message):
    """The message as 'Label: value' lines, whatever its style."""
    lines = [f"{label}: {value}" for label, value, _ in _rows(message)]
    return "\n".join(lines) if lines else (message.raw_text or "")


def mentions_of(message):
    """-> {'catcher': user id or None, 'gifted': user id or None}."""
    out = {"catcher": None, "gifted": None}
    rows = list(_rows(message))
    if rows:
        for label, _, user in rows:
            plain = parsing.normalize(label)
            if "caught by" in plain:
                out["catcher"] = user
            elif "gifted to" in plain:
                out["gifted"] = user
        return out
    raw = (message.raw_text or "").encode("utf-16-le")
    mark = parsing.normalize(message.raw_text or "").find("gifted to")
    for e in message.entities or []:
        if isinstance(e, types.MessageEntityMentionName):
            before = parsing.normalize(raw[:e.offset * 2].decode("utf-16-le", "ignore"))
            out["gifted" if mark >= 0 and "gifted to" in before else "catcher"] = e.user_id
    return out


def info_of(message):
    text = text_of(message)
    info = parsing.parse_details(text)
    info["catcher"], info["gifted"], info["status"] = "", None, None
    for line in text.splitlines():
        plain = parsing.normalize(line)
        if ":" not in line:
            continue
        if "caught by:" in plain:
            info["catcher"] = line.split(":", 1)[1].strip()
        elif "gifted to:" in plain:
            info["gifted"] = line.split(":", 1)[1].strip()
        elif "status:" in plain and "catched" not in plain:     # CATCHED = still held: no mark to read
            info["status"] = "NOT FOUND" if "not found" in plain else "GIFTED" if "gifted" in plain else "SOLD"
    if info["status"] is None and info["gifted"] is not None:
        info["status"] = "SOLD"
    return info


def media_of(message):
    """The Photo / Document of a message, also when it sits inside a rich message."""
    media = message.photo or message.document
    if media is not None:
        return media
    rich = getattr(message, "rich_message", None)
    found = (getattr(rich, "photos", None) or []) + (getattr(rich, "documents", None) or [])
    return found[0] if found else None


async def find(client, target, char_id):
    """The archive messages of one character, newest first. Telegram's search is asked first; it may
    not look inside tables, so the whole archive is also indexed (once, then only what is new)."""
    char_id, done = str(char_id), set()
    chat = utils.get_peer_id(target)
    known = sorted(_index.get(chat, (0, {}))[1].get(char_id, ()), reverse=True)
    if known:       # already indexed: read straight by id, no search and no scan
        for msg in await client.get_messages(target, ids=known):
            if msg is not None and info_of(msg)["char_id"] == char_id:
                done.add(msg.id)
                yield msg
    async for msg in client.iter_messages(target, search=char_id, limit=200):
        if msg.id not in done and info_of(msg)["char_id"] == char_id:
            done.add(msg.id)
            yield msg
    entry = _index.setdefault(chat, [0, {}, asyncio.Lock()])
    async with entry[2]:            # one reader at a time; the others then only read what is new
        newest = entry[0]
        async for msg in client.iter_messages(target, min_id=newest, wait_time=0):
            newest = max(newest, msg.id)
            cid = info_of(msg)["char_id"]
            if cid:
                entry[1].setdefault(cid, set()).add(msg.id)
        entry[0] = newest
    ids = sorted(entry[1].get(char_id, set()) - done, reverse=True)
    if ids:
        for msg in await client.get_messages(target, ids=ids):
            if msg is not None and info_of(msg)["char_id"] == char_id:
                yield msg


# ---------- writing ----------
async def premium(client):
    if client not in _premium:
        _premium[client] = bool(getattr(await client.get_me(), "premium", False))
    return _premium[client]


def _refused(error):
    return "RICH_MESSAGE" in (str(getattr(error, "message", "")) + str(error)).upper()


async def real_user(client, user):
    """The owner's own profile comes as 'self'; a mention in a table needs its real id."""
    if not isinstance(user, (types.InputPeerSelf, types.InputUserSelf)):
        return user
    me = await client.get_me()
    return types.InputUser(me.id, me.access_hash)


async def post(client, target, info, media, catcher=None):
    """Send a new archive message."""
    catcher = await real_user(client, catcher)
    if await premium(client):
        try:
            return await client(functions.messages.SendMessageRequest(
                peer=target, message="", rich_message=build_rich(info, media, catcher)))
        except errors.FloodWaitError:
            raise
        except errors.RPCError as e:
            if _refused(e):
                _premium[client] = False
    text, entities = build_caption(info, catcher)
    if media is not None:
        return await client.send_file(target, media, caption=text, formatting_entities=entities)
    return await client.send_message(target, text, formatting_entities=entities)


async def rewrite(client, target, message, info, catcher=None, gifted=None):
    """Edit an archive message into the current style. -> 'table' | 'caption'."""
    catcher, gifted = await real_user(client, catcher), await real_user(client, gifted)
    was_rich = getattr(message, "rich_message", None) is not None
    if was_rich or await premium(client):
        try:
            await client(functions.messages.EditMessageRequest(
                peer=target, id=message.id, rich_message=build_rich(info, media_of(message), catcher, gifted)))
            return "table"
        except (errors.FloodWaitError, errors.MessageNotModifiedError):
            raise
        except errors.RPCError as e:
            if was_rich:
                raise
            if _refused(e):
                _premium[client] = False
    text, entities = build_caption(info, catcher, gifted)
    await client.edit_message(target, message.id, text, formatting_entities=entities)
    return "caption"
