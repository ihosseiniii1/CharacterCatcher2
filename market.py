"""Black market: move chosen characters from any panel account to one destination account.

A temporary supergroup is made (source account + destination account + game bot), every character is given
with /cgift one at a time (the next only after the receipt), then the group is deleted."""
import asyncio
import random
import time

from flask import jsonify, request
from telethon import errors, utils
from telethon.tl import functions

import gifts
import joins

DEFAULT_TARGET = 338266658      # @iHobit

EXTRA_MAKERS = 5        # when source and destination cannot create the group, this many other panel accounts may try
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


async def start(engine, src, char_ids):
    if busy(engine):
        raise ValueError("یک انتقال در حال انجام است")
    if engine.gift_task and not engine.gift_task.done():
        raise ValueError("گیفت گروهی در حال اجراست؛ اول آن را متوقف کنید")
    ids = [str(i).strip() for i in (char_ids or []) if str(i).strip().isdigit()][:50]
    if not ids:
        raise ValueError("هیچ کاراکتری انتخاب نشده")
    tg = target_tg(engine.db.rows)
    dst = engine.db.rows("SELECT * FROM accounts WHERE tg_id=?", (tg,))
    if not dst:
        raise ValueError(f"اکانت مقصد ({tg}) داخل پنل لاگین نیست")
    acc = engine.db.account(int(src))
    if not acc or acc["id"] == dst[0]["id"]:
        raise ValueError("اکانت فرستنده را درست انتخاب کنید (غیر از مقصد)")
    engine.market = dict(state="اتصال اکانت‌ها", done=0, total=len(ids), error="", source=acc["name"])
    engine.market_task = asyncio.create_task(run(engine, acc, dst[0], ids))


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


def other_makers(engine, client, other):
    """Ids of other enabled panel accounts that may build the group when both parties are refused.
    Online accounts come first (no connecting needed); the source and the destination are never candidates."""
    used = {aid for aid, c in engine.clients.items() if c is client or c is other}
    ids = [r["id"] for r in engine.db.rows("SELECT id FROM accounts WHERE enabled=1 ORDER BY id")
           if r["id"] not in used]
    return ([aid for aid in ids if aid in engine.clients]
            + [aid for aid in ids if aid not in engine.clients])[:EXTRA_MAKERS]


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


async def build(engine, job, maker, joiners, label, tries=CREATE_TRIES):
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
                    title=f"BM {random.randint(1000, 9999)}", about="temporary", megagroup=True))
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
            await asyncio.sleep(2)      # a link of a brand new group may not be accepted at once
            views = {}
            for joiner in joiners:
                seen = await bring_in(engine, maker, joiner, channel, chat.id, code)
                if seen is None:
                    break
                views[joiner] = seen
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
        await asyncio.sleep(3)
    return None


async def make_group(engine, job, client, other):
    """A temporary group holding both accounts and the game bot.
    -> (maker's client, maker's input channel, {client: that account's view of the group})

    Who builds the group, in turn: the source first; if Telegram refuses it (spamreported, too many
    groups, ...), the destination; and when neither of the two can, other enabled accounts of the panel
    build it for them, one after another. Whoever built it is returned as the maker — only the maker can
    delete the group at the end — while the gifts always flow source → destination exactly as before."""
    for maker, joiners, label in ((client, [other], "اکانت فرستنده"), (other, [client], "اکانت مقصد")):
        made = await build(engine, job, maker, joiners, label)
        if made is not None:
            return made
    for aid in other_makers(engine, client, other):
        acc = engine.db.account(aid) or {}
        name = acc.get("name") or f"اکانت {aid}"
        job["state"] = f"ساخت گروه موقت با کمک {name}"
        try:
            maker = await online(engine, aid)
        except Exception as e:
            engine.log(f"🕶 اکانت کمکی {name} وصل نشد ({type(e).__name__}: {e})")
            continue
        made = await build(engine, job, maker, [client, other], f"اکانت کمکی {name}", tries=1)
        if made is not None:
            return made
    raise RuntimeError("هیچ اکانتی نتوانست گروه موقت را بسازد (فرستنده، مقصد و اکانت‌های کمکی همه محدود بودند)")


