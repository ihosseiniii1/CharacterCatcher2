"""The adaptive brain of the panel ("هوش اتوماتیک").

It watches what Telegram does to the accounts and steers every paced action of the project:

 - Pace profiles (settings key `pace`): 0 = عادی (the old rhythm), 1 = تند (default), 2 = حداکثر
   (artificial waits shrink to almost nothing). FloodWaits are ALWAYS respected — never fought.
 - Flood pressure: every FloodWait anywhere in the project is reported here; the more recent floods,
   the more every sleep is stretched again (factor), so the panel slows itself down exactly when
   Telegram starts pushing back, and speeds up again when the air is clear.
 - nap(): every artificial sleep of gifts / market goes through here (a random pause × factor).
 - parallel() / batch(): the number of simultaneous gift accounts and characters per /cgift grow
   with the pace profile, shrinking again under pressure.
 - pick_sources(): the black market chooses by itself which account delivers which character
   (ungifted copy, healthiest and most-loaded accounts first).

State is intentionally in-memory and tiny: it resets on restart, which is exactly what an
adaptive controller wants (a fresh judgement of the current situation).
"""
import asyncio
import random
import time
from collections import deque

PACE_LABELS = ("عادی", "تند", "حداکثر")
FLOOD_WINDOW = 300        # only FloodWaits of the last five minutes count
PRESSURE_MAX = 8          # this many recent FloodWaits = full pressure (sleeps stretch ×3)

_state = {"floods": deque(), "decisions": 0}


def pace(engine):
    """The active pace profile 0/1/2 (settings key `pace`, default 1 = تند)."""
    try:
        return max(0, min(2, int(engine.db.settings().get("pace", "2"))))
    except (ValueError, TypeError):
        return 1


def note_flood(seconds=0):
    """A FloodWait happened somewhere: the whole panel breathes a little calmer for a while."""
    now = time.monotonic()
    floods = _state["floods"]
    floods.append(now)
    while floods and now - floods[0] > FLOOD_WINDOW:
        floods.popleft()
    _state["decisions"] += 1


def pressure():
    """0.0 .. 1.0 — how much Telegram pushed back recently."""
    now = time.monotonic()
    floods = _state["floods"]
    while floods and now - floods[0] > FLOOD_WINDOW:
        floods.popleft()
    return min(1.0, len(floods) / PRESSURE_MAX)


def factor(engine):
    """The sleep multiplier every artificial wait is multiplied with."""
    base = (1.0, 0.55, 0.3)[pace(engine)]
    return max(0.15, base * (1.0 + pressure() * 2.0))


async def nap(engine, lo, hi=None):
    """An adaptive pause between two actions (replaces plain asyncio.sleep for pacing)."""
    hi = lo if hi is None else hi
    await asyncio.sleep(max(0.05, random.uniform(lo, hi) * factor(engine)))


def parallel(engine, base, cap):
    """Accounts working at the same moment: more with a faster pace, less under pressure."""
    p = pace(engine)
    wanted = base + p * (cap - base) / 2.0
    if pressure() > 0.5:
        wanted = min(wanted, base)
    return max(1, min(cap, round(wanted)))


def batch(engine, base, cap=5):
    """Characters per /cgift: bigger commands at a faster pace (fewer commands, less flood)."""
    if pressure() >= 1.0:
        return base
    bonus = (0, 1, 2)[pace(engine)]
    return max(1, min(cap, base + bonus))


def score(engine, acc):
    """Health + load of one account; higher is better (used by the auto source selection)."""
    aid = acc["id"]
    s = 0.0
    if aid in engine.clients:
        s += 5.0
    if engine.flooded(aid):
        s -= 10.0
    if engine.cleaning(aid):
        s -= 10.0
    s += min(5.0, (acc.get("catches") or 0) / 50.0)
    s -= min(5.0, (acc.get("fails") or 0) / 10.0)
    return s


def pick_sources(engine, char_ids, dest_tg=None):
    """Auto plan for the black market: for every character the best account that still holds an
    ungifted copy of it. -> ([(acc_row, [char_id, ...])], [ids nobody holds])."""
    ids = list(dict.fromkeys(str(c).strip() for c in char_ids if str(c).strip()))
    holds = {}                                    # account_id -> {char_id}
    for cid in ids:
        rows = engine.db.rows(
            "SELECT DISTINCT account_id FROM history WHERE char_id=? AND COALESCE(gifted,0)=0", (cid,))
        for r in rows:
            holds.setdefault(r["account_id"], set()).add(cid)
    accs = {a["id"]: a for a in engine.db.rows("SELECT * FROM accounts WHERE enabled=1")}
    ranked = sorted((a for a in holds if a in accs), key=lambda aid: -score(engine, accs[aid]))
    at_dest = set().union(*(holds[a] for a in ranked if accs[a]["tg_id"] == dest_tg))
    ranked = [a for a in ranked if accs[a]["tg_id"] != dest_tg]
    plan, taken = {}, set()
    for cid in ids:                               # one copy of each, from the best account holding it
        aid = next((a for a in ranked if cid in holds[a]), None)
        if aid is not None:
            plan.setdefault(aid, []).append(cid)
            taken.add(cid)
    missing = [c for c in ids if c not in taken and c not in at_dest]
    return [(accs[a], plan[a]) for a in ranked if a in plan], missing


def view(engine):
    """A small status for /api/state and the panel's brain card."""
    return {"pace": pace(engine), "labels": PACE_LABELS, "pressure": round(pressure(), 2),
            "floods": len(_state["floods"]), "decisions": _state["decisions"]}
