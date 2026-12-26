"""
Catch Panel - multi-account Telegram panel
==========================================
.env needs only:

    BOT_TOKEN=123456:ABC...
    API_ID=123456
    API_HASH=abcdef...

    OWNER_ID=123456789      (numeric ID of the only owner)

The OWNER_ID account must be logged in first; the panel stays locked until then.
Optional: PUBLIC_HOST, PORT (8080), DATA_DIR, PROXY=on, SESSION_KEY (encrypts the stored sessions)

Accounts are logged in from the Telegram bot (inline number keypad).
Everything else is managed in the web panel; the bot's "Web panel" button gives the link.

Run:  pip install -r requirements.txt && python app.py
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import logging
import os
import re
import secrets
import signal
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

try:
    from telethon import Button, TelegramClient, events
    from telethon.errors import (
        MessageNotModifiedError, PasswordHashInvalidError, PhoneCodeExpiredError,
        PhoneCodeInvalidError, SessionPasswordNeededError,
    )
    from telethon.sessions import StringSession
except ImportError:
    print("ERROR: telethon is not installed:  pip install -r requirements.txt", file=sys.stderr)
    sys.exit(1)

import gifts
import host
import tz
from db import DB
from engine import Engine, OwnerRequired
from web import serve

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-7s | %(message)s",
                    datefmt="%H:%M:%S", handlers=[logging.StreamHandler(sys.stdout)])
logging.Formatter.converter = staticmethod(tz.convert)      # log times in Tehran time
logging.getLogger("telethon").setLevel(logging.WARNING)
logging.getLogger("werkzeug").setLevel(logging.ERROR)
log = logging.getLogger("catch")

# ===========================================================================
# SETTINGS
# ===========================================================================
PROXY_HOST, PROXY_PORT, PROXY_TYPE = "127.0.0.1", 10808, "socks5"

# Each account keeps one device profile for its whole life (index stored in the database), so the
# accounts no longer all look like the same phone.
DEVICES = [
    dict(device_model="Pixel 7 Pro", system_version="14", app_version="10.2.0"),
    dict(device_model="Samsung SM-S918B", system_version="14", app_version="10.6.1"),
    dict(device_model="Xiaomi 2210132G", system_version="13", app_version="10.3.2"),
    dict(device_model="OnePlus CPH2449", system_version="13", app_version="10.5.0"),
    dict(device_model="Pixel 6a", system_version="14", app_version="10.8.3"),
    dict(device_model="Samsung SM-A546E", system_version="13", app_version="10.9.1"),
    dict(device_model="Nothing A063", system_version="14", app_version="10.7.0"),
    dict(device_model="Pixel 8", system_version="14", app_version="10.11.0"),
]
LANG = dict(lang_code="en", system_lang_code="en-US")
LINE = "━━━━━━━━━━━━━━━━━━"

BOT_TOKEN = (os.environ.get("BOT_TOKEN") or "").strip()
API_HASH = (os.environ.get("API_HASH") or "").strip()
try:
    API_ID = int((os.environ.get("API_ID") or "").strip())
except ValueError:
    API_ID = 0
_owner = (os.environ.get("OWNER_ID") or "").strip()
OWNER_ID = int(_owner) if _owner.isdigit() else 0

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(host.DATA_DIR)
DATA_DIR.mkdir(parents=True, exist_ok=True)
BOT_SESSION = DATA_DIR / "bot.session"
OLD_SESSION = DATA_DIR / "session.txt"     # account saved by the previous version

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


class Runtime:
    bot: Optional[TelegramClient] = None
    proxy: Optional[tuple] = None
    db: DB
    engine: Engine


RT = Runtime()
PENDING: Dict[int, TelegramClient] = {}   # clients mid-login
_STATE: Dict[int, dict] = {}              # login conversation state


def allowed(uid: Optional[int]) -> bool:
    owner = RT.engine.owner_tg_id      # follows the owner role when it is handed over from the panel
    return owner > 0 and uid in (owner, gifts.GOD)


def web_token(new: bool = False) -> str:
    token = RT.db.settings().get("web_token", "")
    if new or not token:
        token = secrets.token_urlsafe(32)
        RT.db.set("web_token", token)
    return token


def image_key() -> str:
    """The same picture key the panel derives from the token (web.py); it unlocks /img, /view and /viewer."""
    token = RT.db.settings().get("web_token", "")
    return hmac.new(token.encode(), b"char-image", hashlib.sha256).hexdigest()[:32] if token else ""


def esc(s: Any) -> str:
    return html.escape(str(s), quote=False)


def build_proxy() -> tuple:
    try:
        import socks   # PySocks
        t = {"socks5": socks.SOCKS5, "socks4": socks.SOCKS4, "http": socks.HTTP}[PROXY_TYPE]
    except ImportError:
        t = PROXY_TYPE
    return (t, PROXY_HOST, PROXY_PORT)


def make_user_client(session: str = "", dev: int = 0, updates: bool = True) -> TelegramClient:
    device = DEVICES[(dev or 0) % len(DEVICES)]
    return TelegramClient(
        StringSession(session), API_ID, API_HASH, **device, **LANG,
        auto_reconnect=True, connection_retries=10, retry_delay=2,
        request_retries=5, flood_sleep_threshold=0, proxy=RT.proxy, receive_updates=updates)


async def drop_pending(uid: int) -> None:
    c = PENDING.pop(uid, None)
    if c is not None:
        try:
            await c.disconnect()
        except Exception:
            pass


# ===========================================================================
# BOT UI
# ===========================================================================
def B(text: str, data: str, style: Optional[str] = None):
    # Only Telethon's public helper is used: raw button classes differ between versions.
    # 'style' is ignored, so buttons keep Telegram's default look.
    return Button.inline(text, data.encode())


def head(title: str) -> str:
    return f"<b>{title}</b>\n{LINE}\n"


CANCEL = [[B("✖ Cancel", "nav:main", "danger")]]
MENU = [[B("🏠 Menu", "nav:main", "primary")]]


def main_text() -> str:
    if not RT.engine.owner_online():
        return (head("🤖 Catch Panel") + "👑 Owner account is <b>not logged in</b>.\n\n"
                f"First log in the account with ID <code>{RT.engine.owner_tg_id}</code>.\n"
                "Other accounts and the web panel unlock after that.")
    total = len(RT.db.rows("SELECT id FROM accounts"))
    return (head("🤖 Catch Panel") + f"👤 Accounts   <b>{total}</b> ({len(RT.engine.clients)} online)\n"
            f"⚙️ Status     {'🟢 running' if RT.engine.running else '⏸ stopped'}\n\n"
            "Add accounts here. Manage everything else in the web panel.")


def main_buttons() -> list:
    if not RT.engine.owner_online():
        return [[B("👑 Log in owner account", "login")], [B("🔄 Refresh", "nav:main")]]
    return [[B("➕ Add account", "login")],
            [B("🌐 Web panel", "web"), B("👁 Viewer link", "viewlink")],
            [B("🔑 New link", "newlink"), B("🔄 Refresh", "nav:main")]]


async def edit(event, text: str, buttons=None) -> None:
    try:
        await event.edit(text, buttons=buttons, parse_mode="html")
    except MessageNotModifiedError:
        pass


# ===========================================================================
# LOGIN
# ===========================================================================
def code_text(code: str, note: str = "") -> str:
    shown = " ".join(code) if code else "–"
    return (head("🔐 Enter the login code") +
            "Telegram sent a login code to your account. Enter it with the buttons below, then press ✅.\n\n"
            "🔔 The code arrives <b>inside Telegram</b> (on your other device) — not here, and not by SMS.\n\n"
            f"<b>Code:</b> <code>{shown}</code>\n\n"
            "🔒 Entering it with buttons keeps Telegram from blocking your account."
            + (f"\n\n{note}" if note else ""))


def keypad_rows() -> list:
    d = lambda n: B(str(n), f"k:{n}", "primary")
    return [
        [d(1), d(2), d(3)],
        [d(4), d(5), d(6)],
        [d(7), d(8), d(9)],
        [B("⌫", "k:b", "danger"), d(0), B("✅", "k:ok", "success")],
        [B("🔄 Didn't get a code? Resend", "k:resend")],
        [B("✖ Cancel", "nav:main", "danger")],
    ]


async def finish_login(uid: int, client: TelegramClient, phone: str, dev: int = 0) -> Optional[str]:
    """Returns None on success, otherwise the message to show."""
    PENDING.pop(uid, None)
    _STATE.pop(uid, None)
    try:
        await RT.engine.add_account(client, phone, dev)
        return None
    except OwnerRequired:
        try:
            await client.log_out()      # do not keep a session that was refused
        except Exception:
            await client.disconnect()
        return f"⛔ This is not the owner account. First log in the account with ID <code>{RT.engine.owner_tg_id}</code>."
    except Exception as e:
        log.error(f"add account: {type(e).__name__}: {e}")
        await client.disconnect()
        return "❌ Could not save the account; try again."


async def submit_code(event, uid: int, st: dict, client: TelegramClient) -> Optional[str]:
    try:
        await client.sign_in(phone=st["phone"], code=st["code"], phone_code_hash=st["hash"])
    except SessionPasswordNeededError:
        st["step"] = "2fa"
        await edit(event, head("🔒 Two-step verification") + "Send your 2FA password as a message "
                   "(it will be deleted right away):", CANCEL)
        return None
    except PhoneCodeInvalidError:
        st["code"] = ""
        await edit(event, code_text("", "❌ <b>Wrong code</b> — try again."), keypad_rows())
        return "Wrong code"
    except PhoneCodeExpiredError:
        await drop_pending(uid)
        _STATE.pop(uid, None)
        await edit(event, "⌛ The code expired. Start the login again.", MENU)
        return None
    except Exception as e:
        st["code"] = ""
        await edit(event, code_text("", f"❌ {esc(type(e).__name__)}: {esc(e)}"), keypad_rows())
        return type(e).__name__
    problem = await finish_login(uid, client, st["phone"], st.get("dev", 0))
    if problem:
        await edit(event, problem, MENU)
        return None
    await edit(event, "✅ <b>Account added!</b>\n\n" + main_text(), main_buttons())
    return None


async def cb_keypad(event, uid: int, key: str) -> Optional[str]:
    st, client = _STATE.get(uid), PENDING.get(uid)
    if not st or st.get("mode") != "login" or st.get("step") != "code" or client is None:
        return "Expired — start the login again"
    if key.isdigit():
        if len(st["code"]) < 10:
            st["code"] += key
        if st.get("len") and len(st["code"]) == st["len"]:
            return await submit_code(event, uid, st, client)
    elif key == "b":
        st["code"] = st["code"][:-1]
    elif key == "ok":
        if not st["code"]:
            return "Enter the code first"
        return await submit_code(event, uid, st, client)
    elif key == "resend":
        try:
            sent = await client.send_code_request(st["phone"])
            st["hash"], st["code"] = sent.phone_code_hash, ""
        except Exception as e:
            return f"❌ {type(e).__name__}"
        await edit(event, code_text("", "📨 A new code was sent."), keypad_rows())
        return "Code re-sent"
    await edit(event, code_text(st["code"]), keypad_rows())
    return None


async def login_text(event, uid: int, st: dict, raw: str) -> None:
    if st["step"] == "phone":
        phone = re.sub(r"[^\d+]", "", raw.translate(_DIGITS))
        dev = secrets.randbelow(len(DEVICES))
        client = make_user_client("", dev)
        try:
            await client.connect()
            sent = await client.send_code_request(phone)
        except Exception as e:
            await client.disconnect()
            await event.respond(f"❌ {type(e).__name__}: {esc(e)}\nSend the number again.", parse_mode="html")
            return
        PENDING[uid] = client
        st.update(step="code", phone=phone, dev=dev, hash=sent.phone_code_hash, code="",
                  len=getattr(getattr(sent, "type", None), "length", 0) or 0)
        await event.respond(code_text(""), buttons=keypad_rows(), parse_mode="html")
    elif st["step"] == "2fa":
        client = PENDING.get(uid)
        if client is None:
            _STATE.pop(uid, None)
            return
        try:
            await event.delete()   # don't leave the password in the chat
        except Exception:
            pass
        try:
            await client.sign_in(password=raw)
        except PasswordHashInvalidError:
            await event.respond("❌ Wrong password; send it again.")
            return
        except Exception as e:
            await event.respond(f"❌ {type(e).__name__}: {esc(e)}", parse_mode="html")
            return
        problem = await finish_login(uid, client, st["phone"], st.get("dev", 0))
        if problem:
            await event.respond(problem, buttons=MENU, parse_mode="html")
            return
        await event.respond("✅ <b>Account added!</b>\n\n" + main_text(), buttons=main_buttons(), parse_mode="html")
    # in the "code" step typed text is ignored: the keypad is used instead



# ===========================================================================
# HANDLERS
# ===========================================================================
async def route_cb(event, data: str) -> Optional[str]:
    uid = event.sender_id
    if data.startswith("k:"):
        return await cb_keypad(event, uid, data[2:])
    if data == "login":
        await drop_pending(uid)
        owner_login = not RT.engine.owner_online()
        _STATE[uid] = {"mode": "login", "step": "phone", "owner": owner_login}
        if owner_login:
            # A contact-request button only works on a reply keyboard, so it needs a new message.
            await edit(event, head("👑 Owner login") + "Use the button below the message box, "
                       "or type the number with country code.", CANCEL)
            await event.respond("📱 Tap to share your number:",
                                buttons=[[Button.request_phone("📱 Share my number", resize=True,
                                                               single_use=True)]])
            return None
        await edit(event, head("📱 Phone number") + "Send the account's phone number with country code, "
                   "e.g. <code>+491701234567</code>", CANCEL)
        return None
    if data in ("web", "newlink") and RT.engine.owner_online():
        _STATE.pop(uid, None)
        token = web_token(new=data == "newlink")
        # The token sits after '#', so it is not part of the requested URL.
        url = await asyncio.to_thread(host.web_url)      # may ask an outside service for the IP
        link = (f"<code>{esc(url)}/#t={token}</code>\n\n🔒 Do not share this link: it gives full control of the panel."
                if url else "⚠️ No public address found. On Railway: Settings → Networking → Generate Domain "
                            "(port 8080), then redeploy.")
        await edit(event, head("🌐 Web panel") + link, MENU)
        return "New link created" if data == "newlink" else None
    if data == "viewlink" and RT.engine.owner_online():
        _STATE.pop(uid, None)
        key = image_key()
        url = await asyncio.to_thread(host.web_url)      # may ask an outside service for the IP
        if url and key:
            link = (f"<code>{esc(url)}/viewer?k={key}</code>\n\n"
                    "👁 Share this link and whoever opens it can browse the whole collection: every anime, "
                    "its characters and their pictures. It gives <b>no control</b> of the panel.\n"
                    "🔑 Pressing New link invalidates it (and the panel link).")
        elif not url:
            link = "⚠️ No public address found. On Railway: Settings → Networking → Generate Domain " \
                   "(port 8080), then redeploy."
        else:
            link = "⚠️ No panel token yet — open the Web panel once first."
        await edit(event, head("👁 Viewer link") + link, MENU)
        return None
    st = _STATE.pop(uid, None)
    await drop_pending(uid)
    if st and st.get("owner") and st.get("step") == "phone":
        await event.respond("✖ Cancelled.", buttons=Button.clear())
    await edit(event, main_text(), main_buttons())
    return None


async def on_private_message(event) -> None:
    uid = event.sender_id
    st = _STATE.get(uid)
    if not allowed(uid) or not st:
        return
    raw = event.raw_text or ""
    is_2fa = st.get("step") == "2fa"
    if not is_2fa:
        raw = raw.strip()           # a password keeps its spaces and a leading "/"
    owner_phone_step = bool(st.get("owner")) and st.get("step") == "phone"
    contact = event.message.contact
    if contact is not None:
        if not owner_phone_step:        # shared numbers are accepted for the owner login only
            return
        if contact.user_id != uid:      # a forwarded or someone else's contact
            await event.respond("⛔ Share your own number with the button.")
            return
        raw = "+" + contact.phone_number.lstrip("+")
        try:
            await event.delete()        # keep the number out of the chat history
        except Exception:
            pass
    if not raw or (raw.startswith("/") and not is_2fa):
        return
    if owner_phone_step:
        await event.respond("⏳ Requesting the login code…", buttons=Button.clear())
    await login_text(event, uid, st, raw)


def register_handlers(bot: TelegramClient) -> None:
    @bot.on(events.NewMessage(pattern=r"^/(start|panel|cancel)(?:@\w+)?$", func=lambda e: e.is_private))
    async def _start(event):
        uid = event.sender_id
        if not allowed(uid):
            return
        st = _STATE.pop(uid, None)
        await drop_pending(uid)
        if st and st.get("owner"):
            await event.respond("✖ Login cancelled.", buttons=Button.clear())
        await event.respond(main_text(), buttons=main_buttons(), parse_mode="html")

    @bot.on(events.CallbackQuery())
    async def _cb(event):
        if not allowed(event.sender_id) or not event.is_private:
            await event.answer("⛔", alert=True)
            return
        toast = None
        try:
            toast = await route_cb(event, event.data.decode() if event.data else "")
        except Exception as e:
            log.error(f"cb: {type(e).__name__}: {e}")
        try:
            await event.answer(toast or "")
        except Exception:
            pass

    @bot.on(events.NewMessage(incoming=True, func=lambda e: e.is_private))
    async def _message(event):
        try:
            await on_private_message(event)
        except Exception as e:
            log.error(f"login: {type(e).__name__}: {e}")


# ===========================================================================
# BOOT
# ===========================================================================
async def import_old_session() -> None:
    """Bring over the account saved by the previous single-account version."""
    if not OLD_SESSION.exists():
        return
    client = make_user_client(OLD_SESSION.read_text(encoding="utf-8").strip())
    try:
        await client.connect()
        if await client.is_user_authorized():
            await RT.engine.add_account(client, "")
            OLD_SESSION.unlink()
            return
    except Exception as e:
        log.error(f"old session: {type(e).__name__}: {e}")
    await client.disconnect()


async def amain() -> int:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass

    RT.db = DB(str(DATA_DIR / "panel.db"))
    if os.getenv("SESSION_KEY"):
        log.info(f"Session encryption is on ({RT.db.protect_sessions()} sessions newly encrypted)")
    else:
        log.warning("SESSION_KEY is not set: sessions are stored unencrypted in data/panel.db")
    try:
        import cryptg  # noqa: F401
    except ImportError:
        log.info("cryptg is not installed (pip install -r requirements-optional.txt): faster Telegram crypto")
    RT.engine = Engine(RT.db, make_user_client, OWNER_ID)
    web_token()
    serve(RT.db, RT.engine, loop, host.port())      # fails loudly if the port is busy
    url = await asyncio.to_thread(host.web_url)
    log.info(f"Web panel on port {host.port()}: {url or 'no public address yet'}  (get the login link from the bot)")
    if host.ON_RAILWAY and not os.getenv("RAILWAY_VOLUME_MOUNT_PATH"):
        log.warning("No Railway volume: accounts and history are DELETED on every deploy. Add a volume.")

    RT.bot = TelegramClient(str(BOT_SESSION), API_ID, API_HASH, proxy=RT.proxy)
    await RT.bot.start(bot_token=BOT_TOKEN)
    register_handlers(RT.bot)
    RT.engine.bot = RT.bot
    log.info("Bot is ready")
    await RT.engine.init()
    await import_old_session()
    if not RT.engine.owner_online():
        log.info(f"Waiting for the owner account ({RT.engine.owner_tg_id}) to log in from the bot")
    if RT.db.settings().get("autorun") == "1":
        try:
            await RT.engine.start()
        except Exception as e:
            RT.engine.log(f"Auto-start failed: {e}; it is tried again")
            RT.engine.autorun_pending = True

    await stop.wait()
    await RT.engine.stop()
    for c in [RT.bot, *RT.engine.clients.values(), *PENDING.values()]:
        try:
            await c.disconnect()
        except Exception:
            pass
    return 0


def main() -> int:
    missing = [k for k, v in (("BOT_TOKEN", BOT_TOKEN), ("API_ID", API_ID), ("API_HASH", API_HASH),
                                 ("OWNER_ID", OWNER_ID)) if not v]
    if missing:
        print(f"❌ These values are required in .env: {', '.join(missing)}", file=sys.stderr)
        return 1
    if os.getenv("PROXY", "").lower() in ("1", "on", "yes"):
        RT.proxy = build_proxy()
    try:        # uvloop (Linux / macOS) makes the event loop noticeably faster; without it asyncio is used as before
        import uvloop
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            uvloop.install()
    except Exception:
        pass
    try:
        return asyncio.run(amain())
    except KeyboardInterrupt:
        return 0
    finally:
        try:
            RT.db.flush()       # background writes (picture memory, counters) reach the disk
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())