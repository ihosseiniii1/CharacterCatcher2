"""A second archive, written by the panel's own bot with tables (bots need no Premium for that).

With "move" on (bot_archive_move), once every character is verified in the new group, the panel's archive
setting is replaced by the new group's link, the old group is deleted, and from then on the bot writes and
edits the archive itself. Until that moment the old group stays the source, so nothing is lost. The bot posts it all into a new group "ARCHIVE", oldest first,
then keeps following: new catches are posted, and a change in the source (gifted / SOLD) is edited
into the bot's copy. What was copied is remembered, so a restart goes on where it stopped.

Members of the new group: the owner, the panel bot and MEMBER. Nobody else is added."""
import asyncio
import collections
import hashlib
import io
import json
import os
import time

from telethon import errors, types, utils
from telethon.tl import functions

import archive
import card
import host
import pacer
import parsing

TITLE = "ARCHIVE"
MEMBER = 338266658
AHEAD = 12              # pictures carried to the bot ahead of their turn
BACKUP = os.path.join(host.DATA_DIR, "old_archive_backup.jsonl")
POLL = 5                # new catches are looked for this often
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


def owns(engine, target):
    """Is this archive the group the panel bot writes to?"""
    group = saved_group(engine)
    return bool(group and engine.bot and getattr(target, "channel_id", None) == group.channel_id)


async def bot_peer(engine):
    group = saved_group(engine)
    known = getattr(engine, "bot_peer_known", None)
    if known and known[0] is engine.bot and known[1] == group.channel_id:
        return known[2]
    # A bot may address a channel it is in with an empty access hash to learn the real one.
    found = await engine.bot(functions.channels.GetChannelsRequest([types.InputChannel(group.channel_id, 0)]))
    peer = types.InputPeerChannel(group.channel_id, found.chats[0].access_hash)
    engine.bot_peer_known = (engine.bot, group.channel_id, peer)
    return peer


async def post_new(engine, owner, target, info, media, catcher_id):
    """A new catch, written straight into the bot's archive."""
    peer = await bot_peer(engine)
    moved = await carry_media(engine, owner, peer, media)
    await engine.bot(functions.messages.SendMessageRequest(
        peer=peer, message="", rich_message=card.build_rich(info, moved, catcher_id)))


async def invite(owner, group, user):
    """-> True when the user is in the group."""
    try:
        result = await owner(functions.channels.InviteToChannelRequest(utils.get_input_channel(group), [user]))
    except errors.UserAlreadyParticipantError:
        return True
    # Newer Telegram layers answer with messages.InvitedUsers and put the failures in `n`;
    # older ones carry them as `missing_invitees`. Without this check a refused invite would
    # be taken for a success and the bot would never really be in the group.
    missing = getattr(result, "n", None) or getattr(result, "missing_invitees", None)
    return not missing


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
    """Make the group once, with the bot and MEMBER in it. -> (owner's peer, bot's peer, made just now)."""
    group = saved_group(engine)
    fresh = group is None
    if fresh:
        made = await owner(functions.channels.CreateChannelRequest(title=TITLE, about="Bot archive", megagroup=True))
        chat = made.chats[0]
        group = types.InputPeerChannel(chat.id, chat.access_hash)
        engine.db.set("bot_archive", f"{chat.id}:{chat.access_hash}")      # saved first: never made twice
        engine.db.set("bot_archive_ready", "")
        engine.log(f"🗂 New group {TITLE} created")
    if engine.db.settings().get("bot_archive_ready") != "1":
        me = await engine.bot.get_me()
        if not await invite(owner, group, await owner.get_input_entity(me.username)):
            raise ValueError("The panel bot could not be added to the new archive group")
        await add_member(engine, owner, group)
        engine.db.set("bot_archive_ready", "1")
    try:
        peer = await bot_peer(engine)
    except (errors.ChannelPrivateError, errors.ChannelInvalidError):
        # The bot is not in the group any more (e.g. the ready flag survived a move to a new
        # server): the flag is cleared, so the next pass invites it again instead of failing
        # with the same error forever.
        if not fresh and engine.db.settings().get("bot_archive_ready") == "1":
            engine.db.set("bot_archive_ready", "")
        raise
    return group, peer, fresh


