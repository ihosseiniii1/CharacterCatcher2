"""Backup / restore of all account sessions; the format of every input is detected automatically."""
import asyncio, base64, io, ipaddress, json, os, re, sqlite3, struct, tempfile, time, zipfile

from telethon.crypto import AuthKey
from telethon.sessions import SQLiteSession, StringSession

from db import DEFAULTS, seal, unseal

DC = {1: "149.154.175.53", 2: "149.154.167.51", 3: "149.154.175.100", 4: "149.154.167.91", 5: "91.108.56.130"}
ACC_COLS = ("enabled", "muted", "catch_mode", "speed_mode", "speed_min", "speed_max", "speed_fixed")
TOKEN = re.compile(r"[A-Za-z0-9_\-+/]{340,400}={0,2}")
MAX_UNZIPPED = 200 * 1024 * 1024
PARALLEL = 12       # accounts restored at the same time


def telethon_string(dc, key, ip=None, port=443):
    packed = ipaddress.ip_address(ip or DC[dc]).packed
    return "1" + base64.urlsafe_b64encode(struct.pack(f">B{len(packed)}sH256s", dc, packed, port, key)).decode()


def from_string(s):
    """Telethon, GramJS or Pyrogram string -> Telethon string, else None."""
    def b64(x):
        return base64.urlsafe_b64decode(x.replace("+", "-").replace("/", "_").rstrip("=") + "=" * (-len(x.rstrip("=")) % 4))
    try:
        if s.startswith("1"):
            d = b64(s[1:])
            n = int.from_bytes(d[1:3], "big")
            if d[0] in DC and 3 <= n <= 64 and len(d) == n + 261:        # GramJS: dc, len, address, port, key
                return telethon_string(d[0], d[-256:])
            if len(d) in (263, 275) and d[0] in DC:
                StringSession(s)
                return s
        d = b64(s)
        if len(d) in (263, 267, 271) and d[0] in DC:                    # Pyrogram (new and old layouts)
            start = 6 if len(d) == 271 else 2
            return telethon_string(d[0], d[start:start + 256])
    except Exception:
        pass
    return None


def from_sqlite(data):
    """A .session file of Telethon or Pyrogram."""
    fd, path = tempfile.mkstemp()
    try:
        os.write(fd, data)
        os.close(fd)
        con = sqlite3.connect(path)
        con.row_factory = sqlite3.Row
        try:
            r = dict(con.execute("SELECT * FROM sessions").fetchone())
        finally:
            con.close()
        return telethon_string(r["dc_id"], r["auth_key"], r.get("server_address"), r.get("port") or 443)
    finally:
        os.remove(path)


def detect(name, data, depth=0):
    """-> (list of {"session", ...}, manifest or None)"""
    found, manifest = [], None
    if data[:15] == b"SQLite format 3":
        try:
            found.append({"session": from_sqlite(data)})
        except Exception:
            pass
    elif data[:2] == b"PK" and depth < 3:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            files = [i for i in z.infolist() if not i.is_dir()]
            if sum(i.file_size for i in files) > MAX_UNZIPPED:
                raise ValueError("The ZIP is too large")
            for i in files:
                more, m = detect(i.filename, z.read(i), depth + 1)
                found += more
                manifest = manifest or m
    else:
        text = data.decode("utf-8-sig", "ignore")
        try:
            doc = json.loads(text)
        except ValueError:
            doc = None
        if isinstance(doc, dict) and doc.get("format") == "catch-panel-backup":
            manifest = doc
            found = [dict(a, session=s) for a in doc.get("accounts", []) if (s := from_string(a.get("session", "")))]
        elif isinstance(doc, (dict, list)):
            stack = [doc]
            while stack:
                v = stack.pop()
                if isinstance(v, dict):
                    key, dc = str(v.get("auth_key", "")), str(v.get("dc_id", v.get("dc", "")))
                    if re.fullmatch(r"[0-9a-fA-F]{512}", key) and dc.isdigit() and int(dc) in DC:
                        found.append({"session": telethon_string(int(dc), bytes.fromhex(key))})
                    stack += v.values()
                elif isinstance(v, list):
                    stack += v
                elif isinstance(v, str):
                    found += [{"session": s} for t in TOKEN.findall(v) if (s := from_string(t))]
        else:
            found = [{"session": s} for t in TOKEN.findall(text) if (s := from_string(t))]
    return found, manifest


def key_of(session):
    return StringSession(session).auth_key.key


