"""Gifting caught characters with /cgift.

A temporary group is made (giftroom.py), the accounts that hold a wanted character join it, and there,
several accounts at a time (each with one open deal), an account
replies to the recipient's message with `/cgift <ID> <ID> <ID>`. Confirm is pressed again and again until
the "gift info" receipt is seen; only then does that account send its next command. The target message link
only names the recipient and may be in any chat.

Who holds what comes from the `history` table, which mirror.py keeps in step with the archive group.

.env (optional): GIFT_BATCH (characters per /cgift, 1-5, default 3), GIFT_PARALLEL (3-20, default 5)."""
import asyncio
import os
import re
import time
from collections import deque

from telethon import errors, types, utils

import brain
import archive
import card
import status
import mirror
import giftroom
import follow
import parsing

LEVELS = ("legendary", "divine", "mystical", "supreme", "cataphract", "crossverse")


def _env(name, default, low, high):
    try:
        return max(low, min(high, int(os.getenv(name, "") or default)))
    except ValueError:
        return default


BATCH = _env("GIFT_BATCH", 3, 1, 5)             # characters in one /cgift command
PARALLEL = _env("GIFT_PARALLEL", 5, 3, 20)      # accounts gifting at the same moment
REPLY_WAIT = 20         # upper limit (seconds) for the deal overview after /cgift; it is used the moment it arrives
REFUSE_GRACE = 2        # a reply that is not an overview may still be edited into one this soon
CLICK_WAIT = 6          # upper limit for a Cancel press to be acknowledged
CLICK_EVERY = 1.5         # Confirm is pressed again after this long without a receipt ...
CLICK_EVERY_MAX = 10    # ... slowing down to this, so Telegram does not flood-limit the account
GONE_CHECKS = 5         # checks without a Confirm button and without a receipt before the result is unknown
RECEIPT_GRACE = 1.0     # more than one receipt may follow the first one: this long is waited for them
PAUSE = (0.6, 1.2)      # random pause between two commands of one account (the previous one is already confirmed)
MAX_STREAK = 2          # this many failures in a row move on to the next account
MAX_FLOOD = 120         # a longer FloodWait skips the rest of that account
SYNC_TTL = 900          # the archive is not read again for a run that starts this soon after the last sync
DELETE_AFTER = 10       # the gift group is deleted this long after the last gift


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
    """https://t.me/c/5662588195/84648 -> (-1005662588195, 84648). A public link gives (username, id)."""
    raw = (raw or "").strip()
    m = _C_LINK.search(raw)
    if m:
        return int("-100" + m.group(1)), int(m.group(2))
    m = _U_LINK.search(raw)
    if m and m.group(1) != "c":
        return m.group(1), int(m.group(2))
    raise ValueError("Invalid target message link; use something like https://t.me/c/5662588195/84648")


async def resolve_recipient(engine, link):
    """Who receives: the sender of the linked message, in whatever chat it is. No game group is needed.
    The answer is saved, so the link keeps working after that chat is gone. -> (user id, name)."""
    link = (link or "").strip()
    saved = engine.db.settings().get("gift_recipient", "").split("|", 2)
    if len(saved) == 3 and saved[0] == link:
        return int(saved[1]), saved[2]
    chat, msg_id = parse_message_link(link)
    owner, _ = engine.owner()
    order = [owner["id"]] + [a for a in engine.clients if a != owner["id"]]
    for aid in order:
        client = engine.clients.get(aid)
        if client is None:
            continue
        try:
            try:
                peer = await client.get_input_entity(chat)
            except ValueError:
                peer = None
                async for d in client.iter_dialogs():
                    if d.id == chat:
                        peer = d.input_entity
                        break
                if peer is None:
                    continue
            msg = await client.get_messages(peer, ids=msg_id)
            if not msg or not msg.sender_id or msg.sender_id < 0:
                continue
            sender = await msg.get_sender()
            name = (utils.get_display_name(sender) if sender else "") or "?"
            engine.db.set("gift_recipient", f"{link}|{msg.sender_id}|{name}")
            return msg.sender_id, name
        except (ValueError, errors.RPCError):
            continue
    raise ValueError("No online panel account can read the target message; check the link and that "
                     "one account is a member of that chat")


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


