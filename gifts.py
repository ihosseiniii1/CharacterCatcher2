"""Gifting caught characters with /cgift.

A temporary group is made (giftroom.py), the accounts that hold a wanted character join it, and there,
several accounts at a time (each with one open deal), an account
replies to the recipient's message with `/cgift <ID> <ID> <ID>`. Confirm is pressed for 3 seconds;
if it does not go through, the deal is cancelled and the command is sent again. Every gift goes to the GOD account.

Who holds what comes from the `history` table, which mirror.py keeps in step with the archive group.

.env (optional): GIFT_BATCH (characters per /cgift, 1-3, default 3), GIFT_PARALLEL (3-20, default 5),
GIFT_REPLY_WAIT (seconds to wait for a silent game bot, default 60)."""
import asyncio
import os
import re
import time
from collections import deque

from telethon import errors

import brain
import archive
import card
import status
import waves
import mirror
import giftroom
import follow
import joins
import parsing

LEVELS = ("legendary", "divine", "mystical", "supreme", "cataphract", "crossverse")


def _env(name, default, low, high):
    try:
        return max(low, min(high, int(os.getenv(name, "") or default)))
    except ValueError:
        return default


BATCH = _env("GIFT_BATCH", 3, 1, 3)             # characters in one /cgift command
PARALLEL = _env("GIFT_PARALLEL", 3, 1, 20)      # accounts per wave; the next wave waits for the whole wave
REPLY_WAIT = _env("GIFT_REPLY_WAIT", 60, 20, 3600)   # a silent bot is waited for this long; /cgift is NOT sent again
REMIND_EVERY = 20       # a log line this often while waiting
REFUSE_GRACE = 2        # a reply that is not an overview may still be edited into one this soon
CLICK_WAIT = 6          # upper limit for a Cancel press to be acknowledged
CONFIRM_WINDOW = 3      # Confirm is pressed over and over for this long, then the deal is cancelled and sent again
CONFIRM_EVERY = 0.6     # pause between two presses inside that window
LATE_WAIT = 3           # last wait for a slow receipt before the deal is cancelled
ACCEPTED_WAIT = REPLY_WAIT  # the Confirm button is gone (press accepted): wait this long for the receipt
RESENDS = 3             # how many times an unconfirmed command is sent again
RECEIPT_GRACE = 1.0     # more than one receipt may follow the first one: this long is waited for them
PAUSE = (0.6, 1.2)      # random pause between two commands of one account (the previous one is already confirmed)
MAX_STREAK = 2          # this many failures in a row move on to the next account
SYNC_TTL = 900          # the archive is not read again for a run that starts this soon after the last sync
# (the transfer group is deleted only when a run ends without any problem; otherwise it is kept)
GOD = 338266658         # the only receiver of group gifts; its own characters are not counted
_NOT_AT_GOD = f"account_id NOT IN (SELECT id FROM accounts WHERE tg_id={GOD})"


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


class GiftJoinNeeded(GiftRefused):
    """The game bot locks gift/trade behind its sponsor channel: 'JOIN THE SPONSOR CHANNEL TO USE
    GIFT/TRADE!' with a link button. `msg` is the bot's reply, so the linked channel can be joined."""

    def __init__(self, msg):
        super().__init__(short(msg.raw_text))
        self.msg = msg


class GiftUnsure(Exception):
    """Confirm was pressed but no receipt was seen, not even after looking at the deal again."""


class GiftStuck(GiftUnsure):
    """Confirm did not go through: the deal was cancelled, so the same command can safely be sent again."""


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
                   "WHERE account_id=? AND COALESCE(gifted,0)=0 AND COALESCE(char_id,'')!='' "
                   f"AND {_NOT_AT_GOD} ORDER BY id", (aid,))
    return [r for r in rows if level_of(r["rarity"]) in levels]


def inventory(db):
    """account id -> how many characters of each level it still holds, and how many it has gifted."""
    out = {}
    for r in db.rows("SELECT account_id, rarity, COALESCE(gifted,0) AS gifted, COUNT(*) AS n "
                     f"FROM history WHERE {_NOT_AT_GOD} GROUP BY account_id, rarity, COALESCE(gifted,0)"):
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
        if joins.is_join_prompt(msg.raw_text):
            raise GiftJoinNeeded(msg)      # the sponsor-channel gate never becomes an overview
        other = msg
        end = min(end, time.monotonic() + REFUSE_GRACE)     # it may still be edited into the overview
    if other is not None:
        raise GiftRefused(short(other.raw_text))
    raise asyncio.TimeoutError


