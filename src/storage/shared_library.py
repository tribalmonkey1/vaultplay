"""Optional public game catalog on a mounted folder. SQLite and personal data stay local."""
from contextlib import contextmanager, ExitStack
from datetime import datetime
from functools import lru_cache
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
import uuid
from urllib.parse import urlsplit, parse_qsl

import db

log = logging.getLogger(__name__)
SETTING = "shared_library_path"
DIRECTORY = ".vaultplay-library-v1"
SECTIONS = ("games", "images", "frames", "videos", "locks")
TEXT = ("store_features", "title", "description", "developer", "publisher", "ip_holder", "release_date")
IDS = ("steam_app_id", "sgdb_id", "igdb_id", "gog_product_id")
ART = ("cover_url", "hero_url", "logo_url")
LISTS = ("screenshots", "genres", "media_gallery")
PAYLOAD = ("description", "screenshots", "media_gallery")
FIELDS = (*TEXT, *IDS, *ART, *LISTS, "trailer_url", "trailer_source", "fetched_at")
HOSTS = ("steamstatic.com", "steamcontent.com", "steampowered.com", "steamgriddb.com",
         "steamcdn-a.akamaihd.net", "steamcommunity-a.akamaihd.net", "igdb.com", "rawg.io",
         "youtube.com", "youtu.be", "ytimg.com", "gog.com", "gog-statics.com")
LIMIT = 2 * 1024 * 1024


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _child(root, name):
    path = root / name
    if path.is_symlink():
        raise ValueError("Unexpected symbolic link in shared library.")
    return path


def validate_folder(path):
    base = Path(path).expanduser()
    if (not base.is_absolute() or base.resolve() == Path("/") or not base.is_dir()
            or DIRECTORY in base.resolve().parts or not os.access(base, os.R_OK | os.X_OK)):
        raise ValueError("Choose an existing mounted folder for the shared database.")
    root = _child(base, DIRECTORY)
    target = root if root.exists() else base
    if not target.is_dir() or not os.access(target, os.W_OK | os.X_OK):
        raise ValueError("The shared database folder needs write access.")
    return base


def connect(path):
    """Only an explicit Connect creates the catalog. Never recreate an offline mount."""
    base = validate_folder(path)
    root = _child(base, DIRECTORY)
    root.mkdir(exist_ok=True)
    for name in SECTIONS:
        _child(root, name).mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=root / "games"):
        pass
    current = db.get_setting(SETTING, "")
    if current and current != str(base):
        make_local()
    db.set_setting(SETTING, str(base))
    return root


def make_local():
    """Recover linked game records before switching this PC to local storage."""
    root = location()
    if root is None:
        return 0
    from storage.local_library import restore
    count = restore(root)
    _payload.cache_clear()
    return count


def location():
    path = db.get_setting(SETTING, "")
    if not path:
        return None
    root = _child(Path(path), DIRECTORY)
    if not root.is_absolute() or not _child(root, "games").is_dir():
        raise OSError("Shared library offline. Check the mount and reconnect.")
    return root


@contextmanager
def _lock(root, key):
    # One lock per shard bounds the number of lock files on large libraries.
    lock = _child(_child(root, "locks"), key[:3] + ".lock")
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


@contextmanager
def _publish(target):
    """A reader always sees a complete file, including during a refresh."""
    # Create with ordinary file permissions so the share's ACL and umask apply.
    stage = target.with_name(f".{uuid.uuid4().hex}.part")
    stage.touch(mode=0o666, exist_ok=False)
    try:
        yield stage
        if not stage.stat().st_size:
            raise ValueError("Empty shared file")
        os.replace(stage, target)
    finally:
        stage.unlink(missing_ok=True)


