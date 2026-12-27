"""Work in several groups at once. The main group stays with engine.py; the extra ones are handled here:
every account joins them, sends its numbers to all groups at the same moment, and every spawn there is caught."""
import asyncio
import random
import time

from telethon import errors, events, utils

import follow
import parsing
from balance import pick
from extra_groups import normalize_links


class MultiGroup:
    def __init__(self, engine, consts):
        self.e, self.k = engine, consts
        self.peers = {}     # account id -> {chat id: that account's peer}
        self.info = {}      # chat id -> {title, link}
        self.ids = {}       # link -> chat id
        self.err = {}       # link -> why it is not working (shown on the group page)
        self.hold = {}      # (account id, chat id or None) -> slow mode ends at
        self.seen = {}
        self.latest = {}    # chat id -> newest spawn message id
        self.wait = {}      # account id -> no joining before this (FloodWait)
        self.tasks = []
        self.boss = None

    def need(self):
        """How many extra groups are wanted."""
        return max(0, int(self.e.db.settings().get("multi_count") or 1) - 1)

    def links(self):
        try:
            return normalize_links(self.e.db.settings().get("multi_groups", "")) if self.need() else []
        except ValueError:
            return []

    def start(self):
        self.stop()
        if self.e.running and self.links():
            self.boss = self.e.boss
            self.boss.add_event_handler(self.on_message, events.NewMessage(incoming=True))
            self.boss.add_event_handler(self.on_message, events.MessageEdited(incoming=True))
            self.tasks = [self.e.spawn_bg(self.sync()), self.e.spawn_bg(self.poll())]

    def stop(self):
        for t in self.tasks:
            t.cancel()
        if self.boss:
            self.boss.remove_event_handler(self.on_message)
        self.tasks, self.boss, self.peers, self.info = [], None, {}, {}
        self.ids, self.err, self.hold, self.latest = {}, {}, {}, {}

    async def sync(self):
        """Join (and keep checking, so accounts added later join too)."""
        gate = asyncio.Semaphore(5)

        async def one(aid, client):
            async with gate:
                if self.wait.get(aid, 0) > time.monotonic():
                    return
                have = set()
                for link in self.links():
                    if len(have) >= self.need():
                        break
                    acc = self.e.db.account(aid)
                    if not acc or not acc["enabled"]:
                        self.peers.pop(aid, None)
                        return
                    known = self.ids.get(link)
                    if known in self.peers.get(aid, {}):    # already inside: nothing is asked of Telegram
                        have.add(known)
                        continue
                    try:
                        gid, joined = await self.e.supreme.extra._join(client, link)
                        if not gid:
                            continue
                        if gid == int(self.e.db.settings()["group_id"] or 0):
                            self.err[link] = "این همان گروه اصلی است؛ لینک گروه دیگری بده"
                            continue
                        try:
                            peer = await client.get_input_entity(gid)
                        except ValueError:          # not in the cache yet right after joining
                            await client.get_dialogs()
                            peer = await client.get_input_entity(gid)
                        if gid not in self.info:
                            chat = await client.get_entity(peer)
                            self.info[gid] = {"title": utils.get_display_name(chat), "link": link}
                        self.peers.setdefault(aid, {})[gid] = peer
                        self.ids[link] = gid
                        self.err.pop(link, None)
                        have.add(gid)
                        if joined:
                            await asyncio.sleep(random.uniform(20, 40))
                    except asyncio.CancelledError:
                        raise
                    except errors.FloodWaitError as ex:
                        self.wait[aid] = time.monotonic() + ex.seconds
                        self.err[link] = f"{acc['name']}: FloodWait {ex.seconds}s"
                        self.e.log(f"Group {link}: {acc['name']} FloodWait {ex.seconds}s; joining later")
                        return
                    except Exception as ex:
                        self.err[link] = f"{acc['name']}: {type(ex).__name__}"
                        self.e.log(f"Group {link}: {acc['name']} could not join ({type(ex).__name__}: {ex})")

        while True:
            await asyncio.gather(*(one(a, c) for a, c in list(self.e.clients.items())))
            await asyncio.sleep(60)

    def targets(self, aid):
        """[(chat id, peer)] this account sends to right now; None = the main group."""
        main = self.e.peers.get(aid)
        if main is None:
            return []
        now = time.monotonic()
        return [(g, p) for g, p in [(None, main), *self.peers.get(aid, {}).items()]
                if self.hold.get((aid, g), 0) <= now]

    def view(self):
        out = []
        for link in self.links():
            gid = self.ids.get(link)
            out.append({"link": link, "title": self.info.get(gid, {}).get("title") or link,
                        "accounts": sum(1 for p in self.peers.values() if gid in p),
                        "error": self.err.get(link) or ("" if gid else "در حال join…" if self.e.running
                                                         else "پنل متوقف است")})
        if self.need() and not out:
            out.append({"link": "", "title": "گروه دوم", "accounts": 0,
                        "error": "لینک گروه در تنظیمات ← اتصال وارد یا ذخیره نشده"})
        return out

    async def on_message(self, event):
        if event.chat_id in self.info:
            self.handle(event.message)

    def handle(self, m):
        e, gid = self.e, m.chat_id
        if m.sender_id != e.game_id:
            return
        text = m.raw_text or ""
        if parsing.flood_minutes(text):
            owner = e.owner()[0]["id"]
            e.spawn_bg(e.game_flood(m, self.peers.get(owner, {}).get(gid)))
        elif parsing.is_spawn(text) and (gid, m.id) not in self.seen:
            self.seen[(gid, m.id)] = True
            while len(self.seen) > 500:
                self.seen.pop(next(iter(self.seen)))
            tier = parsing.spawn_tier(text, m, e.emoji_tier)
            self.latest[gid] = max(self.latest.get(gid, 0), m.id)
            if tier != "ignore":
                e.hold_for_catch(time.monotonic())
                e.spawn_bg(self.catch(gid, m.id, tier))

    async def poll(self):
        """Safety net for updates Telegram does not deliver."""
        last = {}
        while True:
            await asyncio.sleep(2)
            owner = self.e.owner()[0]["id"]
            for gid, peer in list(self.peers.get(owner, {}).items()):
                try:
                    if gid not in last:
                        newest = await self.boss.get_messages(peer, limit=1)
                        last[gid] = newest[0].id if newest else 0
                        continue
                    for m in await follow.newer_than(self.boss, peer, last[gid]):
                        last[gid] = m.id
                        if time.time() - m.date.timestamp() < self.k.SPAWN_TTL:
                            self.handle(m)
                except asyncio.CancelledError:
                    raise
                except Exception as ex:
                    self.e.log(f"Group poll: {type(ex).__name__}")
                    await asyncio.sleep(10)

    def stale(self, gid, spawn_id):
        return self.k.ONLY_LATEST and spawn_id < self.latest.get(gid, 0)

    async def catch(self, gid, spawn_id, tier):
        e, born, tried, tries = self.e, time.monotonic(), set(), 0
        e.log(f"Character spawned in {self.info[gid]['title']} (message {spawn_id})")
        while tries < self.k.MAX_TRIES and time.monotonic() - born < self.k.SPAWN_TTL:
            if self.stale(gid, spawn_id):
                return
            # sending=True: accounts that are only asking about the main group's spawn stay usable here
            ok = [a for a in e.eligible(tried, tier, sending=True) if gid in self.peers.get(a["id"], {})
                  and (not a["is_owner"] or tier in ("divine", "mystical", "supreme"))]
            acc = pick([a for a in ok if a["id"] in e.helpers] or ok)
            if not acc:
                await asyncio.sleep(0.3)        # everybody is busy for a moment: wait, do not drop the spawn
                continue
            tried.add(acc["id"])
            result = await e.supreme.attempt(acc, gid, spawn_id, born,
                                             stale=lambda: self.stale(gid, spawn_id))
            if result not in ("retry", "limited"):
                return
            tries += result == "retry"
