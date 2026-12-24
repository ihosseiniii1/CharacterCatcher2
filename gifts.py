"""Gifting caught characters with /cgift.

Every account replies to one chosen message with `/cgift <ID> <ID> <ID>` (BATCH characters in one command).
The game bot answers with a "gift deal overview" carrying Confirm / Cancel buttons; the account presses Confirm
and waits for the "gift info" receipt. An account NEVER sends its next command before the receipt of the
previous one has been seen (or, when it is late, before the deal message was checked again); when the result
stays unknown the account is stopped instead of guessing. Many accounts work at the same time.

Who holds what comes from the `history` table (every catch the panel recorded). `sync_archive` also
fills in catches that only exist in the archive group (its captions name the catcher).

.env (optional): GIFT_BATCH (characters per /cgift, 1-5, default 3), GIFT_PARALLEL (accounts at the same time)."""
import asyncio
import os
import random
import re
import time
from collections import Counter, deque

from telethon import errors, types, utils

import brain
import archive
import follow
import parsing

LEVELS = ("legendary", "divine", "mystical", "supreme", "cataphract", "crossverse")


def _env(name, default, low, high):
    try:
        return max(low, min(high, int(os.getenv(name, "") or default)))
    except ValueError:
        return default


BATCH = _env("GIFT_BATCH", 3, 1, 5)             # characters in one /cgift command
PARALLEL = _env("GIFT_PARALLEL", 16, 1, 60)     # accounts that gift at the same time
REPLY_WAIT = 20         # upper limit (seconds) for the deal overview after /cgift; it is used the moment it arrives
REFUSE_GRACE = 3        # a reply that is not an overview may still be edited into one this soon
CLICK_WAIT = 6          # upper limit for a Cancel press to be acknowledged
CONFIRM_WAIT = 12       # first wait for the receipt after Confirm
VERIFY_WAIT = 25        # second wait (after looking at the deal message again) before the result counts as unknown
RECEIPT_GRACE = 1.0     # more than one receipt may follow the first one: this long is waited for them
PAUSE = (2.0, 3.5)      # random pause between two commands of one account (the previous one is already confirmed)
START_SPREAD = 0.4      # accounts start within this many seconds of each other
MAX_STREAK = 2          # this many failures in a row move on to the next account
MAX_FLOOD = 120         # a longer FloodWait skips the rest of that account
SYNC_TTL = 900          # the archive is not read again for a run that starts this soon after the last sync
_last_sync = None


class GiftRefused(Exception):
    """The game bot answered /cgift with something that is not a deal overview, or the deal was wrong."""


class GiftMissing(GiftRefused):
    """'Character with id N not found in your harem': the account no longer has it."""

    def __init__(self, text=""):
        super().__init__(short(text))
        self.text = text

    def ids(self, batch):
        """The characters of this batch that the bot named."""
        named = set(re.findall(r"\d+", self.text))
        return [i for i in batch if str(i["char_id"]) in named]


class GiftUnsure(Exception):
    """Confirm was pressed but no receipt was seen, not even after looking at the deal again."""


_C_LINK = re.compile(r"(?:t\.me|telegram\.me)/c/(\d{5,20})/(?:\d+/)?(\d+)")
_U_LINK = re.compile(r"(?:t\.me|telegram\.me)/([A-Za-z]\w{3,31})/(?:\d+/)?(\d+)")


def parse_message_link(raw):
    """https://t.me/c/5662588195/84648 -> (-1005662588195, 84648). A public link gives (None, id)."""
    raw = (raw or "").strip()
    m = _C_LINK.search(raw)
    if m:
        return int("-100" + m.group(1)), int(m.group(2))
    m = _U_LINK.search(raw)
    if m and m.group(1) != "c":
        return None, int(m.group(2))
    raise ValueError("Invalid target message link; use something like https://t.me/c/5662588195/84648")


