"""The status of every character (SOLD / GIFTED) and the archive messages that show it.

history.gifted: 0 = a panel account holds it, 1 = given to someone outside the panel, 2 = the game said it
is not in the holder's harem. history.moved: 1 = handed from one panel account to another.
  SOLD   = gifted 1 or 2
  GIFTED = moved and still held by a panel account

Edits work both in an archive written by the owner account and in one written by the panel bot."""
import asyncio

from telethon import errors, functions

import botarchive
import card
import pacer

PARALLEL = pacer.PARALLEL * 2     # archive edits at the same moment (edits are not paced; only FloodWait stops them)
MAX_WAIT = 300


def of_row(row):
    if row.get("gifted"):
        return "NOT FOUND" if row["gifted"] == 2 else "SOLD"
    return "GIFTED" if row.get("moved") else None


def holder_tg(msg, info):
    """Telegram id of whoever the message says has the character now (None when it is sold)."""
    who = card.mentions_of(msg)
    if info["status"] in ("SOLD", "NOT FOUND"):
        return None
    return who["gifted"] if info["status"] == "GIFTED" else who["catcher"]


def transfer(db, row_id, account, name, tg):
    """account: the panel account that received it, or None for someone outside."""
    if account:
        db.run("UPDATE history SET origin_id=COALESCE(origin_id,account_id), account_id=?, account=?, moved=1, "
               "gifted=0, to_name=?, to_tg=? WHERE id=?", (account["id"], account["name"], name, tg, row_id))
    else:
        db.run("UPDATE history SET gifted=1, to_name=?, to_tg=? WHERE id=?", (name, tg, row_id))


async def _user(owner, db, tg):
    if not tg:
        return None
    try:
        return await owner.get_input_entity(tg)
    except ValueError:
        row = db.rows("SELECT username FROM accounts WHERE tg_id=?", (tg,))
        if row and row[0]["username"]:
            try:
                return await owner.get_input_entity(row[0]["username"])
            except Exception:
                pass
    return None


async def write(engine, owner, target, msg, info, to_tg):
    """Show `info` in this archive message. to_tg: the new owner named in it, or None."""
    who = card.mentions_of(msg)
    if botarchive.owns(engine, target) and not msg.out:
        peer = await botarchive.bot_peer(engine)
        mine = await engine.bot.get_messages(peer, ids=msg.id)     # the bot's own view of the picture
        await engine.bot(functions.messages.EditMessageRequest(
            peer=peer, id=msg.id,
            rich_message=card.build_rich(info, card.media_of(mine), who["catcher"], to_tg)))
    else:
        catcher = await _user(owner, engine.db, who["catcher"])
        if who["catcher"] and catcher is None:
            raise ValueError("the catcher's profile cannot be resolved; the message is left as it is")
        await card.rewrite(owner, target, msg, info, catcher, await _user(owner, engine.db, to_tg))
        engine.copy_dirty.add(msg.id)       # a bot copy that follows this archive shows the change too
        engine.copy_now.set()


async def safe_write(engine, owner, target, msg, info, to_tg):
    try:
        await pacer.of(engine).run(lambda: write(engine, owner, target, msg, info, to_tg),
                                   max_wait=MAX_WAIT, paced=False)
        return True
    except errors.MessageNotModifiedError:
        return True
    except errors.FloodWaitError as e:
        engine.log(f"📝 Archive edit postponed (FloodWait {e.seconds}s)")
    except Exception as e:
        engine.log(f"📝 Archive message {msg.id} not edited ({type(e).__name__}: {e})")
    return False


def plan(db, items):
    """Compare the archive with the history. -> [(item, status, new owner name, new owner tg)] to edit.
    A status that is already written is never taken away."""
    accounts = db.rows("SELECT id,tg_id,name FROM accounts")
    by_id, by_tg = {a["id"]: a for a in accounts}, {a["tg_id"]: a for a in accounts}
    names = {}
    for a in accounts:
        names.setdefault(a["name"], []).append(a["tg_id"])
    pool = {}
    for row in db.rows("SELECT * FROM history WHERE COALESCE(char_id,'')!='' ORDER BY id"):
        pool.setdefault(str(row["char_id"]), []).append(row)
    edits = []
    for item in items:
        # older versions could name the new owner without a profile link: a unique panel name counts
        same = names.get(item["to_name"], [])
        if not item["to_uid"] and len(same) == 1 and same[0] != item["catcher_uid"]:
            item = dict(item, to_uid=same[0])
        rows = pool.get(str(item["char_id"]), [])
        row = None
        for r in rows:
            origin = by_id.get(r.get("origin_id") or r["account_id"])
            if ((origin and origin["tg_id"] == item["catcher_uid"])
                    or (r.get("to_tg") and r["to_tg"] == item["to_uid"])):
                row = r
                break
        if row is None:
            continue
        rows.remove(row)
        shown = item["status"]
        name, tg = row.get("to_name") or item["to_name"], row.get("to_tg") or item["to_uid"]
        inside = by_tg.get(tg)
        if row["gifted"] == 2:
            want = "NOT FOUND"
        elif row["gifted"]:
            if inside and not row.get("moved") and shown:       # it went to a panel account, not away
                want = "GIFTED"
                transfer(db, row["id"], inside, name or inside["name"], tg)
            else:
                want = "SOLD"
        elif row.get("moved"):
            want = "GIFTED"
        elif shown and inside:
            want = "GIFTED"
            transfer(db, row["id"], inside, name or inside["name"], tg)
        else:
            continue
        if want == shown and (not tg or tg == item["to_uid"]):
            continue
        edits.append((item, want, name, tg))
    return edits


async def reconcile(engine, owner, target, items):
    """Edit every archive message whose status is out of date. -> how many were edited."""
    edits = plan(engine.db, items)
    gate, count, fixed = asyncio.Semaphore(PARALLEL), 0, 0

    async def one(item, status, name, tg):
        nonlocal count, fixed
        async with gate:
            info = card.info_of(item["msg"])
            info["status"] = status
            if name or tg:
                info["gifted"] = name or "?"
            if await safe_write(engine, owner, target, item["msg"], info, tg):
                count += 1
                fixed += status == "GIFTED" and item["status"] == "SOLD"

    await asyncio.gather(*(one(*e) for e in edits))
    if count:
        engine.log(f"📝 {count} archive status(es) updated")
    wanted = sum(status == "GIFTED" and item["status"] == "SOLD" for item, status, _, _ in edits)
    engine.status_report = {"fixed": fixed, "failed": wanted - fixed,
                            "sold": sum(i["status"] == "SOLD" for i in items) - fixed}
    return count
