"""The panel's own VPN: VLESS on the Xray core, made for the people inside the panel.

One config per panel account (its uuid + quota in GB + expiry in days). Three TLS inbounds share the
same users: ws+tls, xhttp+tls and httpupgrade+tls, each on its own port (Settings). The Xray binary is
downloaded once from the official releases into DATA_DIR/xray and runs as a quiet child process with its
access and error logs switched off, so the VPN itself never writes into the server log. Traffic per user
comes from Xray's own stats API (`xray api statsquery`, reset after every read) and is accumulated in
SQLite; a config that reaches its quota or its expiry is switched off with a rebuilt config.

Speed: TCP_NODELAY on every socket, no sniffing, freedom outbound with AsIs, h2-first ALPN, the http
transports kept raw (no compression, no extra headers).

Only explicit panel actions (config made/removed/...) produce a single engine.log line; everything the
VPN does on its own is silent and visible on the VPN page only."""
import asyncio
import json
import os
import platform
import re
import time
import urllib.parse
import urllib.request
import urllib.error
import uuid as uuid_mod
import zipfile
import base64

import host

XRAY_DIR = os.path.join(host.DATA_DIR, "xray")
BIN = os.path.join(XRAY_DIR, "xray")
CONFIG = os.path.join(XRAY_DIR, "config.json")
CERT = os.path.join(XRAY_DIR, "cert.pem")
KEY = os.path.join(XRAY_DIR, "key.pem")
RELEASES = {"x86_64": ("Xray-linux-64.zip", "Xray-linux-64-bit.zip"),
            "amd64": ("Xray-linux-64.zip", "Xray-linux-64-bit.zip"),
            "aarch64": ("Xray-linux-arm64-v8a.zip",),
            "armv7l": ("Xray-linux-arm32-v7a.zip",)}
TRAFFIC_EVERY = 20      # seconds between two reads of the stats API (they are reset on every read)
GB = 1024 ** 3
KINDS = ("ws", "xhttp", "httpupgrade")
KIND_FA = {"ws": "WS", "xhttp": "XHTTP", "httpupgrade": "HTTPUpgrade"}
SETTINGS_KEYS = {"vpn_domain", "vpn_port_ws", "vpn_port_xh", "vpn_port_hu",
                 "vpn_path_ws", "vpn_path_xh", "vpn_path_hu", "vpn_cert", "vpn_key"}

_ip = {"at": 0.0, "ip": ""}


def table(engine):
    engine.db.run("CREATE TABLE IF NOT EXISTS vpn("
                  "uuid TEXT PRIMARY KEY, account_id INTEGER UNIQUE, email TEXT, "
                  "quota_gb REAL DEFAULT 0, expire_at INTEGER DEFAULT 0, "
                  "up INTEGER DEFAULT 0, down INTEGER DEFAULT 0, "
                  "enabled INTEGER DEFAULT 1, created INTEGER)")


def on(engine):
    return engine.db.settings().get("vpn_on") == "1"


# ---------- server facts ----------
def server_address(engine, blocking=True):
    """The address clients connect to: the domain setting, else the server's public IP (kept fresh).
    One attempt every 10 s at most, so a slow lookup never repeats inside one request."""
    domain = engine.db.settings().get("vpn_domain", "").strip()
    if domain:
        return domain
    if _ip["ip"]:
        return _ip["ip"]
    if blocking and time.time() - _ip["at"] > 10:
        _ip["at"] = time.time()          # the loop keeps the cache warm; a poll never waits here
        _ip["ip"] = host.public_ip() or _ip["ip"]
    return _ip["ip"]


def ports(engine):
    s = engine.db.settings()
    def num(key, fallback):
        try:
            return int(s.get(key) or fallback)
        except ValueError:
            return fallback
    return {"ws": num("vpn_port_ws", 2053), "xhttp": num("vpn_port_xh", 2087),
            "httpupgrade": num("vpn_port_hu", 8443), "api": num("vpn_port_api", 15490)}


