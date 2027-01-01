"""Explicit shared-to-local transfer. Read the mounted catalog before changing the active mode."""
import json
import shutil

import db
from storage import network_cache
from storage import shared_library as catalog


def _references(conn):
    return [dict(row) for row in conn.execute("""
        SELECT p.*, m.steam_app_id, m.sgdb_id, m.igdb_id, m.gog_product_id, s.fingerprint
        FROM shared_payloads p JOIN metadata m ON m.game_id=p.game_id
        JOIN shared_record_state s ON s.game_id=p.game_id ORDER BY p.game_id
    """)]


def _copy_media(root, urls):
    from catalog import metadata
    from media import trailer_frames
    images = []
    existing = {section: {f.name for f in catalog._child(root, section).iterdir()}
                for section in ("images", "frames")}
    for url in urls:
        for section, local in (("images", metadata._cache_path_for_url),
                               ("frames", trailer_frames.cached_path)):
            if not existing[section]:
                continue
            src = catalog._asset(root, section, url)
            if src.name not in existing[section] or not catalog._ready(src):
                continue
            target = local(url)
            if target.is_symlink() or target.resolve().is_relative_to(root.resolve()):
                raise ValueError("Choose a separate local cache folder before switching.")
            if not catalog._ready(target):
                target.parent.mkdir(parents=True, exist_ok=True)
                with catalog._publish(target) as temp:
                    shutil.copyfile(src, temp)
            if section == "images":
                images.append((url, str(target)))
    return images


def _queries(root):
    from launch import protondb
    from install import redists
    from tracking import tracker_rss
    apps = {g["steam_app_id"] for g in db.get_games_for_protondb()}
    reports, depots, feeds = [], {}, []
    for app in network_cache.existing(root, "protondb", apps):
        record = network_cache.read("protondb", app)
        data = record.data and protondb._validated_report(record.data)
        if data:
            reports.append((record.stamp, json.dumps(data["sample_rows"]), app))
    for app in network_cache.existing(root, "dependencies", apps):
        verbs = redists._shared_depots(network_cache.read("dependencies", app))
        if verbs is not None:
            depots[str(app)] = verbs
    for url in db.rss_last_attempts():
        record = network_cache.read("feeds", url)
        if record.fresh() and record.data.get("success") == record.stamp:
            rows = tracker_rss._decode_shared(record.data.get("entries"))
            feeds.append((url, record.stamp, record.stamp, record.data.get("updated"), json.dumps(rows)))
    if depots:
        redists._store_updates(depots)
    return reports, feeds


def restore(root):
    with db.get_connection() as conn:
        refs = _references(conn)
    # Read directly, bypassing the session cache. An incomplete transfer leaves
    # sharing enabled and all network files untouched.
    updates, urls = [], set()
    for ref in refs:
        key = ref["record_key"]
        if len(key) != 64 or any(ch not in "0123456789abcdef" for ch in key):
            raise ValueError("Invalid game reference. Sync the shared database first.")
        data = catalog._read(catalog._child(catalog._child(root, "games"), key + ".json"), key)
        if data is None or any(ref[k] and data.get(k) != ref[k] for k in catalog.IDS):
            if not any(ref[k] for k in catalog.PAYLOAD):
                continue
            raise ValueError("A shared game is missing or has changed identity. Sync and retry.")
        urls.update(catalog._urls(data))
        fields = {k: json.dumps(data[k]) if k in catalog.LISTS else data.get(k)
                  for k in catalog.PAYLOAD if ref[k]}
        if fields:
            updates.append((ref["game_id"], fields))
    images = _copy_media(root, urls)
    reports, feeds = _queries(root)
    if catalog.location() != root:
        raise ValueError("The shared library changed. Try again.")
    with db.get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if refs != _references(conn) or not conn.execute(
                "UPDATE settings SET value='' WHERE key=? AND value=?",
                (catalog.SETTING, str(root.parent))).rowcount:
            raise ValueError("The library changed during the transfer. Try again.")
        for gid, fields in updates:
            sets = ", ".join(f"{k}=?" for k in fields)
            conn.execute(f"UPDATE metadata SET {sets} WHERE game_id=?", (*fields.values(), gid))
        conn.executemany("INSERT OR REPLACE INTO art_cache(url,local_path) VALUES(?,?)", images)
        conn.executemany("""
            INSERT INTO compatibility_samples(game_id, steam_app_id, fetched_at, reports)
            SELECT game_id, steam_app_id, datetime(?, 'unixepoch'), ? FROM metadata WHERE steam_app_id=?
            ON CONFLICT(game_id) DO UPDATE SET reports=excluded.reports, fetched_at=excluded.fetched_at,
                steam_app_id=excluded.steam_app_id WHERE excluded.fetched_at>=compatibility_samples.fetched_at
        """, reports)
        conn.executemany("""
            INSERT INTO version_rss_cache(url,attempted_at,last_success_at,updated_at,entries,pending_library)
            VALUES(?,?,?,?,?,1) ON CONFLICT(url) DO UPDATE SET
              pending_library=CASE WHEN attempted_at=excluded.attempted_at THEN pending_library ELSE 1 END,
              attempted_at=excluded.attempted_at, last_success_at=excluded.last_success_at,
              updated_at=excluded.updated_at, entries=excluded.entries
            WHERE excluded.attempted_at>=version_rss_cache.attempted_at
        """, feeds)
        for table in ("shared_payloads", "shared_record_state", "shared_media"):
            conn.execute(f"DELETE FROM {table}")
    return len(refs)