async def note_gift(engine, ctx, acc, item, state):
    """Edit the archive message of this character: SOLD, or GIFTED with the new panel owner."""
    if not ctx.get("archive"):
        return
    client, target = ctx["client"], ctx["archive"]
    async for msg in card.find(client, target, item["char_id"]):
        info = card.info_of(msg)
        if status.holder_tg(msg, info) != acc["tg_id"]:
            continue    # already sold, or another account's copy
        info["status"] = state
        if state == "SOLD" and item.get("lost"):
            tg = card.mentions_of(msg)["gifted"]       # it left the harem: no new owner to name
        else:
            info["gifted"], tg = ctx["name"], ctx["tg"]
        await status.safe_write(engine, client, target, msg, info, tg)
        return
    engine.log(f"📝 Archive message {item['name'] or '?'} (ID {item['char_id']}) not found; not edited")


async def edit_worker(engine, ctx):
    """Edits the archive while gifting goes on. Several of these share one queue."""
    queue = ctx["edits"]
    while True:
        acc, item, state = await queue.get()
        try:
            await note_gift(engine, ctx, acc, item, state)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            engine.log(f"📝 Archive edit failed ({type(e).__name__}: {e})")
        finally:
            queue.task_done()


def start_editors(engine, ctx):
    return [asyncio.create_task(edit_worker(engine, ctx)) for _ in range(status.PARALLEL)]


async def stop_editors(workers, ctx, wait=120):
    if workers:
        try:
            await asyncio.wait_for(ctx["edits"].join(), wait)
        except asyncio.TimeoutError:
            pass        # the next archive comparison edits what is left
        for w in workers:
            w.cancel()
        await asyncio.gather(*workers, return_exceptions=True)


def record_done(engine, ctx, acc, item):
    """A receipt arrived: the history and then the archive name the new owner."""
    dest = ctx.get("dest")
    if item["id"] != -1:
        status.transfer(engine.db, item["id"], dest, ctx["name"], ctx["tg"])
    ctx["edits"].put_nowait((acc, item, "GIFTED" if dest else "SOLD"))


def record_missing(engine, ctx, acc, item):
    """'Not found in your harem': SOLD."""
    if item["id"] != -1:
        engine.db.run("UPDATE history SET gifted=2 WHERE id=?", (item["id"],))
    ctx["edits"].put_nowait((acc, dict(item, lost=True), "SOLD"))


def has_button(message, word):
    return any(word in parsing.normalize(getattr(b, "text", "") or "")
               for row in (getattr(message, "buttons", None) or []) for b in row)


async def edit_ctx(engine, tg, name):
    """What the archive editors need. An archive that is not set or unreachable never blocks a transfer."""
    _, boss = engine.owner()
    dest = next(iter(engine.db.rows("SELECT * FROM accounts WHERE tg_id=?", (tg,))), None)
    ctx = {"client": boss, "archive": None, "name": name, "tg": tg, "dest": dest, "edits": asyncio.Queue()}
    raw = engine.db.settings()["archive_group"].strip()
    if raw:
        try:
            ctx["archive"] = await archive.resolve_target(boss, raw)
        except Exception as e:
            engine.log(f"📝 Archive group unavailable; messages will not be edited ({type(e).__name__}: {e})")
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


def is_busy(text):
    plain = parsing.normalize(text)
    return "busy" in plain and ("trade" in plain or "deal" in plain)


