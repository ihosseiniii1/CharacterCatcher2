"""Random look of a new rotation group: an anime and one of its characters in a fancy font.
The names come from the catch history (the same anime / character lists the panel shows)."""
import random

_UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_LOWER = "abcdefghijklmnopqrstuvwxyz"


def _block(upper, lower, holes=None):
    """Two runs of 26 code points -> a letter table. `holes`: letters Unicode keeps in another place."""
    table = {c: chr(upper + i) for i, c in enumerate(_UPPER)}
    table.update({c: chr(lower + i) for i, c in enumerate(_LOWER)})
    table.update(holes or {})
    return str.maketrans(table)


_SMALL = "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ"

FONTS = (
    _block(0x1D400, 0x1D41A),     # bold
    _block(0x1D434, 0x1D44E, {"h": "ℎ"}),     # italic
    _block(0x1D468, 0x1D482),     # bold italic
    _block(0x1D49C, 0x1D4B6, {"B": "ℬ", "E": "ℰ", "F": "ℱ", "H": "ℋ", "I": "ℐ", "L": "ℒ", "M": "ℳ",
                              "R": "ℛ", "e": "ℯ", "g": "ℊ", "o": "ℴ"}),     # script
    _block(0x1D4D0, 0x1D4EA),     # bold script
    _block(0x1D504, 0x1D51E, {"C": "ℭ", "H": "ℌ", "I": "ℑ", "R": "ℜ", "Z": "ℨ"}),     # fraktur
    _block(0x1D56C, 0x1D586),     # bold fraktur
    _block(0x1D538, 0x1D552, {"C": "ℂ", "H": "ℍ", "N": "ℕ", "P": "ℙ", "Q": "ℚ", "R": "ℝ",
                              "Z": "ℤ"}),     # double-struck
    _block(0x1D5A0, 0x1D5BA),     # sans-serif
    _block(0x1D5D4, 0x1D5EE),     # sans-serif bold
    _block(0x1D608, 0x1D622),     # sans-serif italic
    _block(0x1D63C, 0x1D656),     # sans-serif bold italic
    _block(0x1D670, 0x1D68A),     # monospace
    _block(0xFF21, 0xFF41),       # wide
    _block(0x24B6, 0x24D0),       # circled
    _block(0x1F130, 0x1F130),     # squared (capitals only)
    str.maketrans(_LOWER, _SMALL),     # small capitals
)
SEPARATORS = ("✦", "✧", "❖", "•", "⌁", "◈", "✶", "❂", "⟡", "⚝", "✺", "┊", "»", "∞")
FRAMES = (("", ""), ("『", "』"), ("【", "】"), ("« ", " »"), ("꧁ ", " ꧂"), ("✦ ", " ✦"), ("⟦ ", " ⟧"),
          ("✿ ", " ✿"), ("☾ ", " ☽"))
TITLE_LIMIT = 128           # Telegram counts UTF-16 units


def u16(text):
    return len(text.encode("utf-16-le")) // 2


def style(text, font):
    """Latin letters in the chosen font; digits, spaces and other scripts stay as they are."""
    return text.translate(font)


_bags = {}      # kind -> what is still unused in this round
_last = {}


def _draw(kind, items):
    """Every item once, in random order, before any comes again; never the same twice in a row."""
    bag = _bags.get(kind)
    if not bag:
        bag = _bags[kind] = list(range(len(items)))
        random.shuffle(bag)
        if bag[-1] == _last.get(kind):
            bag.insert(0, bag.pop())
    _last[kind] = bag.pop()
    return items[_last[kind]]


def build_title(anime, character, font=None, sep=None):
    font, sep = font or _draw("font", FONTS), sep or _draw("sep", SEPARATORS)
    left, right = _draw("frame", FRAMES)
    anime, character = " ".join(anime.split()), " ".join(character.split())

    def make():
        return f"{left}{style(anime, font)} {sep} {style(character, font)}{right}"

    while u16(make()) > TITLE_LIMIT and len(anime) > 8:
        anime = anime[:-1].rstrip()
    while u16(make()) > TITLE_LIMIT and character:
        character = character[:-1].rstrip()
    return make().strip()


def animes(db, avoid=""):
    """Anime names with at least one known character, in random order; the last one used comes last."""
    rows = db.rows("SELECT MAX(anime) AS anime FROM history WHERE COALESCE(anime,'')!='' "
                   "AND COALESCE(char_id,'')!='' GROUP BY anime COLLATE NOCASE")
    names = [r["anime"] for r in rows]
    random.shuffle(names)
    return sorted(names, key=lambda n: n == avoid)


def characters(db, anime):
    rows = db.rows("SELECT char_id, MAX(name) AS name FROM history WHERE anime=? COLLATE NOCASE "
                   "AND COALESCE(char_id,'')!='' AND COALESCE(name,'')!='' GROUP BY char_id", (anime,))
    random.shuffle(rows)
    return rows
