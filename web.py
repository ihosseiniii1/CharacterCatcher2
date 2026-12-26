"""Web panel API. Runs in a thread and talks to the engine on the asyncio loop."""
import asyncio
import base64
import gzip
import hmac
import json
import os
import re
import threading
import time
from types import SimpleNamespace

from flask import Flask, Response, abort, jsonify, request, send_file
from telethon import errors
from werkzeug.exceptions import HTTPException
from werkzeug.serving import make_server

import backup
import brain
import codes
import extra_groups
import giftroom
import gifts
import host
import joins
import market
import media
import pacer
import renew
import viewerpage
import viewpage
from db import DEFAULTS
from walls import WallStore
from werkzeug.middleware.proxy_fix import ProxyFix

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SMALL_BODY = 16 * 1024          # every request except a background upload
RESTORE_BODY = 40 * 1024 * 1024
WALL_BODY = 1_300_000           # one background picture: 950 000 characters + a thumbnail + JSON
GZIP_MIN = 1024
LIMITS = {"multi_count": (1, 10), "helper_timeout": (5, 120), "result_timeout": (5, 120), "group_rate": (0, 3000), "ask_parallel": (0, 100), "flood_slow_minutes": (0, 180),
          "rotate_minutes": (5, 1440), "pace": (0, 2)}
PUBLIC_SETTINGS = tuple(DEFAULTS)
DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def group_id(raw):
    """Accept -100123..., or the bare number, in Latin or Persian digits."""
    value = raw.translate(DIGITS).replace(" ", "")
    if not re.fullmatch(r"-?[0-9]{5,20}", value):
        raise ValueError("The group ID must be a number, like -1001234567890")
    if value.startswith("-"):
        return value
    if re.fullmatch(r"100[0-9]{10}", value):    # a full channel id whose minus was lost when copying
        return "-" + value
    return "-100" + value