def _public(url):
    """Keep local paths, custom hosts, credentials and signed links off the share."""
    if not isinstance(url, str) or len(url) > 4096 or not url.startswith("https://"):
        return None
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (parsed.netloc.lower() != host or parsed.fragment or "\\" in url
                or any(ord(ch) < 32 for ch in url)
                or any(key not in {"t", "v", "w", "h", "width", "height", "quality", "imw", "imh"}
                       for key, _ in parse_qsl(parsed.query, keep_blank_values=True))):
            return None
        if any(host == domain or host.endswith("." + domain) for domain in HOSTS):
            return url
    except ValueError:
        pass
    return None


def _list(value):
    if isinstance(value, str):
        value = json.loads(value or "[]")
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 500:
        raise ValueError("Invalid catalog list")
    return value


def _record(row):
    """Use the identical allowlist for publication and for untrusted incoming JSON."""
    data = {k: row[k] for k in TEXT if isinstance(row.get(k), str)}
    for k in IDS:
        if type(row.get(k)) is int and 0 < row[k] < 2**63:
            data[k] = row[k]
    for k in ART:
        if value := _public(row.get(k)):
            data[k] = value
    if "store_features" in data:
        from catalog.store_extras import decode
        data["store_features"] = json.dumps(decode(data["store_features"]), sort_keys=True)
    data["genres"] = [g for g in _list(row.get("genres")) if isinstance(g, str) and len(g) <= 128]
    data["screenshots"] = [v for v in _list(row.get("screenshots")) if _public(v)]
    if _public(row.get("trailer_url")) and row.get("trailer_source") in ("steam", "gog", "youtube"):
        data.update(trailer_url=row["trailer_url"], trailer_source=row["trailer_source"])
    gallery = []
    for item in _list(row.get("media_gallery")):
        if (isinstance(item, dict) and item.get("type") in ("video", "image")
                and _public(item.get("url")) and item.get("source") in ("steam", "igdb", "youtube", "gog")):
            gallery.append(dict(type=item["type"], url=item["url"], source=item["source"],
                                thumbnail_url=_public(item.get("thumbnail_url")),
                                label=item["label"][:150] if isinstance(item.get("label"), str) else ""))
    data["media_gallery"] = gallery
    data["fetched_at"] = datetime.strptime(row["fetched_at"], "%Y-%m-%d %H:%M:%S").isoformat(" ")
    if not data.get("title", "").strip():
        raise ValueError("Missing game title")
    return data


def _urls(data):
    urls = {data.get(k) for k in (*ART, "trailer_url")}
    urls.update(data["screenshots"])
    for item in data["media_gallery"]:
        urls.update((item["url"], item["thumbnail_url"]))
    return urls - {None}


def _rows(game_id=None, missing=False):
    sql = """SELECT g.id AS gid, g.category, g.folder_name, c.platform_type, m.*, s.fingerprint,
                    p.record_key, p.description AS ref_description, p.screenshots AS ref_screenshots,
                    p.media_gallery AS ref_media_gallery
             FROM active_games g LEFT JOIN categories c ON c.folder_name=g.category
             LEFT JOIN metadata m ON m.game_id=g.id
             LEFT JOIN shared_record_state s ON s.game_id=g.id
             LEFT JOIN shared_payloads p ON p.game_id=g.id
             WHERE g.file_type!='local' AND COALESCE(g.missing_from_nas,0)=0
               AND COALESCE(c.blacklisted,0)=0 AND COALESCE(m.user_edited,0)=0
               AND COALESCE(m.trailer_manual_override,0)=0"""
    if game_id is not None:
        sql += " AND g.id=?"
    if missing:
        sql += " AND m.title IS NULL"
    with db.get_connection() as conn:
        return [dict(r) for r in conn.execute(sql, (game_id,) if game_id is not None else ())]


def _key(row):
    # Database IDs and absolute mount points differ from machine to machine.
    identity = [row["category"] or "", row["folder_name"], row["platform_type"] or "pc"]
    return _hash(json.dumps(identity))


