"""Telethon add-on: Supreme spawns in extra groups, and the ".id" command.

It does not know how your bot recognises or answers a spawn, so you pass those in
(supreme.py does this for the panel):

    extra = ExtraGroups(
        get_settings=lambda: settings,        # dict with supreme_enabled, supreme_groups, game_bot
        is_supreme=my_is_supreme,             # (message) -> bool
        on_supreme=my_catch,                  # async (client, message): helper-bot + /catch flow
        game_id=lambda: game_bot_user_id,     # optional: compares ids, so no network call per message
        log=print,
    )
    extra.attach(client)                      # once for every logged-in account
    extra.detach(client)                      # when an account disconnects or is removed
    asyncio.create_task(extra.sync())         # at start and again whenever the settings change

on_supreme must use message.chat_id, not the main group id.
"""
import asyncio
import random
import re
from collections import OrderedDict

from telethon import errors, events, functions, utils

import joins

INVITE_RE = re.compile(r"(?:https?://)?t\.me/(?:\+|joinchat/)([\w-]+)/?$")
PUBLIC_RE = re.compile(r"(?:@|(?:https?://)?t\.me/)([A-Za-z]\w{3,31})/?$")
JOIN_DELAY = (20, 40)   # seconds between two joins of ONE account, so Telegram does not flood-limit it
SYNC_PARALLEL = 5       # accounts that join at the same time (each one keeps its own delay)
MAX_LINKS = 30


