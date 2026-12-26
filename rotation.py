"""Group rotation ("پیچیده‌سازی"): every N minutes (default 30) the accounts move to a brand-new group
and the old one is emptied and deleted.

How it stays fast (and survives accounts that Telegram forbids to create groups):

 1. CHECK + POOL (background): every enabled account tries to create ONE group (permissions / slow mode
    copied from the current one, game bot added, invite link ready). An account that Telegram refuses
    (UserRestrictedError "spamreported", too many channels, deactivated...) is remembered in `cant` for
    CANT_HOURS and skipped, so a restricted account can never block a rotation. It still joins groups.
 2. READY: as soon as a pooled group exists, every enabled account joins it (all at the same time),
    the owner becomes a full admin and the others plain admins (a few at a time). No waiting for the timer.
 3. SWITCH: no network call and no await. The next pooled group is made ready at once afterwards, and the
    account that created the old group builds a replacement for the pool.
 4. The creator of the old group clears it (all in parallel batches) and deletes it.

Everything runs on the engine's asyncio loop (same pattern as supreme.py).
"""
import asyncio
import time

from telethon import errors, events, functions, types, utils

import grouptheme
import joins
import media

RETRY = 15              # after a failed build: wait this long, the old group keeps working meanwhile
POOL_MAX = 20           # most prepared groups (one per healthy account)
FILL_PARALLEL = 20      # accounts that create their group at the same moment (limits are per account)
CANT_HOURS = 6          # an account Telegram refuses to let create groups is skipped this long
JOIN_PARALLEL = 50      # accounts that join the next group at the same moment
PROMOTE_PARALLEL = 8    # promotions at the same moment (FloodWaits are waited out in promote())
IDLE_WAIT = 2           # the switch waits at most this long for a running catch to finish
ARCHIVE_WAIT = 20       # the switch also waits this long for the archive to finish writing
GRACE = 2               # the old group is deleted this long after the switch (requests already in flight)
LATE_TRIES = 3          # an account that could not join in time is retried this often
LATE_STEP = 2           # seconds before the first late retry (then 2x, 3x)
THEME_ANIMES = 3        # a new group's look: this many random anime are tried for a character
PHOTO_WAIT = 30         # seconds allowed to fetch one picture (in the background, never blocks)
MAX_PHOTO = 8 * 1024 * 1024
WIPE_PARALLEL = 5       # batches of 100 deleted messages at the same moment
KICK_PARALLEL = 10      # members removed at the same moment
CLEAR_MAX_FLOOD = 300   # a longer FloodWait while clearing: the group is finished at the next start


def _errors(*names):
    return tuple(getattr(errors, n) for n in names if hasattr(errors, n))


# This account cannot create groups right now (it can still be a member of them).
CANT = _errors("UserRestrictedError", "UserChannelsTooMuchError", "ChannelsTooMuchError",
               "UserDeactivatedError", "UserDeactivatedBanError", "PhoneNumberBannedError")

OWNER_RIGHTS = dict(change_info=True, delete_messages=True, ban_users=True, invite_users=True,
                    pin_messages=True, add_admins=True, manage_call=True, other=True)


class Blocked(Exception):
    """Rotation cannot work with the current setup; it waits until the settings are saved again."""


