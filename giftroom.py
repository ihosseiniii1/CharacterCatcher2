"""The temporary group where gifts are sent, so the game group stays clean (like the black market)."""
import asyncio

from telethon import errors, utils
from telethon.tl import functions

import brain
import market

JOIN_PASSES = 3             # accounts that could not join are tried again this many times in total
JOIN_PARALLEL = 6           # accounts joining at the same moment


async def join_all(engine, job, maker, channel, chat, code, views, ids=None):
    """The accounts in `ids` (default: every enabled one) join the group. views: client -> its view of the group
    (filled here). -> {account_id: input peer} of everyone who is inside."""
    if ids is None:
        ids = [r["id"] for r in engine.db.rows("SELECT id FROM accounts WHERE enabled=1 ORDER BY id")
               if not engine.cleaning(r["id"])]
    peers, left, why = {}, list(dict.fromkeys(ids)), {}
    total, gate = len(left), asyncio.Semaphore(JOIN_PARALLEL)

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
                    seen = await market.bring_in(engine, maker, client, channel, chat.id, code)
                    if seen is None:
                        why[aid] = "join refused"
                        return
                    views[client] = seen
                peers[aid] = utils.get_input_peer(views[client])
                left.remove(aid)
                job["state"] = f"عضویت اکانت‌ها {len(peers)}/{total}"
            except errors.FloodWaitError as e:
                engine.on_flood(aid, e.seconds)    # the next pass skips it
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
    """For an account that cannot enter the temporary group (too many groups, restricted, no username ...):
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


async def open_room(engine, job, recipient, owner, ids, title="GIFT"):
    """Make the group, bring in the recipient and the accounts in `ids`, and get the message to reply to."""
    dest = next(iter(engine.db.rows("SELECT * FROM accounts WHERE tg_id=?", (recipient,))), None)
    clients = {owner["id"]: await market.online(engine, owner["id"])}
    clients[dest["id"]] = await market.online(engine, dest["id"])
    made = await market.make_group(engine, job, clients, list(clients), **({"title": title} if title else {}))
    maker, channel, views = made
    room = Room(maker, channel)
    try:
        chat = views[maker]
        link = (await maker(functions.messages.ExportChatInviteRequest(utils.get_input_peer(chat)))).link
        code = link.rsplit("/", 1)[-1].lstrip("+")
        room.peers = await join_all(engine, job, maker, channel, chat, code, views, ids)
        client = clients[dest["id"]]
        room.anchor = (await client.send_message(utils.get_input_peer(views[client]), "🎁")).id
    except BaseException:
        await room.delete(engine)
        raise
    return room