async def run(engine, acc, dst, ids):
    job, maker, channel, keep = engine.market, None, None, False
    try:
        client = await online(engine, acc["id"])
        other = await online(engine, dst["id"])
        maker, channel, views = await make_group(engine, job, client, other)
        peer = utils.get_input_peer(views[client])
        anchor = await other.send_message(utils.get_input_peer(views[other]), "🎁")
        await asyncio.sleep(2)
        for n, cid in enumerate(ids):
            rows = engine.db.rows("SELECT id,name,char_id,rarity,anime FROM history WHERE account_id=? AND char_id=? "
                                  "AND COALESCE(gifted,0)=0 ORDER BY id LIMIT 1", (acc["id"], cid))
            item = rows[0] if rows else dict(id=-1, name="", char_id=cid, rarity="", anime="")
            job["state"] = f"گیفت {item['name'] or cid}"
            await gifts.gift_one(engine, acc["id"], peer, anchor.id, [item], None)
            job["done"] += 1
            engine.db.run("INSERT INTO history(at,account_id,account,name,char_id,rarity,anime,gifted) "
                          "VALUES(?,?,?,?,?,?,?,0)", (time.time(), dst["id"], dst["name"], item["name"], cid,
                                                     item["rarity"], item["anime"]))
            engine.log(f"🕶 {acc['name']} → {dst['name']}: {item['name'] or '?'} (ID {cid})")
            if n + 1 < len(ids):
                await asyncio.sleep(random.uniform(2.5, 4))
        job["state"] = "تمام شد"
    except asyncio.CancelledError:
        job["state"] = "لغو شد"
        raise
    except gifts.GiftUnsure:
        keep = True
        job.update(state="نتیجه نامشخص", error="Confirm زده شد ولی رسید نیامد؛ گروه برای بررسی باقی ماند")
    except asyncio.TimeoutError:
        job.update(state="ناموفق", error="ربات بازی در گروه جواب نداد")
    except Exception as e:
        job.update(state="ناموفق", error=f"{type(e).__name__}: {e}"[:200])
    finally:
        if job["error"]:
            engine.log(f"🕶 {job['error']}")
        if channel is not None and not keep:
            try:
                await maker(functions.channels.DeleteChannelRequest(channel))
            except Exception as e:
                job["error"] = (job["error"] + f" | گروه حذف نشد ({type(e).__name__})").strip(" |")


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

    @app.get("/api/market/stock")
    def market_stock():
        return jsonify(items=db.read(
            "SELECT char_id,MAX(name) AS name,MAX(rarity) AS rarity,MAX(anime) AS anime,COUNT(*) AS n FROM history "
            "WHERE account_id=? AND COALESCE(gifted,0)=0 AND COALESCE(char_id,'')!='' GROUP BY char_id "
            "ORDER BY MAX(at) DESC LIMIT 2000", (request.args.get("aid", 0, type=int),)))

    @app.post("/api/market/<action>")
    def market_action(action):
        data = body()
        if action == "send":
            wait(start(engine, data.get("from"), data.get("ids")))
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
        rows = db.read("SELECT account_id,account,name,rarity,anime,at,COALESCE(gifted,0) AS gifted FROM history "
                       "WHERE char_id=? ORDER BY at DESC", (char_id,))
        head = next((r for r in rows if r["name"]), rows[0] if rows else {})
        holders = {}
        for r in rows:
            if not r["gifted"]:
                holders.setdefault(r["account_id"], dict(id=r["account_id"], name=r["account"], n=0))["n"] += 1
        related = db.read("SELECT char_id,MAX(name) AS name,MAX(rarity) AS rarity FROM history WHERE anime=? AND anime!='' AND char_id!=? "
                          "AND char_id!='' GROUP BY char_id ORDER BY MAX(at) DESC LIMIT 12",
                          (head.get("anime", ""), char_id))
        return jsonify(name=head.get("name", ""), rarity=head.get("rarity", ""), anime=head.get("anime", ""),
                       catches=len(rows), holders=list(holders.values()), timeline=rows[:15], related=related)