def _read(path, key):
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > LIMIT:
        raise ValueError("Invalid shared game file")
    with path.open("rb") as f:
        raw = json.loads(f.read(LIMIT + 1))
    if not isinstance(raw, dict) or raw.get("version") != 1 or raw.get("key") != key:
        raise ValueError("Mismatched catalog record")
    record = _record(raw["game"])
    stamps = raw.get("updated", {})
    if isinstance(stamps, dict):
        record["_updated"] = {k: stamp for k, stamp in stamps.items()
                              if isinstance(stamp, str) and len(stamp) == 19
                              and stamp <= record["fetched_at"]}
    return record


@lru_cache(maxsize=96)
def _payload(base, key, fingerprint):
    # An updated fingerprint after sync invalidates the in-memory copy.
    if len(key) != 64 or any(ch not in "0123456789abcdef" for ch in key):
        raise ValueError("Invalid shared key")
    path = _child(_child(_child(Path(base), DIRECTORY), "games"), key + ".json")
    data = _read(path, key)
    if data is None:
        raise FileNotFoundError("Shared record unavailable")
    return data


def with_payload(row, ref):
    """Rehydrate just the open game's large fields, outside any DB transaction."""
    try:
        data = _payload(ref["base"], ref["record_key"], ref["fingerprint"])
        if any(row[k] and data.get(k) != row[k] for k in IDS):
            return row
        result = dict(row)
        for k in PAYLOAD:
            if ref[k]:
                result[k] = json.dumps(data[k]) if k in LISTS else data.get(k)
        return result
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        log.debug("Shared details unavailable", exc_info=True)
        return row


def _save_local(root, row, data, importing, fingerprint, *, linked):
    gid = row["gid"]
    urls = _urls(data)
    with db.get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM settings WHERE key=? AND value=?",
                            (SETTING, str(root.parent))).fetchone():
            return False  # switched libraries while a background sync was running
        current = conn.execute("SELECT * FROM metadata WHERE game_id=?", (gid,)).fetchone()
        if bool(current) != (row["game_id"] is not None) or (current and (
                current["user_edited"] or current["trailer_manual_override"]
                or any(current[k] != row[k] for k in FIELDS))):
            return False  # a local refresh or edit won the race
        if importing:
            values = {k: None if k in PAYLOAD else json.dumps(data[k]) if k in LISTS else data.get(k)
                      for k in FIELDS}
            conn.execute("""INSERT OR IGNORE INTO metadata(game_id) VALUES (?)""", (gid,))
            assignments = ", ".join(f"{k}=:{k}" for k in FIELDS)
            conn.execute(f"UPDATE metadata SET {assignments} WHERE game_id=:gid", dict(values, gid=gid))
        if linked:
            # Preserve any local-only URLs excluded by the public allowlist.
            refs = {k: bool(data.get(k)) and (importing or k not in LISTS or
                    not row.get(k) or _list(row[k]) == data[k]) for k in PAYLOAD}
            for field, shared in refs.items():
                if shared and not importing and row.get(field) is not None:
                    conn.execute(f"UPDATE metadata SET {field}=NULL WHERE game_id=?", (gid,))
            conn.execute("""INSERT OR REPLACE INTO shared_payloads
                            (game_id, record_key, description, screenshots, media_gallery)
                            VALUES (?,?,?,?,?)""", (gid, _key(row), *(refs[k] for k in PAYLOAD)))
        keys = {_hash(u) for u in urls}
        previous = {r[0] for r in conn.execute("SELECT digest FROM shared_media WHERE game_id=?", (gid,))}
        if previous != keys:
            conn.execute("DELETE FROM shared_media WHERE game_id=?", (gid,))
            conn.executemany("INSERT INTO shared_media VALUES (?,?)", ((gid, k) for k in keys))
        conn.execute("INSERT OR REPLACE INTO shared_record_state VALUES (?,?)", (gid, fingerprint))
        if linked:
            conn.execute("INSERT OR REPLACE INTO shared_field_state VALUES (?,?,?)",
                         (gid, _key(row), json.dumps(_hash_fields(data))))
            from db.games import index_description
            index_description(conn, gid, data.get("description"))
        if importing:
            from db.tags import reconcile_tags
            reconcile_tags(conn, gid, data)
    return True


