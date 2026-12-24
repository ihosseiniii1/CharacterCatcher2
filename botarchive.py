"""A second archive, written by the panel's own bot with tables (bots need no Premium for that).

The archive group of the panel stays the source: the owner keeps saving every catch there, so nothing
is lost while (or after) the copying. The bot posts it all into a new group "ARCHIVE", oldest first,
then keeps following: new catches are posted, and a change in the source (gifted / SOLD) is edited
into the bot's copy. What was copied is remembered, so a restart goes on where it stopped.

Members of the new group: the owner, the panel bot and MEMBER. Nobody else is added."""
import asyncio
import hashlib
import io
import json
import time

from telethon import errors, types, utils
from telethon.tl import functions

import archive
import card
import parsing

TITLE = "ARCHIVE"
MEMBER = 338266658
PAUSE = 3.5             # a group takes about 20 messages per minute
POLL = 20               # new catches are looked for this often
FULL_EVERY = 900        # the whole source is compared this often (edits made meanwhile)
TRIES = 5               # a message that fails this often is passed over until the next full comparison


def on(engine):
    return engine.db.settings().get("bot_archive_on") == "1"


def table(engine):
    engine.db.run("CREATE TABLE IF NOT EXISTS botcopy(src INTEGER, dst INTEGER, src_id INTEGER, "
                  "dst_id INTEGER, sig TEXT, PRIMARY KEY(src, dst, src_id))")


# ---------- the group ----------
def saved_group(engine):
    """-> the owner's input peer of the group made earlier, or None."""
    raw = engine.db.settings().get("bot_archive", "")
    if not raw:
        return None
    cid, access = raw.split(":")
    return types.InputPeerChannel(int(cid), int(access))


async def invite(owner, group, user):
    """-> True when the user is in the group."""
    try:
        result = await owner(functions.channels.InviteToChannelRequest(utils.get_input_channel(group), [user]))
    except errors.UserAlreadyParticipantError:
        return True
    return not getattr(result, "missing_invitees", None)


async def add_member(engine, owner, group):
    row = engine.db.rows("SELECT id,username FROM accounts WHERE tg_id=?", (MEMBER,))
    try:
        try:
            user = await owner.get_input_entity(MEMBER)
        except ValueError:
            if not row or not row[0]["username"]:
                raise
            user = await owner.get_input_entity(row[0]["username"])
        if await invite(owner, group, user):
            return True
    except errors.FloodWaitError:
        raise
    except (ValueError, errors.RPCError) as e:
        engine.log(f"🗂 {MEMBER} could not be added directly ({type(e).__name__})")
    link = (await owner(functions.messages.ExportChatInviteRequest(group))).link
    client = engine.clients.get(row[0]["id"]) if row else None
    if client is not None:
        try:
            await client(functions.messages.ImportChatInviteRequest(link.rsplit("/", 1)[-1].lstrip("+")))
            return True
        except errors.UserAlreadyParticipantError:
            return True
        except errors.RPCError as e:
            engine.log(f"🗂 {MEMBER} could not join ({type(e).__name__})")
    engine.log(f"🗂 Send this link to {MEMBER} yourself: {link}")
    return False


async def ensure_group(engine, owner):
    """Make the group once, with the bot and MEMBER in it. -> (owner's peer, bot's peer)."""
    group = saved_group(engine)
    if group is None:
        made = await owner(functions.channels.CreateChannelRequest(title=TITLE, about="Bot archive", megagroup=True))
        chat = made.chats[0]
        group = types.InputPeerChannel(chat.id, chat.access_hash)
        engine.db.set("bot_archive", f"{chat.id}:{chat.access_hash}")      # saved first: never made twice
        engine.db.set("bot_archive_ready", "")
        engine.log(f"🗂 New group {TITLE} created")
    me = await engine.bot.get_me()
    if engine.db.settings().get("bot_archive_ready") != "1":
        if not await invite(owner, group, await owner.get_input_entity(me.username)):
            raise ValueError("The panel bot could not be added to the new archive group")
        await add_member(engine, owner, group)
        engine.db.set("bot_archive_ready", "1")
    # A bot may address a channel it is in with an empty access hash to learn the real one.
    found = await engine.bot(functions.channels.GetChannelsRequest([types.InputChannel(group.channel_id, 0)]))
    return group, types.InputPeerChannel(group.channel_id, found.chats[0].access_hash)


