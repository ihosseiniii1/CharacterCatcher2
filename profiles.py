"""Every minute: the current name, username and phone number of every connected account."""
import asyncio
import re

from telethon import errors, utils

EVERY = 60
PARALLEL = 5


async def refresh_one(engine, aid, client):
    me = await asyncio.wait_for(client.get_me(), 20)
    acc = engine.db.account(aid)
    if not me or not acc or me.id != acc["tg_id"]:
        return
    new = {"name": utils.get_display_name(me) or acc["name"], "username": me.username or "",
           "phone": acc["phone"] or ""}
    if me.phone and re.sub(r"\D", "", new["phone"]) != me.phone:
        new["phone"] = "+" + me.phone
    if aid in engine.first_names:       # used to recognise the game's greeting of this account
        engine.first_names[aid] = me.first_name or ""
    changed = [k for k, v in new.items() if v != (acc.get(k) or "")]
    if not changed:
        return
    engine.db.run("UPDATE accounts SET name=?,username=?,phone=? WHERE id=?",
                  (new["name"], new["username"], new["phone"], aid))
    if "name" in changed:
        engine.db.run("UPDATE history SET account=? WHERE account_id=?", (new["name"], aid))
    engine.log(f"👤 {new['name']}: account info updated ({', '.join(changed)})")


async def refresh(engine, wait_until):
    gate = asyncio.Semaphore(PARALLEL)
    now = asyncio.get_running_loop().time()

    async def one(aid, client):
        async with gate:
            try:
                await refresh_one(engine, aid, client)
            except errors.FloodWaitError as ex:
                wait_until[aid] = now + ex.seconds
            except asyncio.CancelledError:
                raise
            except Exception as ex:      # offline or revoked: the watchdog and the sender report that
                if not isinstance(ex, (ConnectionError, asyncio.TimeoutError)):
                    engine.log(f"👤 Account {aid}: info not read ({type(ex).__name__})")

    await asyncio.gather(*(one(a, c) for a, c in list(engine.clients.items()) if wait_until.get(a, 0) <= now))


async def loop(engine):
    wait_until = {}
    while True:
        try:
            await refresh(engine, wait_until)
        except asyncio.CancelledError:
            raise
        except Exception as ex:
            engine.log(f"👤 Account info check: {type(ex).__name__}: {ex}")
        await asyncio.sleep(EVERY)
