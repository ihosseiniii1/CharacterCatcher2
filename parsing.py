"""Text matching for the game's stylised messages."""
import re
import unicodedata

_SMALL_CAPS = str.maketrans(
    "ᴀʙᴄᴅᴇꜰғɢʜɪᴊᴋʟᴍɴᴏᴘǫꞯʀꜱᴛᴜᴠᴡʏᴢ",
    "abcdeffghijklmnopqqrstuvwyz",
)


def normalize(text: str) -> str:
    """Strip invisible characters and fold stylised letters to plain lowercase."""
    text = unicodedata.normalize("NFKC", text or "")
    # Cf: zero-width/BOM/word-joiner. Mn: variation selectors and combining marks.
    text = "".join(c for c in text if unicodedata.category(c) not in ("Cf", "Mn"))
    return re.sub(r"[ \t]+", " ", text.translate(_SMALL_CAPS).casefold())


def is_spawn(text: str) -> bool:
    t = normalize(text)
    return "character has spawned" in t and "/catch" in t


# Marks the game puts in a spawn message for the rarest characters.
PREMIUM_MARKS = (("\u269c", "divine"), ("\U0001F4AE", "mystical"), ("\u2753", "supreme"))     # ⚜️ 💮 ❓


def spawn_tier(text: str, message=None, emoji=None) -> str:
    """'divine' (⚜️), 'mystical' (💮), 'supreme' (❓) — or another labelled tier ('cataphract',
    'crossverse') — when the spawn message carries that mark, else ''.
    An emoji explicitly labelled 'ignore' in Settings wins over everything: 'ignore' is returned and
    the spawn is never chased. Looks at the premium emoji ids first, then at the plain text marks."""
    if message is not None and emoji:
        # Premium (custom) emoji: the exact emoji id is in the message even for non-premium accounts.
        for ent in getattr(message, "entities", None) or []:
            tier = emoji.get(getattr(ent, "document_id", None))
            if tier:
                return tier
    pools = [text or ""]
    if message is not None:
        pools.append(getattr(message, "message", "") or "")
        pools.append(getattr(message, "text", "") or "")
    for pool in pools:
        plain = unicodedata.normalize("NFKC", pool).replace("\ufe0f", "").replace("\ufe0e", "")
        for mark, tier in PREMIUM_MARKS:
            if mark in plain:
                return tier
    return ""


def parse_wanted(raw: str) -> set:
    """Owner's wish-list: one character name per line (or separated by , ; |)."""
    return {n for n in (normalize(x).strip() for x in re.split(r"[\n,;|]+", raw or "")) if n}


def command_name(command: str) -> str:
    """'/catch@Bot Nico Robin' -> 'nico robin' (normalized)."""
    parts = (command or "").split(None, 1)
    return normalize(parts[1]).strip() if len(parts) > 1 else ""


def is_success(text: str) -> bool:
    return "you got a new character" in normalize(text)


def is_limit(text: str) -> bool:
    """The game's daily catch limit message: 'your catch limit is reached ... per day'."""
    t = normalize(text)
    return "catch limit" in t and "reached" in t


def is_incorrect_name(text: str) -> bool:
    """The game's refusal of a stale helper answer: '❌ Cʜᴀʀᴀᴄᴛᴇʀ ɴᴀᴍᴇ saki ɪꜱ ɪɴᴄᴏʀʀᴇᴄᴛ' (the small
    caps are folded back to plain letters by normalize). The name the helper bot gave no longer
    exists, so the second helper bot has to be asked instead."""
    t = normalize(text)
    return "character name" in t and "is incorrect" in t


def names_account(text: str, name: str) -> bool:
    """True if the confirmation greets this account: '<name>, you got a new character'."""
    greeting = normalize(text).split("you got a new character")[0].strip(" ,\n")
    wanted = normalize(name).strip()
    # Whole-name match, allowing only emojis/symbols before it (so 'ali' != 'kali').
    if not wanted or not greeting.endswith(wanted):
        return False
    before = greeting[:-len(wanted)].rstrip()
    return not before or not before[-1].isalnum()


# Text a helper bot may put after the name on the same line (check marks, hints, separators).
# Any emoji or pictograph (🪄 ✅ 👈 ...) ends the name: they are marks of the helper bot, never part of a name.
_EMOJI = "\U0001F000-\U0001FAFF\u2190-\u21FF\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF\uFE0F"
_AFTER_NAME = re.compile(rf"\s*(?:[{_EMOJI}]|\(\s*(?:tap|click)|\s\|\s).*$", re.I)
_BEFORE_NAME = re.compile(rf"^[\s{_EMOJI}]+")


def parse_catch_command(text: str, game_bot: str):
    """Build a safe command from the helper reply, or return None."""
    m = re.search(r"/catch(?:@(\w+))?[ \t]+([^\n`]{1,64})", text or "")
    if not m or (m.group(1) and m.group(1).lower() != game_bot.lower()):
        return None
    name = _AFTER_NAME.sub("", _BEFORE_NAME.sub("", m.group(2))).strip()
    return f"/catch@{game_bot} {name}" if name else None


_PAGE_SUFFIX = re.compile(r"\s*[(\[\uff08]\s*\d+\s*/\s*\d+\s*[)\]\uff09]\s*$")


def clean_anime(name: str) -> str:
    """'One piece (3/427)' -> 'One piece'. The game numbers the pages of a big anime; they are one anime."""
    name = " ".join((name or "").split())
    return _PAGE_SUFFIX.sub("", name).strip()


# Everything that is not a letter, a digit, a space or a hyphen is decoration the game puts around a
# name: emojis (🗿 🍷), brackets (【 】), marks, separators. Variants of one character carry them.
_DECORATION = re.compile(r"[^\w\s-]", re.UNICODE)


def base_name(text: str) -> str:
    """The plain character name behind the game's decorated ones:
    '【🗿】Boa Hancock' / '🗿 Boa Hancock' / 'Boa Hancock' all give the same base.
    Emojis, brackets and symbols are dropped; letters of any script, digits, hyphens and spaces stay.
    The result is case-folded, so the profiles can group every variant of one character under one name."""
    text = unicodedata.normalize("NFKC", text or "")
    text = "".join(c for c in text if unicodedata.category(c) not in ("Cf", "Mn"))
    text = _DECORATION.sub(" ", text.replace("_", " "))
    return re.sub(r"\s+", " ", text).strip().casefold()


def parse_details(text: str) -> dict:
    """Extract name, id, rarity and anime from the success message."""
    out = {"name": "", "char_id": "", "rarity": "", "anime": ""}
    for line in (text or "").splitlines():
        plain = normalize(line)
        value = line.split(":", 1)[1].strip() if ":" in line else ""
        if "name:" in plain:
            out["name"] = value.split("|")[0].strip()
            m = re.search(r"\|.*?(\d+)", value)
            out["char_id"] = m.group(1) if m else ""
        elif "rarity:" in plain:
            out["rarity"] = value
        elif "anime:" in plain:
            out["anime"] = clean_anime(value)
        elif re.search(r"\bid:", plain) and not out["char_id"]:
            out["char_id"] = value if value.isdigit() else ""
    return out


def flood_minutes(text: str) -> int:
    """The game bot's anti-flood notice -> minutes it ignores the player; 0 for any other message."""
    t = normalize(text)
    if "ignoring your existence" not in t and not ("flooding" in t and "spamming" in t):
        return 0
    m = re.search(r"(\d+)\s*minute", t)
    return int(m.group(1)) if m else 10