async def confirm_until_done(engine, client, peer, queue, overview, test, ids, after_id, who):
    """Press Confirm again and again until the receipt is seen. It only gives up (GiftUnsure) when the
    deal no longer has a Confirm button (or was deleted) and still no receipt can be found."""
    current, presses, gone, click, said = overview, 0, 0, None, set()
    try:
        while True:
            if click is not None and click.done() and not click.cancelled():
                error = click.exception()
                if isinstance(error, errors.FloodWaitError):
                    engine.log(f"🎁 {who}: FloodWait {error.seconds}s on Confirm; waiting, then pressing again")
                    await asyncio.sleep(error.seconds + 1)
                answer = None if error else getattr(click.result(), "message", None)
                if answer and answer not in said:
                    said.add(answer)
                    engine.log(f"🎁 {who}: the bot answered Confirm with: {short(answer)}")
                click = None
            if has_button(current, "confirm"):
                gone = 0
                if click is None or click.done():
                    click = press_now(current, "confirm")
                    presses += 1
                    if presses % 10 == 0:
                        engine.log(f"🎁 {who}: Confirm pressed {presses} times, still waiting for the receipt")
            try:
                await wait_receipts(queue, test, min(CLICK_EVERY + presses * 0.5, CLICK_EVERY_MAX), ids)
                return
            except asyncio.TimeoutError:
                pass
            except Exception:
                await asyncio.sleep(2)      # the reader failed; the chat is read directly below
            try:
                recent = await client.get_messages(peer, limit=50, min_id=after_id)
                if any(test(m) for m in recent):
                    return
                current = await client.get_messages(peer, ids=overview.id)
            except errors.FloodWaitError as e:
                await asyncio.sleep(e.seconds + 1)
                continue
            except (ConnectionError, OSError, errors.ServerError):
                await asyncio.sleep(3)
                continue
            if current is not None and is_receipt(current.raw_text):
                return
            if not has_button(current, "confirm"):
                gone += 1
                if gone >= GONE_CHECKS:
                    raise GiftUnsure("the deal lost its buttons without a receipt")
    finally:
        if click is not None and not click.done():
            click.cancel()


async def cancel_stale(engine, aid, peers):
    """The bot says this account is busy: cancel its own deals that were left open. -> how many."""
    client, count = engine.clients[aid], 0
    for peer in peers:
        try:
            for msg in await client.get_messages(peer, limit=300):
                if (msg.sender_id != engine.game_id or not is_overview(msg.raw_text)
                        or not has_button(msg, "cancel") or not msg.reply_to_msg_id):
                    continue
                command = await client.get_messages(peer, ids=msg.reply_to_msg_id)
                if command is not None and command.out:
                    await press(msg, "cancel")
                    count += 1
        except errors.FloodWaitError:
            raise
        except Exception as e:
            engine.log(f"🎁 Could not look for open deals ({type(e).__name__})")
    return count


async def gift_one(engine, aid, peer, reply_to, batch, levels):
    """give_once, repeated for as long as the bot says the account is still busy with an earlier deal."""
    tries, name = 0, (engine.db.account(aid) or {}).get("name") or str(aid)
    while True:
        try:
            return await give_once(engine, aid, peer, reply_to, batch, levels)
        except GiftRefused as e:
            if not is_busy(str(e)):
                raise
        tries += 1
        peers = [peer]
        try:
            main = await engine.resolve_group(aid, use_cache=True)
            if main:
                peers.append(main)
        except Exception:
            pass
        cancelled = await cancel_stale(engine, aid, peers)
        if cancelled or tries % 5 == 1:
            engine.log(f"🎁 {name}: the bot says busy with a trade deal; "
                       f"{cancelled} open deal(s) cancelled, trying again")
        if tries > 40:
            raise GiftRefused("still busy with another deal after many tries")
        await asyncio.sleep(1 if cancelled else min(tries, 8))


async def give_once(engine, aid, peer, reply_to, batch, levels):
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

        try:
            await confirm_until_done(engine, client, peer, queue, overview, is_ours, ids, sent.id,
                                     (engine.db.account(aid) or {}).get("name") or str(aid))
        except (GiftUnsure, asyncio.CancelledError):
            raise
        except Exception as e:
            raise GiftUnsure(f"error after Confirm: {type(e).__name__}") from e
    finally:
        if reader is not None:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)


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
            gone = e.ids(batch) or (batch if len(batch) == 1 else [])
            if not gone:
                return await one_by_one(engine, acc, batch, peer, reply_to, levels, ctx, todo, str(e))
            # Definitive: the account no longer owns them. Never tried again, and no failure streak.
            for item in gone:
                record_missing(engine, ctx, acc, item)
            stats["missing"] = stats.get("missing", 0) + len(gone)
            engine.log(f"🎁 {name}: {label_of(gone)} not in this account's harem; marked SOLD")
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
            engine.log(f"🎁 {name}: {label} ← the deal closed without a receipt; this account stops here. "
                       f"Run gifting again later: characters that were given are skipped automatically")
            stats["failed"] = stats.get("failed", 0) + len(batch)
            stats["unsure"] = stats.get("unsure", 0) + len(batch)
            return "stop"
        except asyncio.TimeoutError:
            engine.log(f"🎁 {name}: {label} ← no reply from the bot")
            if attempt == 1:
                await asyncio.sleep(5)      # nothing was confirmed, so the same gift may be asked once more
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
            stats["last_gift"] = time.monotonic()
            for item in batch:
                record_done(engine, ctx, acc, item)      # the archive is edited in the background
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