def _fingerprint(path, data):
    stat = path.stat()
    small = {k: v for k, v in data.items() if k not in PAYLOAD and k != "_updated"}
    return _hash(json.dumps([str(path), stat.st_size, stat.st_mtime_ns, small], sort_keys=True))


def _fields(record):
    """Treat each public provider fact independently, including zero scores."""
    from catalog.store_extras import decode
    values = {k: v for k, v in record.items()
              if k in FIELDS and k not in ("fetched_at", "store_features") and v}
    values.update({"store." + k: v for k, v in decode(record.get("store_features")).items()
                   if v or v == 0})
    return values


def _hash_fields(record):
    return {k: _hash(json.dumps(v, sort_keys=True)) for k, v in _fields(record).items()}


def _merge_public(local, remote, baseline, refreshed):
    """Three-way merge. An omitted field means unknown, never a deletion.
    Explicit identity changes replace the record separately after review.
    """
    old = _fields(remote)
    new = _fields(local)
    stamps = remote.get("_updated", {})
    previous = _hash_fields(local)
    chosen, times = {}, {}
    for k in old.keys() | new.keys():
        stamp = stamps.get(k, remote["fetched_at"])
        changed = baseline.get(k) != previous.get(k)
        take = k not in old or (k in new and new[k] != old[k] and changed and (
            local["fetched_at"] > stamp or
            (local["fetched_at"] == stamp and (refreshed or k in baseline))))
        chosen[k] = new[k] if take else old[k]
        times[k] = local["fetched_at"] if take else stamp
    merged = {k:v for k,v in chosen.items() if not k.startswith("store.")}
    facts = {k[6:]:v for k,v in chosen.items() if k.startswith("store.")}
    if facts or "store_features" in local or "store_features" in remote:
        merged["store_features"] = json.dumps(facts, sort_keys=True)
    merged["fetched_at"] = max(local["fetched_at"], remote["fetched_at"])
    return dict(_record(merged), _updated=times)


def _write_public(path, key, data):
    record = dict(data)
    stamps = record.pop("_updated", {})
    encoded = json.dumps(dict(version=1, key=key, game=record, updated=stamps)).encode()
    if len(encoded) > LIMIT:
        raise ValueError("Game data too large")
    with _publish(path) as tmp:
        tmp.write_bytes(encoded)


def _review_key(root, key, local, remote):
    return _hash(json.dumps([str(root), key, local, remote], sort_keys=True))


def resolve_conflict(conflict, choice):
    """Apply exactly the reviewed versions, rejecting concurrent changes."""
    root = location()
    rows = _rows(conflict["gid"])
    if not root or not rows or choice not in ("local", "shared"):
        raise ValueError("This match is no longer available for review.")
    result, _ = _exchange(root, rows[0], verify=True, decision=(conflict["token"], choice))
    if result == "conflicts":
        raise ValueError("The match changed. Sync again to compare the latest versions.")
    return result


