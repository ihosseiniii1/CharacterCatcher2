"""Reading new messages by asking for them. Accounts run without Telegram's update stream (otherwise
every account receives every number of every other account), so replies are fetched only while
something is actually waiting for them."""
import asyncio

from telethon import errors, events

# Pause before each read: very short while an answer is expected, longer when it is late.
STEPS = (0.15, 0.15, 0.15, 0.2, 0.2, 0.25, 0.3, 0.3)
SLOW = 0.5
LATE = 3
SHARE, SHARE_MAX = 0.015, 0.45   # many accounts reading at once: each reads a bit less often
_reading = 0
REPLY_PAGE = 10         # a helper chat only ever has a few new messages
PAGE = 100
SHORT_FLOOD = 3


async def newer_than(client, peer, after_id, pages=1, page=PAGE):
    """Messages with id > after_id, oldest first. A full page means there may be more: read on."""
    found, offset = {}, 0
    for _ in range(pages):
        batch = await client.get_messages(peer, limit=page, min_id=after_id, offset_id=offset)
        for m in batch:
            found[m.id] = m
        if len(batch) < page:
            break
        offset = min(m.id for m in batch)
    return [found[i] for i in sorted(found)]


def _version(m):
    buttons = tuple(getattr(b, "text", "") for row in (getattr(m, "buttons", None) or []) for b in row)
    return getattr(m, "edit_date", None), m.raw_text, buttons


async def follow(client, peer, after_id, deliver, pinned=(), page=PAGE):
    """Call deliver(message) for every incoming message after `after_id`, and again when it is edited.
    `pinned`: ids that are re-read even after newer messages pushed them off the page.
    Runs until cancelled; an error that cannot be waited out is raised."""
    global _reading
    _reading += 1
    try:
        await _follow(client, peer, after_id, deliver, pinned, page)
    finally:
        _reading -= 1


async def _follow(client, peer, after_id, deliver, pinned, page):
    seen, reads = {}, 0
    while True:
        step = STEPS[reads] if reads < len(STEPS) else SLOW
        if reads > 60:          # a very long wait: ask less often, so Telegram does not limit the account
            step = LATE
        await asyncio.sleep(max(step, min(_reading * SHARE, SHARE_MAX)))
        reads += 1
        try:
            batch = await newer_than(client, peer, after_id, page=page)
            lost = [i for i in list(pinned) if all(m.id != i for m in batch)]
            if lost:
                batch += [m for m in await client.get_messages(peer, ids=lost) if m]
        except errors.FloodWaitError as e:
            if e.seconds > SHORT_FLOOD:
                raise
            await asyncio.sleep(e.seconds + 0.2)
            continue
        for m in batch:
            if not m.out and seen.get(m.id) != _version(m):
                seen[m.id] = _version(m)
                deliver(m)


async def wait_reply(client, peer, after_id, accept, timeout, live=False, page=REPLY_PAGE):
    """-> the first non-None value of accept(message). Raises asyncio.TimeoutError.
    live: this client receives updates, so an answer is also taken the moment it is pushed."""
    future = asyncio.get_running_loop().create_future()

    def deliver(m):
        if not future.done():
            value = accept(m)
            if value is not None:
                future.set_result(value)

    async def pushed(event):
        if event.message.id > after_id:
            deliver(event.message)

    if live:
        for kind in (events.NewMessage, events.MessageEdited):
            client.add_event_handler(pushed, kind(chats=peer, incoming=True))
    task = asyncio.ensure_future(follow(client, peer, after_id, deliver, page=page))

    def failed(t):
        if not t.cancelled() and t.exception() and not future.done():
            future.set_exception(t.exception())

    task.add_done_callback(failed)
    try:
        return await asyncio.wait_for(future, timeout)
    finally:
        if live:
            client.remove_event_handler(pushed)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)