def level_of(rarity):
    plain = parsing.normalize(rarity)
    for level in LEVELS:
        if level in plain:
            return level
    return ""


def is_overview(text):
    return "gift deal overview" in parsing.normalize(text)


def is_receipt(text):
    return "gift info" in parsing.normalize(text)


def short(text):
    return " ".join((text or "").split())[:80] or "?"


def pending_items(db, aid, levels):
    """Characters of this rarity level that the account still holds (not gifted yet), oldest first."""
    rows = db.rows("SELECT id,name,char_id,rarity FROM history "
                   "WHERE account_id=? AND COALESCE(gifted,0)=0 AND COALESCE(char_id,'')!='' ORDER BY id", (aid,))
    return [r for r in rows if level_of(r["rarity"]) in levels]


def inventory(db):
    """account id -> how many characters of each level it still holds, and how many it has gifted."""
    out = {}
    for r in db.rows("SELECT account_id, rarity, COALESCE(gifted,0) AS gifted, COUNT(*) AS n "
                     "FROM history GROUP BY account_id, rarity, COALESCE(gifted,0)"):
        row = out.setdefault(r["account_id"], {**{lv: 0 for lv in LEVELS}, "gifted": 0})
        if r["gifted"] == 1:
            row["gifted"] += r["n"]
        elif level_of(r["rarity"]):
            row[level_of(r["rarity"])] += r["n"]
    return out


async def sync_archive(engine):
    """Add catches that exist in the archive group but not in the history (e.g. from before the panel
    recorded them). The caption's profile link says who caught it; counts are compared per account and
    character ID, so nothing is added twice. Returns how many rows were added."""
    global _last_sync
    raw = engine.db.settings()["archive_group"].strip()
    if not raw:
        return 0
    _, client = engine.owner()
    target = await archive.resolve_target(client, raw)
    accounts = {a["tg_id"]: a for a in engine.db.rows("SELECT id,tg_id,name FROM accounts")}
    found = {}
    async for msg in client.iter_messages(target, search="Caught by", wait_time=0):
        text = msg.raw_text or ""
        if "caught by" not in parsing.normalize(text):
            continue
        uid = next((e.user_id for e in (msg.entities or []) if isinstance(e, types.MessageEntityMentionName)), None)
        details = parsing.parse_details(text)
        acc = accounts.get(uid)
        if acc and details["char_id"]:
            found.setdefault((acc["id"], details["char_id"]), []).append((msg.date.timestamp(), details))
    have = Counter((r["account_id"], r["char_id"]) for r in engine.db.rows("SELECT account_id,char_id FROM history"))
    name_of = {a["id"]: a["name"] for a in accounts.values()}
    added = 0
    for (aid, char_id), items in found.items():
        missing = len(items) - have[(aid, char_id)]
        for at, d in sorted(items, key=lambda x: x[0])[:max(0, missing)]:
            engine.db.run("INSERT INTO history(at,account_id,account,name,char_id,rarity,anime,gifted,base) "
                          "VALUES(?,?,?,?,?,?,?,?,?)",
                          (at, aid, name_of[aid], d["name"], d["char_id"], d["rarity"], d["anime"], 0,
                           parsing.base_name(d["name"])))
            added += 1
    _last_sync = time.monotonic()
    return added


def find_button(message, word):
    flat = [b for row in (message.buttons or []) for b in row]
    if not any(word in parsing.normalize(getattr(b, "text", "") or "") for b in flat):
        raise GiftRefused(f"Button {word} not found")
    return lambda b: word in parsing.normalize(getattr(b, "text", "") or "")


async def press(message, word):
    """Press the button whose (normalised) text contains `word`; waits for the bot's acknowledgement."""
    pick = find_button(message, word)
    try:
        await asyncio.wait_for(message.click(filter=pick), CLICK_WAIT)
    except (asyncio.TimeoutError, errors.BotResponseTimeoutError):
        pass    # the press was sent; the bot just did not answer the callback


