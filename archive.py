"""Archive of caught characters: the photo plus a caption (name, ID, rarity, anime, catcher)
is sent to a separate group. Old messages of the game group are sent once; new ones follow live."""
import asyncio
import re
import time
import weakref

from telethon import errors, types, utils
from telethon.tl import functions

import card
import joins
import parsing

PAUSE = 0.2         # seconds between two archive messages; a FloodWait is waited out
MAX_WAIT = 300      # a longer FloodWait stops the archive until it is restarted


def _errors(*names):
    return tuple(getattr(errors, n) for n in names if hasattr(errors, n))


# Errors that will not go away by retrying: the archive stops and says why.
STOP = _errors("ChatWriteForbiddenError", "UserBannedInChannelError", "ChannelPrivateError",
               "ChatAdminRequiredError", "ChatSendMediaForbiddenError", "ChatSendPhotosForbiddenError",
               "UsernameNotOccupiedError", "UsernameInvalidError", "InviteHashExpiredError",
               "InviteHashInvalidError", "InviteRequestSentError")


def u16(text):
    """Telegram entity offsets are counted in UTF-16 code units."""
    return len(text.encode("utf-16-le")) // 2


async def has_cards(client, target):
    """True when the archive group already holds character cards (a pre-existing archive)."""
    try:
        async for m in client.iter_messages(target, limit=20, wait_time=0):
            if "caught by" in parsing.normalize(card.text_of(m)):
                return True
    except Exception:
        pass
    return False


def greeted_name(text):
    """The name the game greets: '🪷 Mahdi, you got a new character!' -> 'Mahdi'."""
    for line in (text or "").splitlines():
        if "you got a new character" in parsing.normalize(line) and "," in line:
            return re.sub(r"^[\W_]+", "", line.rsplit(",", 1)[0]).strip()
    return ""


_targets = weakref.WeakKeyDictionary()      # client -> {archive setting: input peer}


async def resolve_target(client, raw):
    """The archive group as an input peer. An invite link is only *checked* first: a member gets the group
    straight from that, and joining (which Telegram rate-limits hard) happens only for a non-member.
    The answer is remembered for as long as the client lives."""
    known = _targets.get(client, {}).get(raw)
    if known is not None:
        return known
    ref = joins.parse_ref(raw)
    if not ref:
        raise ValueError("Invalid archive group ID")
    peer = None
    if ref[0] == "id":
        peer = await client.get_input_entity(ref[1])
    elif ref[0] == "invite":
        info = await client(functions.messages.CheckChatInviteRequest(ref[1]))
        if isinstance(info, types.ChatInviteAlready):
            peer = utils.get_input_peer(info.chat)
    if peer is None:
        peer_id = await joins.join(client, ref)
        if not peer_id:
            raise ValueError("The archive ID is not a group or channel")
        peer = await client.get_input_entity(peer_id)
    _targets.setdefault(client, {})[raw] = peer
    return peer


async def find_source(engine, client, group, message):
    """-> (photo or file, user id of the catcher).
    The success message may carry the picture itself; otherwise the picture is on the spawn, which
    is reached through our /catch command: success -> command (sent by the catcher) -> spawn."""
    media = message.photo or message.document
    catcher, current = None, message
    for _ in range(2):
        if not current.reply_to_msg_id:
            break
        parent = await client.get_messages(group, ids=current.reply_to_msg_id)
        if not parent:
            break
        if catcher is None and parent.sender_id not in (None, engine.game_id):
            catcher = parent.sender_id
        if media is None:
            media = parent.photo or parent.document
        if media is not None and catcher is not None:
            break
        current = parent
    return media, catcher


def guess_catcher(engine, text):
    """No reply chain: the account whose (unique) first name the game greeted."""
    hits = [aid for aid, first in engine.first_names.items() if first and parsing.names_account(text, first)]
    acc = engine.db.account(hits[0]) if len(hits) == 1 else None
    return acc["tg_id"] if acc else None


async def send_item(engine, client, target, group, message):
    details = parsing.parse_details(message.raw_text)
    media, catcher = await find_source(engine, client, group, message)
    if catcher is None:
        catcher = guess_catcher(engine, message.raw_text)
    name = greeted_name(message.raw_text)
    if catcher is not None and not name:
        row = engine.db.rows("SELECT name FROM accounts WHERE tg_id=?", (catcher,))
        name = row[0]["name"] if row else ""
    name = name or "Unknown"
    user = None
    if catcher is not None:
        try:
            user = await client.get_input_entity(catcher)
        except Exception:
            user = None     # profile not known to the owner: the name is sent without a link

    info = dict(details, catcher=name)
    import botarchive       # here, not at the top: botarchive imports this module
    if botarchive.owns(engine, target):
        await botarchive.post_new(engine, client, target, info, media, catcher if user else None)
        return
    try:
        await card.post(client, target, info, media, user)
    except STOP + (errors.FloodWaitError,):
        raise
    except errors.RPCError:
        if user is None:
            raise
        await card.post(client, target, info, media)    # Telegram refused the link: without it


