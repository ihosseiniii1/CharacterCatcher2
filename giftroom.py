"""The transfer room: ONE group for every gift and transfer.

All the accounts that take part in a transfer gather in the same group and it is reused for every
following run — a new group is NOT made per gift. The game bot is invited once, the welcome spam
stays away, and the invite load (the thing that earns Telegram's long FloodWaits) happens once.
The group is deleted only via the panel (گروه انتقال → حذف), or rebuilt when Telegram says it is
gone. Whoever builds it is a RANDOM capable account (see market.make_group) — never the same one."""
import asyncio

from telethon import errors, types, utils
from telethon.tl import functions

import brain
import market

JOIN_PASSES = 3             # accounts that could not join are tried again this many times in total
JOIN_PARALLEL = 6           # accounts joining at the same moment
ROOM_KEY = "gift_room"      # "channel_id:access_hash" of the persistent room
MAKER_KEY = "gift_room_maker"   # the account that created it (only it can delete the group)


async def join_all(engine, job, maker, channel, chat, code, views, ids=None):
    """The accounts in `ids` (default: every enabled one) join the group. views: client -> its view of the group
    (filled here). -> {account_id: input peer} of everyone who is inside."""
    if ids is None:
        ids = [r["id"] for r in engine.db.rows("SELECT id FROM accounts WHERE enabled=1 ORDER BY id")
               if not engine.cleaning(r["id"])]
    peers, left, why = {}, list(dict.fromkeys(ids)), {}
    total, gate = len(left), asyncio.Semaphore(JOIN_PARALLEL)
    who = {c: aid for aid, c in engine.clients.items()}

    async def one(aid):
        name = (engine.db.account(aid) or {}).get("name") or str(aid)
        async with gate:
            if engine.flooded(aid):      # never waited for
                left.remove(aid)
                engine.log(f"👥 {name}: in FloodWait; skipped")
                return
            try:
                client = await market.online(engine, aid)
                if client not in views:
                    seen = await market.bring_in(engine, maker, client, channel, chat.id, code, who)
                    if seen is None:
                        why[aid] = "join refused"
                        return
                    views[client] = seen
                peers[aid] = utils.get_input_peer(views[client])
                left.remove(aid)
                job["state"] = f"عضویت اکانت‌ها {len(peers)}/{total}"
            except errors.FloodWaitError as e:
                hit = getattr(e, "who", None)
                engine.on_flood(hit if hit is not None else aid, e.seconds)
                why[aid] = f"FloodWait {e.seconds}s"
            except Exception as e:
                why[aid] = f"{type(e).__name__}: {e}"

    for attempt in range(1, JOIN_PASSES + 1):
        await asyncio.gather(*(one(aid) for aid in list(left)))
        if not left or attempt == JOIN_PASSES:
            break
        await brain.nap(engine, 3, 5)
    for aid in left:
        name = (engine.db.account(aid) or {}).get("name") or str(aid)
        engine.log(f"👥 {name} could not join the group ({why.get(aid, '?')})")
    return peers


class Room:
    def __init__(self, maker, channel):
        self.maker, self.channel = maker, channel
        self.chat = None
        self.peers, self.anchor = {}, None
        self.main, self.lock = None, asyncio.Lock()     # the recipient's message in the game group, if needed

    async def delete(self, engine):
        if self.main:
            client, peer, message = self.main
            try:
                await client.delete_messages(peer, [message])
            except Exception as e:
                engine.log(f"🎁 The gift message in the game group was not deleted ({type(e).__name__})")
        try:
            await self.maker(functions.channels.DeleteChannelRequest(self.channel))
        except Exception as e:
            engine.log(f"🎁 The gift group was not deleted ({type(e).__name__})")


async def fallback(engine, room, dest_id, aid):
    """For an account that cannot enter the room (too many groups, restricted, no username ...):
    it gifts in the game group, where it already is, as a reply to the recipient. -> (peer, anchor id)"""
    await market.online(engine, aid)
    peer = await engine.resolve_group(aid, use_cache=True)
    async with room.lock:
        if room.main is None:
            client = await market.online(engine, dest_id)
            there = await engine.resolve_group(dest_id, use_cache=True)
            if there is None:
                raise ValueError("the recipient is not in the game group")
            room.main = client, there, (await client.send_message(there, "🎁")).id
    if peer is None:
        raise ValueError("not in the game group")
    return peer, room.main[2]


def saved_room(engine):
    """-> (input peer, maker account id) of the persistent room, or (None, None)."""
    raw = engine.db.settings().get(ROOM_KEY, "")
    maker = engine.db.settings().get(MAKER_KEY, "")
    if not raw or ":" not in raw or not maker.isdigit():
        return None, None
    cid, access = raw.split(":", 1)
    return types.InputPeerChannel(int(cid), int(access)), int(maker)


