"""Telegram side: accounts, number sender, spawn coordinator, admin setup."""
import asyncio
import collections
import contextlib
import json
import os
import re
import random
import secrets
import sys
import time
from datetime import datetime, timezone

from telethon import errors, events, functions, types, utils

import archive
import brain
import cleanup
import follow
import botarchive
import gifts
import giftroom
import joins
import mirror
import parsing
import profiles
import rotation
import multigroup
import supreme
import tz
from balance import join_level, pick
from db import seal, unseal

# Errors after which an account must stop sending until the user checks it.
FATAL = (errors.UserBannedInChannelError, errors.ChatWriteForbiddenError,
         errors.PeerFloodError, errors.ChannelPrivateError)
DEAD = (errors.AuthKeyUnregisteredError, errors.SessionRevokedError,
        errors.UserDeactivatedBanError, errors.AuthKeyDuplicatedError)

# ---- speed (messages per minute, per account). Flood-safe: any limit drops it to MIN_RATE.
MIN_RATE, START_RATE, MAX_RATE = 6, 10, 16
SPEED_UP_AFTER = 30         # calm seconds before +1
SPEED_LIMITS = (1, 30)      # allowed range for the per-account speed settings
PARALLEL = 20               # accounts prepared at the same time
START_WAIT, CLICK_WAIT = 6, 4   # upper limits only; replies are used at once

# ---- pause around a catch
CATCH_DELAY = 6.0           # seconds after a spawn: nobody sends numbers, and /catch goes out when they are over
RESUME_SPREAD = (0.2, 1.2)  # accounts restart at slightly different moments, after the /catch has gone out
CATCH_BOOST = 0.3           # afterwards an account sends 30% faster (on top of the panel speed) until the
MAX_OWED = 30.0             # paused seconds are made up; at most this many seconds are ever owed

# ---- catching
SPAWN_TTL = 60              # a spawn older than this is not chased any more
MAX_TRIES = 3               # different accounts tried for one spawn
COOLDOWN = 90               # an account that keeps failing (STREAK_LIMIT times in a row) rests this long
SOFT_COOLDOWN = 8           # a single helper / game timeout only parks the account this long: when the helper bot or
                            # the game is slow for EVERYONE, a long rest would empty the whole pool at once
HELPER_SUSPECT = 600        # after the game refused a helper name ('character name ... is incorrect') the SECOND
                            # helper bot answers first for this long: the first one's data is stale
STREAK_LIMIT = 3            # failures in a row before the long COOLDOWN applies
WEIGHTED = True            # among the free accounts the pick is random but leans to the ones that answered fastest
PICK_RANDOM = True          # the sender is a random one of the free accounts (False = the fairest by score)
POOL_WAIT = 3.0             # seconds a spawn waits for a busy / briefly resting account instead of being dropped
SHORT_FLOOD = 3             # FloodWaits up to this are waited out and retried at once
DAILY_LIMIT = 25            # catches per account per day; it resets at 03:30 Tehran time (see tz.py).
                            # An account that reaches it rests until then (0 = rely on the game's message only)
REJECT_GRACE = 1.5          # after the game answers our command with something else, wait this
                            # long for a possible success before calling it a rejection

# Which spawns an account may catch. 'default': everything (the owner: only the rare tiers and its wish-list).
# A catch mode is one word or a comma list of tiers/"ordinary", e.g. "divine,mystical,supreme".
CATCH_MODES = {"default", "ordinary", "premium", "legendary", "mystical", "divine", "supreme",
               "cataphract", "crossverse", "none"}
SPECIAL = ("divine", "mystical", "supreme", "cataphract", "crossverse")   # the owner always takes these first
TIERS = ("legendary", "cataphract", "crossverse") + ("divine", "mystical", "supreme")   # legendary has no text
# mark: only a premium emoji tells it; cataphract/crossverse are labelled on their premium emojis in Settings
BULK_ACTIONS = {"mode", "mute", "unmute", "enable", "disable", "reconnect"}

# ---- admin setup / watchdog
ADMIN_GAP = 2               # seconds between two promotions (the joins run in parallel before)
WATCH_EVERY = 15            # connection check interval
RETRY_OFFLINE = 120         # an account that failed to connect is tried again this often
NO_SPAWN_ALERT = 900        # warn when the group shows no spawn for this long while running
NO_RETRY = ("authorized", "Unregistered", "Revoked", "Deactivated", "Duplicated", "Ban")

# ---- coordination
WORKERS = 3                 # spawns handled at the same time (an account never takes two ordinary spawns at once)
ONLY_LATEST = True          # the game lets only the newest character be caught: when a new one appears the
                            # older one is dropped, so a /catch with the old name is never sent
HEDGE_AFTER = 1.0           # seconds: when none of the asking accounts has an answer yet, one more asks too
                            # (how many ask at once is the "ask_parallel" setting)
POLL_WAITING = 0.45         # the same while a /catch of ours is waiting for the game's answer
POLL_EVERY = 1.0            # seconds: the owner also reads the new group messages; in a busy group this is
                            # often faster than the live updates, and whichever comes first is used
POLL_PAGES = 5              # up to 500 new messages are read per poll, so none is skipped
# Only the owner receives Telegram's update stream; the others read replies when they wait for one.
# LIGHT_ACCOUNTS=off in .env goes back to updates on every account.
LIGHT_ACCOUNTS = os.getenv("LIGHT_ACCOUNTS", "on").lower() not in ("0", "off", "no")
RECOVER_AFTER = 900         # an account stopped by a temporary error is tried again after this long
HELPER_QUIET = 8           # seconds an account rests after a helper question was dropped (its late answer must not be taken for the next spawn)
TRANSIENT = ("ChatWriteForbiddenError", "PeerFloodError")


def is_manager(entity):
    return bool(getattr(entity, "creator", False) or getattr(entity, "admin_rights", None))


def desc(e):
    return str(e) or type(e).__name__


class OwnerRequired(Exception):
    """The OWNER_ID account has to be logged in before any other account."""


class GameRejected(Exception):
    """The game bot answered our /catch with something that is not a success."""


class GameIgnored(Exception):
    """The account is in a flood pause: nothing may be sent from it."""


class GameLimited(Exception):
    """The game bot says this account reached its daily catch limit."""