def paths(engine):
    s = engine.db.settings()
    def pth(key, fallback):
        v = str(s.get(key) or "").strip() or fallback
        return v if v.startswith("/") else "/" + v
    return {"ws": pth("vpn_path_ws", "/ws"), "xhttp": pth("vpn_path_xh", "/xh"),
            "httpupgrade": pth("vpn_path_hu", "/hu")}


def sni(engine):
    address = server_address(engine)
    return engine.db.settings().get("vpn_sni", "").strip() or address or "panel.local"


# ---------- the binary and the certificate ----------
async def ensure_binary(engine):
    if os.path.isfile(BIN) and os.access(BIN, os.X_OK):
        return
    await asyncio.to_thread(_download)
    engine.vpn_stats["version"] = ""


def _download():
    candidates = RELEASES.get(platform.machine().lower())
    if not candidates:
        raise RuntimeError(f"no Xray build for {platform.machine()}")
    os.makedirs(XRAY_DIR, exist_ok=True)
    tmp = BIN + ".zip.part"
    reply = None
    for name in candidates:          # the release asset names have changed once; try both
        url = f"https://github.com/XTLS/Xray-core/releases/latest/download/{name}"
        req = urllib.request.Request(url, headers={"User-Agent": "catch-panel"})
        try:
            reply = urllib.request.urlopen(req, timeout=180)
            break
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
    if reply is None:
        raise RuntimeError("no Xray binary found on the release page")
    with reply, open(tmp, "wb") as f:
        while True:
            chunk = reply.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
    with zipfile.ZipFile(tmp) as z:
        with z.open("xray") as src, open(BIN + ".new", "wb") as dst:
            while True:
                chunk = src.read(1 << 20)
                if not chunk:
                    break
                dst.write(chunk)
    os.chmod(BIN + ".new", 0o755)
    os.replace(BIN + ".new", BIN)
    os.remove(tmp)