class Rotation:
    def __init__(self, engine):
        self.e = engine
        self.task = None
        self.due = None             # monotonic time of the next switch
        self.nxt = None             # the READY group (everybody joined): {new, invite, peers, creator}
        self.pool = []              # created groups waiting for their turn: {new, invite, creator}
        self.cant = {}              # account id -> wall time until which it cannot create groups
        self.filler = None
        self.fill_retry = 0.0
        self.force = False          # "switch now" was pressed
        self.busy = False
        self.retry_at = 0.0
        self.blocked = ""
        self.state = "Off"
        self.count = 0
        self.took = None            # seconds the last switch itself took (the part nobody can feel)
        self.error = ""
        self.last_anime = ""        # the anime of the previous group look (not repeated twice in a row)
        self.retiring = set()       # ids of old groups that are being cleared right now

    # ---------- settings ----------
    def enabled(self):
        return self.e.db.settings().get("rotate_enabled") == "1"

    def interval(self):
        try:
            minutes = int(self.e.db.settings().get("rotate_minutes") or 30)
        except ValueError:
            minutes = 30
        return max(5, min(1440, minutes)) * 60

    def view(self):
        now = time.monotonic()
        live = self.enabled() and self.e.running and self.due is not None
        cant = [(self.e.db.account(a) or {}).get("name", str(a)) for a in self.cant if self.cant[a] > time.time()]
        return {"state": self.state, "next_in": max(0, int(self.due - now)) if live else None,
                "count": self.count, "took": self.took, "blocked": self.blocked, "error": self.error,
                "pool": len(self.pool) + (1 if self.nxt else 0), "cant": cant, "enabled": self.enabled()}

    # ---------- run / stop ----------
    def resume(self):
        """Called by Engine.start()."""
        self.stop()
        self.due, self.force, self.busy, self.retry_at, self.fill_retry = None, False, False, 0.0, 0.0
        self.load_cant()
        self.task = self.e.spawn_bg(self._loop())

    def stop(self):
        """Engine.stop() also cancels the task; its cancel handler deletes a half-prepared group."""
        if self.task:
            self.task.cancel()
            self.task = None
        if self.filler:
            self.filler.cancel()
            self.filler = None

    def reschedule(self):
        """Settings were saved: start counting again and forget a 'blocked' state."""
        self.blocked, self.retry_at, self.due, self.fill_retry = "", 0.0, None, 0.0

    def request_now(self):
        if not self.e.running:
            raise ValueError("Press Start first")
        if not self.enabled():
            raise ValueError("Enable the rotation and save the settings first")
        if self.busy:
            raise ValueError("A switch is already in progress")
        self.blocked, self.retry_at = "", 0.0
        self.force = True

    def request_check(self):
        """The panel's "check accounts" button: forget who was refused and try every account again."""
        if not self.e.running:
            raise ValueError("Press Start first")
        if not self.enabled():
            raise ValueError("Enable the rotation and save the settings first")
        self.cant.clear()
        self.save_cant()
        self.blocked, self.fill_retry = "", 0.0
        self.e.log("🔀 Checking every account again: who can create a group?")

    # ---------- accounts that cannot create groups ----------
    def load_cant(self):
        out = {}
        for item in self.e.db.settings().get("rotate_cant", "").split(","):
            aid, _, until = item.strip().partition(":")
            try:
                if aid.isdigit() and float(until) > time.time():
                    out[int(aid)] = float(until)
            except ValueError:
                pass
        self.cant = out

    def save_cant(self):
        self.e.db.set("rotate_cant", ",".join(f"{a}:{u:.0f}" for a, u in self.cant.items()))

    def can_create(self, aid):
        until = self.cant.get(aid)
        if until is None:
            return True
        if until > time.time():
            return False
        self.cant.pop(aid, None)
        self.save_cant()
        return True

    def mark_cant(self, acc, ex):
        self.cant[acc["id"]] = time.time() + CANT_HOURS * 3600
        self.save_cant()
        self.e.log(f"🔀 {acc['name']}: cannot create groups ({type(ex).__name__}: {ex}); "
                   f"skipped for {CANT_HOURS} h, it still joins the groups of the others")

    async def _loop(self):
        try:
            self.e.spawn_bg(self.purge_trash())     # in the background: clearing can take a while
            while True:
                await asyncio.sleep(0.2)
                try:
                    await self.tick()
                except asyncio.CancelledError:
                    raise
                except Blocked as ex:
                    self.blocked, self.state = str(ex), "Blocked"
                    self.e.log(f"🔀 Rotation stopped: {ex}. Save the settings again to retry")
                except Exception as ex:
                    self.error = f"{type(ex).__name__}: {ex}"
                    self.retry_at = time.monotonic() + RETRY
                    self.e.log(f"🔀 Rotation: {self.error}; the current group keeps working")
        except asyncio.CancelledError:
            await self.discard()
            raise

    async def tick(self):
        if not self.enabled():
            if self.nxt or self.pool:
                await self.discard()
            self.due, self.force, self.state = None, False, "Off"
            return
        if self.blocked:
            self.state = "Blocked"
            return
        now = time.monotonic()
        if self.due is None:
            self.due = now + self.interval()
        # stage 1 (background): every healthy account gets a group of its own
        if (self.filler is None or self.filler.done()) and now >= self.fill_retry and self.missing():
            self.filler = self.e.spawn_bg(self.fill_task())
        # stage 2: the moment a group exists, everybody joins it, so the switch itself is instant
        if self.nxt is None and self.pool and not self.busy and now >= self.retry_at:
            await self.prepare()
        now = time.monotonic()
        if self.nxt and (self.force or now >= self.due) and not self.e.transferring():
            await self.cutover()
            self.due, self.force = time.monotonic() + self.interval(), False
        elif self.nxt:
            self.state = "Ready"
        else:
            working = self.busy or (self.filler is not None and not self.filler.done())
            self.state = "Building" if working else "Waiting"

    async def prepare(self):
        self.busy, self.state = True, "Building"
        began = time.monotonic()
        try:
            if await self.activate():
                self.error = ""
                self.e.log(f"🔀 Next group is ready ({len(self.nxt['peers'])} accounts joined, "
                           f"{time.monotonic() - began:.1f} s; {len(self.pool)} more in the pool)")
        except Exception:
            self.force = False          # a failed build does not retry in a loop
            raise
        finally:
            self.busy = False

    # ---------- who creates ----------
    def usable(self, aid):
        """May this account take part in a new group? Disabled accounts never join anything."""
        acc = self.e.db.account(aid)
        return bool(acc and acc["enabled"] and aid in self.e.clients and not self.e.cleaning(aid))

    def creators(self, current):
        """Candidates for the next group, in turn: the account after the previous creator comes first,
        and the creator of the current group is only used when there is nobody else."""
        rows = self.e.db.rows("SELECT * FROM accounts WHERE enabled=1 ORDER BY id")
        rows = [a for a in rows if self.usable(a["id"]) and self.can_create(a["id"]) and not self.e.flooded(a["id"])]
        last = int(self.e.db.settings().get("rotate_last_creator") or 0)
        rows.sort(key=lambda a: (a["id"] == current, a["id"] <= last, a["id"]))
        return rows

    def stored_creator(self, gid):
        raw = self.e.db.settings().get("rotate_creator", "")
        group, _, aid = raw.partition(":")
        return int(aid) if group == str(gid) and aid.isdigit() else None

    async def find_chat(self, client, gid):
        async for dialog in client.iter_dialogs():
            if dialog.id == gid:
                return dialog.entity
        return None

    async def creator_of(self, gid, owner, old):
        """Which of our accounts created this group (only it can delete it)."""
        aid = self.stored_creator(gid)
        if aid is not None and self.e.db.account(aid):
            return aid
        if getattr(old, "creator", False):
            return owner["id"]
        for aid, client in list(self.e.clients.items()):
            chat = await self.find_chat(client, gid)
            if chat is not None and getattr(chat, "creator", False):
                return aid
        raise Blocked("none of the accounts is the creator of the current group, so it could not be deleted")

    # ---------- what the panel's group page shows ----------
    async def current_link(self, boss, peer, gid):
        """Link of the group the accounts work in: public @username, the stored invite, or a new invite."""
        username = getattr(peer, "username", None)
        if username:
            return f"https://t.me/{username}"
        group, _, invite = self.e.db.settings().get("rotate_invite", "").partition(":")
        if group == str(gid) and invite:
            return f"https://t.me/+{invite}"
        if peer is None:
            return ""
        try:
            link = await asyncio.wait_for(boss(functions.messages.ExportChatInviteRequest(peer=peer)), 10)
        except Exception:
            return ""
        invite = link.link.rsplit("/", 1)[-1].lstrip("+")
        self.e.db.set("rotate_invite", f"{gid}:{invite}")
        return f"https://t.me/+{invite}"

    async def overview(self):
        """-> the current group, the next group and the rotation state (for /api/group)."""
        e = self.e
        owner, boss = e.owner()
        gid = int(e.db.settings()["group_id"] or 0)
        peer = e.peers.get(owner["id"])
        current = {"id": gid, "title": getattr(peer, "title", "") or "", "accounts": len(e.peers),
                   "link": await self.current_link(boss, peer, gid)}
        n = self.nxt
        if n:
            maker = e.db.account(n["creator"]) or {}
            nxt = {"ready": True, "title": getattr(n["new"], "title", "") or "",
                   "link": f"https://t.me/+{n['invite']}", "joined": len(n["peers"]),
                   "creator": maker.get("name", "")}
        else:
            nxt = {"ready": False}
        return {"current": current, "next": nxt, "rotation": self.view()}

    # ---------- stage 1: check the accounts and give each healthy one a group ----------
    def missing(self):
        """Healthy accounts that have no prepared group yet."""
        have = {g["creator"] for g in self.pool}
        if self.nxt:
            have.add(self.nxt["creator"])
        rows = self.e.db.cached("SELECT * FROM accounts WHERE enabled=1 ORDER BY id")
        rows = [a for a in rows if a["id"] not in have and self.usable(a["id"])
                and self.can_create(a["id"]) and not self.e.flooded(a["id"])]
        return rows[:max(0, POOL_MAX - len(have))]

    async def fill_task(self):
        try:
            await self.fill()
            self.error = ""
        except asyncio.CancelledError:
            raise
        except Blocked as ex:
            self.blocked, self.state = str(ex), "Blocked"
            self.e.log(f"🔀 Rotation stopped: {ex}. Save the settings again to retry")
        except Exception as ex:
            self.error = f"{type(ex).__name__}: {ex}"
            self.fill_retry = time.monotonic() + RETRY
            self.e.log(f"🔀 Rotation: {self.error}; the current group keeps working")
        finally:
            if not (self.pool or self.nxt):
                self.force = False

    async def fill(self):
        """Every account without a group creates one, all at the same time."""
        e = self.e
        owner, boss = e.owner()
        old = await e.target_group(owner["id"])
        gid = utils.get_peer_id(old)
        current = await self.creator_of(gid, owner, old)
        e.db.set("rotate_creator", f"{gid}:{current}")
        todo = self.missing()
        if not todo:
            return
        cfg = e.db.settings()
        full = await boss(functions.channels.GetFullChannelRequest(old))
        bot_admin = await self.bot_rights(boss, old, cfg["game_bot"])
        gate, bad, ok = asyncio.Semaphore(FILL_PARALLEL), [], []

        async def one(acc):
            async with gate:
                if not self.usable(acc["id"]) or not self.can_create(acc["id"]):
                    return
                try:
                    entry = await self.make_group(acc, old, full, bot_admin)
                except CANT as ex:
                    self.mark_cant(acc, ex)
                    bad.append(acc["name"])
                    return
                except errors.FloodWaitError as ex:
                    e.log(f"🔀 {acc['name']}: FloodWait {ex.seconds}s while creating a group; skipped this round")
                    self.fill_retry = time.monotonic() + RETRY
                    return
                except asyncio.CancelledError:
                    raise
                except Exception as ex:
                    e.log(f"🔀 {acc['name']}: could not create a group ({type(ex).__name__}: {ex})")
                    self.fill_retry = time.monotonic() + RETRY
                    return
                if self.enabled() and self.usable(acc["id"]):
                    self.pool.append(entry)
                    ok.append(acc["name"])
                else:
                    await self.delete(e.clients[acc["id"]], entry["new"])

        await asyncio.gather(*(one(a) for a in todo))
        e.log(f"🔀 Accounts checked: {len(ok)} created a group"
              + (f", {len(bad)} cannot create groups ({', '.join(bad)})" if bad else ""))

    def pick_look(self):
        """-> (anime, character, char id) or None. Database only: the picture is fetched later."""
        if self.e.db.settings().get("rotate_themed") == "0":
            return None
        db = self.e.db
        for anime in grouptheme.animes(db, self.last_anime)[:THEME_ANIMES]:
            chars = grouptheme.characters(db, anime)
            if chars:
                self.last_anime = anime
                return anime, chars[0]["name"], chars[0]["char_id"]
        return None

    async def make_group(self, creator, old, full, bot_admin):
        """Create one group: settings copied, game bot added, invite link exported. Nobody has joined yet."""
        e = self.e
        maker = e.clients[creator["id"]]
        look = self.pick_look()
        title = grouptheme.build_title(look[0], look[1]) if look else old.title
        new = None
        try:
            made = await maker(functions.channels.CreateChannelRequest(
                title=title, about=full.full_chat.about or "", megagroup=True))
            new = next((c for c in made.chats if isinstance(c, types.Channel)), None)
            if new is None:
                raise RuntimeError("Telegram did not return the new group")
            results = await asyncio.gather(
                self.clone_settings(maker, old, new, full),
                maker(functions.messages.ExportChatInviteRequest(peer=new)),
                self.add_bot(maker, new, e.db.settings()["game_bot"], bot_admin),
                return_exceptions=True)
            for r in results:
                if isinstance(r, BaseException):
                    raise r
            invite = results[1].link.rsplit("/", 1)[-1].lstrip("+")
        except (Exception, asyncio.CancelledError):
            if new is not None:             # never leave a half-built group behind
                await self.delete(maker, new)
            raise
        e.log(f"🔀 {creator['name']} created a group")
        if look:
            e.spawn_bg(self.decorate(maker, new, look, title))
        return {"new": new, "invite": invite, "creator": creator["id"]}

    async def decorate(self, maker, new, look, title):
        """The character's picture becomes the group picture (background: nobody waits for it)."""
        await self.set_photo(maker, new, await self.picture(look[2]), title)

    # ---------- stage 2: everybody joins the next group ----------
    async def activate(self):
        """Take the group whose turn it is out of the pool and let everybody join. -> True when it is ready."""
        e = self.e
        owner, _ = e.owner()
        keep = [g for g in self.pool if self.usable(g["creator"])]
        for g in self.pool:
            if g not in keep:
                e.spawn_bg(self.drop(g))        # its creator is disabled or offline now
        self.pool = keep
        if not keep:
            return False
        current = self.stored_creator(int(e.db.settings()["group_id"] or 0)) or owner["id"]
        rank = {a["id"]: i for i, a in enumerate(self.creators(current))}
        keep.sort(key=lambda g: rank.get(g["creator"], 10 ** 6))
        entry = keep.pop(0)
        e.db.set("rotate_last_creator", entry["creator"])
        try:
            self.nxt = await self.populate(entry, owner)
        except (Exception, asyncio.CancelledError):
            await self.drop(entry)
            raise
        return True

    async def populate(self, entry, owner):
        e = self.e
        creator = e.db.account(entry["creator"])
        maker, new = e.clients[entry["creator"]], entry["new"]
        members = [a for a in e.db.rows("SELECT * FROM accounts WHERE enabled=1")
                   if a["id"] != creator["id"] and self.usable(a["id"])]
        peers = await self.join_all(members, entry["invite"], new)
        if creator["id"] != owner["id"]:
            if owner["id"] not in peers:
                raise RuntimeError("the owner could not join the new group")
            await self.promote(maker, new, owner, {}, OWNER_RIGHTS)
        others = [a for a in members if a["id"] in peers and a["id"] != owner["id"]]
        await self.promote_all(others, maker, new)
        if members and not peers:
            raise RuntimeError("no account could join the new group")
        peers[creator["id"]] = new
        return {**entry, "peers": peers}

    async def drop(self, entry):
        client = self.e.clients.get(entry["creator"])
        if client is not None:
            await self.delete(client, entry["new"])

    # ---------- a random look: the picture of the chosen character ----------
    async def picture(self, char_id):
        try:
            return await asyncio.wait_for(self.download(char_id), PHOTO_WAIT)
        except Exception:               # no picture, too slow, Telegram refused: the next character is tried
            return None

    async def download(self, char_id):
        for size in ("l", "s"):         # the big picture first; the thumbnail when that is too heavy
            _, chunks = await media.open_stream(self.e, char_id, size)
            data, heavy = bytearray(), False
            try:
                while True:
                    chunk = await media.next_chunk(chunks)
                    if not chunk:
                        break
                    data += chunk
                    if len(data) > MAX_PHOTO:
                        heavy = True
                        break
            finally:
                await media.close(chunks)
            if data and not heavy:
                return bytes(data)
        return None

    async def set_photo(self, boss, new, photo, title):
        try:
            if photo:
                file = await boss.upload_file(photo, file_name="group.jpg")
                await boss(functions.channels.EditPhotoRequest(
                    channel=new, photo=types.InputChatUploadedPhoto(file=file)))
            self.e.log(f"🔀 New group look: {title}" + ("" if photo else " (no picture found)"))
        except errors.RPCError as ex:
            self.e.log(f"🔀 New group {title}: the picture was not set ({type(ex).__name__})")

    async def clone_settings(self, boss, old, new, full):
        """The new group looks like the old one to the game: same permissions and slow mode."""
        rights = getattr(old, "default_banned_rights", None)
        slow = getattr(full.full_chat, "slowmode_seconds", 0) or 0
        try:
            if rights:
                await boss(functions.messages.EditChatDefaultBannedRightsRequest(peer=new, banned_rights=rights))
            if slow:
                await boss(functions.channels.ToggleSlowModeRequest(channel=new, seconds=slow))
        except errors.RPCError as ex:
            self.e.log(f"🔀 Rotation: permissions of the new group were not copied ({type(ex).__name__})")

    async def bot_rights(self, boss, old, bot):
        """-> (admin rights, rank) of the game bot in the old group, or None when it is not an admin."""
        try:
            user = await boss.get_input_entity(bot)
            part = (await boss(functions.channels.GetParticipantRequest(old, user))).participant
        except errors.RPCError:
            return None
        if isinstance(part, types.ChannelParticipantAdmin):
            return part.admin_rights, part.rank or ""
        return None

    async def add_bot(self, maker, new, bot, admin):
        """The game bot joins the new group with the same admin rights it has in the old one."""
        user = await maker.get_input_entity(bot)
        result = await maker(functions.channels.InviteToChannelRequest(new, [user]))
        if getattr(result, "missing_invitees", None):
            raise RuntimeError("Telegram would not add the game bot to the new group")
        if admin:
            await maker(functions.channels.EditAdminRequest(
                channel=new, user_id=user, admin_rights=admin[0], rank=admin[1]))

    async def join_one(self, acc, invite, new):
        """The account joins by the invite link; the group is taken from Telegram's answer (no dialog scan)."""
        client = self.e.clients[acc["id"]]
        result = None
        try:
            result = await client(functions.messages.ImportChatInviteRequest(invite))
            joins.check_result(result)
        except errors.UserAlreadyParticipantError:
            pass
        for chat in getattr(getattr(result, "updates", result), "chats", None) or []:
            if isinstance(chat, types.Channel) and chat.id == new.id:
                return chat
        want = utils.get_peer_id(new)
        async for dialog in client.iter_dialogs():
            if dialog.id == want:
                return dialog.entity
        raise RuntimeError("joined, but the group was not found")

    async def join_all(self, members, invite, new):
        peers, gate = {}, asyncio.Semaphore(JOIN_PARALLEL)

        async def one(acc):
            async with gate:
                if not self.usable(acc["id"]):      # disabled meanwhile: it does not join
                    return
                try:
                    peers[acc["id"]] = await self.join_one(acc, invite, new)
                except errors.FloodWaitError as ex:
                    self.e.log(f"🔀 {acc['name']}: FloodWait {ex.seconds}s while joining the new group")
                except asyncio.CancelledError:
                    raise
                except Exception as ex:
                    self.e.log(f"🔀 {acc['name']}: could not join the new group ({type(ex).__name__}: {ex})")

        await asyncio.gather(*(one(a) for a in members))
        return peers

    async def promote(self, boss, new, acc, cache, rights=None):
        user = await self.e.find_member(boss, new, acc, cache)
        if user is None:
            raise RuntimeError("owner cannot see this member")
        for attempt in (1, 2):
            try:
                await boss(functions.channels.EditAdminRequest(
                    channel=new, user_id=user, admin_rights=types.ChatAdminRights(**(rights or {"other": True})),
                    rank="member"))
                return
            except errors.FloodWaitError as ex:
                if ex.seconds > 120 or attempt == 2:
                    raise
                await asyncio.sleep(ex.seconds + 1)

    async def promote_all(self, accounts, boss, new):
        if not accounts:
            return
        cache = {}
        try:        # one read of the member list instead of one search per account
            cache["members"] = {p.id: p async for p in boss.iter_participants(new)}
            cache["at"] = time.monotonic()
        except errors.RPCError:
            cache = {}
        gate, full = asyncio.Semaphore(PROMOTE_PARALLEL), []

        async def one(acc):
            async with gate:
                if full:
                    return
                try:
                    await self.promote(boss, new, acc, cache)
                except errors.AdminsTooMuchError:
                    full.append(True)
                    self.e.log("🔀 Rotation: the admin limit of the new group is reached")
                except asyncio.CancelledError:
                    raise
                except Exception as ex:
                    self.e.log(f"🔀 {acc['name']}: not promoted in the new group ({type(ex).__name__}: {ex})")

        await asyncio.gather(*(one(a) for a in accounts))

    # ---------- the switch ----------
    def quiet(self):
        e = self.e
        return e.idle.is_set() and e.busy == 0 and e.queue.empty()

    def archiving(self):
        e = self.e
        task = e.archive_task
        return bool(task and not task.done() and (e.archive_busy or e.archive_queue.qsize()))

    async def cutover(self):
        e, nxt = self.e, self.nxt
        self.busy, self.state = True, "Switching"
        try:
            owner, boss = e.owner()
            deadline = time.monotonic() + IDLE_WAIT
            while not self.quiet() and time.monotonic() < deadline:
                await asyncio.sleep(0.1)        # the accounts keep sending in the old group meanwhile
            if not self.quiet():
                e.log("🔀 A catch was still running; switching anyway")
            deadline = time.monotonic() + ARCHIVE_WAIT
            while self.archiving() and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
            # ---- from here to the end of swap() there is no await: nothing can happen in between ----
            old_gid = int(e.db.settings()["group_id"])
            old_creator = self.stored_creator(old_gid) or owner["id"]
            old_peer = e.peers.get(old_creator)     # the creator's own view of the old group
            self.trash_add(old_gid, old_creator)
            began = time.perf_counter()
            dropped = self.swap(boss, owner, nxt)
            self.took = time.perf_counter() - began
            # ------------------------------------------------------------------------------------------
            e.db.set("rotate_creator", f"{utils.get_peer_id(nxt['new'])}:{nxt['creator']}")
            e.db.set("rotate_invite", f"{utils.get_peer_id(nxt['new'])}:{nxt['invite']}")
            self.nxt = None
            self.count += 1
            e.spawn_bg(self.retire(old_gid, old_creator, old_peer))
            for aid in dropped:
                e.spawn_bg(self.late(aid, nxt))
            e.log(f"🔀 Switched to the new group ({utils.get_peer_id(nxt['new'])}) in {self.took * 1000:.0f} ms"
                  + (f"; {len(dropped)} accounts are still joining" if dropped else ""))
            await e.restart_archive()           # the archive follows the new group
        finally:
            self.busy = False

    def swap(self, boss, owner, nxt):
        """Point everything at the new group. Synchronous on purpose. -> ids of active accounts without a peer."""
        e = self.e
        new_gid = utils.get_peer_id(nxt["new"])
        boss.remove_event_handler(e.on_group_message)
        for kind in (events.NewMessage, events.MessageEdited):
            boss.add_event_handler(e.on_group_message, kind(chats=new_gid))
        e.db.set("group_id", str(new_gid))
        peers = dict(nxt["peers"])          # each account's own view, the creator and the owner included
        dropped = []
        for aid in list(e.peers):
            if aid not in peers:                # no seat in the new group: it must not send to the old one
                e.peers.pop(aid, None)
                if aid in e.active:
                    e.active.discard(aid)
                    task = e.senders.pop(aid, None)
                    if task:
                        task.cancel()
                    e.status[aid] = "Not in group"
                    dropped.append(aid)
        for aid, peer in peers.items():
            e.peers[aid] = peer
            e.save_peer(aid, new_gid, peer)
        e.reset_group_state()
        e.feed_add("switch", text=getattr(nxt["new"], "title", "") or "")
        if e.poll_task:
            e.poll_task.cancel()
        e.poll_task = e.spawn_bg(e.poller())
        return dropped

    async def late(self, aid, nxt):
        """An account that missed the join: try again in the background, then let it send."""
        e = self.e
        gid = utils.get_peer_id(nxt["new"])
        for attempt in range(LATE_TRIES):
            await asyncio.sleep(LATE_STEP * (attempt + 1))
            acc = e.db.account(aid)
            if int(e.db.settings()["group_id"]) != gid or not acc or not acc["enabled"] or aid not in e.clients:
                return
            try:
                peer = await self.join_one(acc, nxt["invite"], nxt["new"])
                e.peers[aid] = peer
                e.save_peer(aid, gid, peer)
                try:
                    await self.promote(e.boss, nxt["new"], acc, {})
                except Exception as ex:
                    e.log(f"🔀 {acc['name']}: not promoted ({type(ex).__name__})")
                await e.attach(aid)
                e.log(f"🔀 {acc['name']}: joined the new group late")
                return
            except errors.FloodWaitError as ex:
                await asyncio.sleep(min(ex.seconds + 1, 600))
            except asyncio.CancelledError:
                raise
            except Exception as ex:
                e.log(f"🔀 {acc['name']}: late join failed ({type(ex).__name__}: {ex})")
        e.log("🔀 An account is out of the group; use «فعال‌سازی اکانت‌ها» to bring it back")

    # ---------- the old group ----------
    async def patient(self, fn):
        """One step of the clearing: a FloodWait is waited out, then the step is repeated once."""
        try:
            return await fn()
        except errors.FloodWaitError as ex:
            if ex.seconds > CLEAR_MAX_FLOOD:
                raise
            await asyncio.sleep(ex.seconds + 1)
            return await fn()

    async def wipe_messages(self, client, chat):
        """Every message of everybody. Ids of a supergroup run from 1 up; missing ones are ignored."""
        newest = await self.patient(lambda: client.get_messages(chat, limit=1))
        top = newest[0].id if newest else 0
        batches = [list(range(first, min(first + 100, top + 1))) for first in range(1, top + 1, 100)]

        async def delete(ids):
            await self.patient(lambda: client(functions.channels.DeleteMessagesRequest(channel=chat, id=ids)))

        for i in range(0, len(batches), WIPE_PARALLEL):
            await asyncio.gather(*(delete(b) for b in batches[i:i + WIPE_PARALLEL]))

    async def remove_members(self, client, chat):
        """People first, the bots after them. The account doing the clearing stays until the group is gone."""
        me = (await client.get_me()).id
        members = [u async for u in client.iter_participants(chat) if u.id != me]
        ban = types.ChatBannedRights(until_date=None, view_messages=True)

        async def kick(user):
            await self.patient(lambda: client(functions.channels.EditBannedRequest(
                channel=chat, participant=user, banned_rights=ban)))

        for group in ([u for u in members if not u.bot], [u for u in members if u.bot]):
            for i in range(0, len(group), KICK_PARALLEL):
                done = await asyncio.gather(*(kick(u) for u in group[i:i + KICK_PARALLEL]),
                                            return_exceptions=True)
                for r in done:
                    if isinstance(r, (errors.FloodWaitError, asyncio.CancelledError)):
                        raise r
                    if isinstance(r, errors.RPCError):
                        self.e.log(f"🔀 A member of the old group was not removed ({type(r).__name__})")

    async def clear(self, client, chat):
        """Messages -> members and bots -> group. A failed step does not stop the later ones.
        -> True when the group is deleted."""
        for label, step in (("messages", self.wipe_messages), ("members", self.remove_members)):
            try:
                await step(client, chat)
            except asyncio.CancelledError:
                raise
            except errors.FloodWaitError as ex:
                self.e.log(f"🔀 Clearing the old group: FloodWait {ex.seconds}s; finished at the next start")
                return False
            except Exception as ex:
                self.e.log(f"🔀 The {label} of the old group were not fully removed ({type(ex).__name__}: {ex})")
        return await self.delete(client, chat)

    async def retire(self, gid, aid, peer=None, grace=GRACE):
        """Clear and delete one old group with the account that created it."""
        e = self.e
        if gid in self.retiring or gid == int(e.db.settings()["group_id"] or 0):
            return
        self.retiring.add(gid)
        try:
            await asyncio.sleep(grace)
            account = e.db.account(aid)
            if account:
                client = e.clients.get(aid)
                if client is None:
                    e.log(f"🔀 {account['name']} is offline; its old group is cleared at the next start")
                    return
            else:       # the creator was removed from the panel: the owner clears what an admin can
                client, peer = e.owner()[1], None
            if peer is None:
                peer = await self.find_chat(client, gid)
            if peer is None:
                self.trash_drop(gid)        # already gone
                return
            done = await self.clear(client, peer)
            if done:
                self.e.log("🔀 The old group was emptied and deleted")
            if done or not account:
                self.trash_drop(gid)
        except asyncio.CancelledError:
            raise
        except Exception as ex:
            e.log(f"🔀 The old group could not be cleared ({type(ex).__name__}: {ex})")
        finally:
            self.retiring.discard(gid)

    async def delete(self, client, channel):
        try:
            await asyncio.wait_for(client(functions.channels.DeleteChannelRequest(channel)), 20)
            return True
        except asyncio.CancelledError:
            raise
        except Exception as ex:
            self.e.log(f"🔀 A group could not be deleted ({type(ex).__name__}: {ex})")
            return False

    async def discard(self):
        """Throw away prepared groups that will not be used (rotation switched off / panel stopped)."""
        groups = ([self.nxt] if self.nxt else []) + self.pool
        self.nxt, self.pool = None, []
        if groups:
            await asyncio.gather(*(self.drop(g) for g in groups), return_exceptions=True)

    # ---------- groups waiting for deletion survive a restart ----------
    def _trash(self):
        """{group id: creator account id or None}. A plain id is an entry of the previous version."""
        out = {}
        for item in self.e.db.settings().get("rotate_trash", "").split(","):
            gid, _, aid = item.strip().partition(":")
            if gid.lstrip("-").isdigit():
                out[int(gid)] = int(aid) if aid.isdigit() else None
        return out

    def _save_trash(self, items):
        self.e.db.set("rotate_trash", ",".join(f"{g}:{a}" if a else str(g) for g, a in items.items()))

    def trash_add(self, gid, aid):
        self._save_trash({**self._trash(), gid: aid})

    def trash_drop(self, gid):
        self._save_trash({g: a for g, a in self._trash().items() if g != gid})

    async def purge_trash(self):
        for gid, aid in self._trash().items():
            if gid == int(self.e.db.settings()["group_id"] or 0):
                self.trash_drop(gid)
                continue
            if aid is None:
                try:
                    aid = self.e.owner()[0]["id"]
                except ValueError:
                    continue
            await self.retire(gid, aid, grace=0)