class Engine:
    def __init__(self, db, make_client, owner_tg_id):
        self.db, self.make_client = db, make_client
        self.env_owner_id = owner_tg_id         # OWNER_ID from .env
        # The owner is OWNER_ID from .env, unless the owner role was handed over from the panel
        # (transfer_owner). That choice is kept in the database; it holds only while .env still has the
        # same OWNER_ID it had at the time of the transfer, so editing .env on purpose always wins.
        cfg = db.settings()
        if str(cfg.get("owner_id", "")).isdigit() and str(cfg.get("owner_env", "")) == str(owner_tg_id):
            owner_tg_id = int(cfg["owner_id"])
        self.owner_tg_id = owner_tg_id
        self.hold_until = 0.0           # numbers are paused until then (a character is being caught)
        self.owed = {}                  # account id -> paused seconds still to be made up
        self.due = {}                   # spawn id -> earliest moment its /catch may be sent
        self.transfer_lock = asyncio.Lock()
        db.run("UPDATE accounts SET is_owner=(tg_id=?)", (owner_tg_id,))
        self.clients, self.peers, self.status = {}, {}, {}
        self.emoji_tier = {}                        # custom emoji id -> 'divine' | 'mystical' | 'supreme'
        self.spawn_emoji = collections.OrderedDict()    # spawn message id -> custom emoji ids in it
        self.load_emoji()
        self.flood = {}
        self.slowed = {}             # account id -> wall-clock time until which it sends at half speed
        self.senders = {}            # account id -> sender task
        self.rates, self.calm_since = {}, {}
        self.active = set()          # accounts that have a sender task (the owner included)
        self.muted = {r["id"] for r in db.rows("SELECT id FROM accounts WHERE muted=1")}
        self.cool = {}               # account id -> monotonic time until which it is not picked to catch
        self.streak = collections.Counter()     # account id -> failures in a row (reset by any success)
        self.lat = {}                            # account id -> smoothed seconds the game took to answer it
        self.speed = collections.deque(maxlen=50)   # total seconds (spawn seen -> caught) of the latest catches
        self.cache_stat = collections.Counter()     # picture memory: "hit" / "miss" per spawn
        self.unanswered = collections.Counter()     # picture id -> remembered name that got no answer
        self.archive_busy = False                   # an archive message is being written right now
        self.autorun_pending = False                # Start at boot failed: the watchdog tries again
        self.autorun_retry = 0.0
        self.known = {r["media"]: (r["name"], r["char_id"] or "") for r in
                      self.db.rows("SELECT media,name,char_id FROM known")}    # picture id -> (name, game ID), in RAM
        self.limited = {}            # account id -> monotonic time of the next hourly try after the daily limit
        self.speeds = {}             # account id -> {mode, min, max, fixed}: speed settings of the account
        self.archive_task = None     # sends caught characters to the archive group
        self.archive_queue = asyncio.Queue()
        self.archive_stats = {}
        self.probe = {}              # limit check of all accounts (see start_probe)
        self.proof = {}              # account id -> reset timestamp at which a real catch proved it has no limit
        self.last_cmd = None         # (spawn id, /catch command) of the latest helper answer
        self.latest = 0              # message id of the newest spawn
        self.newer = asyncio.Event()     # set (and replaced) when a newer spawn appears
        self.spawn_media = collections.OrderedDict()    # spawn message id -> id of its picture / video
        self.gift_task = None        # /cgift job: gives characters away, one account at a time
        self.gift_stats = {}
        self.market_task = None
        self.check_task, self.status_report = None, None
        self.bot = None                     # the panel's control bot (set by app.py)
        self.botarchive_stats = {}
        self.copy_now = asyncio.Event()     # set = the bot archive looks at once (see botarchive.py)
        self.copy_dirty, self.copy_fails = set(), {}
        self.mirror_lock = asyncio.Lock()   # one archive comparison at a time (see mirror.py)
        self.mirror_now = asyncio.Event()   # set = compare with the archive without waiting
        self.side_tasks = []         # archive comparison and account info: run also while stopped
        self.down = set()            # accounts whose connection dropped (for one log line per outage)
        self.reports = {}            # cleanup progress per account
        self.plans = {}              # account id -> dialog ids the person reviewed in the scan
        self.clean_task = None
        self.running = False
        self.logs = collections.deque(maxlen=300)
        self.job = None              # admin setup task
        self.worker = None
        self.warmup = None
        self.watch = None
        self.boss = None
        self.bg = set()              # background tasks, cancelled by stop()
        self.queue = asyncio.Queue()
        self.idle = asyncio.Event()  # set = numbers may be sent
        self.seen = collections.deque(maxlen=500)
        self.feed = collections.deque(maxlen=200)       # what happened in the game group: the panel's chat view
        self.feed_n = 0
        self.feed_keys = collections.deque(maxlen=600)  # (group, kind, message id): an edit never adds a second line
        self.replies = collections.deque(maxlen=400)  # recent confirmations (busy groups: every user's catch)
        self.rejects = collections.deque(maxlen=400)  # recent game replies that are not a success
        self.waiters = {}            # our /catch command id -> (first name, name is unique, future, tg id)
        self.cmds = collections.OrderedDict()   # our /catch command id -> (account id, spawn id): who sent what
        self.engaged = collections.Counter()    # account id -> helper questions + catches it is busy with
        self.asking = collections.Counter()     # account id -> the part of that which is only a helper question
        self.busy = 0                # coordinator workers busy with a spawn
        self.workers = []
        self.probe_lock = asyncio.Lock()
        self.recover = {}            # account id -> monotonic time to put an account back after a temporary stop
        self.archive_seen = None     # when the archive was seen stopped by a FloodWait
        self.done = collections.deque(maxlen=500)   # success messages already handled by the live handler
        self.helpers = {}            # account id -> ready helper-bot peer
        self.helper_distrust = 0.0   # while now < this, ask_helper starts from the SECOND helper bot
        self.backups = {}            # account id -> ready backup-bot peer
        self.helper_locks = collections.defaultdict(asyncio.Lock)
        self.fwd_locks = collections.defaultdict(asyncio.Lock)   # one question at a time per account's helper chat
        self.first_names = {}
        self.game_id = None
        self.last_spawn = time.monotonic()
        self.alerted = False
        self.lock = asyncio.Lock()   # guards start/stop
        self.supreme = supreme.Supreme(self, sys.modules[__name__])   # Supreme spawns of the extra groups
        self.multi = multigroup.MultiGroup(self, sys.modules[__name__])
        self.poll_task = None        # the owner's polling safety net (restarted when the group is replaced)
        self.rotation = rotation.Rotation(self)     # the game group is replaced every N minutes

    async def init(self):
        gate = asyncio.Semaphore(PARALLEL)

        async def one(aid):
            async with gate:
                await self.connect(aid)

        await asyncio.gather(*(one(a["id"]) for a in self.db.rows("SELECT id FROM accounts")
                               if a["id"] not in self.clients))
        if not self.watch:
            self.watch = asyncio.create_task(self.watchdog())
        if not self.side_tasks:
            self.side_tasks = [asyncio.create_task(profiles.loop(self)), asyncio.create_task(mirror.loop(self)),
                               asyncio.create_task(botarchive.loop(self))]

    def log(self, msg):
        self.logs.append(f"{tz.stamp()}  {msg}")
        print(msg, flush=True)

    def spawn_bg(self, coro):
        task = asyncio.create_task(coro)
        self.bg.add(task)
        task.add_done_callback(self.bg.discard)
        return task

    def is_owner(self, aid):
        acc = self.db.account(aid)
        return bool(acc and acc["is_owner"])

    # ---------- accounts ----------
    async def connect(self, aid):
        acc = self.db.account(aid)
        if not acc:
            return
        client = None
        try:
            client = self.make_client(unseal(acc["session"]), acc.get("dev") or 0,
                                      bool(acc["is_owner"]) or not LIGHT_ACCOUNTS)
            await client.connect()
            if not await client.is_user_authorized():
                raise RuntimeError("session is not authorized")
        except Exception as e:
            reason = "session is not authorized" if isinstance(e, RuntimeError) and "authorized" in str(e) \
                else type(e).__name__
            self.status[aid] = f"offline: {reason}"
            self.log(f"{acc['name']}: connect failed ({desc(e)})")
            if client:
                try:
                    await client.disconnect()
                except Exception:
                    pass
            return
        self.clients[aid] = client
        self.status[aid] = "online"
        self.supreme.set_client(aid, client)

    async def watchdog(self):
        """Reconnects dropped clients, retries accounts that failed to connect, warns when idle."""
        retry_at = {}
        while True:
            await asyncio.sleep(WATCH_EVERY)
            try:
                await self.watch_once(retry_at)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.log(f"watchdog: {type(e).__name__}: {e}")

    async def watch_once(self, retry_at):
        now = time.monotonic()
        for aid, client in list(self.clients.items()):
            if client.is_connected():
                continue
            acc = self.db.account(aid)
            name = acc["name"] if acc else aid
            if aid not in self.down:
                self.down.add(aid)
                self.log(f"{name}: connection lost; reconnecting")
            self.status[aid] = "Disconnected; reconnecting"
            try:
                await asyncio.wait_for(client.connect(), 30)
                if not await client.is_user_authorized():
                    raise RuntimeError("session is not authorized")
            except Exception as e:
                self.status[aid] = f"Disconnected: {type(e).__name__}"
                continue
            self.down.discard(aid)
            self.status[aid] = "online"
            self.log(f"{name}: reconnected")
        for r in self.db.rows("SELECT id FROM accounts"):
            aid = r["id"]
            status = self.status.get(aid, "")
            if (aid in self.clients or retry_at.get(aid, 0) > now or not status.startswith("offline")
                    or any(w in status for w in NO_RETRY)):
                continue
            retry_at[aid] = now + RETRY_OFFLINE
            await self.connect(aid)
            if aid in self.clients and self.running:
                self.spawn_bg(self.attach(aid))
        for aid, at in list(self.recover.items()):
            if at <= now:
                self.recover.pop(aid, None)
                if self.running and aid in self.clients and aid not in self.active:
                    self.log(f"{self.db.account(aid)['name']}: trying to send again after the temporary stop")
                    self.spawn_bg(self.attach(aid))
        if self.autorun_pending:
            if self.running or self.db.settings().get("autorun") != "1":
                self.autorun_pending = False
            elif now >= self.autorun_retry and self.owner_online():
                self.autorun_retry = now + RETRY_OFFLINE
                try:
                    await self.start()
                    self.autorun_pending = False
                except Exception as e:
                    self.log(f"Auto-start failed again: {e}")
        state = self.archive_stats.get("state", "")
        if self.running and state.startswith("Stopped: FloodWait") and self.db.settings()["archive_group"].strip():
            if self.archive_seen is None:
                self.archive_seen = now
            m = re.search(r"(\d+)s", state)
            if now - self.archive_seen >= (int(m.group(1)) if m else 300) + 5:
                self.archive_seen = None
                self.log("Archive: the FloodWait is over; restarting it")
                await self.restart_archive()
        else:
            self.archive_seen = None
        if self.running and not self.alerted and now - self.last_spawn > NO_SPAWN_ALERT:
            self.alerted = True
            self.log(f"⚠️ {NO_SPAWN_ALERT // 60} minutes without a spawn in the group; "
                     "check the group, the game bot or the owner connection")

    def has_owner(self):
        return bool(self.db.rows("SELECT 1 FROM accounts WHERE is_owner=1"))

    def owner_online(self):
        r = self.db.rows("SELECT id FROM accounts WHERE is_owner=1")
        return bool(r) and r[0]["id"] in self.clients

    async def add_account(self, client, phone, dev=0, me=None, light=False, background=False):
        """Register a freshly authorized client (called by the bot login)."""
        me = me or await client.get_me()
        is_owner = int(me.id == self.owner_tg_id)
        if not is_owner and not self.has_owner():
            raise OwnerRequired()
        session = seal(client.session.save())
        name = utils.get_display_name(me) or phone or str(me.id)
        old = self.db.rows("SELECT id FROM accounts WHERE tg_id=?", (me.id,))
        if old:
            aid = old[0]["id"]
            resume = bool(is_owner) and self.running
            if resume:
                await self.stop()
            await self.detach(aid)
            await self.drop(aid)
            self.db.run("UPDATE accounts SET session=?,name=?,phone=?,dev=? WHERE id=?",
                        (session, name, phone, dev, aid))
        else:
            aid = self.db.run("INSERT INTO accounts(tg_id,phone,name,session,dev) VALUES(?,?,?,?,?)",
                              (me.id, phone, name, session, dev))
            if not is_owner:
                join_level(self.db, aid)
        self.db.run("UPDATE accounts SET is_owner=? WHERE id=?", (is_owner, aid))
        if light or is_owner or not LIGHT_ACCOUNTS:      # light: already opened without updates
            self.clients[aid] = client
            self.status[aid] = "online"
            self.supreme.set_client(aid, client)
        else:               # the login client receives updates: reopen the saved session without them
            await client.disconnect()
            await self.connect(aid)
        self.log(f"{name}: account " + ("connected" if aid in self.clients else "saved; connecting failed")
                 + (" (owner)" if is_owner else ""))
        if old and is_owner and resume:
            await self.start()
        elif background:        # joining the group must not hold up the next account
            self.spawn_bg(self.attach(aid))
        else:
            await self.attach(aid)

    async def drop(self, aid):
        client = self.clients.pop(aid, None)
        self.peers.pop(aid, None)
        self.helpers.pop(aid, None)
        self.backups.pop(aid, None)
        self.first_names.pop(aid, None)
        self.down.discard(aid)
        self.supreme.forget(aid)
        if client:
            await client.disconnect()

    async def delete(self, aid):
        self.check_not_cleaning(aid)
        if self.db.account(aid)["is_owner"]:
            await self.stop()
        await self.detach(aid)
        client = self.clients.get(aid)
        if client:
            try:
                await client.log_out()
            except Exception as e:
                self.log(f"logout failed: {e}")
        await self.drop(aid)
        self.db.run("DELETE FROM accounts WHERE id=?", (aid,))
        self.db.run("DELETE FROM protected WHERE account_id=?", (aid,))
        self.db.run("DELETE FROM helper_ready WHERE account_id=?", (aid,))
        self.muted.discard(aid)
        for table in (self.plans, self.cool, self.limited, self.speeds, self.status, self.flood, self.slowed, self.recover):
            table.pop(aid, None)

    async def toggle(self, aid):
        self.check_not_cleaning(aid)
        acc = self.db.account(aid)
        self.db.run("UPDATE accounts SET enabled=1-enabled WHERE id=?", (aid,))
        if acc["enabled"]:
            await self.detach(aid)
        else:
            if not acc["is_owner"]:
                join_level(self.db, aid)
            await self.attach(aid)
        self.supreme.resync()

    # ---------- one action on several accounts at once ----------
    async def bulk(self, ids, action, value=None):
        """Run one action on many accounts at the same time. -> (done, [(name, error)])."""
        if action not in BULK_ACTIONS:
            raise ValueError("unknown action")
        if action == "mode":
            parts = [x.strip() for x in str(value or "").split(",") if x.strip()]
            if not parts or not set(parts) <= CATCH_MODES or (len(parts) > 1 and {"default", "none"} & set(parts)):
                raise ValueError("Invalid catching mode")
            value = ",".join(dict.fromkeys(parts))
        accounts = [a for a in (self.db.account(i) for i in dict.fromkeys(ids)) if a]
        if not accounts:
            raise ValueError("No account selected")
        gate = asyncio.Semaphore(PARALLEL)

        async def one(acc):
            aid = acc["id"]
            async with gate:
                if action == "mode":
                    self.db.run("UPDATE accounts SET catch_mode=? WHERE id=?", (value, aid))
                elif action in ("mute", "unmute"):
                    if bool(acc["muted"]) != (action == "mute"):
                        await self.mute(aid)
                elif action in ("enable", "disable"):
                    if bool(acc["enabled"]) != (action == "enable"):
                        if acc["is_owner"] and action == "disable":
                            raise ValueError("The owner cannot be disabled")
                        await self.toggle(aid)
                elif action == "reconnect":
                    self.check_not_cleaning(aid)
                    await self.reconnect(aid)

        # The owner goes last: reconnecting it restarts the whole session.
        ordered = [a for a in accounts if not a["is_owner"]] + [a for a in accounts if a["is_owner"]]
        light = [a for a in ordered if not a["is_owner"]]
        results = list(zip(light, await asyncio.gather(*(one(a) for a in light), return_exceptions=True)))
        for acc in (a for a in ordered if a["is_owner"]):
            try:
                await one(acc)
                results.append((acc, None))
            except Exception as e:
                results.append((acc, e))
        failed = [(a["name"], desc(r)) for a, r in results if isinstance(r, Exception)]
        label = {"mode": f"catching mode → {value}", "mute": "Pause sending", "unmute": "Resume sending",
                 "enable": "Enable", "disable": "Disable", "reconnect": "Reconnect"}[action]
        self.log(f"Bulk action ({label}) on {len(accounts)} accounts" + (f"; {len(failed)} errors" if failed else ""))
        return len(accounts) - len(failed), failed

    async def mute(self, aid):
        """Stop / resume only the number sending of one account (it stays connected and can still catch)."""
        acc = self.db.account(aid)
        now_muted = 0 if acc["muted"] else 1
        self.db.run("UPDATE accounts SET muted=? WHERE id=?", (now_muted, aid))
        (self.muted.add if now_muted else self.muted.discard)(aid)
        self.log(f"{acc['name']}: sending " + ("paused" if now_muted else "resumed"))

    async def reconnect(self, aid):
        self.check_not_cleaning(aid)
        is_owner = self.db.account(aid)["is_owner"]
        resume = bool(is_owner) and self.running
        if resume:
            await self.stop()
        await self.detach(aid)
        await self.drop(aid)
        await self.connect(aid)
        if resume:
            await self.start()
        else:
            await self.attach(aid)

    # ---------- live join / leave of one account ----------
    async def attach(self, aid):
        """Add one account to a running session without touching the others."""
        async with self.lock:
            acc = self.db.account(aid)
            if (not self.running or aid in self.active or not acc or not acc["enabled"]
                    or aid not in self.clients or self.cleaning(aid)):
                return
            try:
                if not await self.resolve_group(aid, use_cache=True):
                    self.status[aid] = "Not in group"
                    return
                self.first_names[aid] = (await self.clients[aid].get_me()).first_name or ""
            except Exception as e:
                self.status[aid] = f"Error: {type(e).__name__}"
                self.log(f"{acc['name']}: could not join the run ({type(e).__name__}: {e})")
                return
            if not acc["is_owner"]:
                join_level(self.db, aid)
            self.spawn_sender(aid, 0)
            self.recover.pop(aid, None)
            self.log(f"{acc['name']}: added without stopping")
            self.supreme.resync()
        self.spawn_bg(self.warm_helpers([aid]))

    def spawn_sender(self, aid, offset):
        self.status[aid] = "online"
        self.active.add(aid)
        self.rates[aid], self.calm_since[aid] = self.start_rate(aid), time.monotonic()
        self.senders[aid] = asyncio.create_task(self.sender(aid, offset))

    async def detach(self, aid):
        self.active.discard(aid)
        task = self.senders.pop(aid, None)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    # ---------- cleanup ----------
    def cleaning(self, aid):
        return bool(self.clean_task and not self.clean_task.done()
                    and aid in self.reports and not self.reports[aid].get("finished"))

    def check_not_cleaning(self, aid):
        if self.cleaning(aid):
            raise ValueError("This account is being cleaned")

    async def cleanup_ids(self, ids):
        """Validate a cleanup request. The owner account is never included."""
        owner, _ = self.owner()
        # Resolving the group first guards against a mistyped manual group id.
        if not self.db.settings()["group_id"]:
            raise ValueError("Set your group in Settings first")
        await self.target_group(owner["id"])
        rows = self.db.rows("SELECT id,tg_id FROM accounts WHERE is_owner=0")
        valid = [r["id"] for r in rows if r["id"] in ids and r["id"] in self.clients
                 and r["tg_id"] != self.owner_tg_id]
        if not valid:
            raise ValueError("No cleanable account selected")
        return valid

    async def start_cleanup(self, ids, dry_run):
        if self.clean_task and not self.clean_task.done():
            raise ValueError("Cleanup is running")
        ids = await self.cleanup_ids(ids)
        if not dry_run and any(a not in self.plans for a in ids):
            raise ValueError("Scan the selected accounts first")
        if not dry_run and self.transferring():
            raise ValueError("A gift or black market transfer is running; wait for it to finish")
        self.reports = {a: {"state": "Queued", "dry": dry_run} for a in ids}
        self.clean_task = asyncio.create_task(self._clean(ids, dry_run))

    def transferring(self):
        return any(t and not t.done() for t in (self.gift_task, self.market_task))

    async def cancel_cleanup(self):
        if self.clean_task and not self.clean_task.done():
            self.clean_task.cancel()
            await asyncio.gather(self.clean_task, return_exceptions=True)

    async def _clean(self, ids, dry_run):
        gate = asyncio.Semaphore(cleanup.PARALLEL)

        async def one(aid):
            report = self.reports[aid]
            async with gate:
                try:
                    if dry_run:
                        report["state"] = "Scanning"
                        found, kept = await cleanup.targets(self, aid)
                        count = collections.Counter(kind for kind, _ in found)
                        # The reviewed list: a later delete can only touch these chats.
                        self.plans[aid] = {d.id for _, d in found}
                        report.update(state="Scanned", total=len(found), counts=dict(count),
                                      remove=[d.name or str(d.id) for _, d in found][:200],
                                      keep=kept[:100])
                    else:
                        plan = self.plans.get(aid)
                        if plan is None:
                            raise ValueError("Scan first")
                        await self.detach(aid)      # only this account pauses
                        await cleanup.clean_account(self, aid, report, plan)
                        self.plans.pop(aid, None)   # a new scan is needed for the next cleanup
                except asyncio.CancelledError:
                    report["state"] = "Cancelled"
                    raise
                except Exception as e:
                    report["state"] = f"Error: {e}"
                finally:
                    report["finished"] = True
                    self.log(f"{self.db.account(aid)['name']}: {report['state']}")

        try:
            await asyncio.gather(*(one(a) for a in ids))
        finally:
            for aid in ids:
                self.reports[aid]["finished"] = True
            if not dry_run:
                for aid in ids:
                    self.spawn_bg(self.attach(aid))

    def owner(self):
        r = self.db.rows("SELECT * FROM accounts WHERE is_owner=1")
        if not r or r[0]["id"] not in self.clients:
            raise ValueError("The owner account is not logged in or is offline; log it in from the bot")
        return r[0], self.clients[r[0]["id"]]

    # ---------- handing the owner role to someone else ----------
    async def person_id(self, ref):
        """A numeric Telegram ID, a @username or a t.me link -> the user id (names are looked up by the owner)."""
        raw = str(ref or "").strip()
        if re.fullmatch(r"\d{5,15}", raw):
            return int(raw)
        found = joins.parse_ref(raw)
        if not found or found[0] != "user":
            raise ValueError("Enter a numeric Telegram ID or a @username")
        _, client = self.owner()
        try:
            entity = await client.get_entity(found[1])
        except Exception:
            raise ValueError("That username was not found") from None
        if not isinstance(entity, types.User) or entity.bot or entity.deleted:
            raise ValueError("That is not a person's account")
        return entity.id

    async def check_new_owner(self, acc):
        """Can this connected account run the game group? -> a warning text (maybe empty); raises if it cannot."""
        if not self.db.settings()["group_id"]:
            return ""
        group = await self.resolve_group(acc["id"])
        if not group:
            raise ValueError(f"{acc['name']} is not a member of the game group")
        if not (isinstance(group, types.Channel) and group.megagroup and is_manager(group)):
            raise ValueError(f"{acc['name']} must be the creator or an admin of the game group")
        rights = getattr(group, "admin_rights", None)
        if not group.creator and not (rights and getattr(rights, "add_admins", False)):
            return (f"{acc['name']} cannot add admins to the group, so it cannot promote new accounts "
                    "(Admin setup will fail until it gets that right).")
        return ""

    async def set_owner(self, tg_id):
        """Move the owner flag and reconnect the accounts whose role changed (only the owner receives updates)."""
        before = {r["id"] for r in self.db.rows("SELECT id FROM accounts WHERE is_owner=1")}
        self.owner_tg_id = tg_id
        self.db.run("UPDATE accounts SET is_owner=(tg_id=?)", (tg_id,))
        after = {r["id"] for r in self.db.rows("SELECT id FROM accounts WHERE is_owner=1")}
        for aid in before ^ after:
            await self.detach(aid)
            await self.drop(aid)
            if aid not in after:
                join_level(self.db, aid)        # a former owner joins the others at their lowest score
            await self.connect(aid)
        self.peers.clear()

    async def transfer_owner(self, ref, new_link=False):
        """Give the owner role to another Telegram account (connected here or not).
        -> {pending, restarted, warning, link_changed}. pending: that account is not connected yet, so the
        panel stays locked until the person logs it in from the bot. The old owner stays as a normal account."""
        tg_id = await self.person_id(ref)
        if tg_id == self.owner_tg_id:
            raise ValueError("This account is already the owner")
        if self.clean_task and not self.clean_task.done():
            raise ValueError("Cleanup is running; wait for it to finish")
        if self.gift_task and not self.gift_task.done():
            raise ValueError("Gifting is running; cancel it or wait for it to finish")
        if self.market_task and not self.market_task.done():
            raise ValueError("A black market transfer is running; cancel it or wait for it to finish")
        if self.rotation.busy:
            raise ValueError("The group rotation is switching groups; try again in a minute")
        async with self.transfer_lock:
            before = self.owner_tg_id
            row = self.db.rows("SELECT * FROM accounts WHERE tg_id=?", (tg_id,))
            target = row[0] if row else None
            warning = ""
            if target:
                if not target["enabled"]:
                    raise ValueError("Enable that account first")
                if target["id"] not in self.clients:
                    raise ValueError("That account is offline; reconnect it first")
                warning = await self.check_new_owner(target)
            was_running = self.running
            if was_running:
                try:
                    await self.rotation.discard()       # a prepared group belongs to the old owner
                except Exception as e:
                    self.log(f"Rotation: prepared group not removed ({type(e).__name__})")
                await self.stop()
            try:
                await self.set_owner(tg_id)
                if target and target["id"] not in self.clients:
                    raise ValueError(f"{target['name']} could not connect as the owner; nothing was changed")
            except Exception:
                await self.set_owner(before)            # put everything back
                if was_running:
                    try:
                        await self.start()
                    except Exception as e:
                        self.log(f"Could not restart after the failed transfer: {e}")
                raise
            self.db.set("owner_id", tg_id)
            self.db.set("owner_env", self.env_owner_id)
            rotate = bool(new_link) or target is None   # a person outside this panel never keeps the old link
            if rotate:
                self.db.set("web_token", secrets.token_urlsafe(32))
            name = target["name"] if target else str(tg_id)
            self.log(f"👑 Owner role handed over to {name}" + (" (web link changed)" if rotate else ""))
            restarted = False
            if was_running:
                if target is None:
                    warning = "The panel was stopped: it starts again once the new owner has logged in from the bot."
                else:
                    try:
                        await self.start()
                        restarted = True
                    except Exception as e:
                        warning = f"Owner changed, but the panel could not start again: {e}"
                        self.log(warning)
            return {"pending": target is None, "restarted": restarted, "warning": warning,
                    "link_changed": rotate}

    async def owned_groups(self):
        """Every group the owner account created or administers (archived ones included)."""
        _, client = self.owner()
        found = []
        async for d in client.iter_dialogs():
            e = d.entity
            if not d.is_group or getattr(e, "deactivated", False) or getattr(e, "migrated_to", None):
                continue
            if not is_manager(e):
                continue
            found.append({"id": str(d.id), "title": d.name,
                          "role": "owner" if e.creator else "admin",
                          # Basic groups number messages per account, so replies cannot work there.
                          "usable": bool(isinstance(e, types.Channel) and e.megagroup)})
        return found

    async def target_group(self, owner_id):
        """The configured group, as seen by the owner account (always looked up fresh)."""
        group = await self.resolve_group(owner_id)
        if not group:
            raise ValueError("The owner account does not have this group in its chats; check the group ID")
        if not (isinstance(group, types.Channel) and group.megagroup):
            raise ValueError("The group must be a supergroup")
        if not is_manager(group):
            raise ValueError("The owner account must be the creator or an admin of this group")
        return group

    async def resolve_group(self, aid, use_cache=False):
        """The group of one account. use_cache avoids the (slow) scan of all its dialogs: first the
        in-memory peer, then the stored id + access hash (checked with one request). A wrong cache is
        harmless because a send to a group the account left disables that account."""
        gid = int(self.db.settings()["group_id"])
        cached = self.peers.get(aid)
        if use_cache and cached is not None and utils.get_peer_id(cached) == gid:
            return cached
        client = self.clients[aid]
        if use_cache:
            peer = await self.stored_peer(aid, client, gid)
            if peer is not None:
                self.peers[aid] = peer
                return peer
        async for d in client.iter_dialogs():
            if d.id == gid:
                self.peers[aid] = d.entity
                self.save_peer(aid, gid, d.entity)
                return d.entity
        return None

    async def stored_peer(self, aid, client, gid):
        raw = (self.db.account(aid) or {}).get("grp_peer") or ""
        try:
            stored_gid, access_hash = (int(x) for x in raw.split(":"))
            if stored_gid != gid:
                return None
            peer = types.InputPeerChannel(utils.resolve_id(gid)[0], access_hash)
            await asyncio.wait_for(client.get_messages(peer, limit=1), 20)
            return peer
        except asyncio.CancelledError:
            raise
        except Exception:
            return None

    def save_peer(self, aid, gid, entity):
        access_hash = getattr(entity, "access_hash", None)
        if access_hash:
            self.db.run("UPDATE accounts SET grp_peer=? WHERE id=?", (f"{gid}:{access_hash}", aid))

    # ---------- join + promote ----------
    async def setup_admins(self):
        """Activate the accounts: join + promote in the main group, join the extra groups, prepare the
        helper bot. Everything an account could not join is logged, and listed again at the end."""
        failures, finished = {}, False      # account name -> what did not work
        try:
            for acc in self.db.rows("SELECT * FROM accounts WHERE enabled=1 ORDER BY id"):
                if acc["id"] not in self.clients:
                    self.join_failed(failures, acc, "all groups",
                                     f"account is not connected: {self.status.get(acc['id']) or 'offline'}")
            await self.promote_accounts(failures)
            await self.join_extra_groups(failures)
            await self.prepare_helpers(failures)
            finished = True
        finally:
            if failures:
                self.log(f"Activation: {len(failures)} accounts have problems:")
                for name, what in failures.items():
                    self.log(f"⚠️ {name}: {' | '.join(what)}")
            elif finished:
                self.log("Activation: every enabled account joined")

    def join_failed(self, failures, acc, where, why):
        failures.setdefault(acc["name"], []).append(f"{where} ({why})")
        self.log(f"{acc['name']}: could not join {where} ({why})")

    def activatable(self):
        return [a for a in self.db.rows("SELECT * FROM accounts WHERE enabled=1 ORDER BY id")
                if a["id"] in self.clients and not self.cleaning(a["id"])]

    async def join_extra_groups(self, failures):
        links = list(dict.fromkeys((self.supreme.extra.links() if self.supreme.extra.enabled() else [])
                                   + self.multi.links()))
        if not links:
            return
        self.log(f"Activation: checking {len(links)} extra groups")
        gate = asyncio.Semaphore(5)

        async def one(acc):
            async with gate:
                for number, link in enumerate(links):
                    client = self.clients.get(acc["id"])
                    if client is None:
                        return
                    try:
                        _, joined = await self.supreme.extra._join(client, link)
                    except errors.UserAlreadyParticipantError:
                        continue
                    except errors.InviteRequestSentError:
                        self.join_failed(failures, acc, link, "waiting for an admin to approve")
                        continue
                    except errors.FloodWaitError as e:
                        rest = ", ".join(links[number:])
                        self.join_failed(failures, acc, rest, f"FloodWait {e.seconds}s")
                        return
                    except Exception as e:
                        self.join_failed(failures, acc, link, f"{type(e).__name__}: {e}")
                        continue
                    if joined:
                        self.log(f"{acc['name']}: joined {link}")
                        if number + 1 < len(links):     # same pace as the background join
                            await asyncio.sleep(random.uniform(20, 40))

        await asyncio.gather(*(one(a) for a in self.activatable()))
        self.supreme.resync()

    async def prepare_helpers(self, failures):
        """/start the helper bot where needed, so its forced joins happen now and not during a catch."""
        if not self.db.settings()["helper_bot"].strip():
            return
        gate = asyncio.Semaphore(PARALLEL)

        async def one(acc):
            aid = acc["id"]
            if aid not in self.clients:
                return
            async with gate:
                try:
                    await self.helper_peer(aid)
                except Exception as e:
                    self.join_failed(failures, acc, "helper bot channels", f"{type(e).__name__}: {e}")
                    return
                if aid not in self.helpers:
                    self.join_failed(failures, acc, "helper bot channels", "the helper bot is not ready")

        await asyncio.gather(*(one(a) for a in self.activatable()))

    async def promote_accounts(self, failures):
        """Join and promote only those who need it. Running work is never stopped."""
        owner, boss = self.owner()
        group = await self.target_group(owner["id"])
        admins = {p.id async for p in boss.iter_participants(
            group, filter=types.ChannelParticipantsAdmins())}
        pending, cache = [], {}
        for acc in self.db.rows("SELECT * FROM accounts WHERE enabled=1 AND is_owner=0"):
            if acc["id"] not in self.clients or self.cleaning(acc["id"]):
                continue
            if acc["tg_id"] in admins:
                await self.attach(acc["id"])
            else:
                pending.append(acc)
        self.log(f"{len(admins)} already admins in the group; {len(pending)} accounts need promotion")
        invite = None
        if pending and not group.username:
            link = await boss(functions.messages.ExportChatInviteRequest(peer=group))
            invite = link.link.rsplit("/", 1)[-1].lstrip("+")
        # Joining is each account's own request: all of them at once. Only the promotions (one account,
        # the owner) are spaced out.
        failed, gate = set(), asyncio.Semaphore(8)

        async def joiner(acc):
            async with gate:
                try:
                    await self.join_group(acc, group, invite)
                except Exception as e:
                    failed.add(acc["id"])
                    self.join_failed(failures, acc, "the main group", f"{type(e).__name__}: {e}")

        await asyncio.gather(*(joiner(a) for a in pending))
        pending = [a for a in pending if a["id"] not in failed]
        for number, acc in enumerate(pending):
            if number:
                await asyncio.sleep(ADMIN_GAP)  # spacing between promotions
            try:
                await self.setup_one(acc, boss, group, invite, cache)
                self.log(f"{acc['name']}: promoted to admin")
                await self.attach(acc["id"])
            except errors.FloodWaitError as e:
                for left in pending[number:]:
                    failures.setdefault(left["name"], []).append("not promoted (FloodWait)")
                self.log(f"FloodWait while promoting: {e.seconds} seconds to wait. Try again later")
                return
            except errors.AdminsTooMuchError:
                for left in pending[number:]:
                    failures.setdefault(left["name"], []).append("not promoted (admin limit)")
                self.log("The group's admin limit is reached")
                return
            except Exception as e:
                failures.setdefault(acc["name"], []).append(f"not promoted ({type(e).__name__}: {e})")
                self.log(f"{acc['name']}: join/promote error ({type(e).__name__}: {e})")
        self.log("Admin setup finished")

    async def find_member(self, boss, group, acc, cache):
        """The group member of an account, found without walking the whole member list for each account."""
        try:
            return await boss.get_input_entity(acc["tg_id"])    # known from this run's cache
        except Exception:
            pass
        if acc["name"]:
            async for p in boss.iter_participants(group, search=acc["name"], limit=200):
                if p.id == acc["tg_id"]:
                    return p
        members = cache.get("members")
        if members is None or (acc["tg_id"] not in members and time.monotonic() - cache["at"] > 20):
            members = cache["members"] = {p.id: p async for p in boss.iter_participants(group)}
            cache["at"] = time.monotonic()
        return members.get(acc["tg_id"])

    async def join_group(self, acc, group, invite):
        aid, client = acc["id"], self.clients[acc["id"]]
        if await self.resolve_group(aid, use_cache=True):
            return
        try:
            if invite:
                await client(functions.messages.ImportChatInviteRequest(invite))
            else:
                await client(functions.channels.JoinChannelRequest(group.username))
        except errors.UserAlreadyParticipantError:
            pass
        if not await self.resolve_group(aid):
            raise RuntimeError("could not join the group")

    async def setup_one(self, acc, boss, group, invite, cache=None):
        aid = acc["id"]
        await self.join_group(acc, group, invite)
        user = await self.find_member(boss, group, acc, {} if cache is None else cache)
        if user is None:
            raise RuntimeError("owner cannot see this member")
        # other=True grants admin status without any management power.
        await boss(functions.channels.EditAdminRequest(
            channel=group, user_id=user,
            admin_rights=types.ChatAdminRights(other=True), rank="member"))

    def start_setup(self):
        if self.job and not self.job.done():
            raise ValueError("Setup is already running")
        self.owner()
        self.job = asyncio.create_task(self._setup_guard())

    async def _setup_guard(self):
        try:
            await self.setup_admins()
        except Exception as e:
            self.log(f"Admin setup failed: {e}")

    # ---------- run / stop ----------
    async def start(self):
        async with self.lock:
            if self.running:
                return
            if not self.db.settings()["group_id"]:
                raise ValueError("No group selected")
            owner, boss = self.owner()
            await self.target_group(owner["id"])
            cfg = self.db.settings()
            gate = asyncio.Semaphore(PARALLEL)

            async def check(aid):
                if self.cleaning(aid) or aid not in self.clients:
                    return None
                async with gate:
                    try:
                        if not await self.resolve_group(aid, use_cache=True):
                            self.status[aid] = "Not in group"
                            return None
                        self.first_names[aid] = (await self.clients[aid].get_me()).first_name or ""
                    except Exception as e:      # one broken account must not block the rest
                        self.status[aid] = f"Error: {type(e).__name__}"
                        self.log(f"Preparing account {aid}: {type(e).__name__}: {e}")
                        return None
                self.status[aid] = "online"
                return aid

            # Every enabled account sends numbers, the owner included. The owner is also the central
            # observer of the group, and catches only the spawns marked ⚜️ (divine) or 💮 (mystical).
            players = self.db.rows("SELECT id FROM accounts WHERE enabled=1")
            ready = [a for a in await asyncio.gather(*(check(p["id"]) for p in players)) if a]
            if not ready:
                raise ValueError("No account is ready")
            # Resolved once here, so each incoming message is checked with no network call.
            game = await boss.get_entity(cfg["game_bot"])
            if not getattr(game, "bot", False):
                raise ValueError("The game bot ID does not belong to a bot")
            self.game_id = game.id
            self.helpers.clear()
            self.backups.clear()
            self.cool.clear()
            self.hold_until = 0.0
            self.owed.clear()
            self.due.clear()
            self.streak.clear()
            self.restore_limits()
            self.queue = asyncio.Queue()
            self.latest = 0
            self.spawn_media.clear()
            self.replies.clear()
            self.rejects.clear()
            self.waiters.clear()
            self.engaged.clear()
            self.asking.clear()
            self.busy = 0
            self.idle.set()
            self.active = set()
            self.last_spawn, self.alerted = time.monotonic(), False
            self.running = True
            for kind in (events.NewMessage, events.MessageEdited):
                boss.add_event_handler(self.on_group_message, kind(chats=int(cfg["group_id"])))
            self.boss = boss
            self.senders = {}
            for i, aid in enumerate(ready):
                self.spawn_sender(aid, i * (60 / START_RATE) / len(ready))
            self.workers = [asyncio.create_task(self.coordinator()) for _ in range(WORKERS)]
            self.poll_task = self.spawn_bg(self.poller())
            self.warmup = asyncio.create_task(self.warm_helpers(ready))
            self.supreme.resync()
            self.rotation.resume()
            self.multi.start()
            await self.restart_archive()
            self.log(f"Started with {len(ready)} accounts")

    async def stop(self):
        self.multi.stop()
        async with self.lock:
            if not self.running:
                return
            self.running = False
            if self.probe.get("state") in ("last", "next"):
                self.probe.update(state="Cancelled", pending=[])
            self.supreme.stop()
            self.rotation.stop()
            self.boss.remove_event_handler(self.on_group_message)
            tasks = [t for t in (*self.senders.values(), *self.workers, self.warmup, *self.bg) if t]
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.senders, self.workers = {}, []
            self.waiters.clear()
            self.engaged.clear()
            self.asking.clear()
            self.active = set()
            self.log("Stopped")

    # ---------- archive ----------
    async def restart_archive(self):
        """(Re)start the archive worker; used on start and when the archive group changes."""
        if self.archive_task:
            self.archive_task.cancel()
            await asyncio.gather(self.archive_task, return_exceptions=True)
            self.archive_task = None
        self.archive_stats.clear()
        if self.running and self.db.settings()["archive_group"].strip():
            self.archive_queue = asyncio.Queue()
            self.archive_task = self.spawn_bg(archive.run(self))
        else:
            self.archive_stats["state"] = "Off"

    def archive_add(self, message):
        if self.archive_task and not self.archive_task.done():
            self.archive_queue.put_nowait(message)

    # ---------- gifts (/cgift) ----------
    async def start_gifts(self, levels):
        """Give the characters of one or more rarity levels away, one account and one character at a time."""
        if self.gift_task and not self.gift_task.done():
            raise ValueError("Gifting is already running")
        if getattr(self, "market_task", None) and not self.market_task.done():
            raise ValueError("A black market transfer is running")
        if giftroom.purge_busy(self):
            raise ValueError("Old transfer groups are being removed; try again when it is done")
        if isinstance(levels, str):
            levels = levels.split(",")
        levels = frozenset(x.strip() for x in (levels or []) if x and x.strip())
        if not levels or not levels <= set(gifts.LEVELS):
            raise ValueError("Pick at least one level: " + ", ".join(gifts.LEVELS))
        self.owner()
        self.gift_stats.clear()
        self.gift_stats.update(state="Preparing", level=", ".join(sorted(levels)), done=0, failed=0, total=0)
        self.gift_task = asyncio.create_task(gifts.run(self, levels))
        self.gift_task.add_done_callback(lambda _: self.mirror_now.set())     # check the statuses at once

    async def cancel_gifts(self):
        if self.gift_task and not self.gift_task.done():
            self.gift_task.cancel()
            await asyncio.gather(self.gift_task, return_exceptions=True)

    async def sync_gifts(self):
        """The panel's check button: match the list with the archive and repair SOLD / GIFTED. Runs in the
        background, because editing a large archive takes longer than a web request."""
        if self.gift_task and not self.gift_task.done():
            raise ValueError("Gifting is already running")
        if self.check_task and not self.check_task.done():
            raise ValueError("The check is already running")
        self.owner()

        async def check():
            self.log("📚 Checking the archive statuses…")
            try:
                self.status_report = None
                added, removed = await mirror.run(self)
                r = self.status_report
                if r is None:
                    self.log("📚 The check did not run (no archive set, or a transfer is running)")
                    return
                self.log(f"📚 Check finished: {r['fixed']} changed from SOLD to GIFTED, {r['failed']} could not "
                         f"be edited, {r['sold']} stay SOLD ({added} added, {removed} removed)")
            except Exception as e:
                self.log(f"📚 Check failed ({type(e).__name__}: {e})")

        self.check_task = self.spawn_bg(check())

    def flooded(self, aid):
        return self.flood.get(aid, 0) > time.time()

    def on_flood(self, aid, seconds):
        self.owed.pop(aid, None)
        brain.note_flood(seconds)               # the whole panel paces itself down a little
        self.flood[aid] = max(self.flood.get(aid, 0), time.time() + seconds + 1)   # never shortened
        minutes = int(self.db.settings().get("flood_slow_minutes") or 0)
        note = ""
        if minutes:     # the half speed starts when the FloodWait ends; a new one restarts it, never quarters
            self.slowed[aid] = self.flood[aid] + minutes * 60
            self.calm_since[aid] = time.monotonic()
            note = f"; half speed for {minutes} min after it"
        else:
            self.slow_down(aid)
        self.log(f"{self.db.account(aid)['name']}: FloodWait {seconds} s{note}")

    def speed_cfg(self, aid):
        """Speed settings of one account (cached; changed from the panel)."""
        if aid not in self.speeds:
            acc = self.db.account(aid) or {}
            low = int(acc.get("speed_min") or MIN_RATE)
            self.speeds[aid] = {"mode": acc.get("speed_mode") or "auto", "min": low,
                                "max": max(low, int(acc.get("speed_max") or MAX_RATE)),
                                "fixed": int(acc.get("speed_fixed") or START_RATE)}
        return self.speeds[aid]

    def start_rate(self, aid):
        cfg = self.speed_cfg(aid)
        if cfg["mode"] == "manual":
            return cfg["fixed"]
        return min(max(START_RATE, cfg["min"]), cfg["max"])

    async def set_speed(self, aid, body):
        """Manual: one fixed speed. Auto: starts at the lower end of the range, +1 per calm
        period up to the upper end, and falls back to the lower end after any limit."""
        self.apply_speed(aid, self.speed_body(body))

    async def set_speed_all(self, body):
        """The same speed settings for every account."""
        cfg = self.speed_body(body)
        ids = [r["id"] for r in self.db.rows("SELECT id FROM accounts")]
        for aid in ids:
            self.apply_speed(aid, cfg, quiet=True)
        self.log(f"Speed of all accounts ({len(ids)}): " + self.speed_text(cfg))

    @staticmethod
    def speed_text(cfg):
        return (f"manual {cfg['fixed']}/min" if cfg["mode"] == "manual"
                else f"auto {cfg['min']} to {cfg['max']}/min")

    @staticmethod
    def speed_body(body):
        mode = str(body.get("mode", "auto"))
        if mode not in ("auto", "manual"):
            raise ValueError("Speed mode must be auto or manual")
        try:
            low, high, fixed = (int(body[k]) for k in ("min", "max", "fixed"))
        except (KeyError, TypeError, ValueError):
            raise ValueError("Speeds must be whole numbers")
        bottom, top = SPEED_LIMITS
        if not all(bottom <= v <= top for v in (low, high, fixed)):
            raise ValueError(f"Speed must be between {bottom} and {top} messages per minute")
        if low > high:
            raise ValueError("The minimum cannot be greater than the maximum")
        return {"mode": mode, "min": low, "max": high, "fixed": fixed}

    def apply_speed(self, aid, cfg, quiet=False):
        self.db.run("UPDATE accounts SET speed_mode=?,speed_min=?,speed_max=?,speed_fixed=? WHERE id=?",
                    (cfg["mode"], cfg["min"], cfg["max"], cfg["fixed"], aid))
        self.speeds[aid] = dict(cfg)
        if aid in self.rates:       # applies at once to a running sender
            self.rates[aid], self.calm_since[aid] = self.start_rate(aid), time.monotonic()
        if not quiet:
            self.log(f"{self.db.account(aid)['name']}: speed " + self.speed_text(cfg))

    def hold_for_catch(self, born):
        """A character appeared: every account stops sending numbers for CATCH_DELAY seconds."""
        self.hold_until = max(self.hold_until, born + CATCH_DELAY)

    async def wait_until(self, moment):
        left = moment - time.monotonic()
        if left > 0:
            await asyncio.sleep(left)

    def boosted(self, aid, gap):
        """The gap to the next number, shortened while the account still owes paused time."""
        owed = self.owed.get(aid, 0)
        if owed <= 0 or aid in self.slowed:
            return gap
        fast = gap / (1 + CATCH_BOOST)
        self.owed[aid] = owed - (gap - fast)
        return fast

    def slow_down(self, aid):
        """After a limit an automatic account falls back to the bottom of its range;
        a manual account keeps its fixed speed (the FloodWait itself is still waited out)."""
        self.owed.pop(aid, None)        # after a limit nothing is made up
        cfg = self.speed_cfg(aid)
        if cfg["mode"] == "auto":
            self.rates[aid] = cfg["min"]
        self.calm_since[aid] = time.monotonic()

    def interval(self, aid):
        cfg = self.speed_cfg(aid)
        if cfg["mode"] == "manual":
            self.rates[aid] = cfg["fixed"]
        else:
            now = time.monotonic()
            self.rates[aid] = min(max(self.rates[aid], cfg["min"]), cfg["max"])
            if aid in self.slowed:      # no speeding up during the penalty
                self.calm_since[aid] = now
            elif now - self.calm_since[aid] >= SPEED_UP_AFTER and self.rates[aid] < cfg["max"]:
                self.rates[aid] += 1
                self.calm_since[aid] = now
        gap = 60 / self.rates[aid]
        total = int(self.db.settings().get("group_rate") or 0)
        if total:       # ceiling for all accounts together, shared by those that are sending right now
            talking = sum(1 for a in self.active if a not in self.muted and not self.flooded(a))
            gap = max(gap, 60 * talking / total)
        if aid in self.slowed:
            if time.time() < self.slowed[aid]:
                gap *= 2                # half of whatever the account would do now
            else:
                del self.slowed[aid]
                self.calm_since[aid] = time.monotonic()
                self.log(f"{self.db.account(aid)['name']}: back to normal speed")
        return gap

    def disable(self, aid, reason):
        self.active.discard(aid)
        self.status[aid] = f"Stopped: {reason}"
        if reason in TRANSIENT:     # a temporary refusal (mute, spam limit): the account is tried again later
            self.recover[aid] = time.monotonic() + RECOVER_AFTER
        self.log(f"{self.db.account(aid)['name']}: stopped ({reason})")

    def wake_spread(self):
        """After a catch all accounts wake up together: spread them over more time when there are many."""
        return min(10.0, max(2.0, len(self.active) * 0.15))

    async def sender(self, aid, offset):
        await asyncio.sleep(offset)
        while aid in self.active:
            if aid in self.muted:       # sending of this account is switched off in the panel
                await asyncio.sleep(1)
                continue
            if self.flooded(aid):
                await asyncio.sleep(max(0.5, self.flood[aid] - time.time()))
                continue
            targets, client = self.multi.targets(aid), self.clients.get(aid)
            if not targets or client is None:       # being reconnected, or every group is in slow mode
                await asyncio.sleep(1)
                continue
            if self.hold_until > time.monotonic():      # a catch is going on: stay quiet
                paused = time.monotonic()
                await self.wait_until(self.hold_until)
                await asyncio.sleep(random.uniform(*RESUME_SPREAD))
                self.owed[aid] = min(MAX_OWED, self.owed.get(aid, 0) + time.monotonic() - paused)
                continue        # everything is checked again (a new spawn may have appeared)
            began = time.monotonic()
            # every group at the same moment: one slow or broken group does not delay the others
            results = await asyncio.gather(
                *(client.send_message(p, str(random.randint(1, 10))) for _, p in targets), return_exceptions=True)
            for (gid, _), ex in zip(targets, results):
                if isinstance(ex, errors.FloodWaitError):
                    self.on_flood(aid, ex.seconds)
                elif isinstance(ex, errors.SlowModeWaitError):
                    self.multi.hold[(aid, gid)] = time.monotonic() + ex.seconds
                    if gid is None:
                        self.slow_down(aid)
                elif isinstance(ex, Exception):
                    if gid is not None:             # only that group is dropped; the next sync adds it again
                        self.multi.peers.get(aid, {}).pop(gid, None)
                        self.log(f"send error in an extra group: {type(ex).__name__}")
                    elif isinstance(ex, FATAL + DEAD):
                        self.disable(aid, type(ex).__name__)
                    else:
                        self.log(f"send error: {type(ex).__name__}: {ex}")
                        await asyncio.sleep(10)
            await asyncio.sleep(max(0, self.boosted(aid, self.interval(aid)) - (time.monotonic() - began)))

    # ---------- spawn -> catch ----------
    async def flood_retry(self, fn):
        """A short FloodWait is waited out at once instead of losing the spawn."""
        try:
            return await fn()
        except errors.FloodWaitError as e:
            if e.seconds > SHORT_FLOOD:
                raise
            await asyncio.sleep(e.seconds + 0.2)
            return await fn()

    async def to_helper(self, aid, peer, action, is_start=False):
        """Run an action towards the helper bot; unblock it first if this account blocked it."""
        try:
            return await action()
        except errors.YouBlockedUserError:
            await self.clients[aid](functions.contacts.UnblockRequest(id=peer))
            self.log(f"{self.db.account(aid)['name']}: helper bot was blocked; unblocked")
            # A new /start makes the bot talk to this account again.
            self.db.run("DELETE FROM helper_ready WHERE account_id=?", (aid,))
            if not is_start:    # when the action is itself a /start it is not sent twice
                await self.clients[aid].send_message(peer, "/start")
                await asyncio.sleep(0.3)
            return await action()

    def pushes(self, aid):
        """Does this account's client receive Telegram updates?"""
        return not LIGHT_ACCOUNTS or self.is_owner(aid)

    async def start_helper(self, aid, peer):
        """Send /start and return the bot's answer as soon as it arrives (or None)."""
        client = self.clients[aid]
        sent = await self.to_helper(aid, peer, lambda: client.send_message(peer, "/start"), is_start=True)
        try:
            return await follow.wait_reply(client, peer, sent.id, lambda m: m, START_WAIT,
                                           live=self.pushes(aid))
        except asyncio.TimeoutError:
            return None

    async def choose_english(self, aid, message):
        try:
            await asyncio.wait_for(
                message.click(filter=lambda b: "english" in (b.text or "").casefold()), CLICK_WAIT)
        except (asyncio.TimeoutError, errors.BotResponseTimeoutError):
            pass    # the press was sent; this bot just did not answer the callback
        self.log(f"{self.db.account(aid)['name']}: language set to English")

    async def onboard(self, aid, peer):
        """/start -> forced joins -> language. True once the bot is ready for forwards."""
        reply = await self.start_helper(aid, peer)
        for _ in range(3):
            if reply is None:
                return False
            needed = self.required(reply)
            if not needed and joins.is_join_prompt(reply.raw_text):
                self.log_no_link(aid, reply)
                return False
            if needed:
                await self.join_required(aid, needed)
                await self.press_joined(reply)
                reply = await self.start_helper(aid, peer)
                continue
            if joins.is_language_menu(reply):
                await self.choose_english(aid, reply)
            return True
        self.log(f"{self.db.account(aid)['name']}: could not join, the helper bot still asks to join")
        return False

    async def press_joined(self, message):
        """Some bots only unlock after their "Joined" button is pressed."""
        if not any("joined" in t.casefold() for t in joins.button_texts(message)):
            return
        try:
            await asyncio.wait_for(
                message.click(filter=lambda b: "joined" in (b.text or "").casefold()), CLICK_WAIT)
        except (asyncio.TimeoutError, errors.BotResponseTimeoutError):
            pass

    async def backup_peer(self, aid):
        async with self.helper_locks[aid]:
            if aid not in self.backups:
                bot = self.db.settings()["backup_bot"].lower()
                peer = await self.clients[aid].get_input_entity(bot)
                if not self.db.rows("SELECT 1 FROM helper_ready WHERE account_id=? AND bot=?", (aid, bot)):
                    if not await self.onboard(aid, peer):
                        return peer
                    self.db.run("INSERT OR IGNORE INTO helper_ready VALUES(?,?)", (aid, bot))
                self.backups[aid] = peer
            return self.backups[aid]

    async def helper_peer(self, aid):
        async with self.helper_locks[aid]:     # warm-up and a catch must not both onboard
            if aid not in self.helpers:
                bot = self.db.settings()["helper_bot"].lower()
                peer = await self.clients[aid].get_input_entity(bot)
                if not self.db.rows("SELECT 1 FROM helper_ready WHERE account_id=? AND bot=?",
                                    (aid, bot)):
                    if not await self.onboard(aid, peer):
                        return peer             # not cached: it will be checked again
                    self.mark_ready(aid, peer)
                self.helpers[aid] = peer
            return self.helpers[aid]

    def mark_ready(self, aid, peer):
        """Remember that this account only needs to forward from now on."""
        bot = self.db.settings()["helper_bot"].lower()
        if not self.db.rows("SELECT 1 FROM helper_ready WHERE account_id=? AND bot=?", (aid, bot)):
            self.db.run("INSERT OR IGNORE INTO helper_ready VALUES(?,?)", (aid, bot))
            self.log(f"{self.db.account(aid)['name']}: helper bot ready")
        self.helpers[aid] = peer

    async def warm_helpers(self, ids):
        """Prepare helper chats in parallel so a catch only has to forward (the owner catches too)."""
        gate = asyncio.Semaphore(PARALLEL)

        async def one(aid):
            async with gate:
                try:
                    await self.helper_peer(aid)
                    if self.db.settings()["backup_bot"].strip():
                        await self.backup_peer(aid)     # joins its chats before the first catch
                except errors.FloodWaitError as e:
                    self.on_flood(aid, e.seconds)
                except Exception as e:
                    name = (self.db.account(aid) or {}).get("name", aid)
                    self.log(f"{name}: helper bot preparation failed ({type(e).__name__}: {e})")

        await asyncio.gather(*(one(a) for a in ids))

    def required(self, msg):
        cfg = self.db.settings()
        return joins.required_joins(msg.raw_text, joins.button_urls(msg),
                                    (cfg["helper_bot"], cfg["backup_bot"], cfg["game_bot"]))

    async def join_required(self, aid, needed):
        """Join what the helper bot demands and remember it for cleanup."""
        client, name = self.clients[aid], self.db.account(aid)["name"]
        for number, ref in enumerate(needed):
            if number:
                await asyncio.sleep(0.3)
            try:
                peer_id = await joins.join(client, ref)
            except errors.InviteRequestSentError:
                raise RuntimeError(f"Joining {ref[1]} needs approval from its admin")
            except errors.FloodWaitError as e:
                self.log(f"{name}: could not join {ref[1]} (FloodWait {e.seconds}s)")
                raise
            except Exception as e:
                self.log(f"{name}: could not join {ref[1]} ({type(e).__name__}: {e})")
                raise
            if peer_id:
                self.db.run("INSERT OR IGNORE INTO protected VALUES(?,?)", (aid, peer_id))
                self.log(f"{name}: forced join done ({ref[1]})")

    async def join_gift_gate(self, aid, msg):
        """The game bot answered /cgift with its sponsor-channel gate: join the channel(s) linked in
        that reply (text links and link buttons; the panel's own bots are never joined). True when a
        join was done or the account is already a member — the caller then repeats the command."""
        needed = self.required(msg)
        name = (self.db.account(aid) or {}).get("name", aid)
        if not needed:
            links = ", ".join(u for u in joins.button_urls(msg) if u) or "no link button"
            self.log(f"{name}: the game wants the sponsor channel joined, but no usable link ({links})")
            return False
        await self.join_required(aid, needed)     # logs every join and marks the chats protected
        return True

    def log_no_link(self, aid, msg):
        links = ", ".join(u for u in joins.button_urls(msg) if u) or "no link button"
        self.log(f"{self.db.account(aid)['name']}: could not join, unsupported join button ({links})")

    def feed_add(self, kind, key=None, **data):
        """One line of the panel's chat view (spawn / our command / the game's answer / group switch)."""
        if key is not None:
            k = (self.db.settings()["group_id"], kind, key)
            if k in self.feed_keys:
                return
            self.feed_keys.append(k)
        self.feed_n += 1
        self.feed.append({"id": self.feed_n, "at": time.time(), "kind": kind, **data})

    async def on_group_message(self, event):
        await self.handle(event.message)

    async def handle(self, message, polled=False):
        """A message of the group (live event, or found by the polling safety net)."""
        if message.sender_id != self.game_id:
            return  # only the real game bot is trusted
        text = message.raw_text or ""
        if parsing.flood_minutes(text):
            self.spawn_bg(self.game_flood(message, self.peers.get(self.owner()[0]["id"])))
        if parsing.is_spawn(text):
            if message.id not in self.seen:
                self.seen.append(message.id)
                self.last_spawn, self.alerted = time.monotonic(), False
                self.idle.clear()
                tier = parsing.spawn_tier(text, message, self.emoji_tier)
                if message.id > self.latest:
                    self.latest = message.id
                    self.newer.set()            # whoever still waits for an older spawn stops at once
                    self.newer = asyncio.Event()
                self.note_media(message)
                if tier == "ignore":            # labelled ignore in Settings: never chased, the game moved on
                    asyncio.get_running_loop().call_soon(self.note_emoji, message)
                    self.log(f"Character spawned (message {message.id}) 🚫 ignored emoji; not chased")
                    return
                born = time.monotonic()
                self.hold_for_catch(born)
                self.due[message.id] = born + CATCH_DELAY
                while len(self.due) > 100:
                    self.due.pop(next(iter(self.due)))
                self.queue.put_nowait((message.id, born, tier))     # first: the name is asked at once
                self.log(f"Character spawned (message {message.id})" + (" [found by polling]" if polled else "")
                         + {"legendary": " 🟡 legendary", "divine": " ⚜️ divine", "mystical": " 💮 mystical",
                            "supreme": " ❓ supreme", "cataphract": " 🛡️ cataphract",
                            "crossverse": " 🌀 crossverse"}.get(tier, ""))
                asyncio.get_running_loop().call_soon(self.note_emoji, message)
                self.feed_add("spawn", key=message.id, msg=message.id, tier=tier, text=" ".join(text.split())[:200])
        elif parsing.is_success(text):
            if polled and message.id in self.done:
                return
            if not polled:
                self.done.append(message.id)
            self.archive_add(message)
            d = parsing.parse_details(text)
            self.feed_add("caught", key=message.id, msg=message.id, reply=message.reply_to_msg_id,
                          name=d["name"], char_id=d["char_id"], rarity=d["rarity"], anime=d["anime"],
                          by=archive.greeted_name(text))
            mentioned = {e.user_id for e in (message.entities or [])
                         if isinstance(e, types.MessageEntityMentionName)}
            # Kept in case it arrives before send_message returns.
            self.replies.append((message.id, message.reply_to_msg_id, text, mentioned))
            self.ledger(message, text, mentioned)
            self.check_confirmation()
        elif message.reply_to_msg_id:
            # The game answered a command of ours with something that is not a success.
            self.rejects.append((message.reply_to_msg_id, text))
            self.feed_add("reply", key=message.id, msg=message.id, reply=message.reply_to_msg_id,
                          text=" ".join(text.split())[:200])
            self.check_rejects()

    def saved_floods(self):
        """{account id: wall time} of game-bot pauses that still run; they survive a restart."""
        out = {}
        for item in self.db.settings().get("game_flood", "").split(","):
            aid, _, until = item.partition(":")
            if aid.isdigit() and until.isdigit() and int(until) > time.time():
                out[int(aid)] = int(until)
        return out

    async def game_flood(self, message, peer):
        """The game bot ignores one account for some minutes: it sends and catches nothing meanwhile."""
        key = ("flood", message.chat_id, message.id)
        if key in self.feed_keys:
            return
        self.feed_keys.append(key)
        ids = {x.user_id for x in (message.entities or []) if isinstance(x, types.MessageEntityMentionName)}
        if message.reply_to_msg_id and peer is not None:
            parent = await self.boss.get_messages(peer, ids=message.reply_to_msg_id)
            if parent:
                ids.add(parent.sender_id)
        seconds = parsing.flood_minutes(message.raw_text) * 60
        hits = [a for a in self.db.rows("SELECT * FROM accounts") if a["tg_id"] in ids]
        for acc in hits:
            self.on_flood(acc["id"], seconds)
            saved = self.saved_floods()
            saved[acc["id"]] = time.time() + seconds
            self.db.set("game_flood", ",".join(f"{a}:{u:.0f}" for a, u in saved.items()))
            self.log(f"⛔️ {acc['name']}: ignored by the game bot; paused {seconds // 60} minutes")
        if not hits:
            self.log("⛔️ Flood notice of the game bot for someone who could not be matched to an account")

    def reset_group_state(self):
        """The game group was replaced: message ids start again from 1 there, so everything that is
        keyed by a message id of the old group (or compares ids) must be forgotten."""
        for table in (self.seen, self.done, self.replies, self.rejects, self.cmds, self.spawn_media,
                      self.spawn_emoji):
            table.clear()
        while not self.queue.empty():
            self.queue.get_nowait()
        self.latest, self.last_cmd = 0, None
        if self.probe.get("state") == "last":     # its queue entry is gone: check on the next spawn
            self.probe["state"] = "next"
        self.newer.set()                    # whoever still waits for an old spawn stops at once
        self.newer = asyncio.Event()
        self.last_spawn, self.alerted = time.monotonic(), False
        if self.busy <= 0:
            self.idle.set()

    def key(self, msg_id):
        return f"{self.db.settings()['group_id']}:{msg_id}"

    def ledger(self, message, text, mentioned):
        """The one place that writes a catch down, whoever is waiting for it: a success message is
        matched to our command (it replies to it) or to the account it greets by profile link, and
        recorded once. A confirmation that arrives after our timeout is therefore not lost."""
        reply = message.reply_to_msg_id
        hit = self.cmds.get(reply) if reply else None
        aid, spawn_id = hit if hit else (None, None)
        if aid is None and mentioned:
            for r in self.db.rows("SELECT id,tg_id FROM accounts"):
                if r["tg_id"] in mentioned:
                    aid = r["id"]
                    break
        acc = self.db.account(aid) if aid is not None else None
        if not acc:
            return
        details = parsing.parse_details(text)
        if not (details["name"] or details["char_id"]):
            return
        details["msg_key"] = self.key(message.id)
        if not self.record(acc, details, spawn_id):
            return                  # already written
        self.cool.pop(acc["id"], None)
        self.clear_limit(acc["id"])
        if reply not in self.waiters:   # nobody is waiting for it: it came late
            self.check_daily(acc)
            self.log(f"✅ {acc['name']} caught (confirmation came late): {details['name'] or '?'}")

    def check_confirmation(self):
        for command_id, (name, unique, future, tg_id) in list(self.waiters.items()):
            for msg_id, reply_to, text, mentioned in self.replies:
                if future.done():
                    break
                # Either a reply to our command, or a later non-reply that greets this account: by the
                # profile link in the greeting, or (only when no other account shares the first name) by name.
                if reply_to == command_id or (reply_to is None and msg_id > command_id and (
                        tg_id in mentioned or (unique and len(self.waiters) == 1 and parsing.names_account(text, name)))):
                    future.set_result((msg_id, text))

    def check_rejects(self):
        for command_id, (_, _, future, _) in list(self.waiters.items()):
            mine = [text for reply_to, text in self.rejects if reply_to == command_id]
            if not mine or future.done():
                continue
            if any(parsing.is_limit(t) for t in mine):
                future.set_exception(GameLimited())     # definitive: no success can follow
                continue
            # A success may still follow right behind; only then is it a rejection.
            asyncio.get_running_loop().call_later(REJECT_GRACE, self.reject, future, mine[0])

    @staticmethod
    def reject(future, text):
        if not future.done():
            future.set_exception(GameRejected(" ".join(text.split())[:80] or "?"))

    async def coordinator(self):
        """WORKERS of these run side by side, so one slow catch does not make the next spawn wait."""
        while True:
            spawn_id, born, tier = await self.queue.get()
            self.busy += 1
            try:
                if spawn_id == "probe":
                    async with self.probe_lock:
                        await self.probe_last()
                elif time.monotonic() - born > SPAWN_TTL:
                    self.log(f"Spawn {spawn_id} is stale; skipped")
                else:
                    await self.catch(spawn_id, born, tier)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.log(f"Catch error: {type(e).__name__}: {e}")
            finally:
                self.busy -= 1
                if self.queue.empty() and self.busy <= 0:
                    self.idle.set()

    async def poll_pause(self):
        """POLL_EVERY, cut short once a /catch of ours is waiting for its confirmation."""
        began = time.monotonic()
        while True:
            left = (min(POLL_WAITING, POLL_EVERY) if self.waiters else POLL_EVERY) - (time.monotonic() - began)
            if left <= 0:
                return
            await asyncio.sleep(min(left, 0.1))

    async def poller(self):
        """Safety net: Telegram sometimes stops delivering a group's updates without any error. The
        owner therefore also reads the latest messages now and then; spawns and confirmations that
        the live handler missed go through the same path (duplicates are ignored)."""
        try:
            owner, boss = self.owner()
            group = self.peers.get(owner["id"])
            first = await boss.get_messages(group, limit=1)
            last = first[0].id if first else 0
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.log(f"Polling could not start: {type(e).__name__}: {e}")
            return
        failures = 0
        while True:
            await self.poll_pause()
            try:
                msgs = await asyncio.wait_for(follow.newer_than(boss, group, last, POLL_PAGES), 30)
                if msgs:
                    last = msgs[-1].id
                for m in msgs:
                    if m.sender_id != self.game_id:
                        continue
                    if (parsing.is_spawn(m.raw_text or "")
                            and (datetime.now(timezone.utc) - m.date).total_seconds() > SPAWN_TTL):
                        continue        # too old to chase
                    await self.handle(m, polled=True)
                failures = 0
            except asyncio.CancelledError:
                raise
            except errors.FloodWaitError as e:
                self.log(f"Polling: FloodWait {e.seconds}s")
                await asyncio.sleep(e.seconds + 1)
            except Exception as e:
                failures += 1
                if failures in (1, 10):
                    self.log(f"Polling: {type(e).__name__}: {e}")

    @contextlib.contextmanager
    def engage(self, aid):
        self.engaged[aid] += 1
        try:
            yield
        finally:
            self.engaged[aid] -= 1

    def eligible(self, tried, tier="", sending=False):
        """The accounts that count right now: sending numbers, not tried, not in FloodWait, not resting,
        not limited, catching mode fits. Everyone else does not take part until that changes.
        sending: an account that only waits for its own helper answer can still send a /catch."""
        now = time.monotonic()
        rows = self.db.cached("SELECT id,name,score,is_owner,catch_mode FROM accounts WHERE enabled=1")

        def free(aid):
            return self.engaged[aid] <= (self.asking[aid] if sending else 0)

        return [a for a in rows if a["id"] in self.active and a["id"] not in tried
                and not self.flooded(a["id"]) and self.cool.get(a["id"], 0) <= now
                and self.limited.get(a["id"], 0) <= now and self.accepts(a, tier)
                and (a["is_owner"] or free(a["id"]))]

    def choose(self, tried, tier="", sending=False):
        """The account that sends the /catch: the fairest eligible one, helper-ready first.
        A divine / mystical / supreme spawn goes to the owner first."""
        ok = self.eligible(tried, tier, sending)
        if tier:
            boss = [a for a in ok if a["is_owner"]]
            if boss:
                return boss[0]
            if tier in SPECIAL:
                self.log("⚠️ The owner is not available for this special spawn: " + self.owner_state(tried, tier))
            ok = [a for a in ok if not a["is_owner"]]
            # Accounts set up for exactly this kind of spawn come before the all-round ones.
            ok = [a for a in ok if (a["catch_mode"] or "default") != "default"] or ok
        if sending:
            # The command is already in hand, so helper-readiness is irrelevant: any free account may send it.
            return self.lean_pick(ok) if (ok and PICK_RANDOM) else pick(ok)
        ready = [a for a in ok if a["id"] in self.helpers]
        return pick(ready or ok)

    def lean_pick(self, ok):
        """Random, but an account that answers faster is somewhat more likely (at most 4x). Nobody is ever
        excluded, so the load still spreads over every free account and no daily limit is burnt by one."""
        if not WEIGHTED or len(ok) == 1 or not self.lat:
            return random.choice(ok)
        seen = sorted(self.lat.values())
        mid = max(seen[len(seen) // 2], 0.05)
        weights = [min(2.0, max(0.5, mid / max(self.lat.get(a["id"], mid), 0.05))) for a in ok]
        return random.choices(ok, weights)[0]

    def pool_soon(self, tried, tier=""):
        """True when some account that could take this spawn is only busy with something else or resting
        for a moment (not limited, not in FloodWait): worth waiting POOL_WAIT seconds for."""
        now = time.monotonic()
        for a in self.db.cached("SELECT id,name,score,is_owner,catch_mode FROM accounts WHERE enabled=1"):
            aid = a["id"]
            if (aid in self.active and aid not in tried and not self.flooded(aid)
                    and self.limited.get(aid, 0) <= now and self.accepts(a, tier)
                    and (self.engaged[aid] > 0 or 0 < self.cool.get(aid, 0) - now <= POOL_WAIT)):
                return True
        return False

    def rested(self, tried, tier=""):
        """Last resort once the /catch command is in hand: an account that is only 'resting' after an earlier
        error is still better than dropping a spawn whose name was already found. Limited, FloodWait,
        tried and busy accounts stay out. The one that rests the shortest goes first."""
        now = time.monotonic()
        rows = self.db.cached("SELECT id,name,score,is_owner,catch_mode FROM accounts WHERE enabled=1")
        ok = [a for a in rows if a["id"] in self.active and a["id"] not in tried and not self.flooded(a["id"])
              and self.limited.get(a["id"], 0) <= now and self.accepts(a, tier)
              and self.engaged[a["id"]] <= self.asking[a["id"]]]
        if tier in SPECIAL:
            ok = [a for a in ok if a["is_owner"]] or ok
        else:
            ok = [a for a in ok if not a["is_owner"]] or ok
        ok.sort(key=lambda a: (self.cool.get(a["id"], 0), random.random()))
        return ok[0] if ok else None

    async def pick_sender(self, command, boss, tried, tier, spawn_id):
        """The account that sends the /catch we already hold. Never gives up at once: it looks again for up to
        POOL_WAIT seconds, and falls back to an account that is only resting, so a found name is not wasted."""
        deadline = time.monotonic() + POOL_WAIT
        while True:
            acc = self.sender_for(command, boss, tried, tier)
            if acc:
                return acc
            acc = self.rested(tried, tier)
            if acc:
                self.log(f"⚠️ Every free account is busy; {acc['name']} (resting) sends it")
                return acc
            if (time.monotonic() >= deadline or not self.pool_soon(tried, tier)
                    or (ONLY_LATEST and spawn_id < self.latest)):
                return None
            await asyncio.sleep(0.05)

    # ---------- premium (custom) emoji that mark special spawns ----------
    def load_emoji(self):
        # Real tiers steer the catch; 'ignore' wins over every text mark: that spawn is never chased.
        self.emoji_tier = {r["doc_id"]: ("ignore" if r["tier"] == "ignore" else r["tier"])
                           for r in self.db.rows("SELECT doc_id,tier FROM emoji")
                           if r["tier"] in TIERS or r["tier"] == "ignore"}

    def note_emoji(self, message):
        """Remember every custom emoji of a spawn message; its picture is fetched in the background."""
        try:
            found = message.get_entities_text(types.MessageEntityCustomEmoji)
        except Exception:
            return
        ids, fresh = [], []
        for ent, shown in found:
            did = ent.document_id
            ids.append(did)
            have = self.db.rows("SELECT doc_id,thumb FROM emoji WHERE doc_id=?", (did,))
            self.db.run("INSERT INTO emoji(doc_id,fallback,seen,last) VALUES(?,?,1,?) ON CONFLICT(doc_id) "
                        "DO UPDATE SET seen=seen+1, last=excluded.last, fallback=excluded.fallback",
                        (did, shown, time.time()))
            if not have:
                self.log(f"New premium emoji {shown} in a spawn; label it in Settings → Special emojis")
            if not have or not have[0]["thumb"]:
                fresh.append(did)
        if ids:
            self.spawn_emoji[message.id] = ids
            while len(self.spawn_emoji) > 300:
                self.spawn_emoji.popitem(last=False)
        if fresh:
            self.spawn_bg(self.fetch_emoji(fresh))

    async def store_thumb(self, client, doc):
        data = await client.download_media(doc, file=bytes, thumb=-1)
        if data:
            mime = "image/webp" if data[:4] == b"RIFF" else "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"
            self.db.run("UPDATE emoji SET thumb=?, mime=? WHERE doc_id=?", (data, mime, doc.id))

    async def import_pack(self, links):
        """Load several emoji packs (https://t.me/addemoji/Name, one or many links) to pick the levels from."""
        names = re.findall(r"(?:addemoji|addstickers)(?:/|\?set=)(\w{3,64})", links or "")
        names = list(dict.fromkeys(names or re.findall(r"^\s*(\w{3,64})\s*$", links or "", re.M)))
        if not names:
            raise ValueError("Enter emoji pack links like https://t.me/addemoji/Name")
        _, client = self.owner()
        gate, total, failed = asyncio.Semaphore(6), 0, []

        async def thumb(doc):
            async with gate:
                try:
                    await self.store_thumb(client, doc)
                except Exception:
                    pass

        for name in names[:10]:
            try:
                res = await client(functions.messages.GetStickerSetRequest(
                    stickerset=types.InputStickerSetShortName(short_name=name), hash=0))
            except Exception as e:
                failed.append(f"{name}: {type(e).__name__}")
                continue
            for doc in res.documents:
                alt = next((getattr(a, "alt", "") for a in doc.attributes if getattr(a, "alt", "")), "")
                self.db.run("INSERT INTO emoji(doc_id,fallback,seen,last,pack) VALUES(?,?,0,?,?) "
                            "ON CONFLICT(doc_id) DO UPDATE SET pack=excluded.pack",
                            (doc.id, alt, time.time(), name))
            await asyncio.gather(*(thumb(d) for d in res.documents))
            total += len(res.documents)
        self.log(f"Emoji packs: {total} emoji loaded" + (f"; failed: {', '.join(failed)}" if failed else ""))
        if failed and not total:
            raise ValueError("; ".join(failed))
        return total

    async def fetch_emoji(self, ids):
        try:
            _, client = self.owner()
            docs = await client(functions.messages.GetCustomEmojiDocumentsRequest(document_id=ids))
            for doc in docs:
                await self.store_thumb(client, doc)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.log(f"Could not fetch a premium emoji picture: {desc(e)}")

    def learn_emoji(self, spawn_id, rarity):
        """After a catch: count which rarity each custom emoji of that spawn went with (a suggestion only)."""
        ids = self.spawn_emoji.get(spawn_id)
        if not ids:
            return
        level = gifts.level_of(rarity)
        key = level if level in TIERS else "other"
        for did in set(ids):
            row = self.db.rows("SELECT stats FROM emoji WHERE doc_id=?", (did,))
            if row:
                stats = json.loads(row[0]["stats"] or "{}")
                stats[key] = stats.get(key, 0) + 1
                self.db.run("UPDATE emoji SET stats=? WHERE doc_id=?", (json.dumps(stats), did))

    def record(self, acc, details, spawn_id):
        """-> True when the catch was new: the same success message is never written twice."""
        if not self.db.record_catch(acc, details):
            return False
        try:
            self.learn_emoji(spawn_id, details.get("rarity", ""))
        except Exception:
            pass
        return True

    @staticmethod
    def accepts(acc, tier=""):
        """May this account catch a spawn of this tier ('' = ordinary)?"""
        if tier == "ignore":
            return False
        modes = set((acc.get("catch_mode") or "default").split(","))
        if "default" in modes:
            return (tier in SPECIAL) if acc["is_owner"] else True
        if "none" in modes:
            return False
        if tier:
            return ("premium" in modes and tier in SPECIAL) or tier in modes
        return "ordinary" in modes

    def owner_state(self, tried=(), tier=""):
        """Why the owner cannot catch right now (for the log)."""
        now = time.monotonic()
        row = self.db.rows("SELECT id,enabled FROM accounts WHERE is_owner=1")
        if not row:
            return "owner not logged in"
        aid = row[0]["id"]
        if not row[0]["enabled"]:
            return "owner is disabled"
        if aid not in self.active:
            return "owner is not working (" + str(self.status.get(aid, "?")) + ")"
        mode = self.db.account(aid).get("catch_mode") or "default"
        if tier in SPECIAL and not self.accepts({"is_owner": 1, "catch_mode": mode}, tier):
            return f"owner catching mode ({mode}) does not take this spawn"
        if aid in tried:
            return "already tried for this spawn"
        if self.flooded(aid):
            return "FloodWait"
        if self.cool.get(aid, 0) > now:
            return "resting after an error"
        if self.limited.get(aid, 0) > now:
            return "daily limit reached"
        return "unknown"

    def owner_ready(self):
        """The owner's account row when it may catch right now, else None."""
        now = time.monotonic()
        for a in self.db.rows("SELECT id,name,score,is_owner,catch_mode FROM accounts "
                              "WHERE enabled=1 AND is_owner=1"):
            aid = a["id"]
            if not ({"default", "ordinary"} & set((a["catch_mode"] or "default").split(","))):
                return None     # the owner is set to premium-only / off: no wish-list catching
            if (aid in self.active and not self.flooded(aid) and self.cool.get(aid, 0) <= now
                    and self.limited.get(aid, 0) <= now):
                return a
        return None

    async def preview(self, acc, spawn_id, race=None):
        """Ask the helper bot through this account only; the answer can be reused by any account."""
        aid = acc["id"]
        try:
            return await self.ask_helper(aid, spawn_id)
        except errors.FloodWaitError as e:
            self.on_flood(aid, e.seconds)
        except FATAL + DEAD as e:
            self.disable(aid, type(e).__name__)
        except asyncio.CancelledError:
            self.cool[aid] = max(self.cool.get(aid, 0), time.monotonic() + HELPER_QUIET)
            raise
        except Exception as e:
            if race and race.get("won"):    # the name was already found: only a short rest, not a failure
                self.cool[aid] = max(self.cool.get(aid, 0), time.monotonic() + HELPER_QUIET)
            else:
                self.log(f"❌ {acc['name']}: helper bot gave no answer for the name check ({desc(e)})")
                self.fail(aid, rest=True)
        return None

    # ---------- picture memory: a picture that was caught before needs no helper bot ----------
    def note_media(self, message):
        media = getattr(message, "photo", None) or getattr(message, "document", None)
        media_id = getattr(media, "id", None)
        if media_id:
            self.spawn_media[message.id] = str(media_id)
            while len(self.spawn_media) > 100:
                self.spawn_media.popitem(last=False)

    def recall(self, spawn_id):
        """The /catch command for a picture whose name the game has already confirmed, else None.
        Answered from RAM: no database and no helper bot on this path."""
        hit = self.known.get(self.spawn_media.get(spawn_id))
        if not hit:
            self.cache_stat["miss"] += 1
            return None
        self.cache_stat["hit"] += 1
        return f"/catch@{self.db.settings()['game_bot']} {hit[0]}"

    def remember(self, spawn_id, command, char_id=""):
        media = self.spawn_media.get(spawn_id)
        self.unanswered.pop(media, None)
        parts = command.split(None, 1)
        if media and len(parts) == 2:
            self.known[media] = (parts[1], str(char_id or ""))
            self.db.run_later("INSERT OR REPLACE INTO known(media,name,char_id) VALUES(?,?,?)",
                              (media, parts[1], str(char_id or "")))

    def forget(self, spawn_id):
        media = self.spawn_media.get(spawn_id)
        if media and self.known.pop(media, None):
            self.db.run_later("DELETE FROM known WHERE media=?", (media,))

    def perf_view(self):
        """Numbers for the panel: how often the picture memory answered, and how fast catches were."""
        hit, miss = self.cache_stat["hit"], self.cache_stat["miss"]
        fast = sorted(self.speed)
        return {"known": len(self.known), "hits": hit, "misses": miss,
                "rate": round(100 * hit / (hit + miss)) if hit + miss else None,
                "n": len(fast), "avg": round(sum(fast) / len(fast), 2) if fast else None,
                "best": round(fast[0], 2) if fast else None,
                "median": round(fast[len(fast) // 2], 2) if fast else None}

    def replaced(self, spawn_id):
        if ONLY_LATEST and spawn_id < self.latest:
            self.log(f"Spawn {spawn_id} was replaced by a newer one; dropped")
            return True
        return False

    def ask_in_background(self, acc, spawn_id, state):
        """One helper question. The account does not start another one until this answer is in, also when
        another account was faster: it takes its own late answer, so it cannot be mixed up with the next."""
        aid = acc["id"]
        self.engaged[aid] += 1
        self.asking[aid] += 1
        job = self.spawn_bg(self.preview(acc, spawn_id, state))

        def release(_):
            for counter in (self.engaged, self.asking):
                if counter[aid] > 0:
                    counter[aid] -= 1

        job.add_done_callback(release)
        return job

    async def race(self, boss, tried, tier, spawn_id):
        """Every eligible account asks the helper bot at the same moment; the first usable answer wins.
        The "ask_parallel" setting can cap how many (0 = all).
        `boss`: the owner, when it takes part to look for wish-list names.
        -> (True, command) | (True, None) nobody answered | (False, None) nobody is eligible"""
        askers = self.eligible(tried, tier)
        # Everyone may still be waiting for the answer about the previous spawn, or be busy with another
        # spawn, or rest for a few seconds: the first account that becomes free takes this spawn
        # (instead of the spawn being dropped with "no account is ready").
        waited_from = time.monotonic()
        while not askers and not boss and not (ONLY_LATEST and spawn_id < self.latest):
            if +self.asking:
                cap = int(self.db.settings()["helper_timeout"])
            elif self.pool_soon(tried, tier):
                cap = POOL_WAIT
            else:
                break
            if time.monotonic() - waited_from >= cap:
                break
            await asyncio.sleep(0.05)
            askers = self.eligible(tried, tier)
        askers.sort(key=lambda a: (not (tier and a["is_owner"]), a["id"] not in self.helpers,
                                   a["score"], random.random()))
        cap = int(self.db.settings().get("ask_parallel") or 0)
        spare = []
        if cap:
            askers, spare = askers[:cap], askers[cap:]
        if boss and all(a["id"] != boss["id"] for a in askers):
            askers.insert(0, boss)
        if ONLY_LATEST and spawn_id < self.latest:
            return True, None
        if not askers:
            return False, None
        stop = asyncio.ensure_future(self.newer.wait())
        watched = {stop} if ONLY_LATEST else set()
        state = {}
        pending = {self.ask_in_background(a, spawn_id, state) for a in askers}
        began = time.monotonic()
        try:
            while pending:
                pause = max(0, HEDGE_AFTER - (time.monotonic() - began)) if spare else None
                done, _ = await asyncio.wait(pending | watched, timeout=pause,
                                             return_when=asyncio.FIRST_COMPLETED)
                if stop in done and ONLY_LATEST:
                    break
                for job in done & pending:
                    pending.discard(job)
                    if not job.cancelled() and job.result():
                        state["won"] = True
                        return True, job.result()
                if spare and time.monotonic() - began >= HEDGE_AFTER:   # capped and slow: one more
                    pending.add(self.ask_in_background(spare.pop(0), spawn_id, state))
                    spare = []
                    self.log("The helper bot is slow; one more account asks too")
            return True, None
        finally:
            stop.cancel()

    def sender_for(self, command, boss, tried, tier):
        """Which account sends the /catch we now have: a wish-list name goes to the owner, a special
        spawn to the owner first, everything else to the fairest eligible account."""
        if boss and parsing.command_name(command) in parsing.parse_wanted(
                self.db.settings().get("owner_wanted", "")):
            self.log(f"⭐ {parsing.command_name(command)} is on the owner's list; the owner catches it")
            return boss
        return self.choose(tried, tier, sending=True)

    # ---------- limit check of every account ----------
    def probe_view(self):
        names = lambda ids: [(self.db.account(i) or {}).get("name", str(i)) for i in ids]
        p = self.probe
        if not p:
            return {}
        return {"state": p["state"], **{k: names(p[k]) for k in ("pending", "free", "limited", "unknown")},
                "caught": names(p["caught"])}

    async def start_probe(self):
        """Every account sends /catch for the LAST character: the game answers a limited account with
        its limit message, anyone else with something else. If an account really catches it, the
        accounts still untested go on with the next spawn."""
        if not self.running:
            raise ValueError("Press Start first")
        if self.probe.get("state") in ("last", "next"):
            raise ValueError("A limit check is already running")
        pend = [a["id"] for a in self.db.rows(
            "SELECT id FROM accounts WHERE enabled=1 ORDER BY is_owner DESC, id") if a["id"] in self.active]
        if not pend:
            raise ValueError("No active account")
        self.probe = {"state": "last" if self.last_cmd else "next", "pending": pend,
                      "free": [], "limited": [], "unknown": [], "caught": []}
        if self.last_cmd:
            self.log(f"Limit check of {len(pend)} accounts started on the last character")
            self.idle.clear()
            self.queue.put_nowait(("probe", time.monotonic(), ""))
        else:
            self.log("No character yet; the limit check will run on the next spawn")

    async def cancel_probe(self):
        if self.probe.get("state") in ("last", "next"):
            self.probe.update(state="Cancelled", pending=[])
            self.log("Limit check cancelled")

    def probe_mark(self, aid, result, note=""):
        p = self.probe
        if aid in p["pending"]:
            p["pending"].remove(aid)
        key = "free" if result == "caught" else result
        p[key].append(aid)
        if result == "caught":
            p["caught"].append(aid)
        label = {"caught": "✅ caught (no limit)", "free": "🟢 no limit", "limited": "🔴 limit reached",
                 "unknown": "⚪ unknown"}[result]
        self.log(f"Limit check · {self.db.account(aid)['name']}: {label}" + (f" ({note})" if note else ""))

    def probe_finish(self):
        p = self.probe
        if p.get("pending") or p.get("state") not in ("last", "next"):
            return
        p["state"] = "Finished"
        self.log(f"Limit check finished · no limit: {len(p['free'])} · limited: {len(p['limited'])} · unknown: {len(p['unknown'])}")

    async def probe_one(self, acc, spawn_id, command):
        """-> 'caught' | 'free' | 'limited' | 'unknown' (and the game's words for the log)."""
        aid = acc["id"]
        try:
            with self.engage(aid):
                await self.wait_until(self.due.get(spawn_id, 0))
                details = await self.submit(aid, spawn_id, command)
        except GameLimited:
            self.set_limit(aid, tz.limit_wait())
            return "limited", ""
        except GameRejected as e:       # the game answered, but not with its limit message
            self.clear_limit(aid)
            return "free", str(e)
        except errors.FloodWaitError as e:
            self.on_flood(aid, e.seconds)
        except FATAL + DEAD as e:
            self.disable(aid, type(e).__name__)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            return "unknown", desc(e)
        else:
            self.clear_limit(aid)
            self.cool.pop(aid, None)
            self.proof[aid] = tz.last_reset_ts()    # a real catch: the local 25 rule no longer applies today
            self.record(acc, details, spawn_id)
            return "caught", details["name"]
        return "unknown", "FloodWait/error"

    async def probe_last(self):
        p = self.probe
        if p.get("state") != "last" or not self.last_cmd:
            return
        spawn_id, command = self.last_cmd
        for aid in list(p["pending"]):
            if p.get("state") != "last":
                return
            acc = self.db.account(aid)
            if not acc or aid not in self.active:
                p["pending"].remove(aid)
                continue
            result, note = await self.probe_one(acc, spawn_id, command)
            self.probe_mark(aid, result, note)
            if result == "caught":
                p["state"] = "next"
                self.log("An account caught the character; the rest are checked on the next character")
                return
        self.probe_finish()

    async def probe_spawn(self, spawn_id, born):
        """Next spawn: the untested accounts try it one by one until one catches it."""
        p, command = self.probe, None
        for aid in list(p["pending"]):
            if time.monotonic() - born > SPAWN_TTL or p.get("state") != "next":
                break
            acc = self.db.account(aid)
            if not acc or aid not in self.active:
                p["pending"].remove(aid)
                continue
            if command is None:
                with self.engage(aid):
                    command = await self.preview(acc, spawn_id)
                if not command:
                    self.probe_mark(aid, "unknown", "helper bot did not answer")
                    continue
            result, note = await self.probe_one(acc, spawn_id, command)
            self.probe_mark(aid, result, note)
            if result == "caught":
                self.probe_finish()
                return True
        self.probe_finish()
        return False

    def today_counts(self):
        """Catches per account since the last 03:30 Tehran time."""
        rows = self.db.rows("SELECT COALESCE(origin_id, account_id) AS account_id, COUNT(*) AS n FROM history "
                            "WHERE at>=? GROUP BY COALESCE(origin_id, account_id)",
                            (tz.last_reset_ts(),))
        return {r["account_id"]: r["n"] for r in rows}

    def capped_locally(self, aid):
        """The local 25-per-day rule: the owner has no limit, and an account that really caught
        after the limit check is exempt until the next reset."""
        return (bool(DAILY_LIMIT) and not self.is_owner(aid)
                and self.proof.get(aid) != tz.last_reset_ts())

    def set_limit(self, aid, seconds):
        """The account rests from catching; the end time is also stored, so a restart keeps it."""
        self.limited[aid] = time.monotonic() + seconds
        self.db.run("UPDATE accounts SET limit_until=? WHERE id=?", (time.time() + seconds, aid))

    def clear_limit(self, aid):
        if self.limited.pop(aid, None) is not None:
            self.db.run("UPDATE accounts SET limit_until=0 WHERE id=?", (aid,))

    def restore_limits(self):
        """After a restart: the limits the game announced, and accounts that already reached today's
        limit, stay out until the reset."""
        wall = time.time()
        for aid, until in self.saved_floods().items():
            self.flood[aid] = max(self.flood.get(aid, 0), until)
        for r in self.db.rows("SELECT id,limit_until FROM accounts WHERE limit_until>?", (wall,)):
            self.limited[r["id"]] = max(self.limited.get(r["id"], 0),
                                        time.monotonic() + r["limit_until"] - wall)
        if not DAILY_LIMIT:
            return
        for aid, n in self.today_counts().items():
            if (n >= DAILY_LIMIT and self.capped_locally(aid)
                    and self.limited.get(aid, 0) <= time.monotonic()):
                self.set_limit(aid, tz.seconds_to_reset() + random.uniform(5, 60))

    def check_daily(self, acc):
        if self.capped_locally(acc["id"]) and self.today_counts().get(acc["id"], 0) >= DAILY_LIMIT:
            self.set_limit(acc["id"], tz.seconds_to_reset() + random.uniform(5, 60))
            self.log(f"🎃 {acc['name']}: {DAILY_LIMIT} characters caught today; resting until the 03:30 Tehran reset")

    async def catch(self, spawn_id, born, tier=""):
        began = time.monotonic()
        tried, tries = set(), 0
        if self.probe.get("state") == "next" and self.probe["pending"]:
            async with self.probe_lock:     # only one spawn at a time runs the limit check
                if self.probe.get("state") == "next" and self.probe["pending"]:
                    if await self.probe_spawn(spawn_id, born):
                        return          # one of the tested accounts took this character
        if self.replaced(spawn_id):
            return
        command = self.recall(spawn_id)     # answer already in hand (reused by the next account)
        remembered = command is not None
        wishing = bool(parsing.parse_wanted(self.db.settings().get("owner_wanted", ""))) \
            and tier in ("", "legendary")
        while tries < MAX_TRIES:     # an account at its daily limit does not use up a try
            if time.monotonic() - born > SPAWN_TTL:
                self.log("This spawn's time is up")
                return
            if self.replaced(spawn_id):
                return
            boss = self.owner_ready() if wishing else None
            if boss and boss["id"] in tried:
                boss = None
            if command is None:
                anyone, command = await self.race(boss, tried, tier, spawn_id)
                if not anyone:
                    self.log("No " + ("other " if tried else "") + "account is ready to catch")
                    return
                if command is None:
                    tries += 1      # the helper failure was logged and the account rests
                    continue
            acc = await self.pick_sender(command, boss, tried, tier, spawn_id)
            if not acc:
                self.log("No " + ("other " if tried else "") + "account is ready to catch")
                return
            tried.add(acc["id"])
            result = await self.try_account(acc, spawn_id, began, command, remembered)
            if result == "forgot":      # the remembered name was wrong: ask the helper bot this time
                command, remembered, result = None, False, "retry"
            if result == "limited":
                continue            # next account at once, same spawn
            if result != "retry":
                return
            tries += 1

    def fail(self, aid, rest=False):
        self.db.run_later("UPDATE accounts SET fails=fails+1 WHERE id=?", (aid,))
        if rest:
            self.streak[aid] += 1
            pause = COOLDOWN if self.streak[aid] >= STREAK_LIMIT else SOFT_COOLDOWN
            self.cool[aid] = max(self.cool.get(aid, 0), time.monotonic() + pause)

    async def try_account(self, acc, spawn_id, began, command=None, remembered=False):
        """-> 'ok' | 'stop' (the spawn is decided) | 'retry' (try another account)
        | 'limited' (daily limit: try another account, without using up a try)
        | 'forgot' (a remembered name was refused)."""
        aid, name = acc["id"], acc["name"]
        track = {}              # track["sent"] becomes True once our command has really been sent
        self.log(f"{name} selected to catch")
        with self.engage(aid):
            try:
                command = command or await self.ask_helper(aid, spawn_id)
                if not command:
                    raise RuntimeError("No usable answer from the helper bot")
                named = time.monotonic()        # the name is in hand; the /catch waits for its moment
                await self.wait_until(self.due.get(spawn_id, 0))
                if self.replaced(spawn_id):
                    return "stop"
                track["asked"] = time.monotonic()
                details = await self.submit(aid, spawn_id, command, track)
            except GameIgnored:
                return "limited"      # another account takes this spawn
            except errors.FloodWaitError as e:
                self.on_flood(aid, e.seconds)
                return "retry"
            except FATAL + DEAD as e:
                self.disable(aid, type(e).__name__)
                return "retry"
            except GameLimited:
                self.set_limit(aid, tz.limit_wait())
                self.log(f"🎃 {name}: daily catch limit reached; will retry after the 03:30 Tehran reset")
                return "limited"
            except GameRejected as e:
                self.log(f"❌ {name}: rejected by the game ({e})")
                self.fail(aid)
                # Only a refusal of the NAME makes the memory wrong: "someone else was first" does not.
                wrong = parsing.is_incorrect_name(str(e))
                if remembered and wrong:
                    self.forget(spawn_id)
                if wrong and time.monotonic() >= self.helper_distrust \
                        and self.db.settings()["backup_bot"].strip():
                    # 'character name ... is incorrect': the first helper bot's data is stale, so the
                    # SECOND one answers first for a while and this spawn is asked again from it
                    self.helper_distrust = time.monotonic() + HELPER_SUSPECT
                    self.log(f"⚠ the game refused the helper's name; the second helper bot answers "
                             f"first for the next {HELPER_SUSPECT // 60} minutes, this spawn is retried")
                    return "forgot"
                return "forgot" if remembered and wrong else "stop"
            except asyncio.TimeoutError:
                # After the command was sent the spawn is decided, and a confirmation that still
                # arrives later is recorded by the ledger. Before it was sent another account may try.
                self.log(f"❌ {name}: response timed out" + (" (a late confirmation is still recorded)" if track.get("sent") else ""))
                self.fail(aid, rest=True)
                if remembered and track.get("sent"):
                    # some games ignore a wrong name instead of refusing it; one timeout can also be lag
                    media = self.spawn_media.get(spawn_id)
                    self.unanswered[media] += 1
                    if self.unanswered[media] >= 2:
                        self.forget(spawn_id)
                return "stop" if track.get("sent") else "retry"
            except Exception as e:
                self.log(f"❌ {name}: {desc(e)}")
                self.fail(aid, rest=True)
                return "stop" if track.get("sent") else "retry"
        self.cool.pop(aid, None)
        self.streak.pop(aid, None)
        self.clear_limit(aid)
        self.record(acc, details, spawn_id)     # no-op when the ledger already wrote it
        self.check_daily(acc)
        self.remember(spawn_id, command, details.get("char_id"))
        now = time.monotonic()
        game = now - track["asked"]
        self.speed.append(now - began)
        self.lat[aid] = game if aid not in self.lat else 0.7 * self.lat[aid] + 0.3 * game
        times = ""
        if details.get("char_id"):
            n = self.db.rows("SELECT COUNT(*) c FROM history WHERE char_id=?", (details["char_id"],))[0]["c"]
            times = f" · ID {details['char_id']} · caught {n} time{'s' if n != 1 else ''}"
        self.log(f"✅ {name} caught: {details['name'] or command}{times} (total {now - began:.1f} s · "
                 f"name {named - began:.1f} s{' from memory' if remembered else ''} · "
                 f"game {game:.1f} s)")
        return "ok"

    async def ask_helper(self, aid, spawn_id, chat=None):
        """chat: marked id of another group (Supreme in extra groups); None = the main group.
        While the first helper bot is distrusted (it gave a wrong name recently), the SECOND one
        answers first — and when even it does not know the character, the first one is still asked."""
        helper, backup, began_backup = None, False, False
        if time.monotonic() < self.helper_distrust and self.db.settings()["backup_bot"].strip():
            try:
                helper = await self.backup_peer(aid)
                backup = began_backup = True
            except Exception:
                helper = None            # no second helper reachable: the first one answers as usual
        if helper is None:
            helper = await self.helper_peer(aid)
        for _ in range(6):
            try:
                kind, value = await self.forward_once(aid, helper, spawn_id, chat)
            except asyncio.TimeoutError:
                if not backup:
                    raise
                return None     # the backup bot gave no usable answer: not the account's fault
            if kind == "unknown":
                if backup and began_backup:
                    self.log("The second helper bot does not know this character; asking the first one")
                    helper, backup, began_backup = await self.helper_peer(aid), False, False
                elif backup or not self.db.settings()["backup_bot"].strip():
                    return None
                else:
                    self.log("The helper bot does not know this character; asking the backup bot")
                    helper, backup = await self.backup_peer(aid), True
                continue
            if kind == "command":
                self.streak.pop(aid, None)      # the helper answered: the account is fine
                if not backup:
                    self.mark_ready(aid, helper)    # it works: never send /start again
                if not self.last_cmd or spawn_id >= self.last_cmd[0]:   # a late answer is not "the last"
                    self.last_cmd = (spawn_id, value)
                return value
            if kind == "join":
                await self.join_required(aid, value)
                await self.onboard(aid, helper)         # /start, then language if asked
            else:
                await self.choose_english(aid, value)
            # ...and the same spawn is forwarded again.
        raise RuntimeError("The helper bot still does not give a /catch command")

    async def forward_once(self, aid, helper, spawn_id, chat=None):
        """One question to the helper bot. Never two at once from the same account: the bot's answers
        carry no marker of which question they belong to, so overlapping questions would be mixed up."""
        async with self.fwd_locks[aid]:
            return await self._forward_once(aid, helper, spawn_id, chat)

    async def _forward_once(self, aid, helper, spawn_id, chat=None):
        cfg = self.db.settings()
        client = self.clients[aid]
        sent = await self.flood_retry(lambda: self.to_helper(
            aid, helper, lambda: client.forward_messages(helper, spawn_id, from_peer=chat or self.peers[aid])))
        if isinstance(sent, (list, tuple)):
            sent = sent[0] if sent else None
        if sent is None:
            raise RuntimeError("Forward failed; the group's forwarding restriction must be off")

        def accept(msg):
            # Replies to older forwards are ignored.
            if msg.id <= sent.id or msg.reply_to_msg_id not in (None, sent.id):
                return None
            command = parsing.parse_catch_command(msg.raw_text, cfg["game_bot"])
            if command:
                return "command", command
            needed = self.required(msg)
            if needed:
                return "join", needed
            if joins.is_join_prompt(msg.raw_text):
                self.log_no_link(aid, msg)
            if joins.is_language_menu(msg):
                return "language", msg
            if "recognize this character" in parsing.normalize(msg.raw_text):
                return "unknown", None
            return None

        # Edits count too: some bots first send a placeholder and then edit it into the answer.
        return await follow.wait_reply(client, helper, sent.id, accept, int(cfg["helper_timeout"]),
                                       live=self.pushes(aid))

    async def submit(self, aid, spawn_id, command, track=None):
        """Reply to the spawn and wait for the game bot to confirm (or to refuse)."""
        client = self.clients[aid]
        future = asyncio.get_running_loop().create_future()
        if self.flooded(aid):
            raise GameIgnored()
        sent = await self.flood_retry(
            lambda: client.send_message(self.peers[aid], command, reply_to=spawn_id))
        if track is not None:
            track["sent"] = True
        self.cmds[sent.id] = (aid, spawn_id)
        self.feed_add("cmd", key=sent.id, msg=sent.id, reply=spawn_id, text=" ".join(command.split())[:120],
                      by=(self.db.account(aid) or {}).get("name", ""))
        while len(self.cmds) > 500:
            self.cmds.popitem(last=False)
        name = self.first_names.get(aid, "")
        norm = parsing.normalize(name)
        same = sum(1 for n in self.first_names.values() if parsing.normalize(n) == norm)
        tg_id = (self.db.account(aid) or {}).get("tg_id")
        self.waiters[sent.id] = (name, bool(norm) and same == 1, future, tg_id)
        try:
            self.check_confirmation()
            self.check_rejects()
            msg_id, text = await asyncio.wait_for(future, int(self.db.settings()["result_timeout"]))
        finally:
            self.waiters.pop(sent.id, None)
        details = parsing.parse_details(text)
        details["msg_key"] = self.key(msg_id)
        return details