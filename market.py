"""Black market: move chosen characters from one or many panel accounts to one destination account.

A temporary supergroup is made (every source account + the destination + the game bot), every character is
given with /cgift one at a time (the next only after the receipt), then the group is deleted.

One character that fails (no longer in the sender's harem, the bot refuses, no answer) never stops the
transfer: it is logged, counted and skipped, and the rest is still given. Only when every character had
its turn the temporary group is deleted — and when a Confirm stayed without a receipt, the group stays
so the result can be checked by hand.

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
from collections import Counter

from flask import jsonify, request
from telethon import errors, utils
from telethon.tl import functions

import brain
import gifts
import joins
import parsing

DEFAULT_TARGET = 338266658      # @iHobit

EXTRA_MAKERS = 5        # when no participant can create the group, this many other panel accounts may try
CREATE_TRIES = 2        # one party may build its group this often (the link of a brand-new group can be refused once)

# Telegram refuses these accounts outright (spamreported, too many channels, deactivated...): creating a
# group with them is pointless, the next account has to build it. They still join the group as normal.
CANT = tuple(getattr(errors, n) for n in ("UserRestrictedError", "UserChannelsTooMuchError", "ChannelsTooMuchError",
                                          "UserDeactivatedError", "UserDeactivatedBanError", "PhoneNumberBannedError")
             if hasattr(errors, n))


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
        return brain.pick_sources(engine, ids)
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
        srcs.append((acc, ids))
    if not srcs:
        raise ValueError("هیچ اکانت فرستنده‌ای باقی نماند")
    flooded = [a["name"] for a, _ in srcs if engine.flooded(a["id"])]
    srcs = [(a, i) for a, i in srcs if not engine.flooded(a["id"])]
    if flooded:
        engine.log(f"🕶 در FloodWait هستند و رد شدند: {'، '.join(flooded)}")
    if not srcs:
        raise ValueError("همهٔ اکانت‌های فرستنده در FloodWait هستند")
    names = [a["name"] for a, _ in srcs]
    label = names[0] if len(names) == 1 else f"{names[0]} + {len(names) - 1} اکانت دیگر"
    total = sum(len(i) for _, i in srcs)
    engine.market = dict(state="اتصال اکانت‌ها", done=0, total=total, error="", source=label)
    engine.log(f"🕶 انتقال شروع شد: {total} کاراکتر از {len(srcs)} اکانت به {dest['name']}")
    engine.market_task = asyncio.create_task(run(engine, srcs, dest))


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


async def add_directly(maker, joiner, channel, chat_id):
    """Add the account without a link. -> the group as the joiner sees it, or None."""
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
    except errors.FloodWaitError:
        raise
    except (ValueError, errors.RPCError):
        pass    # privacy settings or a restricted account: try a new group
    return None


async def bring_in(engine, maker, joiner, channel, chat_id, code):
    """The joiner enters the group: by the invite link first, then a direct add. -> its view, or None."""
    try:
        joined = await joiner(functions.messages.ImportChatInviteRequest(code))
        return await joined_chat(joiner, code, joined)
    except errors.FloodWaitError:
        raise
    except (ValueError, errors.RPCError) as e:
        engine.log(f"🕶 عضویت با لینک انجام نشد ({type(e).__name__})؛ افزودن مستقیم امتحان می‌شود")
    return await add_directly(maker, joiner, channel, chat_id)


async def build(engine, job, maker, joiners, label, tries=CREATE_TRIES, title="BM"):
    """One account builds the temporary group: create it, add the game bot, export the link and bring every
    account in `joiners` in. -> (maker, input channel, {client: that account's view of the group}) or None.
    A maker that Telegram refuses outright (spamreported, too many groups, ...) is not retried — the next
    account builds instead; other failures are retried once, because the link of a new group can be refused."""
    for t in range(1, tries + 1):
        job["state"] = f"ساخت گروه موقت ({label}، تلاش {t})" if tries > 1 else f"ساخت گروه موقت ({label})"
        chat, ok = None, False
        try:
            try:
                made = await maker(functions.channels.CreateChannelRequest(
                    title=f"{title} {random.randint(1000, 9999)}", about="temporary", megagroup=True))
            except CANT as e:
                engine.log(f"🕶 {label} اجازهٔ ساخت گروه ندارد ({type(e).__name__}: {e})؛ اکانت بعدی امتحان می‌شود")
                return None
            except errors.FloodWaitError as e:
                engine.log(f"🕶 {label} فعلاً نمی‌تواند گروه بسازد (FloodWait {e.seconds}s)؛ اکانت بعدی امتحان می‌شود")
                return None
            chat = made.chats[0]
            channel = utils.get_input_channel(chat)
            bot = await maker.get_input_entity(await bot_username(engine, maker))
            await maker(functions.channels.InviteToChannelRequest(channel, [bot]))
            link = (await maker(functions.messages.ExportChatInviteRequest(utils.get_input_peer(chat)))).link
            code = link.rsplit("/", 1)[-1].lstrip("+")
            await brain.nap(engine, 0.5, 0.9)      # a link of a brand new group may not be accepted at once
            seen = await asyncio.gather(*(bring_in(engine, maker, j, channel, chat.id, code) for j in joiners))
            views = {j: v for j, v in zip(joiners, seen) if v is not None}
            if len(views) < len(joiners):
                raise RuntimeError("عضویت اکانت‌ها در گروه موقت کامل نشد")
            ok = True
            return maker, channel, {maker: chat, **views}
        except errors.FloodWaitError as e:
            engine.log(f"🕶 ساخت گروه متوقف شد: عضویت اکانت با FloodWait {e.seconds}s")
            raise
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
    clients: {account_id: client}; order: the account ids in build-attempt order.
    -> (maker's client, maker's input channel, {client: that account's view of the group})

    The first candidate builds the group; if Telegram refuses it (spamreported, too many groups, ...),
    the next candidate tries, and when none of the participants can, other enabled accounts of the
    panel build it for them, one after another. Whoever built it is returned as the maker — only the
    maker can delete the group at the end — while every participant joins it as a member."""
    party = list(clients.values())
    for aid in order:
        label = engine.db.account(aid)
        made = await build(engine, job, clients[aid], [c for c in party if c is not clients[aid]],
                           f"اکانت {label['name'] if label else aid}",
                           tries=CREATE_TRIES if aid == order[0] else 1, title=title)
        if made is not None:
            return made
    for hid in other_makers(engine, party):
        acc = engine.db.account(hid) or {}
        name = acc.get("name") or f"اکانت {hid}"
        job["state"] = f"ساخت گروه موقت با کمک {name}"
        try:
            maker = await online(engine, hid)
        except Exception as e:
            engine.log(f"🕶 اکانت کمکی {name} وصل نشد ({type(e).__name__}: {e})")
            continue
        made = await build(engine, job, maker, party, f"اکانت کمکی {name}", tries=1, title=title)
        if made is not None:
            return made
    raise RuntimeError("هیچ اکانتی نتوانست گروه موقت را بسازد (فرستنده‌ها، مقصد و اکانت‌های کمکی همه محدود بودند)")


def other_makers(engine, party):
    """Ids of other enabled panel accounts (online ones first) that may build the group when none of
    the participants is allowed to. The participants themselves are never candidates."""
    used = {aid for aid, c in engine.clients.items() if any(c is p for p in party)}
    ids = [r["id"] for r in engine.db.rows("SELECT id FROM accounts WHERE enabled=1 ORDER BY id")
           if r["id"] not in used and not engine.flooded(r["id"])]
    return ([aid for aid in ids if aid in engine.clients]
            + [aid for aid in ids if aid not in engine.clients])[:EXTRA_MAKERS]


SKIP_REST = ("spam", "ignor", "too fast")   # bot refusals that end this source account for now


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
            engine.log(f"🕶 {acc['name']}: {item['name'] or item['char_id']} در حرم این اکانت نیست؛ SOLD شد")
            return "miss"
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
    job, maker, channel, keep = engine.market, None, None, False
    workers, ctx, last = [], None, 0.0
    try:
        clients = {}
        plan = []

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
        # only the first source and the destination build the group; the other sources join it
        first = plan[0][0]["id"]
        party = {first: clients[first], dst["id"]: clients[dst["id"]]}
        maker, channel, views = await make_group(engine, job, party, [first, dst["id"]])
        import giftroom      # here, not at the top: giftroom imports this module
        chat = views[maker]
        link = (await maker(functions.messages.ExportChatInviteRequest(utils.get_input_peer(chat)))).link
        inside = await giftroom.join_all(engine, job, maker, channel, chat,
                                         link.rsplit("/", 1)[-1].lstrip("+"), views,
                                         [a["id"] for a, _ in plan])
        for acc, ids in plan:
            if acc["id"] not in inside:
                job["total"] -= len(ids)
        plan = [(a, i) for a, i in plan if a["id"] in inside]
        peer_dst = utils.get_input_peer(views[clients[dst["id"]]])
        anchor = await clients[dst["id"]].send_message(peer_dst, "🎁")
        ctx = await gifts.edit_ctx(engine, dst["tg_id"], dst["name"])
        workers = gifts.start_editors(engine, ctx)
        gate = asyncio.Semaphore(gifts.PARALLEL)

        async def lane(acc, ids):
            nonlocal last
            async with gate:
                peer = utils.get_input_peer(views[clients[acc["id"]]])
                for k, cid in enumerate(ids):
                    if engine.flooded(acc["id"]):
                        engine.log(f"🕶 {acc['name']}: در FloodWait است؛ بقیهٔ این اکانت رد شد")
                        job["total"] -= len(ids) - k
                        break
                    rows = engine.db.rows("SELECT id,name,char_id,rarity,anime FROM history WHERE account_id=? "
                                          "AND char_id=? AND COALESCE(gifted,0)=0 ORDER BY id LIMIT 1",
                                          (acc["id"], cid))
                    item = rows[0] if rows else dict(id=-1, name="", char_id=cid, rarity="", anime="")
                    job["state"] = f"گیفت {item['name'] or cid} ({acc['name']})"
                    outcome = await hand_over(engine, job, acc, peer, anchor.id, item)
                    if outcome == "ok":
                        last = time.monotonic()
                        job["done"] += 1
                        gifts.record_done(engine, ctx, acc, item)
                        engine.log(f"🕶 {acc['name']} → {dst['name']}: {item['name'] or '?'} (ID {cid}) GIFTED")
                    elif outcome == "miss":
                        job["fail"] = job.get("fail", 0) + 1
                        gifts.record_missing(engine, ctx, acc, item)
                    elif outcome != "unsure":       # unsure is counted on its own
                        job["fail"] = job.get("fail", 0) + 1
                        if outcome == "stop":       # this account cannot gift for now: its rest is skipped
                            rest = len(ids) - k - 1
                            job["fail"] += rest
                            job["total"] -= rest
                            break
                    if k + 1 < len(ids):
                        await brain.nap(engine, *gifts.PAUSE)

        await asyncio.gather(*(lane(acc, ids) for acc, ids in plan))
        unsure = job.get("unsure", 0)
        job["state"] = "تمام شد" if not unsure else f"تمام شد ({unsure} نامشخص)"
        if unsure:
            keep = True     # a Confirm without receipt: the group stays so it can be checked by hand
            job["error"] = (f"{unsure} کاراکتر بعد از Confirm رسیدی نیامد؛ معلوم نیست گیفت شدند یا نه. "
                            "گروه موقت برای بررسی باقی ماند")
    except asyncio.CancelledError:
        job["state"] = "لغو شد"
        raise
    except asyncio.TimeoutError:
        job.update(state="ناموفق", error="ربات بازی در گروه جواب نداد")
    except Exception as e:
        job.update(state="ناموفق", error=f"{type(e).__name__}: {e}"[:200])
    finally:
        if channel is not None and not keep:
            if last and job["state"] != "لغو شد":
                await asyncio.sleep(max(0, gifts.DELETE_AFTER - (time.monotonic() - last)))
            try:
                await maker(functions.channels.DeleteChannelRequest(channel))
            except Exception as e:
                job["error"] = (job.get("error", "") + f" | گروه حذف نشد ({type(e).__name__})").strip(" |")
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
                           "SUM(CASE WHEN COALESCE(gifted,0)>0 THEN 1 ELSE 0 END) AS sold FROM history "
                           "WHERE COALESCE(base,'')=? AND base!='' AND char_id!=? AND char_id!='' "
                           "GROUP BY char_id ORDER BY n DESC LIMIT 60", (base, char_id)) if base else []
        related = db.read("SELECT char_id,MAX(name) AS name,MAX(rarity) AS rarity,MAX(anime) AS anime,COUNT(*) AS n,"
                          "SUM(CASE WHEN COALESCE(gifted,0)>0 THEN 1 ELSE 0 END) AS sold FROM history "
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
                                                       rarity=r["rarity"], anime=r["anime"], n=0, sold=0))
            v["n"] += 1
            if r["gifted"]:
                v["sold"] += 1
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
            "SUM(CASE WHEN COALESCE(gifted,0)>0 THEN 1 ELSE 0 END) AS sold FROM history "
            "WHERE anime=? AND anime!='' AND COALESCE(base,'')!='' AND COALESCE(base,'')!=? "
            "GROUP BY char_id ORDER BY n DESC LIMIT 60", (anime, b)) if anime and b else []
        return jsonify(name=display, base=b, rarity=top(rcount), anime=anime, catches=len(rows),
                       sold=sum(1 for r in rows if r["gifted"]),
                       holders=sorted(holders.values(), key=lambda h: -h["n"]),
                       timeline=rows[:15],
                       related=sorted(variants.values(), key=lambda v: -v["n"])[:60],
                       anime_related=anime_related)