async def deliver(engine, client, target, group, src, dst, message, seen):
    """Send one success message. True when it is archived, False when it failed (logged)."""
    stats = engine.archive_stats
    for attempt in range(1, 7):
        try:
            await send_item(engine, client, target, group, message)
            break
        except errors.FloodWaitError as e:
            if e.seconds > MAX_WAIT or attempt == 6:
                raise
            before = stats.get("state")
            stats["state"] = f"Waiting {e.seconds}s"
            await asyncio.sleep(e.seconds + 1)
            stats["state"] = before
        except STOP:
            raise
        except Exception as e:
            stats["failed"] = stats.get("failed", 0) + 1
            engine.log(f"Archive message {message.id}: {type(e).__name__}: {e}")
            return False
    engine.db.run("INSERT OR IGNORE INTO archive VALUES(?,?,?,?)", (src, dst, message.id, time.time()))
    seen.add(message.id)
    stats["sent"] = stats.get("sent", 0) + 1
    await asyncio.sleep(PAUSE)
    return True


async def run(engine):
    """Old messages first (resumable), then everything that arrives. One message at a time."""
    stats = engine.archive_stats
    stats.clear()
    stats.update(state="Preparing", sent=0, failed=0, queued=0)
    try:
        owner, client = engine.owner()
        group = engine.peers.get(owner["id"])
        src = utils.get_peer_id(group)
        target = await resolve_target(client, engine.db.settings()["archive_group"])
        dst = utils.get_peer_id(target)
        if dst == src:
            raise ValueError("The archive group must not be the game group")
        seen = {r["msg_id"] for r in engine.db.rows(
            "SELECT msg_id FROM archive WHERE src=? AND dst=?", (src, dst))}
        key = f"archive_cursor:{src}:{dst}"

        stats["state"] = "Sending earlier photos"
        cursor = int(engine.db.settings().get(key) or 0)
        if not cursor and not seen:
            # The panel has no memory of this archive group (e.g. it was moved to a new server,
            # or the database was lost). When the group already holds characters, they ARE the old
            # catches: they are recognized and kept, instead of sending the whole game history all
            # over again. A brand-new empty archive still receives the earlier photos below.
            if await has_cards(client, target):
                async for m in client.iter_messages(group, limit=1):
                    cursor = m.id
                    engine.db.set(key, cursor)
                    engine.log("Archive: the old characters are already in this archive; "
                               "from now on only new catches are sent")
                    break
        frozen, count, top = False, 0, cursor     # the cursor never moves past a message that failed
        async for message in client.iter_messages(group, from_user=engine.game_id, reverse=True,
                                                  min_id=cursor):
            if message.id not in seen and parsing.is_success(message.raw_text or ""):
                if not await deliver(engine, client, target, group, src, dst, message, seen):
                    frozen = True
            count += 1
            if not frozen:
                top = message.id
                if count % 20 == 0:
                    engine.db.set(key, top)
        if not frozen and count:
            engine.db.set(key, top)
        engine.log(f"Archive: earlier photos sent ({stats['sent']} items)")

        stats["state"] = "Active"
        while True:
            message = await engine.archive_queue.get()
            stats["queued"] = engine.archive_queue.qsize()
            if message.id not in seen:
                engine.archive_busy = True
                try:
                    done = await deliver(engine, client, target, group, src, dst, message, seen)
                finally:
                    engine.archive_busy = False
                if not done:
                    frozen = True
                elif not frozen and message.id > top:
                    top = message.id        # the live phase moves the cursor too: a restart does not rescan
                    engine.db.set(key, top)
    except asyncio.CancelledError:
        raise
    except errors.FloodWaitError as e:
        stats["state"] = f"Stopped: FloodWait {e.seconds}s"
        engine.log(f"Archive stopped (FloodWait {e.seconds}s); saving the settings or pressing Start again resumes it")
    except Exception as e:
        stats["state"] = f"Stopped: {type(e).__name__}"
        engine.log(f"Archive stopped: {type(e).__name__}: {e}")