def press_now(message, word):
    """Press without waiting for the acknowledgement: the receipt is awaited straight away instead of
    losing seconds on a callback answer that many bots never send. -> the click task."""
    task = asyncio.ensure_future(message.click(filter=find_button(message, word)))
    task.add_done_callback(lambda t: t.cancelled() or t.exception())    # the error, if any, is shown by the missing receipt
    return task


def checked(item):
    """A read error travels through the queue and is raised where the reply is awaited."""
    if isinstance(item, BaseException):
        raise item
    return item


async def wait_message(queue, test, timeout):
    end = time.monotonic() + timeout
    while True:
        left = end - time.monotonic()
        if left <= 0:
            raise asyncio.TimeoutError
        msg = checked(await asyncio.wait_for(queue.get(), left))
        if test(msg):
            return msg


async def wait_overview(queue, mine, timeout):
    """The deal overview (new message or edit). Any other reply to our command is a refusal."""
    end, other = time.monotonic() + timeout, None
    while True:
        left = end - time.monotonic()
        if left <= 0:
            break
        try:
            msg = await asyncio.wait_for(queue.get(), left)
        except asyncio.TimeoutError:
            break
        msg = checked(msg)
        if not mine(msg):
            continue
        if is_overview(msg.raw_text):
            return msg
        if "not found in your harem" in parsing.normalize(msg.raw_text):
            raise GiftMissing(msg.raw_text)
        other = msg
        end = min(end, time.monotonic() + REFUSE_GRACE)     # it may still be edited into the overview
    if other is not None:
        raise GiftRefused(short(other.raw_text))
    raise asyncio.TimeoutError


async def to_input(client, entity):
    """A received entity as one that may be sent again (profile links need an input user)."""
    if isinstance(entity, types.MessageEntityMentionName):
        try:
            return types.InputMessageEntityMentionName(entity.offset, entity.length,
                                                       await client.get_input_entity(entity.user_id))
        except Exception:
            return None     # profile not known: that name stays plain text
    return entity


async def note_gift(engine, ctx, acc, item):
    """Edit the archive message of this catch so it names the new owner and is tagged SOLD."""
    if not ctx or not ctx.get("archive"):
        return
    client, label = ctx["client"], "\n🎁 Gifted to: "
    async for msg in client.iter_messages(ctx["archive"], search=str(item["char_id"]), limit=300):
        text, plain = msg.raw_text or "", parsing.normalize(msg.raw_text or "")
        if "caught by" not in plain or "gifted to" in plain:
            continue    # not a catch caption, or already handed on once
        uid = next((e.user_id for e in (msg.entities or []) if isinstance(e, types.MessageEntityMentionName)), None)
        if uid != acc["tg_id"] or parsing.parse_details(text)["char_id"] != str(item["char_id"]):
            continue
        entities = [e for e in [await to_input(client, e) for e in (msg.entities or [])] if e]
        if ctx.get("user"):
            entities.append(types.InputMessageEntityMentionName(
                archive.u16(text + label), archive.u16(ctx["name"]), ctx["user"]))
        # everything is appended, so the offsets of the old entities stay correct
        await client.edit_message(ctx["archive"], msg.id, text + label + ctx["name"] + "\n🟥 SOLD",
                                  formatting_entities=entities)
        return
    engine.log(f"🎁 Archive message {item['name'] or '?'} (ID {item['char_id']}) not found; not edited")


async def edit_worker(engine, ctx):
    """Names the new owner in the archive messages, one edit after the other, while gifting goes on."""
    queue = ctx["edits"]
    while True:
        acc, item = await queue.get()
        try:
            for attempt in (1, 2):
                try:
                    await note_gift(engine, ctx, acc, item)
                    break
                except errors.FloodWaitError as e:
                    if attempt == 2 or e.seconds > 120:
                        engine.log(f"🎁 Archive edit skipped (FloodWait {e.seconds}s)")
                        break
                    await asyncio.sleep(e.seconds + 1)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            engine.log(f"🎁 Archive edit failed ({type(e).__name__}: {e})")
        finally:
            queue.task_done()


