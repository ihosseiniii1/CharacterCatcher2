"""Black market: move chosen characters from one or many panel accounts to one destination account.

A temporary supergroup is made (every source account + the destination + the game bot), every character is
given with /cgift one at a time (the next only after the receipt), and the group is DELETED as soon as
the transfer ends — also when it is cancelled: no BM chat stays behind in the chat lists.

One character that fails (no longer in the sender's harem, the bot refuses, no answer) never stops the
transfer: it is logged, counted and skipped, and the rest is still given.

Who does what is decided automatically (brain.py):
 - the payload may name the sources ({items: [{aid, ids}]}, or legacy {from, ids}), or only the characters
   ({char_ids: [...]}) — in the latter case the best holding account is picked per character;
 - an offline source is connected, and one that will not connect is quietly dropped from the plan;
 - the group is built by the first source, then the destination, then the other sources, then other
   panel accounts — whoever Telegram allows (a spamreported account is skipped, never blocking).

After every hand-over the archive caption of the character is edited: it names the new owner and is
tagged SOLD (the same edit the group gift run makes).
"""
import asyncio
import random
import time
from collections import Counter, deque

from flask import jsonify, request
from telethon import errors, utils
from telethon.tl import functions

import brain
import gifts
import joins
import parsing
import waves

DEFAULT_TARGET = 338266658      # @iHobit

EXTRA_MAKERS = 5        # when no participant can create the group, this many other panel accounts may try
CREATE_TRIES = 2        # one party may build its group this often (the link of a brand-new group can be refused once)

# Telegram refuses these accounts outright (spamreported, too many channels, deactivated...): creating a
# group with them is pointless, the next account has to build it. They still join the group as normal.
CANT = tuple(getattr(errors, n) for n in ("UserRestrictedError", "UserChannelsTooMuchError", "ChannelsTooMuchError",
                                          "UserDeactivatedError", "UserDeactivatedBanError", "PhoneNumberBannedError")
             if hasattr(errors, n))


class AllLimited(RuntimeError):
    """No enabled account may create a group right now (all limited, flooded or full). The caller
    (giftroom.open_room) answers with the main-group fallback: GOD joins the main group and the
    transfer happens there — see giftroom.main_room."""


def target_tg(db_rows):
    r = db_rows("SELECT value FROM settings WHERE key='market_target'")
    return int(r[0]["value"]) if r and r[0]["value"] else DEFAULT_TARGET


def busy(engine):
    task = getattr(engine, "market_task", None)
    return bool(task and not task.done())


async def online(engine, aid):
    """The client of an account, connecting it first when it is offline."""
    client = engine.clients.get(aid)
    if client is None or not client.is_connected():
        await engine.connect(aid)
        client = engine.clients.get(aid)
    if client is None:
        raise ValueError(f"اکانت وصل نشد: {engine.status.get(aid, 'offline')}")
    return client


def group_plan(engine, data):
    """Every copy that panel accounts (other than the destination) still hold of one anime, or of one
    character with all its variants. -> [(acc_row, [char_id, ...])]; an ID repeats once per copy."""
    anime = str(data.get("anime") or "").strip()
    name = str(data.get("character") or "").strip()
    if anime:
        where, args = "anime=? COLLATE NOCASE", (anime,)
    elif name:
        base = parsing.base_name(name)
        if base and engine.db.rows("SELECT 1 FROM history WHERE base=? LIMIT 1", (base,)):
            where, args = "base=?", (base,)
        else:
            where, args = "name=? COLLATE NOCASE", (name,)
    else:
        return []
    held = {}
    for r in engine.db.rows("SELECT account_id,char_id FROM history WHERE COALESCE(gifted,0)=0 AND "
                            f"COALESCE(char_id,'')!='' AND {where} ORDER BY at", args):
        held.setdefault(r["account_id"], []).append(str(r["char_id"]))
    target = target_tg(engine.db.rows)
    accs = {a["id"]: a for a in engine.db.rows("SELECT * FROM accounts WHERE enabled=1")}
    return [(accs[aid], ids) for aid, ids in held.items() if aid in accs and accs[aid]["tg_id"] != target]


