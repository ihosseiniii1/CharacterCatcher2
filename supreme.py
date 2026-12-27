"""Supreme spawns in extra groups: the glue between extra_groups.ExtraGroups and the engine.

The main group is handled by engine.py. In an extra group the accounts do not send numbers; they only
catch ❓ Supreme spawns. The account that saw the spawn (the owner, who receives updates) goes first;
other members of that group follow if it fails, up to MAX_TRIES. The helper-bot flow is the engine's own.
Everything runs on the engine's asyncio loop.
"""
import asyncio
import time

from telethon import errors

import archive
import follow
import parsing
from balance import pick
from extra_groups import ExtraGroups

RESULT_GRACE = 1.5      # a refusal may still be edited into a success this soon


class Supreme:
    def __init__(self, engine, consts):
        self.e = engine
        self.k = consts                 # the engine module: MAX_TRIES, SPAWN_TTL, FATAL, DEAD, GameLimited ...
        self.client_of = {}             # account id -> client attached to ExtraGroups
        self.sync_task = None
        self.again = False
        self.extra = ExtraGroups(
            get_settings=engine.db.settings,
            is_supreme=self.is_supreme,
            on_supreme=self.catch,
            log=engine.log,
            game_id=lambda: engine.game_id,
            may_join=self.may_join,
        )

    # ---------- accounts ----------
    def set_client(self, aid, client):
        """Called whenever an account (re)connects: the old client is detached first."""
        old = self.client_of.get(aid)
        if old is not None and old is not client:
            self.extra.detach(old)
        self.client_of[aid] = client
        self.extra.attach(client)

    def forget(self, aid):
        client = self.client_of.pop(aid, None)
        if client is not None:
            self.extra.detach(client)

    def aid_of(self, client):
        for aid, c in self.client_of.items():
            if c is client:
                return aid
        return None

    def may_join(self, client):
        """Only enabled accounts join the extra groups."""
        acc = self.e.db.account(self.aid_of(client))
        return bool(acc and acc["enabled"])

    # ---------- run / stop ----------
    def resync(self):
        """Join the configured groups (background). Safe to call after every settings change or new account:
        a sync that is already running is not cut off; it simply runs once more when it is done."""
        if not self.e.running:
            return
        self.again = True
        if self.sync_task is None or self.sync_task.done():
            self.sync_task = self.e.spawn_bg(self._sync_loop())

    async def _sync_loop(self):
        while self.again:
            self.again = False
            await self.extra.sync()

    def stop(self):
        self.extra.stop()
        if self.sync_task:
            self.sync_task.cancel()
            self.sync_task = None

    # ---------- recognising a Supreme spawn ----------
    def is_supreme(self, message):
        text = message.raw_text or ""
        return parsing.is_spawn(text) and parsing.spawn_tier(text, message, self.e.emoji_tier) == "supreme"

    # ---------- catching ----------
    def candidates(self, chat, tried, first):
        """Accounts that are members of this group and may catch a Supreme spawn now, best first:
        the one that saw the spawn (the owner), then the fairest of the rest."""
        e = self.e
        ok = []
        for acc in e.eligible(tried, "supreme"):
            client = e.clients.get(acc["id"])
            if client is not None and self.extra.member(client, chat):
                ok.append(acc)
        boss = [a for a in ok if a["is_owner"]]
        if boss:
            return boss[0]
        ok = [a for a in ok if a["id"] == first] or ok
        ready = [a for a in ok if a["id"] in e.helpers]
        return pick(ready or ok)

    async def catch(self, client, message):
        e, k = self.e, self.k
        if not e.running or e.game_id is None:
            return
        chat, spawn_id, born = message.chat_id, message.id, time.monotonic()
        if chat in e.multi.info:
            return          # multigroup.py catches everything there
        first = self.aid_of(client)
        e.hold_for_catch(born)
        e.log(f"Supreme spawn in another group (chat {chat}, message {spawn_id}) ❓")
        tried, tries = set(), 0
        while tries < k.MAX_TRIES and time.monotonic() - born < k.SPAWN_TTL:
            acc = self.candidates(chat, tried, first)
            if not acc:
                e.log("Supreme: no account of that group is ready to catch")
                return
            tried.add(acc["id"])
            result = await self.attempt(acc, chat, spawn_id, born)
            if result == "limited":
                continue
            if result != "retry":
                return
            tries += 1

    async def attempt(self, acc, chat, spawn_id, began, stale=None):
        """-> 'ok' | 'stop' | 'retry' | 'limited' (same meaning as Engine.try_account)."""
        e, k = self.e, self.k
        aid, name = acc["id"], acc["name"]
        track = {}
        e.log(f"{name} selected to catch (extra group)")
        with e.engage(aid):
            try:
                command = await e.ask_helper(aid, spawn_id, chat)
                if not command:
                    raise RuntimeError("No usable answer from the helper bot")
                if stale and stale():       # a newer character replaced it while the name was asked
                    return "stop"
                named = time.monotonic()
                await e.wait_until(began + k.CATCH_DELAY)
                if stale and stale():
                    return "stop"
                track["asked"] = time.monotonic()
                details = await self.submit(aid, chat, spawn_id, command, track)
            except k.GameIgnored:
                return "limited"
            except errors.FloodWaitError as ex:
                e.on_flood(aid, ex.seconds)
                return "retry"
            except k.FATAL + k.DEAD as ex:
                e.disable(aid, type(ex).__name__)
                return "retry"
            except k.GameLimited:
                e.set_limit(aid, k.tz.limit_wait())
                e.log(f"🎃 {name}: daily catch limit reached; will retry after the 03:30 Tehran reset")
                return "limited"
            except k.GameRejected as ex:
                e.log(f"❌ {name}: rejected by the game ({ex})")
                e.fail(aid)
                return "stop"
            except asyncio.TimeoutError:
                e.log(f"❌ {name}: response timed out")
                e.fail(aid, rest=True)
                return "stop" if track.get("sent") else "retry"
            except Exception as ex:
                e.log(f"❌ {name}: {k.desc(ex)}")
                e.fail(aid, rest=True)
                return "stop" if track.get("sent") else "retry"
        e.cool.pop(aid, None)
        e.clear_limit(aid)
        e.record(acc, details, None)
        e.check_daily(acc)
        e.spawn_bg(self.archive(chat, details["msg_key"]))
        now = time.monotonic()
        e.log(f"✅ {name} caught: {details['name'] or command} (total {now - began:.1f} s · "
              f"name {named - began:.1f} s · game {now - track['asked']:.1f} s)")
        return "ok"

    async def archive(self, chat, msg_key):
        """Without an archive message the archive sync would later remove this catch from the history."""
        e = self.e
        try:
            raw = e.db.settings()["archive_group"].strip()
            if not raw:
                return
            _, boss = e.owner()
            peer = await boss.get_input_entity(chat)
            message = await boss.get_messages(peer, ids=int(msg_key.rsplit(":", 1)[1]))
            await archive.send_item(e, boss, await archive.resolve_target(boss, raw), peer, message)
        except Exception as ex:
            e.log(f"Archive (extra group): {type(ex).__name__}: {ex}")

    async def submit(self, aid, chat, spawn_id, command, track):
        """Reply to the spawn and read the game's answer by asking for it (no shared waiter table,
        so ids of different groups can never be mixed up)."""
        e, k = self.e, self.k
        client = e.clients[aid]
        if e.flooded(aid):
            raise k.GameIgnored()
        sent = await e.flood_retry(lambda: client.send_message(chat, command, reply_to=spawn_id))
        track["sent"] = True
        timeout = int(e.db.settings()["result_timeout"])

        def accept(kind):
            def test(m):
                if m.out or m.sender_id != e.game_id or m.reply_to_msg_id != sent.id:
                    return None
                text = m.raw_text or ""
                if parsing.is_success(text):
                    return "ok", m
                if kind == "any":
                    return ("limit" if parsing.is_limit(text) else "reject"), m
                return None
            return test

        kind, m = await follow.wait_reply(client, chat, sent.id, accept("any"), timeout, live=e.pushes(aid),
                                        page=follow.PAGE)
        if kind == "limit":
            raise k.GameLimited()
        if kind == "reject":
            try:        # a refusal can still be edited into the success
                kind, m = await follow.wait_reply(client, chat, sent.id, accept("success"), RESULT_GRACE,
                                                  live=e.pushes(aid), page=follow.PAGE)
            except asyncio.TimeoutError:
                raise k.GameRejected(" ".join((m.raw_text or "").split())[:80] or "?")
        details = parsing.parse_details(m.raw_text or "")
        details["msg_key"] = f"{chat}:{m.id}"
        return details
