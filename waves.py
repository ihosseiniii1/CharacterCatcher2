"""Who gifts when. Accounts go in waves of `size`; the next wave starts when the whole wave is through.
An account in FloodWait is set aside at once and nothing waits on it while others still have work. As soon as
it is free a new temporary group is made for it. The run ends when nobody is left."""
import asyncio
import time
from collections import deque

FIRST_DELAY = 30        # pause after a group that could not be made (grows with every failure in a row)


async def run(engine, accounts, size, open_room, serve, has_left, waiting_for, close):
    """open_room(accounts) -> room with .peers {account_id: peer}; serve(account, room) gifts until the account
    is finished or flooded (room.peers may lack it); has_left(account) -> anything still to give;
    waiting_for(count, seconds) reports the pause; close(room) deletes a group."""
    queue = deque(a for a in accounts if not engine.flooded(a["id"]))
    waiting = {a["id"]: a for a in accounts if engine.flooded(a["id"])}
    main, rooms, broken = None, [], 0
    try:
        while queue or waiting:
            free = [a for a in waiting.values() if not engine.flooded(a["id"])]
            if free:        # out of FloodWait: a group of their own, right away
                batch, fresh = free[:size], True
                for a in batch:
                    del waiting[a["id"]]
            elif queue:
                batch, fresh = [queue.popleft() for _ in range(min(size, len(queue)))], False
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
                if fresh:
                    room = await open_room(batch)
                    rooms.append(room)
                else:
                    if main is None:
                        main = await open_room(batch + list(queue))
                        rooms.append(main)
                    room = main
            except asyncio.CancelledError:
                raise
            except Exception as e:
                broken += 1
                if broken >= 5 or not rooms and not waiting:
                    raise
                engine.log(f"🎁 The group was not made ({type(e).__name__}: {e}); trying again")
                waiting.update({a["id"]: a for a in batch})
                await asyncio.sleep(FIRST_DELAY * broken)
                continue
            broken = 0
            # someone who was flooded when the main group was filled, and is free now, gets a new one
            late = [a for a in batch if not fresh and a["id"] not in room.peers]
            await asyncio.gather(*(serve(a, room) for a in batch if a not in late))
            waiting.update({a["id"]: a for a in late})
            waiting.update({a["id"]: a for a in batch if engine.flooded(a["id"]) and has_left(a)})
            if fresh or not queue:
                rooms.remove(room)
                main = None if room is main else main
                await close(room)
    finally:
        for room in rooms:      # stopped or failed half way
            await close(room, at_once=True)