def resolve_plan(engine, data):
    """-> ([(acc_row, [char_id, ...])], [ids nobody holds]) from the request body.
    {items: [{aid, ids}]} / {from, ids} name the sources; {char_ids: [...]} lets the brain pick them."""
    raw = {}
    items = data.get("items")
    if isinstance(items, list):
        for it in items:
            if not isinstance(it, dict):
                continue
            try:
                aid = int(it.get("aid") or 0)
            except (TypeError, ValueError):
                continue
            ids = [str(i).strip() for i in (it.get("ids") or []) if str(i).strip().isdigit()]
            if aid and ids:
                raw.setdefault(aid, []).extend(ids)
    elif data.get("char_ids"):
        ids = [str(i).strip() for i in (data.get("char_ids") or []) if str(i).strip().isdigit()]
        return brain.pick_sources(engine, ids, target_tg(engine.db.rows))
    else:                                   # the original single-source payload
        ids = [str(i).strip() for i in (data.get("ids") or []) if str(i).strip().isdigit()]
        try:
            src = int(data.get("from") or 0)
        except (TypeError, ValueError):
            src = 0
        if src and ids:
            raw[src] = ids
    plan, missing = [], []
    for aid, ids in raw.items():
        acc = engine.db.account(aid)
        if acc:
            plan.append((acc, list(dict.fromkeys(ids))))
        else:
            missing.extend(ids)
    return plan, missing


async def start(engine, data):
    if busy(engine):
        raise ValueError("یک انتقال در حال انجام است")
    if engine.gift_task and not engine.gift_task.done():
        raise ValueError("گیفت گروهی در حال اجراست؛ اول آن را متوقف کنید")
    import giftroom      # here, not at the top: giftroom imports this module
    if giftroom.purge_busy(engine):
        raise ValueError("پاک‌سازی گروه‌های قدیمی در حال اجراست؛ بعد از تمام شدنش امتحان کنید")
    data = data or {}
    if data.get("anime") or data.get("character"):
        plan, missing = group_plan(engine, data), []
    else:
        plan, missing = resolve_plan(engine, data)
    if missing:
        raise ValueError("این کاراکترها الان در هیچ اکانتی موجود نیستند (یا قبلاً گیفت شده‌اند): "
                         + "، ".join(missing[:10]) + (" …" if len(missing) > 10 else ""))
    if not plan:
        raise ValueError("هیچ کاراکتری انتخاب نشده")
    tg = target_tg(engine.db.rows)
    dst = engine.db.rows("SELECT * FROM accounts WHERE tg_id=?", (tg,))
    if not dst:
        raise ValueError(f"اکانت مقصد ({tg}) داخل پنل لاگین نیست")
    dest = dst[0]
    srcs = []
    for acc, ids in plan:
        if acc["id"] == dest["id"]:
            if len(plan) == 1:
                raise ValueError("اکانت فرستنده را درست انتخاب کنید (غیر از مقصد)")
            missing.extend(ids)             # the destination cannot hand over to itself: drop that part
            continue
        if engine.cleaning(acc["id"]):
            raise ValueError(f"اکانت {acc['name']} در حال پاک‌سازی است")
        srcs.append((acc, ids))
    if not srcs:
        raise ValueError("هیچ اکانت فرستنده‌ای باقی نماند")
    names = [a["name"] for a, _ in srcs]
    label = names[0] if len(names) == 1 else f"{names[0]} + {len(names) - 1} اکانت دیگر"
    total = sum(len(i) for _, i in srcs)
    engine.market = dict(state="اتصال اکانت‌ها", done=0, total=total, error="", source=label)
    engine.log(f"🕶 انتقال شروع شد: {total} کاراکتر از {len(srcs)} اکانت به {dest['name']}")
    engine.market_task = asyncio.create_task(run(engine, srcs, dest))
    engine.market_task.add_done_callback(lambda _: engine.mirror_now.set())     # check the statuses at once


async def cancel(engine):
    if busy(engine):
        engine.market_task.cancel()
        await asyncio.gather(engine.market_task, return_exceptions=True)


async def bot_username(engine, client):
    for c in [engine.clients.get(a["id"]) for a in engine.db.rows("SELECT id FROM accounts WHERE is_owner=1")] + [client]:
        if c is None:
            continue
        try:
            name = (await c.get_entity(engine.game_id)).username
            if name:
                return name
        except (ValueError, errors.RPCError):
            pass
    raise ValueError("ربات بازی پیدا نشد؛ اکانت اصلی باید آنلاین باشد")


async def joined_chat(client, code, result):
    """The joined group, as this account sees it (its own access hash)."""
    joins.check_result(result)
    # Old layers: result.chats. New layers: result.updates.chats, which may be absent.
    chats = getattr(getattr(result, "updates", result), "chats", None)
    if chats:
        return chats[0]
    info = await client(functions.messages.CheckChatInviteRequest(code))
    return info.chat