def has_button(message, word):
    return any(word in parsing.normalize(getattr(b, "text", "") or "")
               for row in (getattr(message, "buttons", None) or []) for b in row)


async def market_ctx(engine, dst):
    """An archive-edit context for the black market: after every hand-over the archive caption names the
    new owner and is tagged SOLD (the same background worker as the group gift run uses).
    An archive that is not set or unreachable never blocks the transfer itself."""
    ctx = {"client": None, "archive": None, "name": dst["name"], "user": None, "edits": asyncio.Queue()}
    _, boss = engine.owner()
    ctx["client"] = boss
    try:
        ctx["user"] = await boss.get_input_entity(dst["tg_id"])
    except Exception:
        pass        # the new owner is then named without a profile link
    raw = engine.db.settings()["archive_group"].strip()
    if raw:
        try:
            ctx["archive"] = await archive.resolve_target(boss, raw)
        except Exception as e:
            engine.log(f"🕶 Archive group unavailable; SOLD is not written ({type(e).__name__}: {e})")
    return ctx


def shown_rarities(text):
    """Every 'Rarity:' value of a deal overview (one per character)."""
    return [line.split(":", 1)[1].strip() for line in (text or "").splitlines()
            if "rarity:" in parsing.normalize(line) and ":" in line]


def label_of(batch):
    return ", ".join(f"{i['name'] or '?'} (ID {i['char_id']})" for i in batch)


def take_batch(todo, size):
    """Up to `size` characters with different IDs from the front of `todo` (a repeated ID waits for the next command)."""
    batch, seen, later = [], set(), []
    while todo and len(batch) < size:
        item = todo.popleft()
        cid = str(item["char_id"])
        if cid in seen:
            later.append(item)
            continue
        seen.add(cid)
        batch.append(item)
    todo.extendleft(reversed(later))
    return batch


def receipts_complete(texts, ids):
    named = set(re.findall(r"\d+", " ".join(texts.values())))
    return set(ids) <= named or len(texts) >= len(ids)


async def wait_receipts(queue, test, timeout, ids):
    """The first receipt, then a short grace for the others when the bot sends one per character.
    Raises asyncio.TimeoutError when there is no receipt at all."""
    first = await wait_message(queue, test, timeout)
    texts = {first.id: first.raw_text or ""}
    end = time.monotonic() + RECEIPT_GRACE
    while not receipts_complete(texts, ids):
        left = end - time.monotonic()
        if left <= 0:
            break
        try:
            msg = checked(await asyncio.wait_for(queue.get(), left))
        except asyncio.TimeoutError:
            break
        if test(msg):
            texts[msg.id] = msg.raw_text or ""
    return texts


async def verify_deal(client, peer, queue, overview, test, ids):
    """No receipt in time. Look at the deal message itself: it may already be a receipt, or the first
    Confirm press was lost (then it is pressed again). Only when nothing shows up the result is unknown."""
    fresh = await client.get_messages(peer, ids=overview.id)
    if fresh:
        if is_receipt(fresh.raw_text):
            return
        if has_button(fresh, "confirm"):
            press_now(fresh, "confirm")
    try:
        await wait_receipts(queue, test, VERIFY_WAIT, ids)
    except asyncio.TimeoutError:
        fresh = await client.get_messages(peer, ids=overview.id)
        if fresh and is_receipt(fresh.raw_text):
            return
        raise GiftUnsure("no receipt after Confirm") from None


