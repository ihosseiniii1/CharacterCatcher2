"""The temporary group where gifts are sent, so the game group stays clean (like the black market)."""
import asyncio

from telethon import errors, utils
from telethon.tl import functions

import brain
import market

JOIN_PASSES = 3             # accounts that could not join are tried again this many times in total
MAX_JOIN_FLOOD = 900        # a longer FloodWait on joining is not waited for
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
                why[aid] = f"FloodWait {e.seconds}s"
                brain.note_flood(e.seconds)
                if e.seconds <= MAX_JOIN_FLOOD:
                    engine.log(f"👥 {name}: FloodWait {e.seconds}s while joining; waiting")
                    await asyncio.sleep(e.seconds + 1)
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

    async def delete(self, engine):
        try:
            await self.maker(functions.channels.DeleteChannelRequest(self.channel))
        except Exception as e:
            engine.log(f"🎁 The gift group was not deleted ({type(e).__name__})")


async def open_room(engine, job, recipient, owner, ids):
    """Make the group, bring in the recipient and the accounts in `ids`, and get the message to reply to."""
    dest = next(iter(engine.db.rows("SELECT * FROM accounts WHERE tg_id=?", (recipient,))), None)
    clients = {owner["id"]: await market.online(engine, owner["id"])}
    clients[dest["id"]] = await market.online(engine, dest["id"])
    made = await market.make_group(engine, job, clients, list(clients), title="GIFT")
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