def _self_signed(cn):
    """A TLS certificate for the inbound, made locally (clients then use allowInsecure)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    import datetime as dt
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn or "panel")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=3650))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(cn or "panel")]), critical=False)
            .sign(key, hashes.SHA256()))
    with open(CERT, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(KEY, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM,
                                  serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


async def ensure_cert(engine):
    """-> (cert file, key file, self_signed?). Custom paths win; otherwise one local pair is made."""
    s = engine.db.settings()
    if s.get("vpn_cert", "").strip() and s.get("vpn_key", "").strip():
        return s["vpn_cert"].strip(), s["vpn_key"].strip(), False
    if not (os.path.isfile(CERT) and os.path.isfile(KEY)):
        await asyncio.to_thread(_self_signed, sni(engine))
    return CERT, KEY, True


# ---------- the Xray config ----------
def _users(engine):
    return [{"id": r["uuid"], "email": r["email"], "level": 0}
            for r in engine.db.rows("SELECT uuid,email FROM vpn WHERE enabled=1 ORDER BY created")]


def build_config(engine, cert_file, key_file):
    """The whole Xray config: one api door on localhost and one TLS inbound per transport."""
    pt, ph = ports(engine), paths(engine)
    tls = {"certificates": [{"certificateFile": cert_file, "keyFile": key_file}],
           "alpn": ["h2", "http/1.1"]}
    sock = {"tcpNoDelay": True, "tcpKeepAliveIdle": 300}

    def inbound(tag, port_, network, net_settings):
        return {"tag": tag, "listen": "0.0.0.0", "port": port_, "protocol": "vless",
                "settings": {"clients": _users(engine), "decryption": "none"},
                "streamSettings": {"network": network, "security": "tls", "tlsSettings": dict(tls),
                                   network + "Settings": net_settings, "sockopt": dict(sock)},
                "sniffing": {"enabled": False}}

    return {
        "log": {"access": "none", "error": "none", "loglevel": "none"},   # the VPN writes nothing anywhere
        "stats": {"userUplink": True, "userDownlink": True},
        "api": {"tag": "api", "services": ["HandlerService", "StatsService"]},
        "policy": {"levels": {"0": {"statsUserUplink": True, "statsUserDownlink": True,
                                    "handshake": 4, "connIdle": 300, "uplinkOnly": 2, "downlinkOnly": 5}}},
        "inbounds": [
            {"tag": "api", "listen": "127.0.0.1", "port": pt["api"], "protocol": "dokodemo-door",
             "settings": {"address": "127.0.0.1"}},
            inbound("ws", pt["ws"], "ws", {"path": ph["ws"], "headers": {}}),
            inbound("xhttp", pt["xhttp"], "xhttp", {"path": ph["xhttp"], "mode": "auto"}),
            inbound("httpupgrade", pt["httpupgrade"], "httpupgrade", {"path": ph["httpupgrade"], "host": ""}),
        ],
        "outbounds": [
            {"tag": "direct", "protocol": "freedom",
             "settings": {"domainStrategy": "AsIs", "userLevel": 0},
             "streamSettings": {"sockopt": dict(sock)}},
            {"tag": "block", "protocol": "blackhole", "settings": {"response": {"type": "none"}}},
        ],
        "routing": {"domainStrategy": "AsIs",
                    "rules": [{"type": "field", "inboundTag": ["api"], "outboundTag": "api"}]},
    }


def write_config(engine):
    """Build config.json with a fresh certificate; -> (cert file, key file, self_signed?)."""
    os.makedirs(XRAY_DIR, exist_ok=True)
    cert_file, key_file, self_signed = _cert_flags(engine)
    cfg = build_config(engine, cert_file, key_file)
    tmp = CONFIG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
    os.replace(tmp, CONFIG)
    engine.vpn_stats["self_signed"] = self_signed
    return cert_file, key_file, self_signed


def _cert_flags(engine):
    s = engine.db.settings()
    if s.get("vpn_cert", "").strip() and s.get("vpn_key", "").strip():
        return s["vpn_cert"].strip(), s["vpn_key"].strip(), False
    return CERT, KEY, not (os.path.isfile(CERT) and os.path.isfile(KEY))


# ---------- the process ----------
async def version(engine):
    if engine.vpn_stats.get("version"):
        return engine.vpn_stats["version"]
    if not os.path.isfile(BIN):
        return ""
    try:
        proc = await asyncio.create_subprocess_exec(BIN, "version", stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), 10)
        found = re.search(r"\d+\.\d+\.\d+", out.decode(errors="replace").splitlines()[0]) if out else None
        ver = found.group(0) if found else ""
        engine.vpn_stats["version"] = ver
        return ver
    except Exception:
        return ""


async def start(engine):
    """Download what is missing, write the config and start Xray. -> True when it stays up."""
    table(engine)
    await ensure_binary(engine)
    cert_file, key_file, self_signed = await ensure_cert(engine)
    cfg = build_config(engine, cert_file, key_file)
    tmp = CONFIG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
    os.replace(tmp, CONFIG)
    engine.vpn_stats["self_signed"] = self_signed
    await stop(engine)
    proc = await asyncio.create_subprocess_exec(
        BIN, "run", "-c", CONFIG, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        stdin=asyncio.subprocess.DEVNULL)
    engine.vpn_proc = proc
    await asyncio.sleep(1.5)
    if proc.returncode is not None:
        engine.vpn_stats["error"] = "Xray exited as soon as it started (config or port problem)"
        engine.vpn_proc = None
        return False
    engine.vpn_stats["error"] = ""
    engine.vpn_stats["started"] = time.time()
    await version(engine)
    return True


async def stop(engine):
    proc, engine.vpn_proc = engine.vpn_proc, None
    if proc is None or proc.returncode is not None:
        return
    try:
        proc.terminate()
        await asyncio.wait_for(proc.wait(), 5)
    except (asyncio.TimeoutError, ProcessLookupError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


async def running(engine):
    proc = engine.vpn_proc
    return bool(proc and proc.returncode is None)


async def restart(engine):
    if not on(engine):
        engine.vpn_stats["error"] = "the VPN is switched off"
        return False
    return await start(engine)


async def apply(engine):
    """The users or the settings changed: rebuild the config; restart only when Xray is running."""
    if await running(engine):
        return await start(engine)
    if os.path.isfile(BIN):
        cert_file, key_file, _ = _cert_flags(engine)
        tmp = CONFIG + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(build_config(engine, cert_file, key_file), f, ensure_ascii=False, indent=1)
        os.replace(tmp, CONFIG)
    return True


# ---------- traffic and quota ----------
async def _query(engine):
    pt = ports(engine)
    proc = await asyncio.create_subprocess_exec(
        BIN, "api", "statsquery", f"--server=127.0.0.1:{pt['api']}", "-pattern=user>>>", "-reset",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        stdin=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 15)
    except asyncio.TimeoutError:
        proc.kill()
        raise
    return json.loads(out.decode(errors="replace") or "{}")


async def traffic(engine):
    """Read the per-user counters (they reset on every read), store the sum, switch off what is spent."""
    if not await running(engine):
        return
    st = engine.vpn_stats
    try:
        data = await _query(engine)
    except Exception as e:
        st["error"] = f"stats: {type(e).__name__}"
        return
    st["error"] = ""
    st["checked"] = time.time()
    deltas = {}
    for item in data.get("stat", []):
        parts = str(item.get("name", "")).split(">>>")
        if len(parts) != 4 or parts[0] != "user" or parts[2] != "traffic":
            continue
        try:
            value = int(float(item.get("value", 0)))
        except ValueError:
            continue
        d = deltas.setdefault(parts[1], [0, 0])
        d[0 if parts[3] == "uplink" else 1] += value
    if not deltas:
        return
    now = time.time()
    off = False
    for row in engine.db.rows("SELECT * FROM vpn WHERE enabled=1"):
        d = deltas.pop(row["email"], None)
        up, down = row["up"] + (d or [0, 0])[0], row["down"] + (d or [0, 0])[1]
        if d:
            engine.db.run("UPDATE vpn SET up=?, down=? WHERE uuid=?", (up, down, row["uuid"]))
        spent = row["quota_gb"] > 0 and up + down >= row["quota_gb"] * GB
        expired = row["expire_at"] and now > row["expire_at"]
        if spent or expired:
            engine.db.run("UPDATE vpn SET enabled=0 WHERE uuid=?", (row["uuid"],))
            off = True
    if off:
        await apply(engine)


# ---------- the panel's actions (each one writes a single log line) ----------
def _row(engine, token):
    table(engine)
    rows = engine.db.rows("SELECT * FROM vpn WHERE uuid=?", (str(token or ""),))
    if not rows:
        raise ValueError("No such config")
    return rows[0]


async def create(engine, account_id, quota_gb, days):
    table(engine)
    acc = engine.db.account(account_id)
    if not acc:
        raise ValueError("No such account")
    if engine.db.rows("SELECT uuid FROM vpn WHERE account_id=?", (account_id,)):
        raise ValueError(f"{acc['name']} already has a config")
    token = str(uuid_mod.uuid4())
    engine.db.run("INSERT INTO vpn(uuid,account_id,email,quota_gb,expire_at,enabled,created) VALUES(?,?,?,?,?,1,?)",
                  (token, account_id, f"acc{account_id}@panel", float(quota_gb or 0),
                   int(time.time() + days * 86400) if days and days > 0 else 0, int(time.time())))
    await apply(engine)
    engine.log(f"🔐 VPN: a config was made for {acc['name']}"
               + (f" ({quota_gb:g} GB" + (f", {days:g} days" if days else "") + ")" if quota_gb else ""))
    return token


async def delete(engine, token):
    row = _row(engine, token)
    engine.db.run("DELETE FROM vpn WHERE uuid=?", (row["uuid"],))
    await apply(engine)
    engine.log(f"🔐 VPN: the config of {row['email']} was removed")


async def set_quota(engine, token, quota_gb, days):
    row = _row(engine, token)
    quota_gb = float(quota_gb or 0)
    expire = int(time.time() + days * 86400) if days and days > 0 else 0     # 0 = no expiry
    spent = row["up"] + row["down"]
    reallow = not (quota_gb > 0 and spent >= quota_gb * GB)
    engine.db.run("UPDATE vpn SET quota_gb=?, expire_at=?, enabled=? WHERE uuid=?",
                  (quota_gb, expire, 1 if reallow else 0, row["uuid"]))
    await apply(engine)
    engine.log(f"🔐 VPN: {row['email']} -> quota {quota_gb:g} GB"
               + (f", {days:g} more days" if days and days > 0 else ""))


async def reset_traffic(engine, token):
    row = _row(engine, token)
    engine.db.run("UPDATE vpn SET up=0, down=0, enabled=1 WHERE uuid=?", (row["uuid"],))
    await apply(engine)
    engine.log(f"🔐 VPN: the traffic counter of {row['email']} was reset")


async def toggle(engine, token, enable=None):
    row = _row(engine, token)
    want = bool(row["enabled"]) if enable is None else bool(enable)
    engine.db.run("UPDATE vpn SET enabled=? WHERE uuid=?", (0 if want else 1, row["uuid"]))
    await apply(engine)
    engine.log(f"🔐 VPN: {row['email']} switched {'off' if want else 'on'}")


async def turn_on(engine):
    table(engine)
    engine.db.set("vpn_on", "1")
    ok = await start(engine)
    engine.log("🔐 VPN: Xray " + ("started" if ok else "failed to start (see the VPN page)"))
    return ok


async def turn_off(engine):
    engine.db.set("vpn_on", "0")
    await stop(engine)
    engine.log("🔐 VPN: Xray stopped")
    return True


# ---------- the loop and what the panel sees ----------
async def loop(engine):
    table(engine)
    while True:
        try:
            if on(engine):
                if not await running(engine):
                    await start(engine)
                await asyncio.sleep(TRAFFIC_EVERY)
                await traffic(engine)
                await asyncio.to_thread(server_address, engine)   # keep the public IP fresh
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            engine.vpn_stats["error"] = f"{type(e).__name__}: {e}"    # silent: no line in the panel log
            await asyncio.sleep(15)


def link(row, engine, kind, address=None):
    """The vless:// link of one config for one of the three transports."""
    pt, ph = ports(engine), paths(engine)
    if address is None:
        address = server_address(engine)
    if not address:
        return ""
    q = {"encryption": "none", "security": "tls", "sni": sni(engine), "fp": "chrome",
         "alpn": "h2,http/1.1", "type": kind, "host": address, "path": ph[kind]}
    if kind == "xhttp":
        q["mode"] = "auto"
    if engine.vpn_stats.get("self_signed"):
        q["allowInsecure"] = "1"
    name = f"{row.get('name') or row.get('account') or row['email']} · {KIND_FA[kind]}"
    return "vless://{}@{}:{}?{}#{}".format(row["uuid"], address, pt[kind],
                                           urllib.parse.urlencode(q), urllib.parse.quote(name))


