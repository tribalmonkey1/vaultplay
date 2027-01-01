"""Small per-query records in the mounted catalog. No shared SQLite connection."""
from contextlib import contextmanager
import json
import sqlite3
import time

import db
from storage import shared_library as library

DAY = 86400
# Use different shards when one type of request can trigger another.
KINDS = {"public": "u", "feeds": "r", "trackers": "t", "protondb": "p", "counts": "n",
         "dependencies": "d", "patches": "b", "cooldowns": "c",
         "scans": "s", "integrity": "v", "gog": "g", "critic": "o"}
LIMIT = 8 * 1024 * 1024


def configured():
    try:
        return bool(db.get_setting(library.SETTING, ""))
    except sqlite3.OperationalError as exc:
        # The standalone parsers and the redist CLI can run before DB initialization.
        if "no such table: settings" in str(exc):
            return False
        raise


class Record:
    def __init__(self, path, key):
        self.path, self.key = path, key
        self.stamp, self.data = None, None
        try:
            with path.open("rb") as stream:
                raw = stream.read(LIMIT + 1)
        except FileNotFoundError:
            return
        if len(raw) > LIMIT:
            raise ValueError("Oversize shared record")
        try:
            item = json.loads(raw)
        except RecursionError as exc:
            raise ValueError("Invalid shared record") from exc
        if (not isinstance(item, dict) or item.get("version") != 1 or item.get("key") != key
                or type(item.get("stamp")) is not int or not 0 <= item["stamp"] < 2**40
                or not isinstance(item.get("data"), dict)):
            raise ValueError("Invalid shared record")
        self.stamp, self.data = item["stamp"], item["data"]

    def fresh(self, ttl=DAY, now=None):
        now = int(time.time()) if now is None else now
        return self.stamp is not None and -300 <= now - self.stamp < ttl

    def write(self, data, stamp=None):
        stamp = int(time.time()) if stamp is None else stamp
        raw = json.dumps(dict(version=1, key=self.key, stamp=stamp, data=data),
                         ensure_ascii=False, separators=(",", ":")).encode()
        if len(raw) > LIMIT:
            raise ValueError("Oversize shared record")
        with library._publish(self.path) as staging:
            staging.write_bytes(raw)
        self.data, self.stamp = data, stamp


def _key(kind, identity):
    return library._hash(json.dumps([kind, identity], sort_keys=True))


def existing(root, kind, identities):
    """One directory listing per provider instead of a network stat per game."""
    folder = library._child(root, kind)
    if not folder.exists():
        return set()
    names = {p.name for p in folder.iterdir()}
    return {i for i in identities if _key(kind, i) + ".json" in names}


def _target(kind, identity, *, create=False):
    if kind not in KINDS:
        raise ValueError("Unknown shared query kind")
    key = _key(kind, identity)
    root = library.location()
    if not root:
        raise OSError("Shared library disconnected.")
    folder = library._child(root, kind)
    if create:
        folder.mkdir(exist_ok=True)
    return root, key, library._child(folder, key + ".json")


def read(kind, identity):
    """Atomic publication allows read-only consumers to skip the network lock."""
    _, key, path = _target(kind, identity)
    return Record(path, key)


@contextmanager
def slot(kind, identity):
    """Keep the lock across a cache miss and its network request."""
    if not configured():
        yield None
        return
    root, key, path = _target(kind, identity, create=True)
    with library._lock(root, KINDS[kind] + key):
        yield Record(path, key)

def public(provider, identity, fetch, ttl=DAY):
    """Cache a public provider response. Never serialize credentials or request headers."""
    with slot("public", [provider, identity]) as record:
        if record and record.fresh(ttl) and "result" in record.data:
            from catalog.refresh_report import note
            note("Shared cache")
            return record.data["result"]
        value = fetch()
        if record and isinstance(value, (list, dict)):
            record.write({"result": value})
        return value