def _exchange(root, row, *, refreshed=False, verify=False, reviews=None, decision=None):
    key = _key(row)
    path = _child(_child(root, "games"), key + ".json")
    local = _record(row) if row["title"] and row["fetched_at"] else None
    references = [k for k in PAYLOAD if row["ref_" + k]]
    if not (refreshed or verify) and local and row["fingerprint"] and row["record_key"] == key:
        try:
            if row["fingerprint"] == _fingerprint(path, local):
                return "current", set()
        except FileNotFoundError:
            pass
    with _lock(root, key):
        remote = _read(path, key)
        if local and references:
            if not remote or row["record_key"] != key:
                return "conflicts", set()
        if not local and not remote:
            return "missing", set()
        local_ids = {k for k in IDS if local and local.get(k)}
        remote_ids = {k for k in IDS if remote and remote.get(k)}
        common = local_ids & remote_ids
        conflict = bool(local_ids and remote_ids and (
            not common or any(local[k] != remote[k] for k in common)))
        if decision:
            if not conflict or decision[0] != _review_key(root, key, local, remote):
                return "conflicts", set()
            data = local if decision[1] == "local" else remote
        elif conflict:
            if reviews is not None:
                def summary(record):
                    return record["title"] + " · " + ", ".join(
                        f"{k.split('_')[0].upper()} {record[k]}" for k in IDS if record.get(k))
                reviews.append(dict(gid=row["gid"], folder=row["folder_name"],
                                    local=summary(local), shared=summary(remote),
                                    token=_review_key(root, key, local, remote)))
            return "conflicts", set()
        elif local and remote:
            for field in references:
                local[field] = remote.get(field)
            with db.get_connection() as conn:
                state = conn.execute("SELECT hashes FROM shared_field_state WHERE game_id=? AND record_key=?",
                                     (row["gid"], key)).fetchone()
            data = _merge_public(local, remote, json.loads(state[0]) if state else {}, refreshed)
        else:
            data = local or remote

        def differs(other):
            return not other or data["fetched_at"] != other["fetched_at"] or _fields(data) != _fields(other)

        publishing, importing = differs(remote), differs(local)
        if publishing:
            _write_public(path, key, data)
        fingerprint = _fingerprint(path, data)
    if not _save_local(root, row, data, bool(importing), fingerprint,
                       linked=True):
        return "conflicts", set()
    return ("imported" if importing else "published" if publishing else "current"), _urls(data)


def sync(*, missing=False, seed=False):
    """Runs on a worker. A bad record cannot abort a scan or erase local data."""
    stats = dict(imported=0, published=0, current=0, missing=0, conflicts=0, errors=0, copies=0, reviews=[])
    root = location()
    if not root:
        return stats
    urls = set()
    for row in _rows(missing=missing):
        try:
            result, media = _exchange(root, row, verify=seed, reviews=stats["reviews"])
            stats[result] += 1
            if seed:
                urls.update(media)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            stats["errors"] += 1
            log.warning("Skipped shared record for game %s", row["gid"], exc_info=True)
    if not missing:
        for row in _edited_rows():
            try:
                _receive_features(root, row)
            except (OSError, ValueError, TypeError, KeyError):
                stats["errors"] += 1
    if seed or stats["imported"]:
        from launch import protondb
        stats["errors"] += protondb.sync_shared_reports(root)
    if seed:
        from install import redists
        from tracking import tracker_rss
        from library import scan_records
        stats["errors"] += scan_records.seed()
        stats["copies"] = _seed(root, urls)
        stats["errors"] += tracker_rss.sync_shared_feeds()
        stats["errors"] += redists.seed_shared_depots()
    return stats


def try_sync(*, missing=False):
    try:
        return sync(missing=missing)["imported"]
    except Exception:
        log.warning("Shared library unavailable. Check the mount.", exc_info=True)
        return 0


def _edited_rows(game_id=None):
    with db.get_connection() as conn:
        return [dict(r) for r in conn.execute("""SELECT g.category,g.folder_name,c.platform_type,m.*
            FROM active_games g JOIN metadata m ON m.game_id=g.id
            LEFT JOIN categories c ON c.folder_name=g.category
            WHERE (m.user_edited OR m.trailer_manual_override) AND g.file_type!='local'
            AND NOT g.missing_from_nas AND NOT COALESCE(c.blacklisted,0)
            AND (? IS NULL OR g.id=?)""", (game_id,game_id))]