async def patient(engine, aid, task):
    """Wait for the bot's answer however late it is (the task has its own upper limit). A log line now
    and then; if the game bot starts ignoring the account meanwhile, waiting is pointless."""
    name, waited = (engine.db.account(aid) or {}).get("name") or str(aid), 0
    task = asyncio.ensure_future(task)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=1)
            if done:
                return task.result()
            waited += 1
            if engine.flooded(aid):
                raise asyncio.TimeoutError
            if waited % REMIND_EVERY == 0:
                engine.log(f"🎁 {name}: the bot has not answered for {waited}s; still waiting")
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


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
        if state == "NOT FOUND":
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
    """'Not found in your harem': NOT FOUND (history.gifted = 2)."""
    if item["id"] != -1:
        engine.db.run("UPDATE history SET gifted=2 WHERE id=?", (item["id"],))
    ctx["edits"].put_nowait((acc, item, "NOT FOUND"))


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
    """Press Confirm over and over for CONFIRM_WINDOW seconds. Returns when the receipt is seen.
    Button still there afterwards: the deal is cancelled -> GiftStuck (safe to send again).
    Button gone but no receipt: GiftUnsure (it may have been given; never sent again blindly)."""
    clicks, current = [], overview

    async def received(wait):
        nonlocal current
        try:
            await wait_receipts(queue, test, wait, ids)
            return True
        except asyncio.TimeoutError:
            pass
        except Exception:
            await asyncio.sleep(wait)       # the reader failed; the chat is read directly below
        try:
            recent = await client.get_messages(peer, limit=50, min_id=after_id)
            current = await client.get_messages(peer, ids=overview.id)
        except errors.FloodWaitError as e:
            await asyncio.sleep(e.seconds + 1)
            return False
        except (ConnectionError, OSError, errors.RPCError):
            return False
        return any(test(m) for m in recent) or (current is not None and is_receipt(current.raw_text))

    try:
        end = time.monotonic() + CONFIRM_WINDOW
        while time.monotonic() < end and has_button(current, "confirm"):
            clicks.append(press_now(current, "confirm"))
            if await received(CONFIRM_EVERY):
                return
            for click in clicks:
                if click.done() and not click.cancelled() and isinstance(click.exception(), errors.FloodWaitError):
                    seconds = click.exception().seconds
                    engine.log(f"🎁 {who}: FloodWait {seconds}s on Confirm; waiting, then pressing again")
                    await asyncio.sleep(seconds + 1)
                    end = time.monotonic() + CONFIRM_WINDOW
                    clicks.clear()
                    break
        if await received(LATE_WAIT):
            return
        if has_button(current, "confirm"):
            for click in clicks:
                click.cancel()
            try:
                await press(current, "cancel")
            except Exception as e:
                engine.log(f"🎁 {who}: Cancel failed ({type(e).__name__})")
            if await received(2):       # a Confirm may have landed at the last moment
                return
            raise GiftStuck("Confirm did not go through")
        end, waited = time.monotonic() + ACCEPTED_WAIT, time.monotonic()
        while time.monotonic() < end:
            if await received(min(5, max(0.1, end - time.monotonic()))):
                return
            if time.monotonic() - waited >= REMIND_EVERY:
                waited = time.monotonic()
                engine.log(f"🎁 {who}: still waiting for the receipt")
        raise GiftUnsure("the deal lost its buttons without a receipt")
    finally:
        for click in clicks:
            if not click.done():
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
    tries, stuck, name = 0, 0, (engine.db.account(aid) or {}).get("name") or str(aid)
    while True:
        try:
            return await give_once(engine, aid, peer, reply_to, batch, levels)
        except GiftStuck:
            stuck += 1
            if stuck > RESENDS:
                raise
            engine.log(f"🎁 {name}: not confirmed; sending /cgift again ({stuck}/{RESENDS})")
            await asyncio.sleep(2)
        except GiftMissing as e:
            # 'not found' after a resend: the earlier, unconfirmed deal did go through
            if stuck and (len(batch) == 1 or len(e.ids(batch)) == len(batch)):
                return
            raise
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

        overview = await patient(engine, aid, wait_overview(
            queue, lambda m: from_game(m) and m.reply_to_msg_id == sent.id, REPLY_WAIT))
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
            engine.on_flood(aid, e.seconds)     # still pending: given when the account is free again
            return "stop"
        except GiftMissing as e:
            gone = e.ids(batch) or (batch if len(batch) == 1 else [])
            if not gone:
                return await one_by_one(engine, acc, batch, peer, reply_to, levels, ctx, todo, str(e))
            # Definitive: the account no longer owns them. Never tried again, and no failure streak.
            for item in gone:
                record_missing(engine, ctx, acc, item)
            stats["missing"] = stats.get("missing", 0) + len(gone)
            engine.log(f"🎁 {name}: {label_of(gone)} not in this account's harem; marked NOT FOUND")
            todo.extendleft(reversed([i for i in batch if i not in gone]))
            return "retry"
        except GiftJoinNeeded as e:
            # The game gates gift/trade behind its sponsor channel: join the linked channel,
            # then send the very same /cgift once more.
            try:
                joined = await engine.join_gift_gate(aid, e.msg)
            except errors.FloodWaitError as ex:
                engine.on_flood(aid, ex.seconds)
                return "stop"
            except Exception as ex:
                engine.log(f"🎁 {name}: sponsor channel join failed ({type(ex).__name__}: {ex})")
                joined = False
            if joined and attempt == 1:
                await asyncio.sleep(2)
                continue
            engine.log(f"🎁 {name}: {label} ← still locked behind the sponsor channel; stopping this account")
            fail(stats, len(batch), "کانال اسپانسری")
            return "stop"
        except GiftRefused as e:
            if len(batch) > 1:
                return await one_by_one(engine, acc, batch, peer, reply_to, levels, ctx, todo, str(e))
            engine.log(f"🎁 {name}: {label} ← bot: {e}")
            if any(w in parsing.normalize(str(e)) for w in ("spam", "ignor", "too fast")):
                fail(stats, len(batch), "ربات بازی رد کرد")
                return "stop"
        except GiftStuck:
            engine.log(f"🎁 {name}: {label} ← still not confirmed after {RESENDS} resends; going on")
            fail(stats, len(batch), "تأیید انجام نشد")
            return "fail"
        except GiftUnsure:
            # The bot may or may not have given them away: going on could send the same command twice.
            engine.log(f"🎁 {name}: {label} ← the deal closed without a receipt; not sent again, going on. "
                       f"Run gifting again later: characters that were given are skipped automatically")
            fail(stats, len(batch), "معامله بدون رسید")
            stats["unsure"] = stats.get("unsure", 0) + len(batch)
            return "fail"
        except asyncio.TimeoutError:
            if engine.flooded(aid):
                return "stop"           # still pending: given when the account is free again
            engine.log(f"🎁 {name}: {label} ← no reply from the bot after a long wait; not sent again")
            fail(stats, len(batch), "ربات بازی جواب نداد")
            return "stop"
        except (errors.UserBannedInChannelError, errors.ChatWriteForbiddenError,
                errors.PeerFloodError, errors.ChannelPrivateError) as e:
            engine.log(f"🎁 {name}: {type(e).__name__}; skipping the rest of this account")
            fail(stats, len(batch), type(e).__name__)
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
        fail(stats, len(batch), "ربات بازی رد کرد")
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


