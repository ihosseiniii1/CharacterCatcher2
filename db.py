"""SQLite storage. Thread-safe; shared by the web panel and the engine."""
import base64
import hashlib
import os
import queue
import sqlite3
import threading
import time

from parsing import base_name, clean_anime

DEFAULTS = {
    "group_id": "",
    "game_bot": "Character_Catcher_Bot",
    "helper_bot": "zswaifu_cheat_bot",
    "backup_bot": "Sik_waifu_bot",   # asked when the helper bot does not know the character; empty = off
    "keep_list": "",
    "archive_group": "https://t.me/+58MGTaE5c5k2MzA0",   # CCT ARCHIVE: every caught character is sent here; empty = off
    "owner_wanted": "robin\nnico robin\nnami\nboa hancock",   # legendary names the owner catches itself
    "helper_timeout": "8",
    "result_timeout": "10",
    "flood_slow_minutes": "10",   # after a FloodWait an account sends at half speed this long; 0 = off
    "ask_parallel": "0",    # accounts that ask the helper bot at the same moment; 0 = every eligible one
    "group_rate": "0",      # most numbers per minute from all accounts together; 0 = no ceiling
    "supreme_enabled": "0",  # 1 = Supreme spawns of the extra groups below are caught too (see supreme.py)
    "supreme_groups": "",    # one link / @username per line
    "rotate_enabled": "0",   # 1 = the game group is replaced by a fresh one every rotate_minutes (see rotation.py)
    "rotate_minutes": "30",
    "multi_count": "1",     # groups worked in at the same time (main group included)
    "multi_groups": "",     # links of the extra ones, one per line
    "rotate_themed": "1",    # 1 = every new rotation group gets a random anime + character title and that character's picture
    "pace": "2",             # the brain's speed profile: 0 = عادی, 1 = تند, 2 = حداکثر (see brain.py)
    "vpn_on": "0",           # 1 = the panel's own VPN (see vpn.py): VLESS on the Xray core
    "vpn_domain": "",        # the address clients connect to; empty = the server's own public IP
    "vpn_sni": "",           # the TLS server name in the links; empty = the address itself
    "vpn_port_ws": "2053",   # vless + ws + tls
    "vpn_port_xh": "2087",   # vless + xhttp + tls
    "vpn_port_hu": "8443",   # vless + httpupgrade + tls
    "vpn_port_api": "15490", # Xray's stats API, reachable from this machine only
    "vpn_path_ws": "/ws",
    "vpn_path_xh": "/xh",
    "vpn_path_hu": "/hu",
    "vpn_cert": "",          # a TLS certificate of your own; empty = one is made locally
    "vpn_key": "",
    "vpn_quota": "10",       # default quota of a new config, GB; 0 = unlimited
    "vpn_days": "30",        # default expiry of a new config, days; 0 = never
}

# Columns added after the first release; added to older databases on start.
MIGRATIONS = (
    ("known", "char_id", "TEXT"),                 # the game's ID of the character behind a remembered picture
    ("emoji", "pack", "TEXT DEFAULT ''"),                # short name of the emoji pack it was imported from
    ("accounts", "muted", "INTEGER DEFAULT 0"),   # 1 = this account does not send numbers
    ("accounts", "dev", "INTEGER DEFAULT 0"),     # index of the device profile used by this account
    ("accounts", "speed_mode", "TEXT DEFAULT 'auto'"),   # 'auto' (range) or 'manual' (fixed)
    ("accounts", "speed_min", "INTEGER DEFAULT 6"),      # messages per minute
    ("accounts", "speed_max", "INTEGER DEFAULT 16"),
    ("accounts", "speed_fixed", "INTEGER DEFAULT 10"),
    ("accounts", "catch_mode", "TEXT DEFAULT 'default'"),  # which spawns this account may catch (see engine.CATCH_MODES)
    ("history", "gifted", "INTEGER DEFAULT 0"),           # 1 = this character was given away with /cgift
    ("history", "base", "TEXT DEFAULT ''"),                # the plain name (emoji/decoration removed): groups the variants of one character
    ("history", "msg_key", "TEXT"),                       # '<group>:<message id>' of the game's success message
    ("accounts", "limit_until", "REAL DEFAULT 0"),        # wall-clock time until which the game limits this account
    ("accounts", "username", "TEXT DEFAULT ''"),         # current @username, refreshed every minute
    ("history", "moved", "INTEGER DEFAULT 0"),            # 1 = handed to another panel account (GIFTED)
    ("history", "origin_id", "INTEGER"),                  # the account that caught it, once it has moved
    ("history", "to_name", "TEXT DEFAULT ''"),            # the new owner
    ("history", "to_tg", "INTEGER DEFAULT 0"),
    ("accounts", "grp_peer", "TEXT DEFAULT ''"),          # '<group id>:<access hash>' so a restart needs no dialog scan
)

