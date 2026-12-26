"""Account cleanup: leave chats, delete and block private chats, keeping what the panel needs."""
import asyncio

from telethon import errors, functions, types

import joins

SERVICE_IDS = {777000, 42777}   # Telegram notifications (login codes arrive here)
PARALLEL = 10                   # accounts cleaned at the same time
PAUSE = 0.25                    # seconds between two actions of one account
MAX_WAIT = 300                  # longer FloodWaits end that account's cleanup


async def protected_ids(engine, aid):
    """Everything this account must keep. Any doubt raises, so nothing gets removed."""
    db, client = engine.db, engine.clients[aid]
    cfg = db.settings()
    keep = set(SERVICE_IDS)
    keep.add(int(cfg["group_id"]))
    if cfg.get("bot_archive"):
        keep.add(int("-100" + cfg["bot_archive"].split(":")[0]))
    me = await client.get_me()
    keep.add(me.id)
    bots = [b for b in (cfg["helper_bot"], cfg["backup_bot"]) if b]
    for bot in [cfg["game_bot"], *bots]:
        keep.add(await joins.lookup(client, ("user", bot)))
    keep.update(r["peer_id"] for r in db.rows("SELECT peer_id FROM protected WHERE account_id=?", (aid,)))
    refs = []
    for line in cfg["keep_list"].split():
        ref = joins.parse_ref(line)
        if not ref:
            raise ValueError(f"Invalid entry in the keep list: {line}")
        refs.append(ref)
    # The panel's own groups: the archive and the extra groups the accounts work in.
    for key in ("archive_group", "multi_groups", "supreme_groups"):
        for line in cfg.get(key, "").split():
            ref = joins.parse_ref(line)
            if not ref:
                raise ValueError(f"Invalid group in the settings ({key}): {line}")
            refs.append(ref)
    # Chats the helper bot has demanded before, even if they were joined by hand.
    for bot in bots:
        async for msg in client.iter_messages(bot, limit=100):
            # Ad steps are skipped: their old links expire and would block the cleanup. What the panel joined
            # for them is already in the "protected" table.
            if not msg.out and not joins.is_ad_step(msg.raw_text):
                refs += joins.required_joins(msg.raw_text, joins.button_urls(msg),
                                             (*bots, cfg["game_bot"]))
    for ref in dict.fromkeys(refs):
        try:
            peer = await joins.lookup(client, ref)
        except errors.FloodWaitError:
            raise
        except Exception as e:
            raise ValueError(f"Could not protect {ref[1]} ({type(e).__name__}); nothing was removed for safety")
        if peer:
            keep.add(peer)
    return keep


def classify(dialog, keep):
    """-> 'bot' | 'pv' | 'channel' | 'group' | None (None = keep it)"""
    e = dialog.entity
    if dialog.id in keep:
        return None
    if isinstance(e, types.User):
        if e.is_self or getattr(e, "support", False):
            return None
        return "bot" if e.bot else "pv"
    if getattr(e, "creator", False):
        return None         # never abandon a chat this account created
    if getattr(e, "left", False) or getattr(e, "deactivated", False):
        return None
    return "group" if dialog.is_group else "channel"


async def targets(engine, aid):
    keep = await protected_ids(engine, aid)
    found, kept = [], []
    async for d in engine.clients[aid].iter_dialogs():
        kind = classify(d, keep)
        if kind:
            found.append((kind, d))
        else:
            kept.append(d.name or str(d.id))
    return found, kept


async def remove(client, kind, dialog):
    # revoke=False: only this account's copy is removed, never the other person's.
    try:
        await client.delete_dialog(dialog.input_entity, revoke=False)
    except errors.UserNotParticipantError:
        pass
    if kind in ("bot", "pv"):
        await client(functions.contacts.BlockRequest(id=dialog.input_entity))


async def clean_account(engine, aid, report, plan):
    """Remove only what the person reviewed in the scan (`plan` = dialog ids), never anything new."""
    client = engine.clients[aid]
    found, _ = await targets(engine, aid)     # re-checked now: protection is evaluated again
    found = [(kind, d) for kind, d in found if d.id in plan]
    report.update(total=len(found), done=0, failed=0, state="running")
    for kind, dialog in found:
        for attempt in (1, 2):
            try:
                await remove(client, kind, dialog)
                report["done"] += 1
                break
            except errors.FloodWaitError as e:
                if e.seconds > MAX_WAIT or attempt == 2:
                    report["state"] = f"FloodWait {e.seconds}s; continue later"
                    return
                report["state"] = f"Waiting {e.seconds}s"
                await asyncio.sleep(e.seconds + 1)
                report["state"] = "running"
            except Exception as e:
                report["failed"] += 1
                engine.log(f"Cleanup {dialog.name}: {type(e).__name__}")
                break
        await asyncio.sleep(PAUSE)
    report["state"] = "Finished"