def normalize_links(raw):
    """Text with one link per line -> clean list. Raises ValueError on an invalid line (used by the web panel)."""
    out = []
    for line in str(raw or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if not (INVITE_RE.match(line) or PUBLIC_RE.match(line)):
            raise ValueError(f"Invalid group link: {line[:60]}")
        if line.lower() not in (x.lower() for x in out):
            out.append(line)
    if len(out) > MAX_LINKS:
        raise ValueError(f"At most {MAX_LINKS} groups")
    return out


class ExtraGroups:
    def __init__(self, get_settings, is_supreme, on_supreme, log=print, game_id=None, may_join=None):
        self.get_settings = get_settings
        self.is_supreme = is_supreme
        self.on_supreme = on_supreme
        self.log = log
        self.game_id = game_id
        self.may_join = may_join or (lambda client: True)     # False = this account joins nothing
        self.clients = []
        self.chats = {}              # client -> set of chat ids it is a member of
        self._handlers = {}          # client -> [(callback, event builder), ...]
        self._seen = OrderedDict()   # (chat_id, message_id): one catch per spawn
        self._tasks = set()
        self._sync_lock = asyncio.Lock()
        self._watched = frozenset()  # every chat id any account is a member of (cheap first filter)

    # ---------- accounts ----------
    def attach(self, client):
        if client in self.clients:
            return
        self.clients.append(client)
        self.chats[client] = set()

        async def spawn(event):
            await self._on_message(client, event)

        async def show_id(event):
            await self._on_id(event)

        pairs = [(spawn, events.NewMessage(incoming=True)),
                 (show_id, events.NewMessage(outgoing=True, pattern=r"^\.id$"))]
        for callback, builder in pairs:
            client.add_event_handler(callback, builder)
        self._handlers[client] = pairs

    def detach(self, client):
        if client not in self.clients:
            return
        self.clients.remove(client)
        self.chats.pop(client, None)
        for callback, builder in self._handlers.pop(client, ()):
            try:
                client.remove_event_handler(callback, builder)
            except Exception:
                pass
        self._refresh()

    def stop(self):
        for task in list(self._tasks):
            task.cancel()

    def _refresh(self):
        self._watched = frozenset(c for ids in self.chats.values() for c in ids)

    def member(self, client, chat_id):
        return chat_id in self.chats.get(client, ())

    # ---------- settings ----------
    def links(self):
        try:
            return normalize_links(self.get_settings().get("supreme_groups", ""))
        except ValueError:
            return []

    def enabled(self):
        return self.get_settings().get("supreme_enabled") == "1"

    # ---------- joining ----------
    async def _join(self, client, link):
        """Join if needed and return (chat_id, joined_now)."""
        invite = INVITE_RE.match(link)
        if invite:
            code = invite.group(1)
            info = await client(functions.messages.CheckChatInviteRequest(code))
            chat = getattr(info, "chat", None)
            if chat is not None and type(info).__name__ == "ChatInviteAlready":
                return utils.get_peer_id(chat), False
            result = await client(functions.messages.ImportChatInviteRequest(code))
            joins.check_result(result)
            return await joins.invite_peer_id(client, code, result), True
        public = PUBLIC_RE.match(link)
        if not public:
            raise ValueError("invalid link")
        entity = await client.get_entity(public.group(1))
        try:
            await client(functions.channels.GetParticipantRequest(entity, "me"))
            return utils.get_peer_id(entity), False
        except errors.UserNotParticipantError:
            joins.check_result(await client(functions.channels.JoinChannelRequest(entity)))
            return utils.get_peer_id(entity), True

    async def _sync_one(self, client, links):
        found = set()
        for link in links:
            if not self.may_join(client):       # disabled account: it does not join and does not listen
                found = set()
                if client in self.chats:
                    self.chats[client] = found
                self._refresh()
                return
            try:
                chat_id, joined = await self._join(client, link)
            except errors.FloodWaitError as e:
                self.log(f"supreme: FloodWait {e.seconds}s, this account will retry on the next sync")
                break
            except asyncio.CancelledError:
                raise
            except Exception as e:   # one bad link must not stop the others
                self.log(f"supreme: could not join {link}: {type(e).__name__}")
                continue
            if not chat_id:
                continue
            found.add(chat_id)
            if client in self.chats:
                self.chats[client] = found | self.chats[client]
                self._refresh()
            if joined:
                await asyncio.sleep(random.uniform(*JOIN_DELAY))
        else:
            if client in self.chats:
                self.chats[client] = found       # also drops removed links
        self._refresh()

    async def sync(self):
        """Make every account a member of every configured group (accounts work side by side)."""
        async with self._sync_lock:
            links = self.links() if self.enabled() else []
            gate = asyncio.Semaphore(SYNC_PARALLEL)

            async def one(client):
                async with gate:
                    await self._sync_one(client, links)

            await asyncio.gather(*(one(c) for c in list(self.clients)), return_exceptions=True)
            if not links:
                self._refresh()

    # ---------- spawns ----------
    async def _on_message(self, client, event):
        chat_id = event.chat_id
        if chat_id not in self._watched or chat_id not in self.chats.get(client, ()) or not self.enabled():
            return
        message = event.message
        if self.game_id is not None:
            if message.sender_id != self.game_id():
                return
        else:
            bot = str(self.get_settings().get("game_bot", "")).lstrip("@").lower()
            sender = await event.get_sender()
            if not bot or (getattr(sender, "username", None) or "").lower() != bot:
                return
        if not self.is_supreme(message):
            return
        key = (chat_id, message.id)
        if key in self._seen:
            return
        self._seen[key] = None
        while len(self._seen) > 500:
            self._seen.popitem(last=False)
        task = asyncio.create_task(self._catch(client, message))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _catch(self, client, message):
        try:
            await self.on_supreme(client, message)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.log(f"supreme: catch failed in {message.chat_id}: {type(e).__name__}: {e}")

    # ---------- .id ----------
    async def _on_id(self, event):
        chat = await event.get_chat()
        if event.is_private:
            kind = "چت خصوصی"
        elif event.is_channel:
            kind = "سوپرگروه" if event.is_group else "کانال"
        else:
            kind = "گروه معمولی"
        title = getattr(chat, "title", None) or getattr(chat, "first_name", None) or "—"
        username = getattr(chat, "username", None)
        lines = [f"نام: {title}", f"ID: `{event.chat_id}`", f"نوع: {kind}",
                 f"یوزرنیم: @{username}" if username else "یوزرنیم: ندارد"]
        if event.is_group:
            try:
                members = await event.client.get_participants(chat, limit=0)
                lines.append(f"اعضا: {members.total}")
            except Exception:
                pass
        try:
            await event.edit("\n".join(lines))
        except errors.RPCError as e:
            self.log(f"id: could not edit the message: {type(e).__name__}")