async def add_directly(maker, joiner, channel, chat_id, ids=None):
    """Add the account without a link. -> the group as the joiner sees it, or None.
    ids: {client: account id} — a FloodWait of the INVITE belongs to the maker, not the joiner,
    and Telegram punishes inviters with waits of many hours; it must land on the right account."""
    try:
        me = await joiner.get_me()
        if not me.username:
            return None
        await maker(functions.channels.InviteToChannelRequest(channel, [await maker.get_input_entity(me.username)]))
        for _ in range(3):
            await asyncio.sleep(1)
            for dialog in await joiner.get_dialogs(limit=20):
                if getattr(dialog.entity, "id", None) == chat_id:
                    return dialog.entity
    except errors.FloodWaitError as e:
        if ids:
            e.who = ids.get(maker)      # the invite was sent by the maker's session
        raise
    except (ValueError, errors.RPCError):
        pass    # privacy settings or a restricted account: try a new group
    return None


async def bring_in(engine, maker, joiner, channel, chat_id, code, ids=None):
    """The joiner enters the group: by the invite link first, then a direct add. -> its view, or None."""
    try:
        joined = await joiner(functions.messages.ImportChatInviteRequest(code))
        return await joined_chat(joiner, code, joined)
    except errors.FloodWaitError as e:
        if ids and getattr(e, "who", None) is None:
            e.who = ids.get(joiner)     # the import was the joiner's own request
        raise
    except errors.UserAlreadyParticipantError:      # already inside, e.g. after an interrupted try
        return (await joiner(functions.messages.CheckChatInviteRequest(code))).chat
    except (ValueError, errors.RPCError) as e:
        engine.log(f"🕶 عضویت با لینک انجام نشد ({type(e).__name__})؛ افزودن مستقیم امتحان می‌شود")
    return await add_directly(maker, joiner, channel, chat_id, ids)


async def build(engine, job, maker, joiners, label, tries=CREATE_TRIES, title="BM", ids=None, pre=None):
    """One account builds the temporary group: create it (or take the group `pre` = (chat, channel) that
    the parallel scan race already made), add the game bot, export the link and bring every
    account in `joiners` in. -> (maker, input channel, {client: that account's view of the group}) or None.
    A maker that Telegram refuses outright (spamreported, too many groups, ...) is not retried — the next
    account builds instead; other failures are retried once, because the link of a new group can be refused.
    A FloodWait never fails the whole job: a flooded JOINER is recorded and the build goes on without it,
    and a flooded MAKER (its invite is what earns the long waits) is passed over — the next candidate builds.
    ids: {client: account id}, so a FloodWait is recorded on the account that really earned it."""
    for t in range(1, tries + 1):
        job["state"] = f"ساخت گروه موقت ({label}، تلاش {t})" if tries > 1 else f"ساخت گروه موقت ({label})"
        chat, ok = None, False
        try:
            if pre is not None:                # the scan race already created this group with this maker
                chat, channel = pre
            else:
                try:
                    chat, channel = await create_channel(maker, title)
                except CANT as e:
                    engine.log(f"🕶 {label} اجازهٔ ساخت گروه ندارد ({type(e).__name__}: {e})؛ اکانت بعدی امتحان می‌شود")
                    return None
                except errors.FloodWaitError as e:
                    if ids and ids.get(maker) is not None:
                        engine.on_flood(ids.get(maker), e.seconds)
                    engine.log(f"🕶 {label} فعلاً نمی‌تواند گروه بسازد (FloodWait {e.seconds}s)؛ اکانت بعدی امتحان می‌شود")
                    return None
            bot = await maker.get_input_entity(await bot_username(engine, maker))
            await maker(functions.channels.InviteToChannelRequest(channel, [bot]))
            link = (await maker(functions.messages.ExportChatInviteRequest(utils.get_input_peer(chat)))).link
            code = link.rsplit("/", 1)[-1].lstrip("+")
            await brain.nap(engine, 0.5, 0.9)      # a link of a brand new group may not be accepted at once
            seen = await asyncio.gather(*(bring_in(engine, maker, j, channel, chat.id, code, ids)
                                          for j in joiners), return_exceptions=True)
            views = {}
            for j, res in zip(joiners, seen):
                if isinstance(res, errors.FloodWaitError):
                    who = getattr(res, "who", None)
                    if who is None and ids:
                        who = ids.get(j)
                    if who is not None:
                        engine.on_flood(who, res.seconds)
                elif isinstance(res, BaseException):
                    engine.log(f"🕶 عضویت یکی از اکانت‌ها ناکام ماند ({type(res).__name__}: {res})")
                elif res is not None:
                    views[j] = res
            if not views and joiners:
                raise RuntimeError("هیچ اکانتی عضو گروه موقت نشد")
            ok = True
            return maker, channel, {maker: chat, **views}
        except errors.FloodWaitError as e:
            if ids and getattr(e, "who", None) is None:
                e.who = ids.get(maker)      # the bot invite or the link export was the maker's request
            who = getattr(e, "who", None)
            if who is not None:
                engine.on_flood(who, e.seconds)
            engine.log(f"🕶 ساخت گروه با FloodWait {e.seconds}s رد شد؛ اکانت بعدی امتحان می‌شود")
            return None
        except Exception as e:
            engine.log(f"🕶 ساخت گروه موقت ناکام ماند ({label}، تلاش {t}: {type(e).__name__}: {e})")
        finally:
            if chat is not None and not ok:     # never leave a half-built group behind
                try:
                    await maker(functions.channels.DeleteChannelRequest(utils.get_input_channel(chat)))
                except Exception as e:
                    engine.log(f"🕶 گروه موقت حذف نشد ({type(e).__name__})")
        await brain.nap(engine, 1.4, 2.4)
    return None


