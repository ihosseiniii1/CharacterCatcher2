"""Archive writes at the highest speed Telegram accepts: several at once and no fixed pause. Edits are
not paced at all - they only stop when Telegram itself answers with a FloodWait, whose seconds hold every
writer; the small gap a flood leaves behind shrinks again while writes succeed. The speed of the last
seconds is measured, so the panel can show how fast the archive is going."""
import asyncio
import collections
import time

from telethon import errors

PARALLEL = 8        # paced archive writes (new posts) on the way at the same moment
MAX_GAP = 3.0
WINDOW = 10.0       # the speed shown in the panel is measured over this many seconds


class Pacer:
    def __init__(self):
        self.slots = asyncio.Semaphore(PARALLEL)
        self.gap = self.until = self.free = 0.0
        self.writes = collections.deque()   # when the last writes finished: the panel's speed

    def _trim(self, now):
        while self.writes and self.writes[0] < now - WINDOW:
            self.writes.popleft()

    def speed(self):
        """-> finished writes per second over the last WINDOW seconds."""
        now = time.monotonic()
        self._trim(now)
        return round(len(self.writes) / WINDOW, 1)

    def view(self):
        """-> what the panel shows about the speed: writes/s, the seconds still owed to a FloodWait and
        the caution distance a flood left behind (it shrinks again while writes succeed)."""
        now = time.monotonic()
        self._trim(now)
        return {"rate": round(len(self.writes) / WINDOW, 1),
                "wait_left": max(0, round(self.until - now)),
                "flood_slow": round(self.gap, 2)}

    async def turn(self, paced=True):
        while True:
            now = time.monotonic()
            # A paced write keeps its distance from the one before it (only what a flood taught).
            # An edit waits for nothing but an active FloodWait: Telegram itself is its speed limit.
            wait = max(self.until, self.free if paced else 0.0) - now
            if wait <= 0:
                if paced:
                    self.free = now + self.gap
                return
            await asyncio.sleep(wait)

    async def run(self, make, max_wait=None, on_wait=None, paced=True):
        """make() -> a new awaitable for every try. paced=False (edits) skips the slot and the gap: only
        a FloodWait stops it. A FloodWait longer than max_wait is raised."""
        if not paced:
            return await self._tries(make, max_wait, on_wait, False)
        async with self.slots:
            return await self._tries(make, max_wait, on_wait, True)

    async def _tries(self, make, max_wait, on_wait, paced):
        for attempt in range(1, 9):
            await self.turn(paced)
            try:
                result = await make()
            except errors.FloodWaitError as e:
                if attempt == 8 or (max_wait is not None and e.seconds > max_wait):
                    raise
                now = time.monotonic()
                fresh = now >= self.until       # the first writer of this flood; the others only extend it
                if fresh:                       # several writers hit the same wait: slow down once
                    self.gap = min(MAX_GAP, max(0.25, self.gap * 2))
                self.until = max(self.until, now + e.seconds + 0.5)
                if on_wait:
                    on_wait(e.seconds, fresh)
                continue
            self.gap = self.gap * 0.9 if self.gap > 0.05 else 0.0
            now = time.monotonic()
            self.writes.append(now)
            self._trim(now)
            return result


def of(engine):
    """One pacer for the whole panel: every archive writer shares the same Telegram limit."""
    if getattr(engine, "pacer", None) is None:
        engine.pacer = Pacer()
    return engine.pacer