# ---------- one message ----------
def record_of(message):
    """-> (info, mentions, signature), or None for a message that is no character."""
    info = card.info_of(message)
    if "caught by" not in parsing.normalize(card.text_of(message)):
        return None
    who = card.mentions_of(message)
    sig = hashlib.sha1(json.dumps([info, who], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return info, who, sig


async def carry_media(engine, owner, peer, message):
    """The picture, moved over to the bot (it cannot use the owner's file). -> Photo / Document / None."""
    media = card.media_of(message)
    if media is None:
        return None
    data = await owner.download_media(media, file=bytes)
    if not data:
        raise ValueError("the picture could not be downloaded")
    if isinstance(media, types.Photo):
        file = await engine.bot.upload_file(io.BytesIO(data), file_name="card.jpg")
        up = types.InputMediaUploadedPhoto(file)
        return (await engine.bot(functions.messages.UploadMediaRequest(peer=peer, media=up))).photo
    mime = media.mime_type or "application/octet-stream"
    file = await engine.bot.upload_file(io.BytesIO(data), file_name="card." + mime.split("/")[-1])
    up = types.InputMediaUploadedDocument(file, mime, media.attributes)
    return (await engine.bot(functions.messages.UploadMediaRequest(peer=peer, media=up))).document


def rich_of(info, who, media):
    return card.build_rich(info, media, who["catcher"], who["gifted"])


async def post(engine, owner, peer, src, message, info, who):
    """Send one card as the bot. -> id of the new message. The random id is derived from the source
    message, so a repeat after a crash is refused by Telegram and not posted twice."""
    media = await carry_media(engine, owner, peer, message)
    seed = hashlib.sha1(f"{src}:{peer.channel_id}:{message.id}".encode()).digest()
    random_id = int.from_bytes(seed[:8], "big", signed=True)
    try:
        result = await engine.bot(functions.messages.SendMessageRequest(
            peer=peer, message="", random_id=random_id, rich_message=rich_of(info, who, media)))
    except errors.RandomIdDuplicateError:
        return 0
    return next((u.id for u in getattr(result, "updates", [])
                 if isinstance(u, types.UpdateMessageID)), getattr(result, "id", 0))


async def change(engine, owner, peer, dst_id, message, info, who):
    media = await carry_media(engine, owner, peer, message)
    try:
        await engine.bot(functions.messages.EditMessageRequest(
            peer=peer, id=dst_id, rich_message=rich_of(info, who, media)))
    except errors.MessageNotModifiedError:
        pass


async def copy_one(engine, owner, peer, src, message, done):
    """Post or update one source message. -> True when the source is in step afterwards."""
    found = record_of(message)
    if found is None:
        return True
    info, who, sig = found
    old = done.get(message.id)
    if old and old[1] == sig:
        return True
    stats = engine.botarchive_stats
    while True:
        try:
            if old is None:
                dst_id = await post(engine, owner, peer, src, message, info, who)
                stats["sent"] = stats.get("sent", 0) + 1
            else:
                dst_id = old[0]
                if dst_id:
                    await change(engine, owner, peer, dst_id, message, info, who)
                    stats["edited"] = stats.get("edited", 0) + 1
            break
        except errors.FloodWaitError as e:
            stats["state"] = f"Waiting {e.seconds}s"
            await asyncio.sleep(e.seconds + 1)
            if not on(engine):
                return False
            stats["state"] = "Copying"
    engine.db.run("INSERT OR REPLACE INTO botcopy VALUES(?,?,?,?,?)", (src, peer.channel_id, message.id, dst_id, sig))
    done[message.id] = (dst_id, sig)
    await asyncio.sleep(PAUSE)
    return True


# ---------- the loop ----------
async def sync(engine, full):
    """One pass: everything (full) or only what is newer than the newest copy. Oldest first."""
    stats = engine.botarchive_stats
    raw = engine.db.settings()["archive_group"].strip()
    if not raw:
        raise ValueError("No archive group is set")
    _, owner = engine.owner()
    source = await archive.resolve_target(owner, raw)
    group, peer = await ensure_group(engine, owner)
    src = utils.get_peer_id(source)
    if src == utils.get_peer_id(group):
        raise ValueError("The panel's archive setting must stay on the old archive group")
    done = {r["src_id"]: (r["dst_id"], r["sig"]) for r in engine.db.rows(
        "SELECT src_id,dst_id,sig FROM botcopy WHERE src=? AND dst=?", (src, peer.channel_id))}
    dirty, engine.copy_dirty = engine.copy_dirty, set()
    if dirty and not full:
        for message in await owner.get_messages(source, ids=sorted(dirty)):
            if message is not None and message.id in done:
                await copy_one(engine, owner, peer, src, message, done)
    stats["state"] = "Copying"
    start = 0 if full else max(done, default=0)
    async for message in owner.iter_messages(source, reverse=True, min_id=start, wait_time=1):
        if not on(engine):
            return
        try:
            if not await copy_one(engine, owner, peer, src, message, done):
                return
        except asyncio.CancelledError:
            raise
        except Exception as e:
            if "RICH_MESSAGE" in str(e).upper():
                raise
            fails = engine.copy_fails[message.id] = engine.copy_fails.get(message.id, 0) + 1
            engine.log(f"🗂 Message {message.id} not copied ({type(e).__name__}: {e}); try {fails}")
            if fails < TRIES:
                return      # the order is kept: the same message is tried again first
            stats["failed"] = stats.get("failed", 0) + 1
    stats["state"] = "Active"


async def loop(engine):
    table(engine)
    last_full = 0.0
    while True:
        try:
            await asyncio.wait_for(engine.copy_now.wait(), POLL)
        except asyncio.TimeoutError:
            pass
        engine.copy_now.clear()
        if not on(engine) or engine.bot is None or not engine.owner_online():
            continue
        full = time.monotonic() - last_full > FULL_EVERY or not last_full
        try:
            await sync(engine, full)
            if full and engine.botarchive_stats.get("state") == "Active":
                last_full = time.monotonic()
        except asyncio.CancelledError:
            raise
        except errors.FloodWaitError as e:
            engine.botarchive_stats["state"] = f"Waiting {e.seconds}s"
            await asyncio.sleep(e.seconds + 1)
        except Exception as e:
            engine.botarchive_stats["state"] = f"Error: {e}"[:160]
            engine.log(f"🗂 Bot archive: {type(e).__name__}: {e}")
            await asyncio.sleep(60)