async def make_group(engine, job, clients, order, title="BM"):
    """A temporary group holding every participant (all sources + the destination) and the game bot.
    clients: {account_id: client}; order: the account ids that take part.
    -> (maker's client, maker's input channel, {client: that account's view of the group})

    WHO can build is scanned in ONE step: every enabled account asks Telegram for a brand-new group at
    the same moment — the scan takes seconds even with 50 accounts instead of testing them one by one.
    Only the accounts Telegram lets create a group stay in the race; a RANDOM one of them wins and
    equips its group (game bot, link, joiners) — never always the same one: the invites of a group are
    what earn Telegram's long FloodWaits, so they spread over the accounts. Every losing account's
    throwaway group is deleted the moment the winner is chosen."""

    party = list(clients.values())
    used = {aid for aid, c in engine.clients.items() if any(c is p for p in party)}
    enabled = [r["id"] for r in engine.db.rows("SELECT id FROM accounts WHERE enabled=1 ORDER BY id")
               if r["id"] not in used and not engine.flooded(r["id"])]
    participants = [aid for aid in order if aid in clients and not engine.flooded(aid)]
    candidates = list(dict.fromkeys(participants + enabled))[:RACE_MAX]
    job["state"] = f"اسکن اکانت‌های سازنده ({len(candidates)} اکانت هم‌زمان)"

    gate = asyncio.Semaphore(RACE_CONNECT)

    async def prep(aid):
        client = clients.get(aid)
        if client is not None:
            return aid, client
        async with gate:
            return aid, await online(engine, aid)      # offline accounts connect side by side

    prepped = await asyncio.gather(*(prep(a) for a in candidates), return_exceptions=True)
    ready = []
    for r in prepped:
        if isinstance(r, BaseException):
            engine.log(f"🕶 یک اکانت برای اسکن سازنده‌ها وصل نشد ({type(r).__name__}: {r})")
        else:
            ready.append(r)
    who = {client: aid for aid, client in ready}       # every FloodWait lands on its own account

    scanned = await asyncio.gather(*(create_channel(c, title) for _a, c in ready), return_exceptions=True)
    winners, refused, held = [], 0, 0
    for (aid, client), res in zip(ready, scanned):
        if not isinstance(res, BaseException):
            winners.append((aid, client, res[0], res[1]))   # (aid, client, chat, input channel)
        elif isinstance(res, CANT):
            refused += 1
        elif isinstance(res, errors.FloodWaitError):
            held += 1                          # the burst itself: no wait is recorded on the account
        else:
            engine.log(f"🕶 ساخت گروه آزمایشی برای یک اکانت رد شد ({type(res).__name__}: {res})")
    if refused:
        engine.log(f"🕶 {refused} اکانت اصلاً اجازهٔ ساخت گروه ندارند؛ از فهرست سازنده‌ها حذف شدند")
    if held:
        engine.log(f"🕶 {held} اکانت همین حالا اجازهٔ ساخت ندارند (FloodWait)؛ این دور کنار گذاشته شدند")
    if not winners:
        raise AllLimited("هیچ اکانتی نتوانست گروه موقت را بسازد (همه محدود یا پُر بودند)")
    random.shuffle(winners)         # a random capable account builds — the load spreads over all of them
    engine.log(f"🕶 {len(winners)} اکانت توانستند گروه بسازند؛ سازنده تصادفی انتخاب می‌شود")

    async def drop(race_chat):
        _aid, client, _chat, channel = race_chat
        try:
            await client(functions.channels.DeleteChannelRequest(channel))
        except Exception as e:
            engine.log(f"🕶 گروه آزمایشی یک اکانت حذف نشد ({type(e).__name__})")

    made, tried = None, 0
    try:
        for aid, client, chat, channel in winners:
            acc = engine.db.account(aid) or {}
            name = acc.get("name") or f"اکانت {aid}"
            tried += 1                          # from here build() owns this group (deletes it on failure)
            made = await build(engine, job, client, [c for c in party if c is not client],
                               f"اکانت {name}", ids=who, title=title, pre=(chat, channel), tries=1)
            if made is not None:
                break
    finally:                                    # also on cancel: only the winner's group survives
        await asyncio.gather(*(drop(w) for w in winners[tried:]), return_exceptions=True)
    if made is None:
        raise AllLimited("هیچ اکانتی نتوانست گروه موقت را بسازد (همه محدود یا پُر بودند)")
    return made