async def gift_one(engine, aid, peer, reply_to, batch, levels):
    """One /cgift for 1..BATCH characters: command -> overview -> Confirm -> receipt.
    Returns only when the receipt was seen; then every character of the batch is marked as gifted."""
    client = engine.clients[aid]
    ids = [str(i["char_id"]) for i in batch]
    queue, pinned, reader = asyncio.Queue(), [], None
    try:
        sent = await engine.flood_retry(
            lambda: client.send_message(peer, "/cgift " + " ".join(ids), reply_to=reply_to))
        reader = asyncio.ensure_future(follow.follow(client, peer, sent.id, queue.put_nowait, pinned))
        reader.add_done_callback(
            lambda t: t.cancelled() or (t.exception() and queue.put_nowait(t.exception())))

        def from_game(msg):
            return msg.sender_id == engine.game_id

        overview = await wait_overview(
            queue, lambda m: from_game(m) and m.reply_to_msg_id == sent.id, REPLY_WAIT)
        pinned.append(overview.id)     # the receipt may be an edit of it, far up in a busy group
        shown = shown_rarities(overview.raw_text)
        if levels is None:
            wrong = []
        elif shown:
            wrong = [r for r in shown if level_of(r) not in levels]
        else:
            wrong = ["?"] if len(batch) == 1 else []   # several characters: the list picked by level is trusted
        if wrong:
            await press(overview, "cancel")
            raise GiftRefused(f"Rarity does not match ({wrong[0] or '?'}); cancelled")

        def is_ours(m):
            return (from_game(m) and is_receipt(m.raw_text)
                    and (m.id == overview.id or m.reply_to_msg_id in (sent.id, overview.id)))

        click = press_now(overview, "confirm")
        try:
            try:
                await wait_receipts(queue, is_ours, CONFIRM_WAIT, ids)
            except asyncio.TimeoutError:
                await verify_deal(client, peer, queue, overview, is_ours, ids)
        except (GiftUnsure, asyncio.CancelledError):
            raise
        except Exception as e:
            raise GiftUnsure(f"error after Confirm: {type(e).__name__}") from e
        finally:
            if not click.done():
                click.cancel()
    finally:
        if reader is not None:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
    marks = ",".join("?" * len(batch))
    engine.db.run(f"UPDATE history SET gifted=1 WHERE id IN ({marks})", [i["id"] for i in batch])


async def send_batch(engine, acc, batch, peer, reply_to, levels, ctx, todo):
    """-> 'ok' | 'fail' | 'retry' (the rest of the batch was put back) | 'stop' (this account ends)."""
    stats, aid, name = engine.gift_stats, acc["id"], acc["name"]
    label = label_of(batch)
    stats["current"] = f"{name}: {label}"
    for attempt in (1, 2):
        try:
            await gift_one(engine, aid, peer, reply_to, batch, levels)
        except errors.FloodWaitError as e:
            engine.on_flood(aid, e.seconds)
            if e.seconds > MAX_FLOOD or attempt == 2:
                engine.log(f"🎁 {name}: FloodWait {e.seconds}s; skipping the rest of this account")
                stats["failed"] = stats.get("failed", 0) + len(batch)
                return "stop"
            await asyncio.sleep(e.seconds + 1)
            continue
        except GiftMissing as e:
            gone = e.ids(batch)
            if not gone:
                return await one_by_one(engine, acc, batch, peer, reply_to, levels, ctx, todo, str(e))
            # Definitive: the account no longer owns them. Never tried again, and no failure streak.
            marks = ",".join("?" * len(gone))
            engine.db.run(f"UPDATE history SET gifted=2 WHERE id IN ({marks})", [i["id"] for i in gone])
            stats["missing"] = stats.get("missing", 0) + len(gone)
            engine.log(f"🎁 {name}: {label_of(gone)} no longer in this account's harem; skipped")
            todo.extendleft(reversed([i for i in batch if i not in gone]))
            return "retry"
        except GiftRefused as e:
            if len(batch) > 1:
                return await one_by_one(engine, acc, batch, peer, reply_to, levels, ctx, todo, str(e))
            engine.log(f"🎁 {name}: {label} ← bot: {e}")
            if any(w in parsing.normalize(str(e)) for w in ("spam", "ignor", "too fast")):
                stats["failed"] = stats.get("failed", 0) + len(batch)
                return "stop"
        except GiftUnsure:
            # The bot may or may not have given them away: going on could send the same command twice.
            engine.log(f"🎁 {name}: {label} ← Confirm pressed but no receipt; this account stops here. "
                       f"Run gifting again later: characters that were given are skipped automatically")
            stats["failed"] = stats.get("failed", 0) + len(batch)
            return "stop"
        except asyncio.TimeoutError:
            engine.log(f"🎁 {name}: {label} ← no reply from the bot")
            if attempt == 1:
                await asyncio.sleep(30)     # nothing was confirmed, so the same gift may be asked once more
                continue
            stats["failed"] = stats.get("failed", 0) + len(batch)
            return "stop"
        except (errors.UserBannedInChannelError, errors.ChatWriteForbiddenError,
                errors.PeerFloodError, errors.ChannelPrivateError) as e:
            engine.log(f"🎁 {name}: {type(e).__name__}; skipping the rest of this account")
            stats["failed"] = stats.get("failed", 0) + len(batch)
            return "stop"
        except errors.RPCError as e:
            engine.log(f"🎁 {name}: {label} ← {type(e).__name__}")
        else:
            stats["done"] = stats.get("done", 0) + len(batch)
            engine.log(f"🎁 {name} → {label} gifted")
            if ctx and ctx.get("edits") is not None:
                for item in batch:
                    ctx["edits"].put_nowait((acc, item))      # edited in the background, never slows gifting
            return "ok"
        stats["failed"] = stats.get("failed", 0) + len(batch)
        return "fail"
    return "fail"


