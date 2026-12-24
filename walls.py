"""Server-side storage for panel backgrounds (stdlib only, framework independent).

Files live in ./walls_data/ : index.json + <id>.json per picture.
Every method returns a JSON-serialisable dict and raises ValueError on bad input.
Call these only from routes that already check the panel token.
"""
import base64
import binascii
import json
import os
import re
import secrets
import threading

PREFIX = "data:image/jpeg;base64,"
ID_RE = re.compile(r"[a-f0-9]{16}")


class WallStore:
    MAX_COUNT = 12
    MAX_DATA = 950_000   # characters; stays below a 1 MB request limit
    MAX_THUMB = 60_000

    def __init__(self, root="walls_data"):
        self.root = root
        self.lock = threading.Lock()
        os.makedirs(root, exist_ok=True)

    def _path(self, name):
        return os.path.join(self.root, name + ".json")

    def _read(self, name, default=None):
        try:
            with open(self._path(name), encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return default

    def _write(self, name, obj):
        tmp = self._path(name) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f)
        os.replace(tmp, self._path(name))

    def _index(self):
        return self._read("index", {"walls": [], "active": None, "dim": 45, "blur": 0})

    @staticmethod
    def _jpeg(value, limit):
        if not isinstance(value, str) or len(value) > limit or not value.startswith(PREFIX):
            raise ValueError("عکس نامعتبر است یا حجمش زیاد است")
        try:
            raw = base64.b64decode(value[len(PREFIX):], validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("داده‌ی عکس خراب است") from None
        if not raw.startswith(b"\xff\xd8\xff"):
            raise ValueError("فقط JPEG پذیرفته می‌شود")
        return value

    def list(self):
        with self.lock:
            return self._index()

    def get(self, wall_id):
        if not ID_RE.fullmatch(str(wall_id)):
            raise ValueError("شناسه‌ی نامعتبر")
        with self.lock:
            item = self._read(wall_id)
        if item is None:
            raise ValueError("این پس‌زمینه پیدا نشد")
        return item

    def add(self, body):
        data = self._jpeg(body.get("data"), self.MAX_DATA)
        thumb = self._jpeg(body.get("thumb"), self.MAX_THUMB)
        with self.lock:
            index = self._index()
            if len(index["walls"]) >= self.MAX_COUNT:
                raise ValueError(f"حداکثر {self.MAX_COUNT} پس‌زمینه")
            wall_id = secrets.token_hex(8)
            self._write(wall_id, {"data": data})
            index["walls"].append({"id": wall_id, "thumb": thumb, "x": 50, "y": 50})
            self._write("index", index)
        return {"id": wall_id}

    @staticmethod
    def _num(body, key, high, default):
        try:
            return min(high, max(0, int(body.get(key, default))))
        except (TypeError, ValueError, OverflowError):
            raise ValueError("مقدار نامعتبر است: " + key) from None

    def select(self, body):
        wall_id = body.get("id")
        dim = self._num(body, "dim", 90, 45)
        blur = self._num(body, "blur", 20, 0)
        x = self._num(body, "x", 100, 50)
        y = self._num(body, "y", 100, 50)
        with self.lock:
            index = self._index()
            item = next((w for w in index["walls"] if w["id"] == wall_id), None)
            if wall_id is not None:
                if item is None:
                    raise ValueError("این پس‌زمینه پیدا نشد")
                item.update(x=x, y=y)
            index.update(active=wall_id, dim=dim, blur=blur)
            self._write("index", index)
        return {"ok": True}

    def delete(self, wall_id):
        if not ID_RE.fullmatch(str(wall_id)):
            raise ValueError("شناسه‌ی نامعتبر")
        with self.lock:
            index = self._index()
            index["walls"] = [w for w in index["walls"] if w["id"] != wall_id]
            if index["active"] == wall_id:
                index["active"] = None
            self._write("index", index)
            try:
                os.remove(self._path(wall_id))
            except FileNotFoundError:
                pass
        return {"ok": True}
