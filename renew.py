"""Give accounts a fresh session: the current session approves a QR login token.
The previous session is NEVER logged out; it is archived (table old_sessions) before anything changes."""
import asyncio, time

from telethon import errors, functions, types

from db import seal, unseal

PARALLEL = 3        # logins at once; many logins in a row draw Telegram limits
_tasks = set()


async def login(old, new, api_id, api_hash, password):
    """Authorize `new` (connected, empty session) with the help of `old`. -> the new account's user."""
    export = functions.auth.ExportLoginTokenRequest(api_id=api_id, api_hash=api_hash, except_ids=[])
    token = await new(export)
    await old(functions.auth.AcceptLoginTokenRequest(token=token.token))
    try:
        done = await new(export)
        if isinstance(done, types.auth.LoginTokenMigrateTo):
            await new._switch_dc(done.dc_id)
            done = await new(functions.auth.ImportLoginTokenRequest(token=done.token))
        if not isinstance(done, types.auth.LoginTokenSuccess):
            raise ValueError("Telegram did not complete the login")
    except errors.SessionPasswordNeededError:
        if not password:
            raise ValueError("this account needs the two-step password")
        await new.sign_in(password=password)
    return await new.get_me()


async def renew_one(engine, aid, api_id, api_hash, password):
    acc = engine.db.account(aid)
    old = engine.clients.get(aid)
    if not old:
        raise ValueError("offline: an online session is needed to approve the new one")
    new = engine.make_client("", acc.get("dev") or 0, False)
    try:
        await asyncio.wait_for(new.connect(), 20)
        me = await asyncio.wait_for(login(old, new, api_id, api_hash, password), 40)
        if not me or me.id != acc["tg_id"]:
            raise ValueError("the new session did not pass the check")
        session = new.session.save()
    finally:
        await new.disconnect()      # disconnect only; the engine opens it again below
    engine.db.run("UPDATE accounts SET session=? WHERE id=?", (seal(session), aid))
    try:
        await engine.reconnect(aid)
        if aid not in engine.clients:
            raise ValueError("could not connect with the new session")
    except Exception:
        engine.db.run("UPDATE accounts SET session=? WHERE id=?", (acc["session"], aid))     # back to the old one
        await engine.reconnect(aid)
        raise


async def run(engine, ids, api_id, api_hash, password, job):
    try:
        rows = [a for a in (engine.db.account(i) for i in ids) if a]
        for a in rows:      # archive every current session first (stored as it is, so encryption is kept)
            engine.db.run("INSERT OR IGNORE INTO old_sessions(tg_id,name,session,at) VALUES(?,?,?,?)",
                          (a["tg_id"], a["name"], a["session"], time.time()))
        job["total"] = len(rows)
        gate, halt = asyncio.Semaphore(PARALLEL), []

        async def one(a):
            async with gate:
                try:
                    if halt:
                        job["skipped"] += 1
                        return
                    await renew_one(engine, a["id"], api_id, api_hash, password)
                    job["added"] += 1
                    await asyncio.sleep(2)
                except errors.FloodWaitError as e:
                    halt.append(1)      # stop here: pushing on only makes the limit longer
                    job["errors"].append(f"{a['name']}: FloodWait {e.seconds}s; the rest were not touched")
                except Exception as e:
                    job["errors"].append(f"{a['name']}: {type(e).__name__}: {e}"[:160])
                finally:
                    job["done"] += 1

        # the owner goes last and alone: reconnecting it restarts the run
        await asyncio.gather(*(one(a) for a in rows if not a["is_owner"]))
        for a in rows:
            if a["is_owner"]:
                await one(a)
        engine.log(f"New sessions: {job['added']} made, {len(job['errors'])} errors")
    finally:
        job["running"] = False


def start(loop, *args):
    def launch():
        task = loop.create_task(run(*args))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    loop.call_soon_threadsafe(launch)
