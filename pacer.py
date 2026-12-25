"""Archive writes at the highest speed Telegram accepts: several at once and no fixed pause. A FloodWait
holds every writer for exactly that long and adds a small gap, which shrinks again while writes succeed."""
import asyncio
import time

from telethon import errors

PARALLEL = 8        # archive writes on the way at the same moment
MAX_GAP = 3.0


class Pacer:
    def __init__(self):
        self.slots = asyncio.Semaphore(PARALLEL)
        self.gap = self.until = self.free = 0.0

    async def turn(self):
        while True:
            now = time.monotonic()
            wait = max(self.until, self.free) - now
            if wait <= 0:
                self.free = now + self.gap
                return
            await asyncio.sleep(wait)

    async def run(self, make, max_wait=None, on_wait=None):
        """make() -> a new awaitable for every try. A FloodWait longer than max_wait is raised."""
        async with self.slots:
            for attempt in range(1, 9):
                await self.turn()
                try:
                    result = await make()
                except errors.FloodWaitError as e:
                    if attempt == 8 or (max_wait is not None and e.seconds > max_wait):
                        raise
                    now = time.monotonic()
                    if now >= self.until:       # several writers hit the same wait: slow down once
                        self.gap = min(MAX_GAP, max(0.25, self.gap * 2))
                    self.until = max(self.until, now + e.seconds + 0.5)
                    if on_wait:
                        on_wait(e.seconds)
                    continue
                self.gap = self.gap * 0.9 if self.gap > 0.05 else 0.0
                return result


def of(engine):
    """One pacer for the whole panel: every archive writer shares the same Telegram limit."""
    if getattr(engine, "pacer", None) is None:
        engine.pacer = Pacer()
    return engine.pacer