def fail(stats, count, why):
    """Count characters that were not given, with the reason shown in the panel."""
    if count > 0:
        stats["failed"] = stats.get("failed", 0) + count
        why_map = stats.setdefault("why", {})
        why_map[why] = why_map.get(why, 0) + count


async def gift_account(engine, acc, items, peer, reply_to, levels, ctx):
    """All pending characters of one account: BATCH per command, the next one only after the receipt."""
    aid, name = acc["id"], acc["name"]
    size = max(1, ctx.get("batch", BATCH))
    todo, streak = deque(items), 0
    while todo:
        if engine.flooded(aid):
            engine.log(f"🎁 {name}: in FloodWait; set aside, joins the room again when it is free")
            return
        if streak >= MAX_STREAK:
            engine.log(f"🎁 {name}: {MAX_STREAK} errors in a row; moving to the next account")
            fail(engine.gift_stats, len(todo), "خطای پشت‌سرهم")
            return
        batch = take_batch(todo, size)
        outcome = await send_batch(engine, acc, batch, peer, reply_to, levels, ctx, todo)
        if outcome == "stop":
            if not engine.flooded(aid):
                fail(engine.gift_stats, len(todo), "اکانت متوقف شد")
            else:
                engine.log(f"🎁 {name}: in FloodWait; set aside, joins the room again when it is free")
            return
        if outcome == "fail":
            streak += 1
        elif outcome == "ok":
            streak = 0
        await brain.nap(engine, *PAUSE)


