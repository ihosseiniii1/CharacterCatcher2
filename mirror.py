"""The archive group is the only list of characters: the history table is made to match it.

Only the archive group that is set NOW counts. A character in the history without a message there is
removed (also everything that came from an earlier archive group), an archive message without a history
row is added. Nothing is removed unless the whole archive was read, or for a catch of the last few minutes
(it may still be on its way). Removed rows are written to data/removed_history.jsonl first."""
import asyncio
import json
import os
import time

import archive
import card
import host
import parsing
import status

EVERY = 300         # seconds between two comparisons
FIRST = 60          # the first one this long after the program starts
YOUNG = 600         # catches newer than this may still be on their way to the archive
REMOVED = os.path.join(host.DATA_DIR, "removed_history.jsonl")


def key_of(char_id, name):
    return str(char_id) if char_id else "name:" + (name or "").casefold()


async def read_archive(client, target):
    """Every character message of the archive. Any error raises: a partial list is never used."""
    items = []
    async for msg in client.iter_messages(target, wait_time=0):
        text = card.text_of(msg)
        plain = parsing.normalize(text)
        if "caught by" not in plain:
            continue
        details = parsing.parse_details(text)
        if not (details["char_id"] or details["name"] not in ("", "?")):
            continue
        who, info = card.mentions_of(msg), card.info_of(msg)
        items.append(dict(details, uid=status.holder_tg(msg, info) or who["catcher"], catcher=info["catcher"],
                          catcher_uid=who["catcher"], to_uid=who["gifted"], to_name=info["gifted"] or "",
                          status=info["status"], msg=msg, at=msg.date.timestamp(),
                          gifted={"SOLD": 1, "NOT FOUND": 2}.get(info["status"], 0)))
    return items


def compare(rows, items, cutoff):
    """-> (archive items to add, history rows to remove). Copies of one character are counted."""
    have, extra = {}, []
    for row in rows:
        have.setdefault(key_of(row["char_id"], row["name"]), []).append(row)
    unmatched = []
    for item in items:          # first the row of the same account...
        group = have.get(key_of(item["char_id"], item["name"]), [])
        row = next((r for r in group if item["aid"] and r["account_id"] == item["aid"]), None)
        if row is None:
            unmatched.append(item)
        else:
            group.remove(row)
    for item in unmatched:      # ...then any row of the same character
        group = have.get(key_of(item["char_id"], item["name"]), [])
        if group:
            group.pop(0)
        else:
            extra.append(item)
    remove = [r for group in have.values() for r in group if (r["at"] or 0) < cutoff]
    return extra, remove


async def run(engine, force=False):
    """-> (added, removed). Also brings the SOLD / GIFTED marks of the archive up to date.
    force: the gift job itself asks, before it starts."""
    lock = engine.mirror_lock
    async with lock:
        raw = engine.db.settings()["archive_group"].strip()
        jobs = (engine.gift_task, getattr(engine, "market_task", None))
        if not raw or (not force and any(t and not t.done() for t in jobs)):
            return 0, 0
        _, client = engine.owner()
        target = await archive.resolve_target(client, raw)
        began = time.time()
        items = await read_archive(client, target)
        if engine.db.settings()["archive_group"].strip() != raw:
            return 0, 0         # the archive was changed while it was read: the next run takes the new one

        accounts = engine.db.rows("SELECT id,tg_id,name FROM accounts")
        by_tg = {a["tg_id"]: a for a in accounts}
        by_id = {a["tg_id"]: a["id"] for a in accounts}
        for item in items:
            acc = by_tg.get(item["uid"])
            if acc is None and item["uid"] is None:
                same = [a for a in accounts if a["name"] == item["catcher"]]
                acc = same[0] if len(same) == 1 else None
            item["aid"] = acc["id"] if acc else 0
            item["moved"] = int(item["status"] == "GIFTED")
            item["origin"] = by_id.get(item["catcher_uid"], 0) if item["moved"] else None
            if acc:
                item["catcher"] = acc["name"]

        rows = engine.db.rows("SELECT * FROM history")
        add, remove = compare(rows, items, began - YOUNG)
        for d in add:
            engine.db.run("INSERT INTO history(at,account_id,account,name,char_id,rarity,anime,gifted,base,"
                          "moved,origin_id,to_name,to_tg) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (d["at"], d["aid"], d["catcher"], d["name"], d["char_id"], d["rarity"], d["anime"],
                           d["gifted"], parsing.base_name(d["name"]), d["moved"], d["origin"],
                           d["to_name"], d["to_uid"] or 0))
        if remove:
            os.makedirs(os.path.dirname(REMOVED), exist_ok=True)
            with open(REMOVED, "a", encoding="utf-8") as f:
                f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in remove)
            for r in remove:
                engine.db.run("DELETE FROM history WHERE id=?", (r["id"],))
        if add or remove:
            engine.log(f"📚 Archive sync: {len(add)} characters added, {len(remove)} removed")
        await status.reconcile(engine, client, target, items)
        engine.mirror_at = time.monotonic()
        return len(add), len(remove)


async def loop(engine):
    """Shortly after the start, then every EVERY seconds, and at once when the archive group is changed."""
    wait = FIRST
    while True:
        try:
            await asyncio.wait_for(engine.mirror_now.wait(), wait)
        except asyncio.TimeoutError:
            pass
        engine.mirror_now.clear()
        wait = EVERY
        try:
            if engine.owner_online():
                await run(engine)
            else:
                wait = FIRST
        except asyncio.CancelledError:
            raise
        except Exception as ex:
            engine.log(f"📚 Archive sync failed ({type(ex).__name__}: {ex}); nothing was removed")
            wait = FIRST
