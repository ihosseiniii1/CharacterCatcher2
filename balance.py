"""Fair random selection of the catching account."""
import random


def pick(candidates):
    """Random choice among the accounts with the lowest score."""
    if not candidates:
        return None
    low = min(a["score"] for a in candidates)
    return random.choice([a for a in candidates if a["score"] == low])


def join_level(db, aid):
    """A new or re-enabled account starts at the others' lowest score."""
    others = db.rows("SELECT MIN(score) AS m FROM accounts WHERE enabled=1 AND is_owner=0 AND id!=?", (aid,))
    if others and others[0]["m"] is not None:
        db.run("UPDATE accounts SET score=MAX(score,?) WHERE id=?", (others[0]["m"], aid))
