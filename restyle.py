"""Edits the existing archive messages into the new style, one by one. The old text of every message is
written to data/restyle_backup.jsonl first. Nothing is ever deleted or re-sent."""
import asyncio
import json
import os
import time

from telethon import errors

import archive
import card
import host
import parsing

PAUSE = 3.5
BACKUP = os.path.join(host.DATA_DIR, "restyle_backup.jsonl")


async def people(client, message, db):
    """-> (catcher, gifted) as input users. Raises ValueError when a linked profile cannot be resolved:
    editing then would lose the link the panel uses to know whose character it is."""
    out = []
    for user in card.mentions_of(message).values():
        if not user:
            out.append(None)
            continue
        try:
            out.append(await client.get_input_entity(user))
        except ValueError:
            row = db.rows("SELECT username FROM accounts WHERE tg_id=?", (user,))
            if not row or not row[0]["username"]:
                raise
            out.append(await client.get_input_entity(row[0]["username"]))
    return out


def done(message, has_premium):
    """Already in the newest style this account can write."""
    if getattr(message, "rich_message", None) is not None:
        return True
    return not has_premium and (message.raw_text or "").startswith(card.TITLE)


def backup(message):
    os.makedirs(os.path.dirname(BACKUP), exist_ok=True)
    with open(BACKUP, "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": time.time(), "id": message.id, "text": message.raw_text,
                            "mentions": card.mentions_of(message)}, ensure_ascii=False) + "\n")


async def convert(client, target, message, db):
    """One message. -> 'table' | 'caption'. Raises RuntimeError when the result lost something."""
    info = card.info_of(message)
    catcher, gifted = await people(client, message, db)
    had_media = card.media_of(message) is not None
    backup(message)
    style = await card.rewrite(client, target, message, info, catcher, gifted)
    fresh = await client.get_messages(target, ids=message.id)
    lost = (fresh is None or card.info_of(fresh)["char_id"] != info["char_id"]
            or (had_media and card.media_of(fresh) is None))
    if lost:
        raise RuntimeError(f"message {message.id} lost its picture or ID after the edit; stopped")
    return style


async def run(engine, only_one):
    stats = engine.restyle_stats
    try:
        async with engine.mirror_lock:       # the archive comparison must not read half-edited lists
            raw = engine.db.settings()["archive_group"].strip()
            if not raw:
                raise ValueError("No archive group is set")
            _, client = engine.owner()
            target = await archive.resolve_target(client, raw)
            has_premium = await card.premium(client)
            stats["premium"] = has_premium
            if not has_premium:
                engine.log("🎨 The owner account has no Telegram Premium: tables are not allowed, "
                           "the framed caption is used instead")
            async for message in client.iter_messages(target, wait_time=1):
                if "caught by" not in parsing.normalize(card.text_of(message)) or done(message, has_premium):
                    continue
                for attempt in (1, 2):
                    try:
                        style = await convert(client, target, message, engine.db)
                        stats["done"] += 1
                        stats["style"] = style
                    except errors.FloodWaitError as e:
                        if attempt == 2 or e.seconds > 900:
                            raise
                        stats["state"] = f"Waiting {e.seconds}s"
                        await asyncio.sleep(e.seconds + 1)
                        stats["state"] = "Editing"
                        continue
                    except errors.MessageNotModifiedError:
                        pass
                    except (errors.RPCError, ValueError) as e:
                        stats["failed"] += 1
                        engine.log(f"🎨 Archive message {message.id} not changed: {type(e).__name__}: {e}")
                    break
                if only_one and stats["done"] + stats["failed"]:
                    break
                await asyncio.sleep(PAUSE)
        stats["state"] = "Finished"
        engine.log(f"🎨 Archive restyle: {stats['done']} changed ({stats.get('style', '-')}), {stats['failed']} failed")
    except asyncio.CancelledError:
        stats["state"] = "Cancelled"
        raise
    except Exception as e:
        stats["state"] = f"Stopped: {e}"
        engine.log(f"🎨 Archive restyle stopped: {type(e).__name__}: {e}")
