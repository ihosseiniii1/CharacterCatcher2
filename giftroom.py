"""The transfer room: ONE group for all the gifts and waves of one run — deleted when the run ends.

All the accounts that take part in a transfer gather in the same group; every wave of the run and
every following open_room of the SAME run reuses it — a new group is NOT made per wave. The game bot
is invited once, the welcome spam stays away, and the invite load (the thing that earns Telegram's
long FloodWaits) happens once. As soon as the run is over (or cancelled) the group is DELETED — no
GIFT/BM chat stays behind in the chat lists; the next run builds a fresh one. Whoever builds it is a
RANDOM capable account, picked by a parallel scan (see market.make_group): every account asks Telegram
for a group at the same moment, so the scan takes seconds even with 50 accounts. The room is only
kept in memory between the waves of one run; a run that dies and leaves a group behind is cleaned by
«حذف گروه انتقال» or «حذف گروه‌های انتقال قدیمی» in the panel.

When EVERY account is limited (nobody may create a group — market.make_group raises AllLimited), the
transfer does not die: the recipient (GOD) is added to the MAIN group (گروه اصلی), posts the 🎁 anchor
there and every account gifts in the group it is already in (see main_room). The main group is NEVER
deleted: when the run ends the anchor message goes and the guest (GOD) leaves the group again — that
is the only trace left."""
import asyncio
import re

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
        # main-group mode (all accounts limited): the "room" IS the main group. The guest (GOD) was
        # only added for this run and leaves again at the end; the group itself is never deleted.
        self.main_mode = False
        self.god, self.main_peer = None, None
        self.joined_main = False                        # True only when this run added the guest
        self.dest_aid, self.dest_name = None, "GOD"
        self.extra = []                 # 🎁 messages of earlier waves in the game group
        self.old_main = None            # an earlier wave's main-group room the guest still has to leave

    def absorb(self, old):
        """Take over what an earlier wave of the same run left in the main group."""
        self.extra += old.extra
        if old.main:
            if self.main is None:
                self.main = old.main    # fallback() reuses it instead of posting another one
            elif old.main != self.main:
                self.extra.append(old.main)
        if old.main_mode:
            if self.main_mode:
                self.joined_main = self.joined_main or old.joined_main
            else:
                self.old_main = old
        else:
            self.old_main = old.old_main

    async def delete(self, engine):
        """The anchor message in the game group and the group itself go away (main mode: only the
        anchor goes and the guest leaves — the main group itself is never touched). -> really gone."""
        for client, peer, message in self.extra + ([self.main] if self.main else []):
            try:
                await client.delete_messages(peer, [message])
            except Exception as e:
                engine.log(f"🎁 The gift message in the game group was not deleted ({type(e).__name__})")
        if self.old_main:
            await self.old_main.leave_main(engine)
        if self.main_mode:
            return await self.leave_main(engine)
        try:
            await self.maker(functions.channels.DeleteChannelRequest(self.channel))
        except Exception as e:
            engine.log(f"🎁 The gift group was not deleted ({type(e).__name__})")
            return False
        return True

    async def leave_main(self, engine):
        """The main group stays; only the guest (GOD) leaves it. -> True when it is out (or was never
        added by this run, because it was already a member before)."""
        if not self.joined_main:
            return True         # it was inside before the run: the run leaves it as it found it
        peers = getattr(engine, "peers", None)
        if peers is not None:
            peers.pop(self.dest_aid, None)              # its view of the group is stale from here on
        try:
            await self.god(functions.channels.LeaveChannelRequest(utils.get_input_channel(self.main_peer)))
            engine.log(f"🎁 {self.dest_name} از گروه اصلی خارج شد؛ گروه اصلی سر جایش است")
            return True
        except Exception as e:
            engine.log(f"🎁 خروج از گروه اصلی انجام نشد ({type(e).__name__}: {e})؛ می‌توانید دستی خارجش کنید")
            return False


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


async def delete_requested(engine):
    """The panel's button: never pull the room away from under a running transfer."""
    if engine.transferring():
        raise ValueError("یک انتقال در حال اجراست؛ گروه بعد از تمام شدنش خودش حذف می‌شود")
    return await delete_saved(engine)


async def close_room(engine, room):
    """The run is over (or cancelled): the transfer group is deleted — no GIFT chat stays behind.
    The memory is cleared only when the group is really gone, so the panel can retry a failed delete."""
    try:
        gone = await room.delete(engine)
    except Exception as e:
        engine.log(f"🎁 گروه انتقال حذف نشد ({type(e).__name__}: {e})؛ دکمهٔ «حذف گروه انتقال» را امتحان کن")
        return False
    if gone and not room.main_mode:
        drop_room(engine)
        engine.log("🎁 گروه انتقال حذف شد؛ هیچ گروهی از این انتقال باقی نماند")
    elif gone:
        engine.log("🎁 انتقال در گروه اصلی تمام شد؛ گروه اصلی سر جایش است")
    elif not room.main_mode:
        engine.log("🎁 گروه انتقال حذف نشد؛ دکمهٔ «حذف گروه انتقال» در پنل بعداً امتحانش می‌کند")
    return gone