SKIP_REST = ("spam", "ignor", "too fast")   # bot refusals that end this source account for now


async def create_channel(maker, title):
    """CreateChannelRequest only: a brand-new megagroup with a random number in its title.
    -> (chat, input channel); CANT / FloodWaitError pass through untouched."""
    made = await maker(functions.channels.CreateChannelRequest(
        title=f"{title} {random.randint(1000, 9999)}", about="temporary", megagroup=True))
    chat = made.chats[0]
    return chat, utils.get_input_channel(chat)


RACE_CONNECT = 20       # accounts connecting at the same moment before the builder scan
RACE_MAX = 80           # at most this many accounts join the create race in one burst


async def hand_over(engine, job, acc, peer, anchor_id, item):
    """One /cgift of one character inside the temporary group. -> 'ok' | 'miss' | 'unsure' | 'fail' | 'stop'.
    Never raises for a broken character: the transfer has to go on with the rest."""
    for attempt in (1, 2):
        try:
            await gifts.gift_one(engine, acc["id"], peer, anchor_id, [item], None)
            return "ok"
        except errors.FloodWaitError as e:
            engine.on_flood(acc["id"], e.seconds)
            engine.log(f"🕶 {acc['name']}: FloodWait {e.seconds}s؛ بقیهٔ این اکانت رد شد")
            return "stop"
        except gifts.GiftMissing:
            engine.log(f"🕶 {acc['name']}: {item['name'] or item['char_id']} در حرم این اکانت نیست؛ NOT FOUND شد")
            return "miss"
        except gifts.GiftJoinNeeded as e:
            # The game gates gift/trade behind its sponsor channel: join the linked channel,
            # then the loop's second attempt sends the same /cgift again.
            try:        # an error here must not end the whole transfer
                joined = await engine.join_gift_gate(acc["id"], e.msg)
            except errors.FloodWaitError as ex:
                engine.on_flood(acc["id"], ex.seconds)
                return "stop"
            except Exception as ex:
                engine.log(f"🕶 {acc['name']}: کانال اسپانسری ({type(ex).__name__}: {ex})")
                return "fail"
            if joined and attempt == 1:
                engine.log(f"🕶 {acc['name']}: عضویت در کانال اسپانسری انجام شد؛ دوباره تلاش می‌شود")
                await asyncio.sleep(2)
                continue
            engine.log(f"🕶 {acc['name']}: {item['name'] or item['char_id']} ← کانال اسپانسری هنوز اجازهٔ معامله نمی‌دهد")
            return "fail"
        except gifts.GiftUnsure:
            engine.log(f"🕶 {acc['name']}: {item['name'] or item['char_id']} ← Confirm زده شد ولی رسید نیامد؛ "
                       "ادامه با بقیهٔ کاراکترها")
            job["unsure"] = job.get("unsure", 0) + 1
            return "unsure"
        except gifts.GiftRefused as e:
            text = parsing.normalize(str(e))
            if any(w in text for w in SKIP_REST):
                engine.log(f"🕶 {acc['name']}: ربات بازی موقتاً این اکانت را رد کرد ({gifts.short(str(e))})؛ "
                           "بقیهٔ این اکانت رد شد")
                return "stop"
            engine.log(f"🕶 {acc['name']}: {item['name'] or item['char_id']} ← ربات: {gifts.short(str(e))}")
            if attempt == 2:
                return "fail"
            await brain.nap(engine, 1.5, 2.5)
        except asyncio.TimeoutError:
            engine.log(f"🕶 {acc['name']}: {item['name'] or item['char_id']} ← ربات بازی جواب نداد")
            if attempt == 2:
                return "fail"
            await asyncio.sleep(8)      # nothing was confirmed, so the same gift may be asked once more
        except asyncio.CancelledError:
            raise
        except Exception as e:
            engine.log(f"🕶 {acc['name']}: {item['name'] or item['char_id']} ← {type(e).__name__}: {gifts.short(str(e))}")
            if attempt == 2:
                return "fail"
            await brain.nap(engine, 1.5, 2.5)
    return "fail"