async def run(engine, levels):
    """The whole job: archive sync, then every holding account gathers in the ONE transfer room of
    this run (a new group is not made per wave) and several accounts gift side by side. When the run
    ends the room is deleted, so no GIFT chat stays behind."""
    stats = engine.gift_stats
    workers, ctx = [], None
    try:
        owner, _ = engine.owner()
        dest = next(iter(engine.db.rows("SELECT * FROM accounts WHERE tg_id=?", (GOD,))), None)
        if not dest:
            raise ValueError(f"The GOD account ({GOD}) is not logged in to the panel")
        recipient, name = GOD, dest["name"]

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
            if not items:
                continue
            plan.append((acc, items))
        plan.sort(key=lambda p: -len(p[1]))
        stats.update(total=sum(len(i) for _, i in plan), batch=BATCH)
        if not plan:
            stats.update(state="Finished")
            engine.log("🎁 Nothing to gift for these levels")
            return
        ctx = await edit_ctx(engine, recipient, name)
        ctx["batch"] = BATCH                            # never more than 3, whatever the pace
        stats["batch"] = ctx["batch"]
        workers = start_editors(engine, ctx)
        counts = {a["id"]: len(i) for a, i in plan}

        def has_left(acc):
            return not engine.cleaning(acc["id"]) and bool(pending_items(engine.db, acc["id"], levels))

        async def open_room(accs):
            # only the accounts that hold one of these characters join the group
            room = await giftroom.open_room(engine, stats, recipient, owner, [a["id"] for a in accs])
            room.last = 0.0
            stats["state"] = "Sending"
            return room

        async def serve(acc, room):
            items = pending_items(engine.db, acc["id"], levels)
            peer, anchor = room.peers.get(acc["id"]), room.anchor
            if peer is None:
                if engine.flooded(acc["id"]):
                    return
                try:
                    peer, anchor = await giftroom.fallback(engine, room, dest["id"], acc["id"])
                    engine.log(f"🎁 {acc['name']}: could not join the gift group; gifting in the game group")
                except errors.FloodWaitError as e:
                    engine.on_flood(acc["id"], e.seconds)
                    return
                except Exception as e:
                    engine.log(f"🎁 {acc['name']}: not in the gift group or the game group ({type(e).__name__}: {e})")
                    fail(stats, len(items), f"نه گروه گیفت، نه گروه اصلی ({type(e).__name__})")
                    return
            stats["account"] = acc["name"]
            unsure = stats.get("unsure", 0)
            try:
                await gift_account(engine, acc, items, peer, anchor, levels, ctx)
            except errors.FloodWaitError as e:
                engine.on_flood(acc["id"], e.seconds)
            except Exception as e:
                engine.log(f"🎁 {acc['name']}: {type(e).__name__}: {e}")
                fail(stats, len(pending_items(engine.db, acc["id"], levels)), type(e).__name__)
            room.last = time.monotonic()

        def waiting_for(count, seconds):
            stats["waiting"] = count
            if seconds:
                stats.update(state=f"Waiting for FloodWait ({seconds}s)", current="", account="")

        async def close(room, at_once=False, finished=False):
            # the run is over — also when cancelled (waves.run calls close in its finally): the
            # transfer group is deleted, so no GIFT chat stays in the accounts' chat lists.
            clean = (finished and not stats.get("failed") and not stats.get("unsure")
                     and not any(has_left(a) for a, _ in plan))
            if clean or room.main_mode:
                await giftroom.close_room(engine, room)
            else:
                engine.log("🎁 The run had problems or was stopped: the gift group is KEPT for the next run")

        engine.log(f"🎁 Gift run started for {', '.join(sorted(levels))}: {stats['total']} characters from "
                   f"{len(counts)} accounts, {PARALLEL} accounts at a time")
        await waves.run(engine, [a for a, _ in plan], PARALLEL, open_room, serve, has_left, waiting_for, close)
        stats["state"] = "Finishing archive edits"
        await stop_editors(workers, ctx)
        workers = []
        stats.update(state="Finished", current="", account="")
        engine.log(f"🎁 Gift run ended for {', '.join(sorted(levels))}: {stats.get('done', 0)} succeeded, "
                   f"{stats.get('failed', 0)} failed, {stats.get('missing', 0)} marked NOT FOUND (not in harem)")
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