async def one_by_one(engine, acc, batch, peer, reply_to, levels, ctx, todo, why):
    """The bot did not take the whole command: the same characters are given one per command, so a single
    bad one cannot hold the others back."""
    engine.log(f"🎁 {acc['name']}: {label_of(batch)} ← bot: {why}; trying one by one")
    good, bad = False, 0
    for item in batch:
        result = await send_batch(engine, acc, [item], peer, reply_to, levels, ctx, todo)
        if result == "stop":
            return "stop"
        bad = 0 if result == "ok" else bad + 1
        if bad >= MAX_STREAK:      # several refusals in a row: the problem is not one bad character
            return "stop"
        good = good or result == "ok"
        await brain.nap(engine, *PAUSE)
    return "ok" if good else "fail"


async def gift_account(engine, acc, items, peer, reply_to, levels, ctx=None):
    """All pending characters of one account: BATCH per command, the next one only after the receipt."""
    aid, name = acc["id"], acc["name"]
    size = max(1, (ctx or {}).get("batch", BATCH))
    todo, streak = deque(items), 0
    while todo:
        if streak >= MAX_STREAK:
            engine.log(f"🎁 {name}: {MAX_STREAK} errors in a row; moving to the next account")
            return
        while engine.flooded(aid):
            await asyncio.sleep(max(1, engine.flood[aid] - time.time()))
        batch = take_batch(todo, size)
        outcome = await send_batch(engine, acc, batch, peer, reply_to, levels, ctx, todo)
        if outcome == "stop":
            return
        if outcome == "fail":
            streak += 1
        elif outcome == "ok":
            streak = 0
        await brain.nap(engine, *PAUSE)