def keep_room(engine, chat, aid):
    """The room is remembered, so every following run reuses the same group."""
    engine.db.set(ROOM_KEY, f"{chat.id}:{chat.access_hash}")
    engine.db.set(MAKER_KEY, str(aid))


def drop_room(engine):
    engine.db.set(ROOM_KEY, "")
    engine.db.set(MAKER_KEY, "")


async def delete_saved(engine):
    """The panel asked to remove the room: the group is deleted and the memory cleared.
    -> True when the group was really deleted."""
    saved, maker_aid = saved_room(engine)
    drop_room(engine)
    if saved is None:
        return False
    try:
        maker = await market.online(engine, maker_aid)
        await maker(functions.channels.DeleteChannelRequest(
            types.InputChannel(saved.channel_id, saved.access_hash)))
        engine.log("🎁 گروه انتقال حذف شد؛ دفعهٔ بعد گروه تازه ساخته می‌شود")
        return True
    except Exception as e:
        engine.log(f"🎁 گروه انتقال حذف نشد ({type(e).__name__}: {e}) — فقط سازندهٔ گروه می‌تواند حذفش کند")
        return False


async def anchor_of(engine, room, dest):
    """The recipient posts 🎁 once per run; every /cgift of the run replies to it."""
    client = await market.online(engine, dest["id"])
    if dest["id"] not in room.peers:
        raise ValueError("the recipient is not in the room")
    room.anchor = (await client.send_message(room.peers[dest["id"]], "🎁")).id


async def reopen(engine, job, saved, maker_aid, want, dest):
    """The saved room, when it still exists. -> the room, or None (a new one is built)."""
    try:
        maker = await market.online(engine, maker_aid)
        found = await maker(functions.channels.GetChannelsRequest(
            [types.InputChannel(saved.channel_id, saved.access_hash)]))
        chat = found.chats[0]
        room = Room(maker, types.InputChannel(chat.id, chat.access_hash))
        room.chat = chat
        link = (await maker(functions.messages.ExportChatInviteRequest(utils.get_input_peer(chat)))).link
        code = link.rsplit("/", 1)[-1].lstrip("+")
        room.peers = await join_all(engine, job, maker, room.channel, chat, code, {}, want)
        await anchor_of(engine, room, dest)
        return room
    except (errors.ChannelPrivateError, errors.ChannelInvalidError):
        engine.log("🎁 گروه انتقال قبلی دیگر وجود ندارد؛ گروه تازه ساخته می‌شود")
    except errors.FloodWaitError as e:
        hit = getattr(e, "who", None)
        engine.on_flood(hit if hit is not None else maker_aid, e.seconds)
        engine.log(f"🎁 گروه انتقال موقتاً در دسترس نیست (FloodWait {e.seconds}s)؛ بعداً دوباره استفاده می‌شود")
        return None      # the room itself is fine: it stays saved for the next run
    except Exception as e:
        engine.log(f"🎁 گروه انتقال قبلی قابل استفاده نیست ({type(e).__name__}: {e})؛ گروه تازه ساخته می‌شود")
    drop_room(engine)
    return None


async def build_room(engine, job, recipient, owner, want, dest, title):
    """A brand-new room, built by a random capable account, remembered for every following run."""
    clients = {owner["id"]: await market.online(engine, owner["id"])}
    clients[dest["id"]] = await market.online(engine, dest["id"])
    made = await market.make_group(engine, job, clients, list(clients), **({"title": title} if title else {}))
    maker, channel, views = made
    room = Room(maker, channel)
    try:
        chat = views[maker]
        room.chat = chat
        link = (await maker(functions.messages.ExportChatInviteRequest(utils.get_input_peer(chat)))).link
        code = link.rsplit("/", 1)[-1].lstrip("+")
        room.peers = await join_all(engine, job, maker, channel, chat, code, views, want)
        await anchor_of(engine, room, dest)
    except BaseException:
        await room.delete(engine)
        raise
    maker_aid = next((aid for aid, c in engine.clients.items() if c is maker), None)
    if maker_aid is not None:
        keep_room(engine, chat, maker_aid)
    return room


async def open_room(engine, job, recipient, owner, ids, title="GIFT"):
    """The persistent transfer room: the accounts in `ids` (and the recipient) gather in ONE group that
    every run and every wave reuses. A new group is made only when there is none yet, or Telegram says
    the old one is gone. The recipient's 🎁 message of this run is the reply anchor."""
    dest = next(iter(engine.db.rows("SELECT * FROM accounts WHERE tg_id=?", (recipient,))), None)
    want = list(dict.fromkeys(list(ids) + [dest["id"]]))
    saved, maker_aid = saved_room(engine)
    room = None
    if saved is not None:
        room = await reopen(engine, job, saved, maker_aid, want, dest)
    if room is None:
        room = await build_room(engine, job, recipient, owner, want, dest, title)
    return room