def publish_provider_values(game_id, provider):
    """A local override is never a public value, even if its URL is on an allowed host."""
    try:
        root = location()
        if not root:
            return
        from catalog.store_extras import decode
        for row in _edited_rows(game_id):
            ids = {k:v for k in IDS if (v := provider.get(k))}
            if not ids or any(row[k] != v for k,v in ids.items()):
                continue
            key = _key(row)
            path = _child(_child(root, "games"), key + ".json")
            with _lock(root, key):
                prior = _read(path, key) or {}
                if any(prior.get(k) and prior[k] != v for k,v in ids.items()):
                    continue
                # Do not use the local record as a base, even for an empty catalog.
                values = {**prior, **{k:v for k,v in provider.items() if v and k in FIELDS}}
                if not values.get("title"):
                    continue
                values["store_features"] = json.dumps({**decode(prior.get("store_features")),
                                                       **decode(provider.get("store_features"))})
                values["fetched_at"] = row["fetched_at"]
                data = _record(values)
                if prior:
                    data = _merge_public(data, prior, {}, True)
                _write_public(path, key, data)
    except Exception:
        log.warning("Could not share automatic details for %s", game_id, exc_info=True)


def _receive_features(root, row):
    # These are public store-only fields, independent of any local manual pins.
    key = _key(row)
    remote = _read(_child(_child(root, "games"), key + ".json"), key)
    if not remote:
        return
    pairs = [(row[k],remote[k]) for k in IDS if row[k] and remote.get(k)]
    if not pairs or any(a != b for a,b in pairs):
        return
    if remote["fetched_at"] >= (row["fetched_at"] or ""):
        db.fill_metadata_gaps(row["game_id"], {"store_features": remote.get("store_features")},
                              expected_revision=row["revision"], app_id=row["steam_app_id"])


def publish(game_id):
    try:
        root = location()
        if root:
            for row in _rows(game_id):
                _exchange(root, row, refreshed=True)
    except Exception:
        log.warning("Could not share updated game %s", game_id, exc_info=True)


@contextmanager
def lookup_turn(game_id):
    """Check again after waiting for a peer fetching the same missing game."""
    with ExitStack() as stack:
        hit = False
        try:
            root = location()
            if root:
                rows = _rows(game_id)
                if rows:
                    row = rows[0]
                    stack.enter_context(_lock(root, "q" + _key(row)))
                    current = _rows(game_id)
                    hit = not current or bool(current[0]["title"]) or _exchange(root, current[0])[0] == "imported"
        except (OSError, ValueError) as exc:
            raise OSError("Shared lookup unavailable. Check the mount.") from exc
        yield hit


def _asset(root, section, url):
    ext = Path(urlsplit(url).path).suffix.lower()
    if section == "frames":
        ext = ".jpg"
    elif section == "videos":
        if ext not in (".mp4", ".webm"):
            raise ValueError("Only direct trailer files can be cached")
    elif ext not in (".png", ".jpg", ".jpeg", ".webp", ".avif", ".gif"):
        ext = ".img"
    return _child(_child(root, section), _hash(url) + ext)


def _eligible(url):
    if not _public(url):
        return None
    with db.get_connection() as conn:
        row = conn.execute("""SELECT value FROM settings WHERE key=? AND value!='' AND EXISTS (
            SELECT 1 FROM shared_media s JOIN metadata m ON s.game_id=m.game_id
            WHERE digest=? AND COALESCE(user_edited,0)=0 AND COALESCE(trailer_manual_override,0)=0
        )""", (SETTING, _hash(url))).fetchone()
    if row:
        root = _child(Path(row[0]), DIRECTORY)
        if root.is_absolute() and root.is_dir():
            return root
        raise OSError("Shared media folder unavailable.")
    return None


def _ready(path):
    return path.is_file() and path.stat().st_size > 0


def cached(url, section="images"):
    try:
        root = _eligible(url)
        if root:
            path = _asset(root, section, url)
            if _ready(path):
                return str(path)
    except (OSError, ValueError):
        pass
    return None


def steam_capsule(url):
    """Only Steam-hosted public images can be shared before a game is matched."""
    if not _public(url):
        return None
    host = urlsplit(url).hostname
    domains = ("steamstatic.com", "steamcontent.com", "steampowered.com", "steamcdn-a.akamaihd.net")
    return url if any(host == d or host.endswith("." + d) for d in domains) else None