async def run(engine, levels):
    """The whole job: archive sync, then account after account."""
    stats = engine.gift_stats
    try:
        owner, boss = engine.owner()
        chat, reply_to = parse_message_link(engine.db.settings()["gift_link"])
        group = await engine.target_group(owner["id"])
        if chat is not None and chat != utils.get_peer_id(group):
            raise ValueError("The target message must be inside the game group")
        target = await boss.get_messages(group, ids=reply_to)
        if not target:
            raise ValueError("Target message not found; check the link")
        recipient = target.sender_id

        if _last_sync is None or time.monotonic() - _last_sync > SYNC_TTL:    # a recent sync is not repeated
            stats["state"] = "Archive sync"
            try:
                added = await sync_archive(engine)
                if added:
                    engine.log(f"🎁 {added} characters added from the archive")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                engine.log(f"🎁 Archive sync failed ({type(e).__name__}: {e}); continuing with the current list")

        ctx = {"client": boss, "archive": None, "name": "?", "user": None, "edits": asyncio.Queue(),
               "batch": brain.batch(engine, BATCH)}      # the brain widens the batch when Telegram is calm
        try:
            ctx["name"] = utils.get_display_name(await boss.get_entity(recipient)) or "?"
            ctx["user"] = await boss.get_input_entity(recipient)
        except Exception:
            pass        # the new owner is then named without a profile link
        raw_archive = engine.db.settings()["archive_group"].strip()
        if raw_archive:
            try:
                ctx["archive"] = await archive.resolve_target(boss, raw_archive)
            except Exception as e:
                engine.log(f"🎁 Archive group unavailable; messages will not be edited ({type(e).__name__})")

        plan = []
        for acc in engine.db.rows("SELECT * FROM accounts WHERE enabled=1 ORDER BY is_owner, id"):
            if acc["tg_id"] == recipient or acc["id"] not in engine.clients or engine.cleaning(acc["id"]):
                continue
            items = pending_items(engine.db, acc["id"], levels)
            if items:
                plan.append((acc, items))
        plan.sort(key=lambda p: -len(p[1]))      # the biggest accounts start first: the run ends sooner
        stats.update(total=sum(len(i) for _, i in plan), state="Sending", batch=BATCH)
        engine.log(f"🎁 Gift run started for {", ".join(sorted(levels))}: {stats['total']} characters from "
                   f"{len(plan)} accounts ({min(PARALLEL, len(plan))} accounts at a time, {BATCH} per /cgift)")
        gate, active = asyncio.Semaphore(brain.parallel(engine, PARALLEL, 40)), []
        worker = asyncio.create_task(edit_worker(engine, ctx)) if ctx["archive"] else None
        if worker is None:
            ctx["edits"] = None

        async def one(acc, items):
            async with gate:
                name = acc["name"]
                await asyncio.sleep(random.uniform(0, START_SPREAD))
                peer = await engine.resolve_group(acc["id"], use_cache=True)
                if not peer:
                    engine.log(f"🎁 {name}: not in the group; skipped")
                    return
                active.append(name)
                stats["account"] = ", ".join(active[:4]) + (f" +{len(active) - 4}" if len(active) > 4 else "")
                try:
                    await gift_account(engine, acc, items, peer, reply_to, levels, ctx)
                finally:
                    active.remove(name)
                    stats["account"] = ", ".join(active[:4]) + (f" +{len(active) - 4}" if len(active) > 4 else "")

        try:
            results = await asyncio.gather(*(one(a, i) for a, i in plan), return_exceptions=True)
            for (acc, _), r in zip(plan, results):
                if isinstance(r, Exception):
                    engine.log(f"🎁 {acc['name']}: {type(r).__name__}: {r}")
            if worker is not None:
                stats["state"] = "Finishing archive edits"
                await ctx["edits"].join()
        finally:
            if worker is not None:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
        stats.update(state="Finished", current="", account="")
        engine.log(f"🎁 Gift run ended for {", ".join(sorted(levels))}: {stats.get('done', 0)} succeeded, {stats.get('failed', 0)} failed, "
                   f"{stats.get('missing', 0)} no longer available")
    except asyncio.CancelledError:
        stats.update(state="Cancelled", current="")
        engine.log("🎁 Gifting cancelled")
        raise
    except Exception as e:
        stats.update(state=f"Error: {e}", current="")
        engine.log(f"🎁 Gifting failed: {type(e).__name__}: {e}")