async def run(engine, srcs, dst):
    job = engine.market
    workers, ctx = [], None
    try:
        import giftroom      # here, not at the top: giftroom imports this module
        clients, plan = {}, []

        async def up(acc, ids):
            try:
                clients[acc["id"]] = await online(engine, acc["id"])
                plan.append((acc, ids))
            except Exception as e:      # the brain drops a source that stays dark instead of failing all
                engine.log(f"🕶 اکانت فرستنده {acc['name']} وصل نشد؛ از این انتقال حذف شد ({type(e).__name__}: {e})")
                job["total"] -= len(ids)

        await asyncio.gather(*(up(acc, ids) for acc, ids in srcs))
        if not plan:
            raise ValueError("هیچ اکانت فرستنده‌ای آنلاین نشد")
        clients[dst["id"]] = await online(engine, dst["id"])
        left = {a["id"]: deque(ids) for a, ids in plan}
        ctx = await gifts.edit_ctx(engine, dst["tg_id"], dst["name"])
        workers = gifts.start_editors(engine, ctx)

        async def open_room(accs):
            # only the first source and the destination build the group; the other sources join it
            room = await giftroom.open_room(engine, job, dst["tg_id"], accs[0], [a["id"] for a in accs], title=None)
            room.keep, room.last = False, 0.0
            return room

        async def serve(acc, room):
            aid, ids = acc["id"], left[acc["id"]]
            peer, anchor = room.peers.get(aid), room.anchor
            if peer is None:
                if engine.flooded(aid):
                    return
                try:
                    peer, anchor = await giftroom.fallback(engine, room, dst["id"], aid)
                    engine.log(f"🕶 {acc['name']}: وارد گروه موقت نشد؛ در گروه اصلی گیفت می‌کند")
                except errors.FloodWaitError as e:
                    engine.on_flood(aid, e.seconds)
                    return
                except Exception as e:
                    engine.log(f"🕶 {acc['name']}: نه گروه موقت، نه گروه اصلی ({type(e).__name__}: {e})؛ رد شد")
                    job["fail"] = job.get("fail", 0) + len(ids)
                    ids.clear()
                    return
            while ids and not engine.flooded(aid):
                cid = ids.popleft()
                rows = engine.db.rows("SELECT id,name,char_id,rarity,anime FROM history WHERE account_id=? "
                                      "AND char_id=? AND COALESCE(gifted,0)=0 ORDER BY id LIMIT 1", (aid, cid))
                item = rows[0] if rows else dict(id=-1, name="", char_id=cid, rarity="", anime="")
                job["state"] = f"گیفت {item['name'] or cid} ({acc['name']})"
                outcome = await hand_over(engine, job, acc, peer, anchor, item)
                if outcome == "ok":
                    job["done"] += 1
                    gifts.record_done(engine, ctx, acc, item)
                    engine.log(f"🕶 {acc['name']} → {dst['name']}: {item['name'] or '?'} (ID {cid}) GIFTED")
                elif outcome == "miss":
                    job["fail"] = job.get("fail", 0) + 1
                    gifts.record_missing(engine, ctx, acc, item)
                elif outcome == "unsure":       # counted on its own
                    pass
                elif outcome == "stop" and engine.flooded(aid):
                    ids.appendleft(cid)         # not given: stays for the group after the FloodWait
                else:
                    job["fail"] = job.get("fail", 0) + 1
                    if outcome == "stop":       # this account cannot gift for now: its rest is skipped
                        job["fail"] += len(ids)
                        ids.clear()
                room.last = time.monotonic()
                if ids:
                    await brain.nap(engine, *gifts.PAUSE)

        def waiting_for(count, seconds):
            job["waiting"] = count
            if seconds:
                job["state"] = f"منتظر پایان FloodWait: {count} اکانت ({seconds} ثانیه)"

        async def close(room, at_once=False, finished=False):
            # the transfer is over — also when it is cancelled (waves.run calls close in its finally):
            # the group is deleted at once, so no BM chat stays in the accounts' chat lists.
            clean = finished and not job.get("fail") and not job.get("unsure") and not any(left.values())
            if clean or room.main_mode:
                await giftroom.close_room(engine, room)
            else:
                engine.log("🕶 انتقال مشکل داشت یا متوقف شد؛ گروه انتقال حذف نشد و دفعهٔ بعد استفاده می‌شود")

        await waves.run(engine, [a for a, _ in plan], gifts.PARALLEL, open_room, serve,
                        lambda a: bool(left[a["id"]]), waiting_for, close)
        unsure = job.get("unsure", 0)
        job["state"] = "تمام شد" if not unsure else f"تمام شد ({unsure} نامشخص)"
        if unsure:
            job["error"] = (f"{unsure} کاراکتر بعد از Confirm رسیدی نیامد؛ معلوم نیست گیفت شدند یا نه. "
                            "با «بررسی و اصلاح وضعیت‌ها» در صفحهٔ گیفت وضعیت‌ها را چک کن")
    except asyncio.CancelledError:
        job["state"] = "لغو شد"
        raise
    except asyncio.TimeoutError:
        job.update(state="ناموفق", error="ربات بازی در گروه جواب نداد")
    except Exception as e:
        job.update(state="ناموفق", error=f"{type(e).__name__}: {e}"[:200])
    finally:
        if workers:
            await gifts.stop_editors(workers, ctx)
        if job.get("error"):
            engine.log(f"🕶 {job['error']}")