def create_app(db, engine, loop):
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=RESTORE_BODY)     # the real cap per route is checked in guard()
    wall_store = WallStore(os.getenv("WALLS_DIR") or os.path.join(host.DATA_DIR, "walls"))
    attempts = {}
    if host.ON_RAILWAY:     # behind Railway's proxy: count failed logins per visitor, not per proxy
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)
    heavy = {"at": 0.0, "val": None}     # totals that need a full-table scan: refreshed every few seconds only

    def wait(coro, timeout=300):
        return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout)

    async def call(fn):
        return fn()

    def image_key():
        """Derived from the panel token (the token itself is never put in a link); changes with it."""
        token = db.settings().get("web_token", "")
        return hmac.new(token.encode(), b"char-image", "sha256").hexdigest()[:32] if token else ""

    @app.before_request
    def guard():
        if request.path.startswith(("/img/", "/view/")) or request.path == "/viewer":
            # A picture (or its full-view page, or the public collection viewer) opened as a normal page of
            # this site (address bar, new tab, copied link): it cannot send the X-Token header, so the link
            # carries a key that only unlocks pictures, never the API.
            ip, now = request.remote_addr, time.time()
            recent = [t for t in attempts.get(ip, []) if now - t < 300]
            if len(recent) >= 10:
                return Response("Too many attempts; wait a few minutes", 429, mimetype="text/plain")
            expected = image_key()
            if not expected or not hmac.compare_digest(request.args.get("k", "").encode(), expected.encode()):
                attempts[ip] = recent + [now]
                if request.path == "/viewer":
                    return Response(viewerpage.denied(), 401, mimetype="text/html")
                return Response("unauthorized", 401, mimetype="text/plain")
            if request.path == "/viewer":
                return None if engine.has_owner() else Response(viewerpage.unready(), 403, mimetype="text/html")
            return None if engine.has_owner() else Response("not ready", 403, mimetype="text/plain")
        if request.path == "/api/viewer/link":
            pass                        # hands out the key itself: only the owner (token guard below) may ask
        elif request.path.startswith("/api/viewer/"):
            # The public viewer API: read-only collection lists, unlocked by the same picture key as /img.
            ip, now = request.remote_addr, time.time()
            recent = [t for t in attempts.get(ip, []) if now - t < 300]
            if len(recent) >= 10:
                return jsonify(error="Too many attempts; wait a few minutes"), 429
            expected = image_key()
            if not expected or not hmac.compare_digest(request.args.get("k", "").encode(), expected.encode()):
                attempts[ip] = recent + [now]
                return jsonify(error="unauthorized"), 401
            if not engine.has_owner():
                return jsonify(error="not ready"), 403
            return None
        if not request.path.startswith("/api/"):
            return None
        ip, now = request.remote_addr, time.time()
        recent = [t for t in attempts.get(ip, []) if now - t < 300]
        if len(recent) >= 10:
            return jsonify(error="Too many attempts; wait a few minutes"), 429
        expected = db.settings().get("web_token", "")
        given = request.headers.get("X-Token", "")
        if not expected or not hmac.compare_digest(given.encode(), expected.encode()):
            attempts[ip] = recent + [now]
            if len(attempts) > 200:         # forget addresses whose attempts are all old
                for key in [k for k, v in attempts.items() if not v or now - v[-1] >= 300]:
                    attempts.pop(key, None)
            return jsonify(error="unauthorized"), 401
        if not engine.has_owner():
            return jsonify(error="First log the owner account in from the bot"), 403
        limit = WALL_BODY if (request.method == "POST" and request.path == "/api/walls") else SMALL_BODY
        if request.method == "POST" and request.path == "/api/market/send":
            limit = WALL_BODY       # no cap on how many characters one transfer may carry
        if request.method == "POST" and request.path == "/api/restore":
            limit = RESTORE_BODY
        if (request.content_length or 0) > limit:
            return jsonify(error="The request is too large"), 413
        return None

    @app.after_request
    def headers(resp):
        for key, value in {"X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff",
                           "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}.items():
            resp.headers.setdefault(key, value)      # a route may set its own Cache-Control (pictures)
        # The state and the picture lists are large JSON that the panel reloads all the time.
        if (resp.mimetype == "application/json" and not resp.direct_passthrough and resp.status_code == 200
                and "gzip" in request.headers.get("Accept-Encoding", "").lower() and "Content-Encoding" not in resp.headers):
            data = resp.get_data()
            if len(data) >= GZIP_MIN:
                resp.set_data(gzip.compress(data, 4))
                resp.headers["Content-Encoding"] = "gzip"
                resp.headers["Vary"] = "Accept-Encoding"
        return resp

    @app.errorhandler(Exception)
    def failed(e):
        if isinstance(e, HTTPException):
            return jsonify(error=e.name), e.code
        return jsonify(error=str(e) or type(e).__name__), 400

    @app.get("/")
    @app.get("/<path:page>")
    def index(page=""):
        # The panel routes by path (/live, /accounts, /acc/3, /collection/<anime> ...): a refresh or a
        # copied link must open the same single page. Specific routes (/api, /img, /sw.js ...) win over this one.
        if page.split("/", 1)[0] in ("api", "img", "view", "viewer") or "." in page.rsplit("/", 1)[-1]:
            abort(404)
        return send_file(os.path.join(os.path.dirname(os.path.abspath(__file__)), "panel.html"))

    def heavy_state():
        now = time.monotonic()
        if heavy["val"] is None or now - heavy["at"] > 15:
            day = time.time() - 86400
            hours = [0] * 24
            for r in db.read("SELECT CAST((at-?)/3600 AS INTEGER) AS h, COUNT(*) AS n FROM history "
                             "WHERE at>? GROUP BY h", (day, day)):
                hours[max(0, min(23, int(r["h"])))] += r["n"]
            heavy["val"] = dict(hours=hours,
                                total=db.read("SELECT COUNT(*) AS n FROM history")[0]["n"],
                                inv={str(k): v for k, v in
                                     gifts.inventory(SimpleNamespace(rows=db.read)).items()})
            heavy["at"] = now
        return heavy["val"]

    # ---- offline support: the panel opens without a network (needs https or localhost) ------------
    ICON = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48"><defs><linearGradient id="g" x2="1" y2="1">'
            '<stop stop-color="#5b54e8"/><stop offset="1" stop-color="#c05cf0"/></linearGradient></defs>'
            '<rect width="48" height="48" rx="24" fill="url(#g)"/><path d="M33 15a13 13 0 1 0 0 18" fill="none" '
            'stroke="#fff" stroke-width="5" stroke-linecap="round"/><circle cx="31" cy="24" r="4.5" fill="#fff"/></svg>')

    @app.get("/sw.js")
    def service_worker():
        resp = send_file(os.path.join(BASE_DIR, "sw.js"), mimetype="application/javascript")
        resp.headers["Service-Worker-Allowed"] = "/"
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.get("/manifest.webmanifest")
    def manifest():
        resp = jsonify(name="Catch Panel", short_name="Catch Panel", start_url="/#collection", scope="/",
                       display="standalone", dir="rtl", lang="fa", background_color="#111111",
                       theme_color="#5b54e8",
                       icons=[dict(src="/icon.svg", sizes="any", type="image/svg+xml", purpose="any maskable")])
        resp.mimetype = "application/manifest+json"
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.get("/icon.svg")
    def icon():
        resp = Response(ICON, mimetype="image/svg+xml")
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    @app.get("/api/state")
    def state():
        accounts = db.read("SELECT id,name,phone,username,tg_id,enabled,is_owner,muted,catches,fails,catch_mode,"
                           "speed_mode,speed_min,speed_max,speed_fixed FROM accounts ORDER BY id")
        for a in accounts:
            a["online"] = a["id"] in engine.clients
            a["status"] = engine.status.get(a["id"], "offline")
            a["sending"] = a["id"] in engine.active and not a["muted"]
            a["rate"] = engine.rates.get(a["id"]) if a["sending"] else None
            a["flood"] = max(0, int(engine.flood.get(a["id"], 0) - time.time()))
            a["slow"] = max(0, int(engine.slowed.get(a["id"], 0) - time.time()))
            if a["slow"] and a["rate"]:
                a["rate"] = round(a["rate"] / 2, 1)
            a["limit"] = max(0, int(engine.limited.get(a["id"], 0) - time.monotonic()))
        cfg = db.settings()
        big = heavy_state()
        return jsonify(running=engine.running,
                       busy=bool(engine.job and not engine.job.done()),
                       archive=dict(engine.archive_stats),
                       imgkey=image_key(),
                       gift=dict(engine.gift_stats, room=bool(giftroom.saved_room(engine)[0])),
                       botarchive=dict(engine.botarchive_stats, **pacer.of(engine).view(),
                                       on=cfg.get("bot_archive_on") == "1"),
                       perf=engine.perf_view(),
                       gifting=bool(engine.gift_task and not engine.gift_task.done()),
                       probe=engine.probe_view(),
                       rotation=engine.rotation.view(),
                       brain=brain.view(engine),
                       inv=big["inv"],
                       cleaning=bool(engine.clean_task and not engine.clean_task.done()),
                       reports={str(k): dict(v) for k, v in list(engine.reports.items())},
                       owner_id=engine.owner_tg_id,
                       accounts=accounts, settings={k: cfg[k] for k in PUBLIC_SETTINGS},
                       logs=list(engine.logs)[-200:], hours=big["hours"], total=big["total"],
                       history=db.read("SELECT * FROM history ORDER BY at DESC LIMIT 30"))

    @app.get("/api/groups")
    def groups():
        return jsonify(groups=wait(engine.owned_groups()))

    @app.post("/api/settings")
    def settings():
        body = request.get_json(silent=True) or {}
        data = {k: str(v).strip() for k, v in body.items() if k in PUBLIC_SETTINGS}
        for key, value in data.items():
            if key in LIMITS:
                low, high = LIMITS[key]
                if not (value.isdigit() and low <= int(value) <= high):
                    raise ValueError(f"Value of {key} must be between {low} and {high}")
            if key.endswith("_bot") and (value or key != "backup_bot"):
                data[key] = value = value.lstrip("@")
                if not (5 <= len(value) <= 32 and value.replace("_", "").isalnum() and value.isascii()):
                    raise ValueError("Invalid bot username")
            if key == "group_id" and value:
                data[key] = group_id(value)     # format only; no Telegram lookup here
            if key == "archive_group" and value:
                ref = joins.parse_ref(value)
                if not ref:
                    raise ValueError("Archive group: enter an @username, link or numeric ID")
                data[key] = "@" + ref[1] if ref[0] == "user" else group_id(value) if ref[0] == "id" else value
            if key in ("supreme_enabled", "rotate_enabled", "rotate_themed"):
                data[key] = "1" if value.lower() in ("1", "true", "on", "yes") else "0"
            if key == "multi_groups":
                data[key] = "\n".join(extra_groups.normalize_links(value))
            if key == "supreme_groups":
                data[key] = "\n".join(extra_groups.normalize_links(value))     # raises a readable error
            if key == "owner_wanted" and len(value) > 3000:
                raise ValueError("The owner character list is too long")
            if key == "keep_list" and (len(value) > 3000
                                       or any(not joins.parse_ref(x) for x in value.split())):
                raise ValueError("Keep list: each entry must be an @username, link or numeric ID")
        old = db.settings()
        changed = {k for k, v in data.items() if v != old[k]}
        # Only a new group or game bot needs a restart, and it happens automatically.
        restart = engine.running and bool(changed & {"group_id", "game_bot"})
        if restart:
            wait(engine.stop())
        for key, value in data.items():
            db.set(key, value)
        if "helper_bot" in changed:
            engine.helpers.clear()
        if "backup_bot" in changed:
            engine.backups.clear()
        if changed & {"supreme_enabled", "supreme_groups"} and not restart:
            wait(call(engine.supreme.resync))       # joins the new groups in the background
        if changed & {"multi_count", "multi_groups"} and not restart:
            wait(call(engine.multi.start))
        if changed & {"rotate_enabled", "rotate_minutes"} and not restart:
            wait(call(engine.rotation.reschedule))      # the timer starts again from now
        if "archive_group" in changed and engine.running and not restart:
            wait(engine.restart_archive())      # only the archive restarts; the catching goes on
        if "archive_group" in changed:
            wait(call(engine.mirror_now.set))       # only the new archive group counts from now on
        if restart:
            try:
                wait(engine.start())
            except Exception as e:
                db.set("autorun", "0")      # do not retry the same failure after every reboot
                raise ValueError(f"Settings were saved but the restart failed ({e or type(e).__name__}). "
                                 "Press Start after fixing it.")
        return jsonify(ok=True)

    @app.post("/api/control/<action>")
    def control(action):
        if action == "start":
            wait(engine.start())
            db.set("autorun", "1")
        elif action == "stop":
            wait(engine.stop())
            db.set("autorun", "0")
        elif action == "admins":
            wait(call(engine.start_setup))
        else:
            raise ValueError("unknown action")
        return jsonify(ok=True)

    @app.post("/api/accounts/speed")
    def speed_all():
        wait(engine.set_speed_all(request.get_json(silent=True) or {}))
        return jsonify(ok=True)

    @app.post("/api/account/<int:aid>/speed")
    def speed(aid):
        if not db.account(aid):
            raise ValueError("Account not found")
        wait(engine.set_speed(aid, request.get_json(silent=True) or {}))
        return jsonify(ok=True)

    @app.get("/api/account/<int:aid>/catches")
    def catches(aid):
        """Which characters this account received, with their IDs."""
        return jsonify(
            catches=db.read("SELECT at,name,char_id,rarity,anime FROM history WHERE account_id=? "
                            "ORDER BY at DESC LIMIT 300", (aid,)),
            rarities=db.read("SELECT rarity,COUNT(*) AS n FROM history WHERE account_id=? "
                             "GROUP BY rarity ORDER BY n DESC", (aid,)))

    @app.get("/api/account/<int:aid>/codes")
    def login_codes(aid):
        """Login codes (and new-login notices) that Telegram sent to this account, newest first."""
        if not db.account(aid):
            raise ValueError("Account not found")
        return jsonify(wait(codes.fetch(engine, aid), 30))

    @app.post("/api/account/<int:aid>/<action>")
    def account(aid, action):
        acc = db.account(aid)
        if not acc:
            raise ValueError("Account not found")
        if action not in ("delete", "toggle", "reconnect", "mute"):
            raise ValueError("unknown action")
        if acc["is_owner"] and action == "toggle":
            raise ValueError("The owner cannot be disabled; use Pause sending instead")
        wait(getattr(engine, action)(aid))      # only this account is affected
        return jsonify(ok=True)

    @app.post("/api/owner/transfer")
    def transfer_owner():
        """Hand the owner role to a connected account (account_id) or to any person (person: ID / @username)."""
        body = request.get_json(silent=True) or {}
        if body.get("confirm") != "TRANSFER":
            raise ValueError("Confirmation is missing")
        if body.get("account_id") not in (None, ""):
            acc = db.account(int(body["account_id"]))
            if not acc:
                raise ValueError("Account not found")
            ref = str(acc["tg_id"])
        else:
            ref = str(body.get("person", "")).translate(DIGITS).strip()
            if not ref:
                raise ValueError("Enter a Telegram ID or a @username")
        result = wait(engine.transfer_owner(ref, bool(body.get("new_link"))), 900)
        return jsonify(ok=True, **result)

    @app.post("/api/accounts/bulk")
    def bulk():
        body = request.get_json(silent=True) or {}
        ids = [int(x) for x in body.get("ids", [])][:200]
        done, failed = wait(engine.bulk(ids, str(body.get("action", "")), body.get("value")))
        return jsonify(ok=True, done=done, failed=[f"{n}: {e}" for n, e in failed])

    # ---- anime / character pictures -------------------------------------------------------------
    market.register(app, engine, db, wait)

    @app.get("/market.js")
    def market_js():
        resp = send_file(os.path.join(BASE_DIR, "market.js"), mimetype="application/javascript")
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    # ---- collection data (the panel and the public viewer read the same queries) ------------------
    def anime_rows():
        """Every anime seen in the catch history, with its number of different characters."""
        return db.read("SELECT MAX(anime) AS anime, COUNT(DISTINCT CASE WHEN COALESCE(char_id,'')!='' THEN char_id ELSE name END) "
                       "AS chars, COUNT(*) AS catches FROM history WHERE COALESCE(anime,'')!='' "
                       "GROUP BY anime COLLATE NOCASE ORDER BY chars DESC, anime COLLATE NOCASE")

    def anime_char_rows(name):
        slug = lambda s: "-".join(re.findall(r"[^\W_]+", s or "")).casefold()
        if not db.read("SELECT 1 FROM history WHERE anime=? COLLATE NOCASE LIMIT 1", (name,)):
            name = next((r["anime"] for r in db.read("SELECT anime FROM history WHERE anime!='' GROUP BY anime "
                                                     "ORDER BY COUNT(*) DESC") if slug(r["anime"]) == slug(name)), name)
        rows = db.read("SELECT COALESCE(char_id,'') AS char_id, MAX(name) AS name, MAX(rarity) AS rarity, "
                       "MAX(COALESCE(base,'')) AS base, COUNT(*) AS n, "
                       "SUM(CASE WHEN gifted=1 THEN 1 ELSE 0 END) AS sold, SUM(CASE WHEN gifted=2 THEN 1 ELSE 0 END) AS nf, "
                       "MAX(CASE WHEN msg_key IS NOT NULL THEN 1 ELSE 0 END) AS src "
                       "FROM history WHERE anime=? COLLATE NOCASE "
                       "GROUP BY CASE WHEN COALESCE(char_id,'')!='' THEN char_id ELSE name END "
                       "ORDER BY name COLLATE NOCASE LIMIT 3000", (name,))
        for r in rows:
            r.pop("src")
            r["img"] = bool(r["char_id"])      # the picture is found in the game group or, failing that, the archive
        return rows, name

    def char_search_rows(q):
        """Find characters by ID (exact or prefix) or by name, in every anime at once."""
        if not q:
            return []
        esc = lambda s: s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        digits = q.translate(DIGITS)
        exact = digits if digits.isdigit() else ""
        rows = db.read(
            "SELECT COALESCE(char_id,'') AS char_id, MAX(name) AS name, MAX(rarity) AS rarity, "
            "MAX(anime) AS anime, MAX(COALESCE(base,'')) AS base, COUNT(*) AS n, "
            "SUM(CASE WHEN gifted=1 THEN 1 ELSE 0 END) AS sold, SUM(CASE WHEN gifted=2 THEN 1 ELSE 0 END) AS nf FROM history "
            "WHERE (?!='' AND char_id=?) OR (?!='' AND char_id LIKE ? ESCAPE '\\') OR name LIKE ? ESCAPE '\\' "
            "OR base LIKE ? ESCAPE '\\' "
            "GROUP BY CASE WHEN COALESCE(char_id,'')!='' THEN char_id ELSE name END "
            "ORDER BY MAX(CASE WHEN char_id=? THEN 1 ELSE 0 END) DESC, name COLLATE NOCASE LIMIT 120",
            (exact, exact, exact, esc(exact) + "%", "%" + esc(q) + "%", "%" + esc(q.casefold()) + "%", exact))
        for r in rows:
            r["img"] = bool(r["char_id"])
        return rows

    @app.get("/api/anime")
    def anime_list():
        return jsonify(anime=anime_rows())

    @app.get("/api/anime/characters")
    def anime_characters():
        rows, name = anime_char_rows(request.args.get("name", ""))
        return jsonify(characters=rows, name=name)

    @app.get("/api/characters/search")
    def character_search():
        """Find characters by ID (exact or prefix) or by name, in every anime at once."""
        return jsonify(characters=char_search_rows(" ".join(request.args.get("q", "").split())[:60]))

    def stream_image(char_id, headers=None):
        """Streams the picture from Telegram to the browser; the server keeps nothing."""
        if not re.fullmatch(r"[0-9]{1,15}", char_id):
            raise ValueError("Invalid character ID")
        size = "l" if request.args.get("size") == "l" else "s"
        agen = None
        try:
            mime, agen = wait(media.open_stream(engine, char_id, size), 60)
            first = wait(media.next_chunk(agen), 60)
            if not first:
                raise media.Missing("empty file")
        except media.Missing:
            if agen is not None:
                wait(media.close(agen), 10)
            return jsonify(error="No picture for this character"), 404
        except errors.FloodWaitError as e:
            resp = jsonify(error=f"Telegram asks to wait {e.seconds}s")
            resp.status_code = 429
            resp.headers["Retry-After"] = str(min(e.seconds, 120))
            return resp

        def body():
            try:
                chunk = first
                while chunk:
                    yield chunk
                    chunk = wait(media.next_chunk(agen), 60)
            finally:     # also runs when the browser leaves early: the Telegram download stops
                try:
                    wait(media.close(agen), 10)
                except Exception:
                    pass
        resp = Response(body(), mimetype=mime)
        resp.headers.update(headers or {})
        return resp

    @app.get("/api/char/<char_id>/image")
    def char_image(char_id):
        return stream_image(char_id)

    @app.get("/img/<char_id>")
    def char_page(char_id):
        """The same picture under a real address of this site: http://host:port/img/<ID>?size=l&k=<key>.
        ?dl=1 makes the browser save it instead of showing it."""
        headers = {"Cache-Control": "private, max-age=86400"}
        if request.args.get("dl") == "1":
            headers["Content-Disposition"] = f'attachment; filename="character_{char_id}.jpg"'
        return stream_image(char_id, headers)

    @app.get("/view/<char_id>")
    def char_view(char_id):
        """The designed full-view page of a picture (viewpage.py). ?l=<id,id,...> adds the pictures that were
        open next to it, so the page can step through them; all details are embedded in the page."""
        digits = re.compile(r"[0-9]{1,15}")
        if not digits.fullmatch(char_id):
            abort(404)
        ids = []
        for part in request.args.get("l", "").split(","):
            if digits.fullmatch(part) and part not in ids:
                ids.append(part)
            if len(ids) >= viewpage.LIST_MAX:
                break
        if char_id not in ids:
            ids.insert(0, char_id)
            del ids[viewpage.LIST_MAX:]
        marks = ",".join("?" * len(ids))
        info = {}
        for r in db.read("SELECT char_id,name,rarity,anime,account,at,COALESCE(gifted,0) AS gifted FROM history "
                         f"WHERE char_id IN ({marks}) ORDER BY at DESC", tuple(ids)):
            row = info.setdefault(r["char_id"], dict(r, n=0, sold=0, nf=0))     # the newest catch of this character
            row["n"] += 1
            if r["gifted"]:
                row["nf" if r["gifted"] == 2 else "sold"] += 1
        items = [info.get(i) or {"char_id": i, "n": 0} for i in ids]
        page = viewpage.render(items, ids.index(char_id) if char_id in ids else 0, image_key())
        return Response(page, mimetype="text/html")

    # ---- viewer mode: a shareable read-only link for the whole collection (/viewer?k=<picture key>) --
    @app.get("/viewer")
    def viewer_page():
        """The public collection page (viewerpage.py). Same key as /img and /view; no token, no panel."""
        return Response(viewerpage.render(image_key()), mimetype="text/html")

    @app.get("/api/viewer/link")
    def viewer_link():
        """The shareable viewer address (for the panel's and the bot's button); owner-only (token)."""
        key = image_key()
        return jsonify(ok=bool(key),
                       url=request.host_url + "viewer?k=" + key if key else "",
                       anime=len(anime_rows()),
                       chars=db.read("SELECT COUNT(DISTINCT CASE WHEN COALESCE(char_id,'')!='' THEN char_id ELSE name END) "
                                     "AS n FROM history")[0]["n"])

    @app.get("/api/viewer/anime")
    def viewer_anime():
        return jsonify(anime=anime_rows())

    @app.get("/api/viewer/characters")
    def viewer_characters():
        rows, name = anime_char_rows(request.args.get("name", ""))
        return jsonify(characters=rows, name=name)

    @app.get("/api/viewer/search")
    def viewer_search():
        return jsonify(characters=char_search_rows(" ".join(request.args.get("q", "").split())[:60]))

    # ---- panel backgrounds (stored on the server, see walls.py) ----------------------------------
    @app.get("/api/walls")
    def walls_list():
        return jsonify(wall_store.list())

    @app.post("/api/walls")
    def walls_add():
        return jsonify(wall_store.add(request.get_json(silent=True) or {}))

    @app.post("/api/walls/select")
    def walls_select():
        return jsonify(wall_store.select(request.get_json(silent=True) or {}))

    @app.get("/api/walls/<wall_id>")
    def walls_get(wall_id):
        return jsonify(wall_store.get(wall_id))

    @app.post("/api/walls/<wall_id>/delete")
    def walls_delete(wall_id):
        return jsonify(wall_store.delete(wall_id))

    @app.get("/api/emoji")
    def emoji_list():
        out = []
        for r in db.read("SELECT doc_id,fallback,seen,last,tier,stats,thumb,mime,pack FROM emoji ORDER BY pack, seen DESC, rowid LIMIT 2000"):
            stats = json.loads(r["stats"] or "{}")
            special = {k: v for k, v in stats.items() if k != "other"}
            suggest = next(iter(special)) if len(special) == 1 and not stats.get("other") else ""
            pic = "data:%s;base64,%s" % (r["mime"] or "image/jpeg", base64.b64encode(r["thumb"]).decode()) if r["thumb"] else ""
            out.append(dict(id=str(r["doc_id"]), fallback=r["fallback"], seen=r["seen"], tier=r["tier"],
                            stats=stats, suggest=suggest, pic=pic, pack=r["pack"] or ""))
        return jsonify(emoji=out)

    @app.post("/api/emoji/pack")
    def emoji_pack():
        n = wait(engine.import_pack((request.get_json(silent=True) or {}).get("link", "")))
        return jsonify(ok=True, count=n)

    @app.post("/api/emoji")
    def emoji_set():
        body = request.get_json(silent=True) or {}
        tier = str(body.get("tier", ""))
        if tier not in ("", "legendary", "divine", "mystical", "supreme", "cataphract", "crossverse", "ignore"):
            raise ValueError("Invalid tier")
        db.run("UPDATE emoji SET tier=? WHERE doc_id=?", (tier, int(body.get("id"))))
        engine.load_emoji()
        return jsonify(ok=True)

    job = {"running": False}

    @app.get("/api/backup/<fmt>")
    def backup_get(fmt):
        name, data = backup.export(db, fmt, int(os.getenv("API_ID", "0")))
        return Response(data, mimetype="application/octet-stream", headers={"X-Filename": name})

    @app.post("/api/restore")
    def restore_start():
        if job["running"] or renewal.get("running"):
            raise ValueError("A restore is already running")
        inputs = [(f.filename, f.read()) for f in request.files.getlist("f")]
        text = request.form.get("text", "").strip()
        if text:
            inputs.append(("text", text.encode()))
        if not inputs:
            raise ValueError("Nothing to restore")
        job.update(running=True, total=0, done=0, added=0, skipped=0, errors=[])
        backup.start(loop, engine, inputs, request.form.get("settings") == "1", job)
        return jsonify(ok=True)

    @app.get("/api/restore")
    def restore_status():
        return jsonify(job)

    renewal = {"running": False}

    @app.post("/api/renew")
    def renew_start():
        if job["running"] or renewal["running"]:
            raise ValueError("A restore or renewal is already running")
        body = request.get_json(silent=True) or {}
        ids = [int(x) for x in body.get("ids", [])][:500]
        if not ids:
            raise ValueError("No account selected")
        renewal.update(running=True, total=len(ids), done=0, added=0, skipped=0, errors=[])
        renew.start(loop, engine, ids, int(os.getenv("API_ID", "0")), os.getenv("API_HASH", "").strip(),
                    str(body.get("password", "")), renewal)
        return jsonify(ok=True)

    @app.get("/api/renew")
    def renew_status():
        return jsonify(renewal)

    @app.post("/api/probe/<action>")
    def probe_control(action):
        if action == "start":
            wait(engine.start_probe())
        elif action == "cancel":
            wait(engine.cancel_probe())
        else:
            raise ValueError("unknown action")
        return jsonify(ok=True)

    @app.post("/api/gifts/<action>")
    def gift_control(action):
        if action == "start":
            body = request.get_json(silent=True) or {}
            wait(engine.start_gifts(body.get("levels") or body.get("level")))
        elif action == "cancel":
            wait(engine.cancel_gifts())
        elif action == "sync":
            wait(engine.sync_gifts())
        elif action == "room-delete":
            wait(giftroom.delete_requested(engine))
        elif action == "room-purge":
            wait(giftroom.purge_start(engine))
        else:
            raise ValueError("unknown action")
        return jsonify(ok=True)

    @app.post("/api/botarchive/<action>")
    def bot_archive_control(action):
        if action not in ("start", "stop"):
            raise ValueError("unknown action")

        async def switch():
            if action == "start":
                engine.owner()
                if not engine.db.settings()["archive_group"].strip():
                    raise ValueError("No archive group is set")
                engine.copy_fails.clear()
            engine.db.set("bot_archive_on", "1" if action == "start" else "0")
            engine.db.set("bot_archive_move", "")
            engine.botarchive_stats["state"] = "Starting" if action == "start" else "Stopped"
            engine.copy_now.set()
        wait(switch())
        return jsonify(ok=True)

    @app.get("/api/group")
    def group_page():
        """The group page: link of the current group, the next group, and the chat-like feed since `after`."""
        try:
            after = int(request.args.get("after", 0))
        except ValueError:
            after = 0
        info = wait(engine.rotation.overview())
        info["multi"] = engine.multi.view()
        top = engine.feed_n
        if after > top:                 # the server restarted: numbers begin again
            after = 0
        feed = [m for m in list(engine.feed) if m["id"] > after]
        # How many times each caught character (by the game's ID) has been caught so far, from the catch history.
        ids = sorted({m["char_id"] for m in feed if m.get("kind") == "caught" and m.get("char_id")})
        if ids:
            counts = {r["char_id"]: r for r in db.read(
                "SELECT char_id, COUNT(*) AS n, SUM(CASE WHEN gifted=1 THEN 1 ELSE 0 END) AS sold, SUM(CASE WHEN gifted=2 THEN 1 ELSE 0 END) AS nf "
                "FROM history WHERE char_id IN (%s) GROUP BY char_id" % ",".join("?" * len(ids)), tuple(ids))}
            feed = [dict(m, n=counts[m["char_id"]]["n"], sold=counts[m["char_id"]]["sold"] or 0)
                    if m.get("kind") == "caught" and m.get("char_id") and m["char_id"] in counts else m
                    for m in feed]
        return jsonify(**info, top=top, feed=feed)

    @app.post("/api/rotate/<action>")
    def rotate(action):
        if action == "now":
            wait(call(engine.rotation.request_now))
        elif action == "check":
            wait(call(engine.rotation.request_check))
        else:
            raise ValueError("unknown action")
        return jsonify(ok=True)

    @app.post("/api/cleanup/<action>")
    def clean(action):
        if action == "cancel":
            wait(engine.cancel_cleanup())
            return jsonify(ok=True)
        if action not in ("scan", "start"):
            raise ValueError("unknown action")
        body = request.get_json(silent=True) or {}
        ids = {int(x) for x in body.get("ids", [])}
        if action == "start":
            if body.get("confirm") != "DELETE":
                raise ValueError("Type DELETE to confirm")
            scanned = {a for a, r in engine.reports.items() if r.get("dry") and "keep" in r}
            if not ids <= scanned:
                raise ValueError("Scan the selected accounts first")
        wait(engine.start_cleanup(ids, action == "scan"))
        return jsonify(ok=True)

    return app


def serve(db, engine, loop, port):
    cert, key = os.getenv("SSL_CERT"), os.getenv("SSL_KEY")
    server = make_server(os.getenv("HOST", "0.0.0.0"), port, create_app(db, engine, loop),
                         threaded=True, ssl_context=(cert, key) if cert and key else None)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