# ---------- one message ----------
def record_of(message):
    """-> (info, mentions, signature), or None for a message that is no character."""
    info = card.info_of(message)
    if "caught by" not in parsing.normalize(card.text_of(message)):
        return None
    who = card.mentions_of(message)
    sig = hashlib.sha1(json.dumps([info, who], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return info, who, sig


async def carry_media(engine, owner, peer, media):
    """The picture, moved over to the bot (it cannot use the owner's file). -> Photo / Document / None."""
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


async def post(engine, owner, peer, src, message, info, who, ready=None, salt=0):
    """Send one card as the bot. -> id of the new message, or 0 when Telegram refuses it as a
    duplicate: the same random id was sent before, so the copy exists but this panel's memory does
    not know it (a move to a new server, a crash between send and save). The caller recognizes the
    existing copy or, when it is really gone, posts once more with a new salt. The random id is
    derived from the source message, so a repeat after a crash is refused and not posted twice."""
    media = await (ready or carry_media(engine, owner, peer, card.media_of(message)))
    seed = hashlib.sha1(f"{src}:{peer.channel_id}:{message.id}:{salt}".encode()).digest()
    random_id = int.from_bytes(seed[:8], "big", signed=True)
    try:
        result = await engine.bot(functions.messages.SendMessageRequest(
            peer=peer, message="", random_id=random_id, rich_message=rich_of(info, who, media)))
    except errors.RandomIdDuplicateError:
        return 0
    return next((u.id for u in getattr(result, "updates", [])
                 if isinstance(u, types.UpdateMessageID)), getattr(result, "id", 0))


async def change(engine, owner, peer, dst_id, message, info, who, mine=None, src=None):
    # The copy already has the picture: it is used again, nothing is downloaded or uploaded.
    mine = mine or await engine.bot.get_messages(peer, ids=dst_id)
    if mine is None:
        # The copy was deleted by hand: a fresh one is posted instead of editing a dead id
        # (Telegram would refuse every edit with MESSAGE_ID_INVALID from now on).
        return await post(engine, owner, peer, src, message, info, who)
    media = card.media_of(mine)
    if media is None:
        media = await carry_media(engine, owner, peer, card.media_of(message))
    try:
        await engine.bot(functions.messages.EditMessageRequest(
            peer=peer, id=dst_id, rich_message=rich_of(info, who, media)))
    except errors.MessageNotModifiedError:
        pass
    return dst_id


# ---------- copies that are already in the group ----------
async def bot_pool(engine, peer):
    """The character cards the bot's group already holds: identity -> [(message id, sig), ...],
    oldest first. Used to recognize copies that this panel's memory (botcopy) no longer knows,
    e.g. after the panel was moved to a new server and the database was not brought over."""
    index = collections.defaultdict(collections.deque)
    async for m in engine.bot.iter_messages(peer, wait_time=0):
        found = record_of(m)
        if found is None:
            continue
        info, who, sig = found
        index[(info["char_id"] or info["name"], info["catcher"],
               card.media_of(m) is not None)].append((m.id, sig))
    for dq in index.values():
        dq.reverse()        # the read is newest first; the source is matched oldest first
    return index


class Pool:
    """Recognizes the copies that are already in the group, so the old characters are not
    posted all over again when the panel's memory was lost."""
    def __init__(self):
        self.wanted = False     # True = this pass has lost memory: look up before every post
        self.index = None       # None = not read yet, False = reading failed or nothing to read

    def take(self, key):
        """-> (message id, sig) of an unused existing copy with this identity, or None."""
        dq = (self.index or {}).get(key)
        return dq.popleft() if dq else None


async def find_copy(engine, peer, pool, info, message):
    """-> (dst id, the bot's message, sig) of an existing copy of this character, or None.
    The index is read once per pass, at the first lookup."""
    if pool.index is False:
        return None
    if pool.index is None:
        try:
            pool.index = await bot_pool(engine, peer)
        except Exception as e:
            engine.log(f"🗂 The copies already in the group could not be read ({type(e).__name__}: {e})")
            pool.index = False
            return None
    while True:
        got = pool.take((info["char_id"] or info["name"], info["catcher"],
                         card.media_of(message) is not None))
        if not got:
            return None
        dst_id, sig = got
        mine = await engine.bot.get_messages(peer, ids=dst_id)
        if mine is None:        # that copy was deleted by hand: the next one, or nothing
            continue
        return dst_id, mine, sig


async def copy_one(engine, owner, peer, src, message, done, ready=None, mine=None, pool=None):
    """Post or update one source message. -> True when the source is in step afterwards."""
    found = record_of(message)
    if found is None:
        return True
    info, who, sig = found
    old = done.get(message.id)
    if old and old[1] == sig:
        return True
    stats = engine.botarchive_stats
    dst_id = old[0] if old else None
    if old is None or not dst_id:
        # The memory has no usable entry for this message (nothing at all, or a refused 0):
        # a copy may still exist in the group from before. It is recognized here instead of
        # being posted again, and its real id is written to the memory.
        got = await find_copy(engine, peer, pool, info, message) if pool is not None and pool.wanted else None
        if got is not None:
            dst_id, mine, copy_sig = got
            stats["recognized"] = stats.get("recognized", 0) + 1
            if copy_sig == sig:      # the copy already shows what the source shows
                engine.db.run("INSERT OR REPLACE INTO botcopy VALUES(?,?,?,?,?)",
                              (src, peer.channel_id, message.id, dst_id, sig))
                done[message.id] = (dst_id, sig)
                return True
            old = (dst_id, copy_sig)     # the copy is older: it is brought in step below
    # Whatever reaches this point needs a write: a new post (no memory entry), an edit of the
    # copy the memory knows, or a poisoned 0 the pool could not resolve. A repeat post is
    # refused by Telegram as a duplicate while the copy still exists (its random id was used),
    # and the retry below posts a fresh one with a new salt when the copy is really gone —
    # skipping here would leave a poisoned row stuck at 0 for good.
    if old is None or dst_id or (old is not None and not old[0]):
        pc = pacer.of(engine)

        def waiting(seconds, fresh):
            stats["state"] = f"Waiting {seconds}s"
            if fresh:               # one log per flood, with the speed it stopped
                engine.log(f"🗂 FloodWait {seconds}s at {pc.speed()} writes/s; the archive waits it out "
                           "and then continues at full speed")

        async def send(salt=0):
            if not on(engine):
                return None
            stats["state"] = "Copying"
            return await post(engine, owner, peer, src, message, info, who, ready, salt)

        async def write():
            if not on(engine):
                return None
            stats["state"] = "Copying"
            if old is None:
                return await send()
            return await change(engine, owner, peer, dst_id, message, info, who, mine, src)

        # new posts keep their slot and distance; edits are not paced - Telegram's own
        # FloodWait is the only thing that slows them down
        result = await pc.run(write, on_wait=waiting, paced=old is not None)
        if result is None:
            return False
        if not result and pool is not None:
            # Telegram refused the post: a copy with this random id was sent before, but the
            # memory does not know it. The existing copy is recognized (and brought in step);
            # when it is really gone, a fresh random id posts a new one.
            pool.wanted = True
            got = await find_copy(engine, peer, pool, info, message)
            if got is not None:
                dst_id, mine, copy_sig = got
                stats["recognized"] = stats.get("recognized", 0) + 1
                if copy_sig != sig:
                    result = await pc.run(
                        lambda: change(engine, owner, peer, dst_id, message, info, who, mine, src),
                        paced=False)
                else:
                    result = dst_id
            elif pool.index is not False:
                result = await pc.run(lambda: send(1), on_wait=waiting, paced=True)
        dst_id = result or 0
        if dst_id:
            kind = "sent" if old is None else "edited"
            stats[kind] = stats.get(kind, 0) + 1
    engine.db.run("INSERT OR REPLACE INTO botcopy VALUES(?,?,?,?,?)", (src, peer.channel_id, message.id, dst_id, sig))
    done[message.id] = (dst_id, sig)
    return True


async def edit_many(engine, owner, peer, src, messages, done, pool=None):
    """Changes need no order, so they are written side by side. -> True when none has to be tried again."""
    changed = []
    for message in messages:
        found = record_of(message)
        if found and done[message.id][1] != found[2]:
            changed.append(message)
    if not changed:
        return True
    ids = [done[m.id][0] for m in changed if done[m.id][0]]
    mine = {m.id: m for m in (await engine.bot.get_messages(peer, ids=ids) if ids else []) if m}
    stats = engine.botarchive_stats

    async def one(message):
        try:
            return await copy_one(engine, owner, peer, src, message, done,
                                  mine=mine.get(done[message.id][0]), pool=pool)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            if "RICH_MESSAGE" in str(e).upper():
                raise
            fails = engine.copy_fails[message.id] = engine.copy_fails.get(message.id, 0) + 1
            engine.log(f"🗂 Message {message.id} not updated ({type(e).__name__}: {e}); try {fails}")
            if fails < TRIES:
                engine.copy_dirty.add(message.id)
                return False
            stats["failed"] = stats.get("failed", 0) + 1
            return True

    ok = True
    for i in range(0, len(changed), pacer.PARALLEL * 2):     # in small groups, so "stop" works quickly
        if not on(engine):
            return False
        results = await asyncio.gather(*(one(m) for m in changed[i:i + pacer.PARALLEL * 2]))
        ok = all(results) and ok
    return ok


# ---------- the loop ----------
async def sync(engine, full):
    """One pass: everything (full) or only what is newer than the newest copy. Oldest first."""
    stats = engine.botarchive_stats
    raw = engine.db.settings()["archive_group"].strip()
    if not raw:
        raise ValueError("No archive group is set")
    _, owner = engine.owner()
    source = await archive.resolve_target(owner, raw)
    group, peer, fresh = await ensure_group(engine, owner)
    src = utils.get_peer_id(source)
    if src == utils.get_peer_id(group):
        raise ValueError("The panel's archive setting must stay on the old archive group")
    done = {r["src_id"]: (r["dst_id"], r["sig"]) for r in engine.db.rows(
        "SELECT src_id,dst_id,sig FROM botcopy WHERE src=? AND dst=?", (src, peer.channel_id))}
    # A move to a new server (or a lost database) leaves the memory empty while the bot's group
    # still holds the copies from before: they are recognized instead of posted all over again.
    pool = Pool()
    pool.wanted = not fresh and (not done or any(not dst for dst, _ in done.values()))
    dirty, engine.copy_dirty = engine.copy_dirty, set()
    in_step = True
    if dirty and not full:
        found = await owner.get_messages(source, ids=sorted(dirty))
        in_step = await edit_many(engine, owner, peer, src, [m for m in found if m and m.id in done], done, pool)
    stats["state"] = "Copying"
    start = 0 if full else max(done, default=0)
    gate = asyncio.Semaphore(6)
    old = []            # already copied: compared and updated together

    async def fetch(message):
        async with gate:
            return await carry_media(engine, owner, peer, card.media_of(message))

    async def step(message, ready):
        """-> False when this message needs another try (at the end of this pass). A message is
        passed over only after TRIES failures, so ONE stubborn message never holds the rest back."""
        try:
            ok = await copy_one(engine, owner, peer, src, message, done, ready, pool=pool)
            if ok:
                engine.copy_fails.pop(message.id, None)     # it worked: the fail counter starts fresh
            return ok
        except asyncio.CancelledError:
            raise
        except Exception as e:
            fails = engine.copy_fails[message.id] = engine.copy_fails.get(message.id, 0) + 1
            engine.log(f"🗂 Message {message.id} not copied ({type(e).__name__}: {e}); try {fails}")
            if fails < TRIES:
                return False
            stats["failed"] = stats.get("failed", 0) + 1
            return True         # passed over for now: the pass goes on, the backup keeps the card

    queue = collections.deque()     # (message, picture being carried ahead or None): oldest first
    retry = collections.deque()     # what failed once: one more try before the pass ends
    try:
        async for message in owner.iter_messages(source, reverse=True, min_id=start, wait_time=0):
            if not on(engine):
                return
            if message.id in done:
                old.append(message)
                if len(old) >= 100:
                    in_step = await edit_many(engine, owner, peer, src, old, done, pool) and in_step
                    old = []
                continue
            new = record_of(message) is not None
            queue.append((message, asyncio.ensure_future(fetch(message)) if new else None))
            if len(queue) >= AHEAD:
                item = queue.popleft()
                if not await step(*item):
                    retry.append(item)
        while queue:
            item = queue.popleft()
            if not await step(*item):
                retry.append(item)
        while retry:                # the pass never abandons the rest: every failed card is tried again
            if not on(engine):
                return
            await step(*retry.popleft())
        in_step = await edit_many(engine, owner, peer, src, old, done, pool) and in_step
        if on(engine):
            stats["state"] = "Active" if in_step else "Retrying"
    finally:
        left = [task for _, task in queue if task]
        for task in left:
            task.cancel()
        await asyncio.gather(*left, return_exceptions=True)


# ---------- the move: the new group becomes THE archive ----------
async def contents(client, source):
    """-> (Counter of characters, their records for the backup)."""
    found, records = collections.Counter(), []
    async for message in client.iter_messages(source, wait_time=0):
        if record_of(message) is None:
            continue
        info = card.info_of(message)
        found[(info["char_id"] or info["name"], info["catcher"], card.media_of(message) is not None)] += 1
        records.append({"id": message.id, "text": card.text_of(message), "mentions": card.mentions_of(message)})
    return found, records


def point_to(engine, old, new, link):
    """The archive setting and the "already sent" memory move to the new group. From now on the
    new group IS the archive for good: every new catch goes there and nothing points at the old
    group any more — even a later bot-archive run builds a fresh group of its own."""
    engine.db.run("UPDATE OR IGNORE archive SET dst=? WHERE dst=?", (new, old))
    for key, value in engine.db.settings().items():
        if key.startswith("archive_cursor:") and key.endswith(f":{old}"):
            engine.db.set(f"{key.rsplit(':', 1)[0]}:{new}", value)
    engine.db.set("archive_group", link)
    engine.db.set("bot_archive_on", "0")
    engine.db.set("bot_archive_move", "")
    engine.db.set("bot_archive", "")
    engine.db.set("bot_archive_ready", "")


async def move(engine):
    """Verify the copy, replace the archive link, delete the old group. -> True when done."""
    jobs = (engine.gift_task, getattr(engine, "market_task", None))
    if any(t and not t.done() for t in jobs):
        return False
    stats = engine.botarchive_stats
    async with engine.mirror_lock:
        _, owner = engine.owner()
        source = await archive.resolve_target(owner, engine.db.settings()["archive_group"].strip())
        group = saved_group(engine)
        old, new = utils.get_peer_id(source), utils.get_peer_id(group)
        if old == new:
            engine.db.set("bot_archive_move", "")
            return True
        task = engine.archive_task      # no new catch may land in the old group from here on
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        try:
            stats["state"] = "Checking the copy"
            await sync(engine, False)
            have, records = await contents(owner, source)
            copied, _ = await contents(owner, group)
            missing = sum((have - copied).values())
            if missing:
                # A card that failed TRIES times cannot hold the switch hostage for ever: it is in
                # the text backup. The move goes on when every missing card is one the copy gave up
                # on AND they are a small part of the archive — an archive that could not be copied
                # at all is never swapped for an empty group.
                stuck = sum(1 for f in engine.copy_fails.values() if f >= TRIES)
                total = sum(have.values())
                if missing > stuck or missing * 2 > total:
                    stats["state"] = f"Not moved: {missing} character(s) missing in the new group"
                    engine.log(f"🗂 {missing} character(s) are not in the new archive yet; the old one is kept")
                    return False
                engine.log(f"🗂 {missing} character(s) could not be posted after {TRIES} tries each; "
                           "they are kept in the text backup and the move goes on")
            os.makedirs(os.path.dirname(BACKUP), exist_ok=True)
            with open(BACKUP, "a", encoding="utf-8") as f:
                f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in records)
            link = (await owner(functions.messages.ExportChatInviteRequest(group))).link
            point_to(engine, old, new, link)
            stats["state"] = "Moved"
            engine.log(f"🗂 {sum(have.values())} characters verified; the archive is now {link}")
            try:
                await owner(functions.channels.DeleteChannelRequest(utils.get_input_channel(source)))
                engine.log("🗂 The old archive group is deleted")
            except Exception as e:
                engine.log(f"🗂 The old archive group could not be deleted ({type(e).__name__}); "
                           "delete it by hand (only its creator can)")
            return True
        finally:
            if task:
                await engine.restart_archive()
            engine.mirror_now.set()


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
            if engine.botarchive_stats.get("state") != "Active":
                await asyncio.sleep(30)     # a pass that ended early gets a breath before the next scan
                continue
            if full:
                last_full = time.monotonic()
            if engine.db.settings().get("bot_archive_move") == "1" and not await move(engine):
                last_full = 0.0             # compare everything again, later
                await asyncio.sleep(60)
        except asyncio.CancelledError:
            raise
        except errors.FloodWaitError as e:
            engine.botarchive_stats["state"] = f"Waiting {e.seconds}s"
            engine.log(f"🗂 FloodWait {e.seconds}s outside the writes (speed was "
                       f"{pacer.of(engine).speed()} writes/s); the archive continues after it")
            await asyncio.sleep(e.seconds + 1)
        except Exception as e:
            engine.botarchive_stats["state"] = f"Error: {e}"[:160]
            engine.log(f"🗂 Bot archive: {type(e).__name__}: {e}")
            await asyncio.sleep(60)
