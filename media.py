"""Character pictures for the web panel, streamed from Telegram. Nothing is written to disk: every
chunk goes from Telegram through the server straight to the browser, which keeps its own copy."""
import asyncio

from telethon import errors, types

import archive
import parsing

THUMB = 300             # a thumbnail is the smallest size whose longest side reaches this
CHUNK = 128 * 1024
PARALLEL = 3            # downloads from Telegram at the same moment (all browsers together)
_slots = None
_archive_peers = {}       # (owner client, archive reference) -> peer (the lookup may join, so it is done once)


class Missing(Exception):
    """No picture can be found for this character."""


def slots():
    global _slots
    if _slots is None:
        _slots = asyncio.Semaphore(PARALLEL)
    return _slots


def _side(s):
    return max(getattr(s, "w", 0), getattr(s, "h", 0))


def _sizes(items):
    """Real downloadable sizes (no stripped/cached previews), smallest first."""
    return sorted((s for s in items or [] if isinstance(s, (types.PhotoSize, types.PhotoSizeProgressive))),
                  key=_side)


def _choose(sizes, size):
    if size == "s":
        return next((s for s in sizes if _side(s) >= THUMB), sizes[-1])
    return sizes[-1]


def pick_location(media, size):
    """-> (input file location, dc id, mime) for a thumbnail ('s') or the biggest version ('l')."""
    if isinstance(media, types.Photo):
        sizes = _sizes(media.sizes)
        if not sizes:
            raise Missing("photo has no downloadable size")
        loc = types.InputPhotoFileLocation(id=media.id, access_hash=media.access_hash,
                                           file_reference=media.file_reference,
                                           thumb_size=_choose(sizes, size).type)
        return loc, media.dc_id, "image/jpeg"
    if isinstance(media, types.Document):
        def doc(thumb_size):
            return types.InputDocumentFileLocation(id=media.id, access_hash=media.access_hash,
                                                   file_reference=media.file_reference, thumb_size=thumb_size)
        sizes = _sizes(media.thumbs)
        if size == "l" and (media.mime_type or "").startswith("image/"):
            return doc(""), media.dc_id, media.mime_type
        if sizes:       # video, sticker, gif...: its preview picture
            return doc(_choose(sizes, size).type), media.dc_id, "image/jpeg"
        if (media.mime_type or "").startswith("image/"):
            return doc(""), media.dc_id, media.mime_type
    raise Missing("unsupported media")


async def _iterate(client, loc, dc):
    async with slots():
        async for chunk in client.iter_download(loc, dc_id=dc, request_size=CHUNK):
            yield chunk


async def open_stream(engine, char_id, size):
    """-> (mime, async iterator of bytes). Pictures come ONLY from the history of the archive group that is
    set now, read by the owner account (always read again, so the file reference is fresh).
    Raises Missing when there is nothing to show."""
    raw = engine.db.settings()["archive_group"].strip()
    if not raw:
        raise Missing("no archive group is set")
    _, client = engine.owner()
    async with slots():
        key = (client, raw)
        target = _archive_peers.get(key)
        if target is None:
            try:
                target = _archive_peers[key] = await archive.resolve_target(client, raw)
            except errors.FloodWaitError:
                raise
            except Exception:
                raise Missing("the archive group is unreachable") from None
        async def candidates():
            async for found in client.iter_messages(target, search=str(char_id), limit=200):
                yield found
            # Telegram's search can lag behind: also look at the newest messages directly.
            async for found in client.iter_messages(target, limit=100):
                yield found

        async for msg in candidates():
            if parsing.parse_details(msg.raw_text or "")["char_id"] != str(char_id):
                continue
            media = msg.photo or msg.document
            if media is None:
                continue
            try:
                loc, dc, mime = pick_location(media, size)
            except Missing:
                continue
            return mime, _iterate(client, loc, dc)
    raise Missing("no picture found")


async def next_chunk(agen):
    try:
        return await agen.__anext__()
    except StopAsyncIteration:
        return b""


async def close(agen):
    await agen.aclose()