def sub_body(row, engine):
    """The subscription text for the client's 'import from clipboard': base64 of the links.
    The address is looked up once, so all three links carry the same one."""
    address = server_address(engine)
    links = [l for l in (link(row, engine, k, address) for k in KINDS) if l]
    return base64.b64encode("\n".join(links).encode()).decode()


def view(engine):
    """Everything the VPN page shows, computed fresh on every panel poll."""
    table(engine)
    st = dict(engine.vpn_stats)
    pt, ph = ports(engine), paths(engine)
    address = server_address(engine, blocking=False)     # the loop keeps it warm, never block a poll
    rows = engine.db.rows("SELECT v.*, a.name AS account FROM vpn v "
                          "LEFT JOIN accounts a ON a.id=v.account_id ORDER BY v.created")
    for r in rows:
        r["links"] = {k: link(r, engine, k, address) for k in KINDS}
    return {"on": on(engine), "running": engine.vpn_proc is not None and engine.vpn_proc.returncode is None,
            "address": address, "sni": sni(engine),
            "ports": {"ws": pt["ws"], "xhttp": pt["xhttp"], "httpupgrade": pt["httpupgrade"]},
            "paths": ph, "railway": host.ON_RAILWAY, "rows": rows,
            "total": sum(r["up"] + r["down"] for r in rows), "state": st}
