"""The temporary group where gifts are sent, so the game group stays clean (like the black market)."""
import asyncio

from telethon import errors, utils
from telethon.tl import functions

import brain
import market

JOIN_PASSES = 3             # accounts that could not join are tried again this many times in total
MAX_JOIN_FLOOD = 900        # a longer FloodWait on joining is not waited for
JOIN_PARALLEL = 6           # accounts joining at the same moment
RECIPIENT_WAIT = 600        # an outside recipient has this long to join and send a message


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
    if dest:
        clients[dest["id"]] = await market.online(engine, dest["id"])
    made = await market.make_group(engine, job, clients, list(clients), title="GIFT")
    maker, channel, views = made
    room = Room(maker, channel)
    try:
        chat = views[maker]
        link = (await maker(functions.messages.ExportChatInviteRequest(utils.get_input_peer(chat)))).link
        code = link.rsplit("/", 1)[-1].lstrip("+")
        room.peers = await join_all(engine, job, maker, channel, chat, code, views, ids)
        if dest:
            client = clients[dest["id"]]
            room.anchor = (await client.send_message(utils.get_input_peer(views[client]), "🎁")).id
        else:
            room.anchor = await outside_recipient(engine, job, maker, chat, link, recipient)
    except BaseException:
        await room.delete(engine)
        raise
    return room


async def outside_recipient(engine, job, maker, chat, link, recipient):
    """The recipient is not a panel account: send them the link and wait for one message of theirs."""
    job["state"] = "منتظر پیام گیرنده در گروه گیفت"
    engine.log(f"🎁 The recipient is not in the panel. They must join {link} and send any message "
               f"(within {RECIPIENT_WAIT // 60} minutes)")
    peer = utils.get_input_peer(chat)
    try:
        await maker.send_message(await maker.get_input_entity(recipient),
                                 f"برای دریافت گیفت وارد این گروه شو و یک پیام بفرست:\n{link}")
    except Exception as e:
        engine.log(f"🎁 The link could not be sent to the recipient ({type(e).__name__}); send it yourself")
    for _ in range(RECIPIENT_WAIT):
        for msg in await maker.get_messages(peer, limit=50):
            if msg.sender_id == recipient and not msg.action:
                return msg.id
        await asyncio.sleep(1)
    raise ValueError("The recipient did not send a message in the gift group")