async def anchor_of(engine, room, dest):
    """The recipient posts 🎁 once per run; every /cgift of the run replies to it."""
    client = await market.online(engine, dest["id"])
    if dest["id"] not in room.peers:
        raise ValueError("the recipient is not in the room")
    room.anchor = (await client.send_message(room.peers[dest["id"]], "🎁")).id


async def reopen(engine, job, saved, maker_aid, want, dest):
    """The saved room of a previous run, when it still exists. -> the room, or None (a new one is built)."""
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
        return None      # the room itself is fine: open_room deletes it before building a fresh one
    except Exception as e:
        engine.log(f"🎁 گروه انتقال قبلی قابل استفاده نیست ({type(e).__name__}: {e})؛ گروه تازه ساخته می‌شود")
        return None      # it still exists: open_room deletes it before building a fresh one
    drop_room(engine)
    return None


async def build_room(engine, job, recipient, owner, want, dest, title):
    """A brand-new room, built by a random capable account, remembered for every wave of this run."""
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


async def main_room(engine, job, owner, dest, want):
    """ALL the accounts are limited (nobody may create a group): the transfer happens in the MAIN
    group (گروه اصلی) instead. The recipient (GOD) is added to the main group by the panel owner
    (direct add, then its invite link), posts the 🎁 anchor there, and every account gifts in the
    group it is already in — no new group is made, so nothing needs deleting at the end. When the
    run ends, the anchor goes and the guest leaves the group again; the group itself stays as it was.
    If the guest was already a member before the run, nothing is added and nothing is left."""
    god = await market.online(engine, dest["id"])
    room = Room(god, None)
    room.main_mode = True
    room.dest_aid = dest["id"]
    room.dest_name = dest["name"] or str(dest["tg_id"])
    room.god = god
    job["state"] = f"همهٔ اکانت‌ها محدود بودند؛ افزودن {room.dest_name} به گروه اصلی"

    candidates = []                                     # who may add/link the guest: the panel owner first
    own = engine.db.rows("SELECT * FROM accounts WHERE is_owner=1 ORDER BY id LIMIT 1")
    if own:
        candidates.append(own[0]["id"])
    candidates += [owner["id"], *want]
    tried, last_error = set(), None
    for aid in candidates:
        if aid == dest["id"] or aid in tried:
            continue
        tried.add(aid)
        try:
            inviter = await market.online(engine, aid)
            grp = await engine.resolve_group(aid)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            last_error = e
            continue
        if grp is None:                                 # this account is not in the main group
            continue
        try:
            link = (await inviter(functions.messages.ExportChatInviteRequest(utils.get_input_peer(grp)))).link
        except errors.FloodWaitError as e:
            if getattr(e, "who", None) is None:
                e.who = aid
            engine.on_flood(aid, e.seconds)
            engine.log(f"🎁 لینک گروه اصلی با FloodWait {e.seconds}s رد شد؛ اکانت بعدی امتحان می‌شود")
            continue
        except asyncio.CancelledError:
            raise
        except Exception as e:
            last_error = e
            continue
        code = link.rsplit("/", 1)[-1].lstrip("+")
        channel = utils.get_input_channel(grp)
        joined_now, seen = True, None
        try:
            joined = await god(functions.messages.ImportChatInviteRequest(code))
            seen = await market.joined_chat(god, code, joined)
        except errors.UserAlreadyParticipantError:       # inside since before: the run changes nothing
            joined_now, seen = False, await engine.resolve_group(dest["id"])
        except errors.FloodWaitError as e:
            if getattr(e, "who", None) is None:
                e.who = dest["id"]
            engine.on_flood(dest["id"], e.seconds)
            engine.log(f"🎁 ورود {room.dest_name} به گروه اصلی با FloodWait {e.seconds}s رد شد؛ افزودن مستقیم امتحان می‌شود")
        except (ValueError, errors.RPCError):
            pass
        if seen is None:                                # the link was refused: the owner adds it directly
            seen = await market.add_directly(inviter, god, channel, grp.id, ids={inviter: aid})
            joined_now = seen is not None and joined_now
        if seen is None:
            if engine.flooded(dest["id"]):
                raise ValueError(f"{room.dest_name} به خاطر FloodWait نمی‌تواند وارد گروه اصلی شود؛ "
                                 "بعداً دوباره امتحان کنید")
            continue
        room.joined_main = joined_now
        room.main_peer = utils.get_input_peer(seen)
        room.chat = seen
        room.anchor = (await god.send_message(room.main_peer, "🎁")).id
        room.main = (god, room.main_peer, room.anchor)      # fallback() reuses it for stragglers
        for other in want:
            if other == dest["id"]:
                continue
            try:
                peer = await engine.resolve_group(other, use_cache=True)
            except asyncio.CancelledError:
                raise
            except Exception:
                peer = None
            if peer is not None:
                room.peers[other] = utils.get_input_peer(peer)
        engine.log(f"🎁 همهٔ اکانت‌ها محدود بودند؛ {room.dest_name} به گروه اصلی اضافه شد و انتقال همان‌جا انجام می‌شود"
                   + ("" if joined_now else " (از قبل عضو بود)"))
        job["state"] = f"انتقال در گروه اصلی ({room.dest_name})"
        return room
    raise ValueError(f"هیچ اکانتی نتوانست {room.dest_name} را به گروه اصلی اضافه کند"
                     + (f" ({type(last_error).__name__}: {last_error})" if last_error else ""))