def materialize(url, section, writer, *, search_art=False):
    """Return a shared path or None for local-only media. Never duplicate a failed download."""
    try:
        if search_art:
            if section != "images" or not steam_capsule(url):
                raise ValueError("Invalid Steam search image")
            root = location()
        else:
            root = _eligible(url)
        if root:
            target = _asset(root, section, url)
            if not _ready(target):
                with _lock(root, _hash(url)):
                    if not _ready(target):
                        with _publish(target) as tmp:
                            writer(tmp)
            return str(target)
    except (OSError, ValueError) as exc:
        raise OSError("Shared media unavailable.") from exc
    return None


def _seed(root, urls):
    """Reuse existing VaultPlay downloads, never uploads or arbitrary art_cache paths."""
    from catalog import metadata
    from media import trailer_frames
    count = 0
    for url in urls:
        for section, src in (("images", metadata._cache_path_for_url(url)),
                             ("frames", trailer_frames.cached_path(url))):
            try:
                if src.is_symlink() or not _ready(src):
                    continue
                target = _asset(root, section, url)
                with _lock(root, _hash(url)):
                    if not _ready(target):
                        with _publish(target) as tmp:
                            shutil.copyfile(src, tmp)
                        count += 1
            except OSError:
                log.warning("Could not seed shared %s", section, exc_info=True)
    return count


def direct_video(url):
    return bool(_public(url) and urlsplit(url).path.lower().endswith((".mp4", ".webm")))


def playback_url(url):
    """Worker-only. Keep adaptive manifests, third-party players and expiring links streaming."""
    if not direct_video(url):
        return url
    import requests

    def download(path):
        limit = 512 * 1024 * 1024
        with requests.get(url, stream=True, timeout=15, allow_redirects=False) as response:
            if response.status_code != 200 or not response.headers.get("Content-Type", "").startswith("video/"):
                raise ValueError("Not a direct video")
            size = int(response.headers.get("Content-Length") or 0)
            if size > limit:
                raise ValueError("Trailer too large for the shared cache")
            with path.open("wb") as out:
                for chunk in response.iter_content(256 * 1024):
                    if out.tell() + len(chunk) > limit:
                        raise ValueError("Trailer too large for the shared cache")
                    out.write(chunk)
                if size and out.tell() != size:
                    raise ValueError("Incomplete trailer")

    if db.get_setting("shared_library_videos", "false") == "true":
        try:
            return materialize(url, "videos", download) or url
        except OSError:
            return url
    return cached(url, "videos") or url


def free_local_copies():
    """Explicit cleanup of identical, generated image files. Never traverse the share."""
    import filecmp
    from catalog import metadata
    from media import trailer_frames
    root = location()
    if not root:
        raise ValueError("Connect the shared library first.")
    with db.get_connection() as conn:
        icons = {row[0] for row in conn.execute("SELECT launch_icon FROM installs WHERE launch_icon IS NOT NULL")}
    removed = size = 0
    urls = set()
    for row in _rows():
        if row["title"] and row["fetched_at"]:
            data = _record(row)
            if row["record_key"] == _key(row):
                data = _payload(str(root.parent), row["record_key"], row["fingerprint"])
            urls.update(_urls(data))
    for url in urls:
        for section, src in (("images", metadata._cache_path_for_url(url)),
                             ("frames", trailer_frames.cached_path(url))):
            if (str(src) in icons or src.is_symlink() or src.parent.is_symlink() or not _ready(src)
                    or src.resolve().is_relative_to(root.resolve())):
                continue
            target = _asset(root, section, url)
            if _ready(target) and filecmp.cmp(src, target, shallow=False):
                length = src.stat().st_size
                src.unlink()
                size += length
                removed += 1
                if section == "images":
                    with db.get_connection() as conn:
                        conn.execute("DELETE FROM art_cache WHERE url=? AND local_path=?", (url, str(src)))
    return removed, size