async def gift_account(engine, acc, items, peer, reply_to, levels, ctx):
    """All pending characters of one account: BATCH per command, the next one only after the receipt."""
    aid, name = acc["id"], acc["name"]
    size = max(1, ctx.get("batch", BATCH))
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
    """The whole job: archive sync, a temporary group with only the holding accounts, several accounts
    gifting side by side, and the group deleted DELETE_AFTER seconds after the last gift."""
    stats = engine.gift_stats
    room, workers, ctx = None, [], None
    try:
        owner, _ = engine.owner()
        recipient, name = await resolve_recipient(engine, engine.db.settings()["gift_link"])

        if time.monotonic() - getattr(engine, "mirror_at", -SYNC_TTL) >= SYNC_TTL:
            stats["state"] = "Archive sync"
            try:
                await mirror.run(engine, force=True)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                engine.log(f"🎁 Archive sync failed ({type(e).__name__}: {e}); continuing with the current list")

        plan = []
        for acc in engine.db.rows("SELECT * FROM accounts WHERE enabled=1 ORDER BY is_owner, id"):
            if acc["tg_id"] == recipient or engine.cleaning(acc["id"]):
                continue
            items = pending_items(engine.db, acc["id"], levels)
            if items:
                plan.append((acc, items))
        plan.sort(key=lambda p: -len(p[1]))
        stats.update(total=sum(len(i) for _, i in plan), batch=BATCH)
        if not plan:
            stats.update(state="Finished")
            engine.log("🎁 Nothing to gift for these levels")
            return
        ctx = await edit_ctx(engine, recipient, name)
        ctx["batch"] = brain.batch(engine, BATCH)       # the brain widens the batch when Telegram is calm
        stats["batch"] = ctx["batch"]
        # only the accounts that hold one of these characters join the group
        room = await giftroom.open_room(engine, stats, recipient, owner, [a["id"] for a, _ in plan])
        stats["state"] = "Sending"
        engine.log(f"🎁 Gift run started for {', '.join(sorted(levels))}: {stats['total']} characters from "
                   f"{len(plan)} accounts, {PARALLEL} accounts at a time")
        workers = start_editors(engine, ctx)
        gate = asyncio.Semaphore(PARALLEL)

        async def lane(acc, items):
            peer = room.peers.get(acc["id"])
            if peer is None:
                engine.log(f"🎁 {acc['name']}: could not join the gift group; skipped")
                stats["failed"] = stats.get("failed", 0) + len(items)
                return
            async with gate:
                stats["account"] = acc["name"]
                try:
                    await gift_account(engine, acc, items, peer, room.anchor, levels, ctx)
                except Exception as e:
                    engine.log(f"🎁 {acc['name']}: {type(e).__name__}: {e}")

        await asyncio.gather(*(lane(acc, items) for acc, items in plan))
        if not stats.get("unsure"):
            since = time.monotonic() - stats.get("last_gift", 0)
            await asyncio.sleep(max(0, DELETE_AFTER - since))
            await room.delete(engine)
        else:
            engine.log("🎁 The gift group is kept: check the deals without a receipt by hand")
        room = None
        stats["state"] = "Finishing archive edits"
        await stop_editors(workers, ctx)
        workers = []
        stats.update(state="Finished", current="", account="")
        engine.log(f"🎁 Gift run ended for {', '.join(sorted(levels))}: {stats.get('done', 0)} succeeded, "
                   f"{stats.get('failed', 0)} failed, {stats.get('missing', 0)} marked SOLD (not in harem)")
    except asyncio.CancelledError:
        stats.update(state="Cancelled", current="")
        engine.log("🎁 Gifting cancelled")
        raise
    except Exception as e:
        stats.update(state=f"Error: {e}", current="")
        engine.log(f"🎁 Gifting failed: {type(e).__name__}: {e}")
    finally:
        for w in workers:
            w.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        if room is not None and not stats.get("unsure"):
            await room.delete(engine)