def register(app, engine, db, wait):
    body = lambda: request.get_json(silent=True) or {}

    @app.get("/api/market")
    def market_state():
        rows = db.read("SELECT id,name,username,tg_id,is_owner FROM accounts ORDER BY is_owner DESC,id")
        held = {r["account_id"]: r["n"] for r in db.read(
            "SELECT account_id,COUNT(*) AS n FROM history WHERE COALESCE(gifted,0)=0 AND COALESCE(char_id,'')!='' "
            "GROUP BY account_id")}
        for a in rows:
            a.update(online=a["id"] in engine.clients, count=held.get(a["id"], 0))
        return jsonify(accounts=rows, target=target_tg(db.read), busy=busy(engine),
                       job=dict(getattr(engine, "market", {})))

    @app.get("/api/market/group")
    def market_group():
        plan = group_plan(engine, request.args)
        return jsonify(total=sum(len(i) for _, i in plan), accounts=len(plan))

    @app.get("/api/market/stock")
    def market_stock():
        return jsonify(items=db.read(
            "SELECT char_id,MAX(name) AS name,MAX(rarity) AS rarity,MAX(anime) AS anime,COUNT(*) AS n FROM history "
            "WHERE account_id=? AND COALESCE(gifted,0)=0 AND COALESCE(char_id,'')!='' GROUP BY char_id "
            "ORDER BY MAX(at) DESC", (request.args.get("aid", 0, type=int),)))

    @app.post("/api/market/<action>")
    def market_action(action):
        data = body()
        if action == "send":
            wait(start(engine, data))
        elif action == "cancel":
            wait(cancel(engine))
        elif action == "target":
            async def save():
                if busy(engine):
                    raise ValueError("هنگام انتقال نمی‌شود مقصد را عوض کرد")
                engine.db.run("INSERT OR REPLACE INTO settings(key,value) VALUES('market_target',?)",
                              (str(int(data.get("tg_id"))),))
            wait(save())
        else:
            raise ValueError("unknown action")
        return jsonify(ok=True)

    @app.get("/api/char/<char_id>/profile")
    def char_profile(char_id):
        rows = db.read("SELECT account_id,account,name,rarity,anime,at,COALESCE(gifted,0) AS gifted,"
                       "COALESCE(base,'') AS base FROM history WHERE char_id=? ORDER BY at DESC", (char_id,))
        head = next((r for r in rows if r["name"]), rows[0] if rows else {})
        holders = {}
        for r in rows:
            if not r["gifted"]:
                holders.setdefault(r["account_id"], dict(id=r["account_id"], name=r["account"], n=0))["n"] += 1
        base = next((r["base"] for r in rows if r["base"]), "") or parsing.base_name(head.get("name", ""))
        # the variants: the other IDs that carry the same plain name ('【🗿】Boa Hancock' & 'Boa Hancock' ...)
        variants = db.read("SELECT char_id,MAX(name) AS name,MAX(rarity) AS rarity,MAX(anime) AS anime,COUNT(*) AS n,"
                           "SUM(CASE WHEN gifted=1 THEN 1 ELSE 0 END) AS sold, SUM(CASE WHEN gifted=2 THEN 1 ELSE 0 END) AS nf FROM history "
                           "WHERE COALESCE(base,'')=? AND base!='' AND char_id!=? AND char_id!='' "
                           "GROUP BY char_id ORDER BY n DESC LIMIT 60", (base, char_id)) if base else []
        related = db.read("SELECT char_id,MAX(name) AS name,MAX(rarity) AS rarity,MAX(anime) AS anime,COUNT(*) AS n,"
                          "SUM(CASE WHEN gifted=1 THEN 1 ELSE 0 END) AS sold, SUM(CASE WHEN gifted=2 THEN 1 ELSE 0 END) AS nf FROM history "
                          "WHERE anime=? AND anime!='' AND char_id!=? AND char_id!='' "
                          "AND (COALESCE(base,'')='' OR COALESCE(base,'')!=?) "
                          "GROUP BY char_id ORDER BY n DESC LIMIT 60",
                          (head.get("anime", ""), char_id, base)) if head.get("anime") else []
        return jsonify(name=head.get("name", ""), rarity=head.get("rarity", ""), anime=head.get("anime", ""),
                       base=base, sold=sum(1 for r in rows if r["gifted"]),
                       catches=len(rows), holders=list(holders.values()), timeline=rows[:15],
                       variants=variants, related=related)

    @app.get("/api/name/<path:uname>/profile")
    def name_profile(uname):
        """The profile of one character NAME (e.g. 'Boa Hancock'): every variant of it, who holds what,
        and the newest catches. The panel opens it as /char/<name> when the id is not a number.
        The match is on the plain base name, so the decorated variants ('【🗿】Boa Hancock', '🍷 Boa
        Hancock', ...) are part of the same profile even though their stored names differ."""
        uname = (uname or "").strip()
        if not uname:
            raise ValueError("نام کاراکتر خالی است")
        b = parsing.base_name(uname)
        sel = "SELECT char_id,name,rarity,anime,at,account_id,account,COALESCE(gifted,0) AS gifted FROM history "
        rows = db.read(sel + "WHERE base=? ORDER BY at DESC", (b,)) if b else []
        if not rows:        # no base group for it (e.g. a name made of symbols only): exact name then
            rows = db.read(sel + "WHERE name=? COLLATE NOCASE ORDER BY at DESC", (uname,))
        variants, holders, rcount, acount, names = {}, {}, {}, {}, Counter()
        for r in rows:
            v = variants.setdefault(r["char_id"], dict(char_id=r["char_id"], name=r["name"] or uname,
                                                       rarity=r["rarity"], anime=r["anime"], n=0, sold=0, nf=0))
            v["n"] += 1
            if r["gifted"]:
                v["nf" if r["gifted"] == 2 else "sold"] += 1
            if not v["rarity"]:
                v["rarity"] = r["rarity"]
            if r["name"]:
                names[r["name"]] += 1
            if r["gifted"]:
                continue
            h = holders.setdefault(r["account_id"], dict(id=r["account_id"], name=r["account"], n=0, ids=[]))
            h["n"] += 1
            if r["char_id"] not in h["ids"]:
                h["ids"].append(r["char_id"])
            if r["rarity"]:
                rcount[r["rarity"]] = rcount.get(r["rarity"], 0) + 1
            if r["anime"]:
                acount[r["anime"]] = acount.get(r["anime"], 0) + 1
        top = lambda d: max(d, key=d.get) if d else ""
        # the title is the most often stored spelling of this character ('Boa Hancock', not 'boa hancock')
        display = max(names, key=names.get) if names else uname
        anime = top(acount)
        # the anime section: the other characters of the same anime (this character's own variants excluded)
        anime_related = db.read(
            "SELECT char_id,MAX(name) AS name,MAX(rarity) AS rarity,MAX(anime) AS anime,COUNT(*) AS n,"
            "SUM(CASE WHEN gifted=1 THEN 1 ELSE 0 END) AS sold, SUM(CASE WHEN gifted=2 THEN 1 ELSE 0 END) AS nf FROM history "
            "WHERE anime=? AND anime!='' AND COALESCE(base,'')!='' AND COALESCE(base,'')!=? "
            "GROUP BY char_id ORDER BY n DESC LIMIT 60", (anime, b)) if anime and b else []
        return jsonify(name=display, base=b, rarity=top(rcount), anime=anime, catches=len(rows),
                       sold=sum(1 for r in rows if r["gifted"]),
                       holders=sorted(holders.values(), key=lambda h: -h["n"]),
                       timeline=rows[:15],
                       related=sorted(variants.values(), key=lambda v: -v["n"])[:60],
                       anime_related=anime_related)
