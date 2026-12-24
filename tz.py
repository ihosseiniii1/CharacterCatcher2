"""Iran (Tehran) time. Iran has had no daylight saving since 2022, so a fixed UTC+03:30 offset is exact
and needs no tzdata package on the server."""
import random
from datetime import datetime, timedelta, timezone

TEHRAN = timezone(timedelta(hours=3, minutes=30))
RESET_HOUR, RESET_MINUTE = 3, 30    # the game's daily catch limit resets at 03:30 Tehran time
SETTLE = 900        # a limit message this soon after the reset may just be the game being late...
RECHECK = 300       # ...so such an account is tried again after this many seconds


def now():
    return datetime.now(TEHRAN)


def stamp():
    return now().strftime("%H:%M:%S")


def convert(ts):
    """For logging.Formatter.converter: epoch seconds -> struct_time in Tehran."""
    return datetime.fromtimestamp(ts, TEHRAN).timetuple()


def _last_reset(at):
    reset = at.replace(hour=RESET_HOUR, minute=RESET_MINUTE, second=0, microsecond=0)
    return reset if reset <= at else reset - timedelta(days=1)


def last_reset_ts():
    """Epoch time of the most recent 03:30 Tehran: catches since then count for today's limit."""
    return _last_reset(now()).timestamp()


def seconds_to_reset():
    at = now()
    return (_last_reset(at) + timedelta(days=1) - at).total_seconds()


def limit_wait():
    """Seconds until an account that hit the daily limit should try to catch again."""
    at = now()
    if (at - _last_reset(at)).total_seconds() < SETTLE:
        return RECHECK
    return seconds_to_reset() + random.uniform(5, 60)   # small spread: not all accounts at the same second