def export(db, fmt, api_id):
    """-> (file name, bytes)"""
    rows = db.rows("SELECT * FROM accounts ORDER BY id")
    for a in rows:
        a["session"] = unseal(a["session"])
    rows = [a for a in rows if a["session"]]
    stamp = time.strftime("%Y%m%d-%H%M")
    if fmt == "old":        # sessions from before "new session", newest first
        old = db.rows("SELECT session FROM old_sessions ORDER BY at DESC")
        return f"old-sessions-{stamp}.txt", "\n".join(unseal(r["session"]) for r in old).encode()
    if fmt == "telethon":
        return f"telethon-{stamp}.txt", "\n".join(a["session"] for a in rows).encode()
    if fmt == "pyrogram":
        lines = []
        for a in rows:
            s = StringSession(a["session"])
            raw = struct.pack(">BI?256sQ?", s.dc_id, api_id, False, s.auth_key.key, a["tg_id"], False)
            lines.append(base64.urlsafe_b64encode(raw).decode().rstrip("="))
        return f"pyrogram-{stamp}.txt", "\n".join(lines).encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        if fmt == "files":
            with tempfile.TemporaryDirectory() as tmp:
                for a in rows:
                    s, path = StringSession(a["session"]), os.path.join(tmp, f"{a['tg_id']}.session")
                    f = SQLiteSession(path)
                    f.set_dc(s.dc_id, s.server_address, s.port)
                    f.auth_key = AuthKey(s.auth_key.key)
                    f.save()
                    f.close()
                    z.write(path, f"{a['tg_id']}.session")
        elif fmt == "full":
            cfg = db.settings()
            z.writestr("backup.json", json.dumps({
                "format": "catch-panel-backup", "version": 1,
                "accounts": [{k: a[k] for k in ("tg_id", "phone", "name", "session", "dev") + ACC_COLS} for a in rows],
                "settings": {k: cfg[k] for k in DEFAULTS},
                "emoji": db.rows("SELECT doc_id,fallback,tier,pack FROM emoji")}, ensure_ascii=False))
        else:
            raise ValueError("unknown format")
    return f"catch-{fmt}-{stamp}.zip", out.getvalue()


_tasks = set()       # asyncio keeps only weak references: a task nobody holds can vanish while it runs


def start(loop, engine, inputs, with_settings, job):
    """Called from the web thread: run restore() on the engine's loop and hold on to it until it ends."""
    def launch():
        task = loop.create_task(restore(engine, inputs, with_settings, job))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    loop.call_soon_threadsafe(launch)


async def restore(engine, inputs, with_settings, job):
    """inputs: [(file name, bytes)]. Accounts already in the panel and online are never replaced."""
    try:
        items, manifest = [], None
        for name, data in inputs:
            try:
                more, m = detect(name, data)
                items += more
                manifest = manifest or m
            except Exception as e:
                job["errors"].append(f"{name}: {e}")
        db = engine.db
        have = {}
        for r in db.rows("SELECT id,session FROM accounts"):
            try:
                have[key_of(unseal(r["session"]))] = r["id"]
            except Exception:
                pass
        unique = {key_of(i["session"]): i for i in items}
        job["total"] = len(unique)
        gate, claimed = asyncio.Semaphore(PARALLEL), set()

        async def one(n, key, item):
            client, kept = None, False
            async with gate:
                try:
                    aid = have.get(key)
                    known = db.rows("SELECT id FROM accounts WHERE tg_id=?", (item.get("tg_id"),))
                    if aid in engine.clients or (known and known[0]["id"] in engine.clients):
                        job["skipped"] += 1
                        return
                    dev = item.get("dev") or n % 8
                    client = engine.make_client(item["session"], dev, False)    # no updates: opened only once
                    await asyncio.wait_for(client.connect(), 20)
                    me = await asyncio.wait_for(client.get_me(), 20)             # None = not authorized
                    if me is None:
                        raise ValueError("session is not authorized")
                    row = db.rows("SELECT id FROM accounts WHERE tg_id=?", (me.id,))
                    if me.id in claimed or (row and row[0]["id"] in engine.clients):
                        job["skipped"] += 1
                        return
                    claimed.add(me.id)
                    light = me.id != engine.owner_tg_id
                    if not light:               # the owner needs a client that receives updates
                        await client.disconnect()
                        client = engine.make_client(item["session"], dev, True)
                        await asyncio.wait_for(client.connect(), 20)
                    await engine.add_account(client, item.get("phone") or me.phone or "", dev,
                                             me=me, light=light, background=True)
                    kept = True
                    cols = [c for c in ACC_COLS if c in item]
                    if cols:        # runs before the background join starts
                        db.run(f"UPDATE accounts SET {','.join(c + '=?' for c in cols)} WHERE tg_id=?",
                               [item[c] for c in cols] + [me.id])
                        aid = db.rows("SELECT id FROM accounts WHERE tg_id=?", (me.id,))[0]["id"]
                        (engine.muted.add if item.get("muted") else engine.muted.discard)(aid)
                    job["added"] += 1
                except Exception as e:
                    job["errors"].append(f"{item.get('name') or f'#{n}'}: {type(e).__name__}: {e}"[:160])
                finally:
                    if client and not kept:
                        await client.disconnect()
                    job["done"] += 1

        await asyncio.gather(*(one(n, k, i) for n, (k, i) in enumerate(unique.items(), 1)))
        if manifest:
            for e in manifest.get("emoji", []):
                db.run("INSERT INTO emoji(doc_id,fallback,tier,pack,last) VALUES(?,?,?,?,?) ON CONFLICT(doc_id) "
                       "DO UPDATE SET tier=excluded.tier, pack=excluded.pack",
                       (e["doc_id"], e.get("fallback"), e.get("tier", ""), e.get("pack", ""), time.time()))
            engine.load_emoji()
            ids = [r["doc_id"] for r in db.rows("SELECT doc_id FROM emoji WHERE thumb IS NULL")]
            for i in range(0, len(ids), 100):
                await engine.fetch_emoji(ids[i:i + 100])
            if with_settings:
                for k, v in manifest.get("settings", {}).items():
                    if k in DEFAULTS:
                        db.set(k, v)
        if not items:
            job["errors"].append("No session was found in the input")
        engine.log(f"Restore: {job['added']} added, {job['skipped']} already online, {len(job['errors'])} errors")
    finally:
        job["running"] = False