_fernet = None


def _cipher():
    """Optional encryption of stored sessions: set SESSION_KEY in .env to enable it."""
    global _fernet
    key = os.getenv("SESSION_KEY", "").strip()
    if not key:
        return None
    if _fernet is None:
        try:
            from cryptography.fernet import Fernet
        except ImportError:
            raise RuntimeError("SESSION_KEY is set but the 'cryptography' package is not installed")
        _fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))
    return _fernet


def seal(text):
    """Session string -> value stored in the database."""
    cipher = _cipher()
    if not cipher or not text or text.startswith("enc:"):
        return text
    return "enc:" + cipher.encrypt(text.encode()).decode()


def unseal(text):
    """Value stored in the database -> session string. Plain legacy values pass through."""
    if not text or not text.startswith("enc:"):
        return text
    cipher = _cipher()
    if not cipher:
        raise RuntimeError("the sessions are encrypted: SESSION_KEY is missing from .env")
    return cipher.decrypt(text[4:].encode()).decode()


class DB:
    def __init__(self, path="data/panel.db"):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.lock = threading.RLock()
        self.con = sqlite3.connect(path, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self._cfg = None
        self.rlock = threading.Lock()
        self.version = 0        # raised by every write: cached() results are valid for one version only
        self._cache = {}
        self._wq = None         # queue of run_later() writes (the writer thread starts on first use)
        try:
            os.chmod(path, 0o600)  # the file holds account sessions
        except OSError:
            pass
        with self.lock:
            self.wal = False
            try:   # fewer fsyncs: writes no longer stall the event loop
                self.wal = str(self.con.execute("PRAGMA journal_mode=WAL").fetchone()[0]).lower() == "wal"
                self.con.execute("PRAGMA synchronous=NORMAL")
                self.con.execute("PRAGMA busy_timeout=5000")
                self.con.execute("PRAGMA cache_size=-16000")     # ~16 MB page cache
                self.con.execute("PRAGMA temp_store=MEMORY")
            except sqlite3.DatabaseError:
                pass
        with self.lock, self.con:
            self.con.executescript("""
            CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS accounts(
              id INTEGER PRIMARY KEY, tg_id INTEGER UNIQUE, phone TEXT, name TEXT,
              session TEXT, enabled INTEGER DEFAULT 1, is_owner INTEGER DEFAULT 0,
              score INTEGER DEFAULT 0, catches INTEGER DEFAULT 0, fails INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS protected(
              account_id INTEGER, peer_id INTEGER, PRIMARY KEY(account_id, peer_id));
            CREATE TABLE IF NOT EXISTS helper_ready(
              account_id INTEGER, bot TEXT, PRIMARY KEY(account_id, bot));
            CREATE TABLE IF NOT EXISTS history(
              id INTEGER PRIMARY KEY, at REAL, account_id INTEGER, account TEXT,
              name TEXT, char_id TEXT, rarity TEXT, anime TEXT);
            CREATE INDEX IF NOT EXISTS history_at ON history(at);
            CREATE INDEX IF NOT EXISTS history_account ON history(account_id, id);
            CREATE INDEX IF NOT EXISTS history_anime ON history(anime);
            CREATE INDEX IF NOT EXISTS history_char ON history(char_id);
            CREATE TABLE IF NOT EXISTS emoji(
              doc_id INTEGER PRIMARY KEY, fallback TEXT, seen INTEGER DEFAULT 0, last REAL,
              tier TEXT DEFAULT '', stats TEXT DEFAULT '{}', thumb BLOB, mime TEXT);
            CREATE TABLE IF NOT EXISTS old_sessions(
              tg_id INTEGER, name TEXT, session TEXT UNIQUE, at REAL);
            CREATE TABLE IF NOT EXISTS known(media TEXT PRIMARY KEY, name TEXT, char_id TEXT);
            CREATE TABLE IF NOT EXISTS archive(
              src INTEGER, dst INTEGER, msg_id INTEGER, at REAL, PRIMARY KEY(src, dst, msg_id));
            """)
            for table, column, ddl in MIGRATIONS:
                have = {r["name"] for r in self.con.execute(f"PRAGMA table_info({table})")}
                if column not in have:
                    self.con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            # The game numbers the pages of a big anime ("One piece (3/427)"): one anime, one name.
            for row in self.con.execute("SELECT DISTINCT anime FROM history WHERE anime LIKE '%/%'").fetchall():
                fixed = clean_anime(row[0])
                if fixed != row[0]:
                    self.con.execute("UPDATE history SET anime=? WHERE anime=?", (fixed, row[0]))
            # One success message of the game is one history row, however often it is seen.
            self.con.execute("CREATE UNIQUE INDEX IF NOT EXISTS history_msg_key ON history(msg_key) "
                             "WHERE msg_key IS NOT NULL")
            # The variant groups: every stored name gets its plain base ('【🗿】Boa Hancock' -> 'boa hancock').
            self.con.execute("CREATE INDEX IF NOT EXISTS history_base ON history(base)")
            for row in self.con.execute("SELECT id,name FROM history WHERE COALESCE(base,'')='' "
                                        "AND COALESCE(name,'')!=''").fetchall():
                b = base_name(row["name"])
                if b:
                    self.con.execute("UPDATE history SET base=? WHERE id=?", (b, row["id"]))
        # A second, read-only connection for the web panel: with WAL it never waits for the engine's writes.
        self.rcon = None
        if self.wal:
            self.rcon = sqlite3.connect(path, check_same_thread=False, timeout=5)
            self.rcon.row_factory = sqlite3.Row

    def run(self, sql, args=()):
        with self.lock, self.con:
            self.version += 1
            return self.con.execute(sql, args).lastrowid

    def run_later(self, sql, args=()):
        """A write that nobody waits for (failure counters, the picture memory): a background thread does it
        in small batches, so the event loop that catches characters never waits for SQLite."""
        if self._wq is None:
            self._wq = queue.Queue()
            threading.Thread(target=self._writer, name="db-writer", daemon=True).start()
        self._wq.put((sql, tuple(args)))

    def _writer(self):
        while True:
            batch = [self._wq.get()]
            while len(batch) < 100:
                try:
                    batch.append(self._wq.get_nowait())
                except queue.Empty:
                    break
            try:
                with self.lock, self.con:
                    for sql, args in batch:
                        try:
                            self.con.execute(sql, args)
                        except sqlite3.Error:
                            pass
                    self.version += 1
            finally:
                for _ in batch:
                    self._wq.task_done()

    def flush(self):
        """Wait until every run_later write is on disk (used before the program exits)."""
        if self._wq is not None:
            self._wq.join()

    def cached(self, sql, args=()):
        """Like rows(), for the hot path: the same query is answered from memory until the next write."""
        key = (sql, tuple(args))
        with self.lock:
            hit = self._cache.get(key)
            if hit is None or hit[0] != self.version:
                if len(self._cache) > 64:
                    self._cache.clear()
                hit = self._cache[key] = (self.version, [dict(r) for r in self.con.execute(sql, args).fetchall()])
            return [dict(r) for r in hit[1]]

    def rows(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.con.execute(sql, args).fetchall()]

    def read(self, sql, args=()):
        """Read-only query on its own connection (web panel); falls back to the shared one without WAL."""
        if self.rcon is None:
            return self.rows(sql, args)
        with self.rlock:
            return [dict(r) for r in self.rcon.execute(sql, args).fetchall()]

    def settings(self):
        with self.lock:
            if self._cfg is None:   # cached: it is read on every message of the hot path
                self._cfg = {**DEFAULTS, **{r["key"]: r["value"] for r in self.rows("SELECT * FROM settings")}}
            return dict(self._cfg)

    def set(self, key, value):
        self.run("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, str(value)))
        with self.lock:
            self._cfg = None

    def account(self, aid):
        r = self.cached("SELECT * FROM accounts WHERE id=?", (aid,))
        return r[0] if r else None

    def record_catch(self, acc, d):
        """-> True when the catch was written, False when this success message is already recorded.
        One transaction: the score and the history row are never out of step."""
        with self.lock, self.con:
            cur = self.con.execute(
                "INSERT OR IGNORE INTO history(at,account_id,account,name,char_id,rarity,anime,base,msg_key) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (time.time(), acc["id"], acc["name"], d["name"], d["char_id"], d["rarity"], d["anime"],
                 base_name(d["name"]), d.get("msg_key")))
            if cur.rowcount == 0:
                return False
            self.con.execute("UPDATE accounts SET catches=catches+1, score=score+1 WHERE id=?", (acc["id"],))
            self.version += 1
        return True

    def protect_sessions(self):
        """Encrypt sessions that are still stored in plain text (only when SESSION_KEY is set)."""
        if not _cipher():
            return 0
        n = 0
        for r in self.rows("SELECT id,session FROM accounts"):
            if r["session"] and not r["session"].startswith("enc:"):
                self.run("UPDATE accounts SET session=? WHERE id=?", (seal(r["session"]), r["id"]))
                n += 1
        return n