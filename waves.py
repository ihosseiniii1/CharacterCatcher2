"""Who gifts when. Accounts go in waves of `size`; the next wave starts when the whole wave is through.
ONE room holds every selected account of the run: the first wave opens it, and every later wave (also
one that just came out of a FloodWait) joins the SAME group — a new group is not made per wave. An
account in FloodWait is set aside at once and nothing waits on it while others still have work. The
run ends when nobody is left; the transfer group is deleted only after a run without any problem."""
import asyncio
import time
from collections import deque

FIRST_DELAY = 30        # pause after a room that could not be opened (grows with every failure in a row)


async def run(engine, accounts, size, open_room, serve, has_left, waiting_for, close):
    """open_room(accounts) -> room with .peers {account_id: peer} (the persistent group; the new
    accounts of the wave join it); serve(account, room) gifts until the account is finished or flooded
    (room.peers may lack it); has_left(account) -> anything still to give; waiting_for(count, seconds)
    reports the pause; close(room, finished=...) runs once at the end."""
    queue = deque(a for a in accounts if not engine.flooded(a["id"]))
    waiting = {a["id"]: a for a in accounts if engine.flooded(a["id"])}
    main, broken, finished = None, 0, False
    try:
        while queue or waiting:
            free = [a for a in waiting.values() if not engine.flooded(a["id"])]
            if free:        # out of FloodWait: they join the same room right away
                batch = free[:size]
                for a in batch:
                    del waiting[a["id"]]
            elif queue:
                batch = [queue.popleft() for _ in range(min(size, len(queue)))]
            else:
                until = min(engine.flood.get(aid, 0) for aid in waiting)
                waiting_for(len(waiting), max(1, int(until - time.time())))
                await asyncio.sleep(1)
                continue
            waiting_for(len(waiting), 0)
            batch = [a for a in batch if has_left(a)]
            if not batch:
                continue
            try:
                room = await open_room(batch)       # the persistent group; the wave's accounts join it
                if main is not None and main is not room and hasattr(room, "absorb"):
                    room.absorb(main)       # the earlier wave's leftovers are cleaned with this one
                main = room
            except asyncio.CancelledError:
                raise
            except Exception as e:
                broken += 1
                if broken >= 3 and main is None:
                    raise
                engine.log(f"🎁 The group could not be opened ({type(e).__name__}: {e})")
                if broken < 3:
                    waiting.update({a["id"]: a for a in batch})
                    await asyncio.sleep(FIRST_DELAY * broken)
                    continue
                room = main     # go on in the group this run already has
            broken = 0
            results = await asyncio.gather(*(serve(a, room) for a in batch), return_exceptions=True)
            for a, r in zip(batch, results):    # one broken account never ends the run for the others
                if isinstance(r, Exception):
                    engine.log(f"🎁 {a.get('name', a['id'])}: {type(r).__name__}: {r}; the next accounts go on")
            waiting.update({a["id"]: a for a in batch if engine.flooded(a["id"]) and has_left(a)})
        finished = True
    finally:
        if main is not None:
            try:
                await asyncio.shield(close(main, at_once=True, finished=finished))
            except asyncio.CancelledError:
                pass