async def open_room(engine, job, recipient, owner, ids, title="GIFT"):
    """The transfer room of one run: the accounts in `ids` (and the recipient) gather in ONE group that
    every wave of the run reuses. A new group is made only when there is none yet, or Telegram says
    the old one is gone. The recipient's 🎁 message of this run is the reply anchor."""
    dest = next(iter(engine.db.rows("SELECT * FROM accounts WHERE tg_id=?", (recipient,))), None)
    want = list(dict.fromkeys(list(ids) + [dest["id"]]))
    saved, maker_aid = saved_room(engine)
    room = None
    if saved is not None:
        room = await reopen(engine, job, saved, maker_aid, want, dest)
        if room is None and saved_room(engine)[0] is not None:
            # a brand-new room would orphan the saved one: delete it first (it could not be reopened)
            await delete_saved(engine)
    if room is None:
        try:
            room = await build_room(engine, job, recipient, owner, want, dest, title)
        except market.AllLimited:       # every account is limited: the main group takes over
            room = await main_room(engine, job, owner, dest, want)
    return room


PURGE_TITLE = re.compile(r"^\s*(GIFT|BM)\s*\d{4,6}\s*$")   # the titles make_group gives its rooms


def purge_busy(engine):
    task = getattr(engine, "gift_purge_task", None)
    return bool(task and not task.done())


async def purge_start(engine):
    """The panel asked for the old transfer groups (GIFT …, BM …) to be hunted down. Runs in the
    background: the endpoint returns at once and the logs tell what was deleted."""
    if getattr(engine, "gift_task", None) and not engine.gift_task.done():
        raise ValueError("گیفت در حال اجراست؛ بعد از تمام شدن پاک‌سازی را بزن")
    if getattr(engine, "market_task", None) and not engine.market_task.done():
        raise ValueError("یک انتقال در حال اجراست؛ بعد از تمام شدن پاک‌سازی را بزن")
    if purge_busy(engine):
        raise ValueError("پاک‌سازی قبلی هنوز تمام نشده")
    stats = {"state": "اسکن اکانت‌ها", "deleted": 0}
    engine.gift_purge_stats = stats
    engine.gift_purge_task = asyncio.create_task(purge_old(engine, stats))


async def purge_old(engine, stats):
    """Every enabled account lists its dialogs (a few at a time) and deletes the transfer groups it
    itself created — the GIFT/BM leftovers of earlier runs and versions. Nothing of other people is
    touched: only groups this account is the CREATOR of and whose title matches the room pattern."""
    aids = [r["id"] for r in engine.db.rows("SELECT id FROM accounts WHERE enabled=1 ORDER BY id")
            if not engine.flooded(r["id"]) and not engine.cleaning(r["id"])]
    stats["accounts"] = len(aids)
    gate = asyncio.Semaphore(10)
    seen, dead = set(), []

    async def one(aid):
        async with gate:
            try:
                client = await market.online(engine, aid)
            except Exception as e:
                engine.log(f"🎁 اکانت {aid} برای پاک‌سازی وصل نشد ({type(e).__name__}: {e})")
                return
            try:
                dialogs = await client.get_dialogs(limit=300)
            except errors.FloodWaitError as e:
                engine.on_flood(aid, e.seconds)
                return
            except Exception as e:
                engine.log(f"🎁 فهرست گفتگوهای اکانت {aid} نیامد ({type(e).__name__}: {e})")
                return
        for d in dialogs:
            ent = getattr(d, "entity", None)
            if not isinstance(ent, types.Channel) or not ent.megagroup or not ent.creator:
                continue
            if ent.id in seen or not PURGE_TITLE.match(ent.title or ""):
                continue
            seen.add(ent.id)
            try:
                await client(functions.channels.DeleteChannelRequest(
                    types.InputChannel(ent.id, ent.access_hash)))
                dead.append(ent.title)
                stats["deleted"] = len(dead)
                engine.log(f"🎁 گروه انتقال قدیمی حذف شد: {ent.title}")
            except errors.FloodWaitError as e:
                engine.on_flood(aid, e.seconds)
            except Exception as e:
                engine.log(f"🎁 {ent.title} حذف نشد ({type(e).__name__}: {e})")

    await asyncio.gather(*(one(aid) for aid in aids))
    stats["state"] = "Finished"
    engine.log(f"🎁 پاک‌سازی گروه‌های انتقال قدیمی تمام شد: {len(dead)} گروه حذف شد")
