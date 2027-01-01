"""Local, reversible library operations and install recovery."""
from collections import defaultdict
import os
from pathlib import Path

import db
from catalog import gamematch


def remove(ids, *, missing_only=False):
    # Recheck the flag in the write itself in case a scan found the game
    # while a confirmation dialog was open.
    query = "UPDATE games SET removed_at=CURRENT_TIMESTAMP WHERE id=? AND removed_at IS NULL"
    if missing_only:
        query += " AND missing_from_nas=1"
    with db.get_connection() as conn:
        return conn.executemany(query, [(gid,) for gid in ids]).rowcount


def removed():
    with db.get_connection() as conn:
        return conn.execute("""SELECT g.id, COALESCE(m.title,g.display_name,g.folder_name) AS title,
            g.category, g.nas_path, datetime(g.removed_at,'localtime') AS removed
            FROM games g LEFT JOIN metadata m ON m.game_id=g.id WHERE removed_at IS NOT NULL
            ORDER BY g.removed_at DESC""").fetchall()


def undo(ids, *, purge=False):
    with db.get_connection() as conn:
        action = "DELETE FROM games" if purge else "UPDATE games SET removed_at=NULL"
        conn.executemany(action + " WHERE id=? AND removed_at IS NOT NULL", [(gid,) for gid in ids])


def duplicates():
    """Explain candidate groups. Title/size similarity never establishes byte equality."""
    groups = defaultdict(list)
    with db.get_connection() as conn:
        rows = conn.execute("""SELECT g.id,g.category,g.nas_path,g.size_bytes,g.archive_name,
            COALESCE(c.platform_type,'pc') AS platform, COALESCE(m.title,g.display_name,g.folder_name) AS title,
            m.steam_app_id,m.gog_product_id,m.release_date,
            COALESCE(m.current_version_dotted,m.current_version_plain,m.current_version_date,'') AS version
            FROM active_games g LEFT JOIN metadata m ON m.game_id=g.id
            LEFT JOIN categories c ON c.folder_name=g.category
            WHERE g.missing_from_nas=0 ORDER BY title COLLATE NOCASE""").fetchall()
    for g in rows:
        for label, key in (("Steam", g["steam_app_id"]), ("GOG", g["gog_product_id"]),
                           ("Similar title", gamematch.group_key(g["title"]))):
            if key:
                groups[label, key].append(g)
    result, seen = [], set()
    for (label, key), group in sorted(groups.items(), key=lambda item: item[0][0] == "Similar title"):
        ids = frozenset(g["id"] for g in group)
        if len(ids) < 2 or ids in seen:
            continue
        seen.add(ids)
        reasons = [f"{label} · {key}"]
        for field, description in (("platform", "platforms"), ("version", "versions"),
                                   ("title", "titles / editions"), ("release_date", "release dates"),
                                   ("steam_app_id", "Steam IDs"), ("gog_product_id", "GOG IDs")):
            if len({g[field] for g in group if g[field]}) > 1:
                reasons.append("different " + description)
        if len({(g["archive_name"], g["size_bytes"]) for g in group}) == 1 and group[0]["archive_name"]:
            reasons.append("same archive name and size")
        result.append((" · ".join(reasons), group))
    return result


def related(gid):
    """Four unstarted games that share visible tags, excluding copies of this game."""
    with db.get_connection() as conn:
        rows = conn.execute("""SELECT g.id, COALESCE(m.title,g.display_name,g.folder_name) AS title,
            m.cover_url, group_concat(t.name, ', ') AS matches,
            sum(1.0 / (SELECT count(*) FROM game_tags x WHERE x.tag_id=t.id)) AS score
            FROM game_tags seed JOIN game_tags gt ON gt.tag_id=seed.tag_id
            JOIN tags t ON t.id=gt.tag_id JOIN active_games g ON g.id=gt.game_id
            LEFT JOIN game_state gs ON gs.game_id=g.id LEFT JOIN metadata m ON m.game_id=g.id
            LEFT JOIN categories c ON c.folder_name=g.category
            WHERE seed.game_id=? AND t.suppressed=0 AND COALESCE(gs.is_hidden,0)=0
              AND COALESCE(c.blacklisted,0)=0 AND g.missing_from_nas=0 AND
              (g.id=? OR (COALESCE(gs.playtime_minutes,0)=0 AND
               COALESCE(gs.completion_status,'unplayed') IN ('unplayed','not_started')))
            GROUP BY g.id ORDER BY score DESC,title COLLATE NOCASE""", (gid, gid)).fetchall()
    seen = {gamematch.group_key(g["title"]) for g in rows if g["id"] == gid}
    result = []
    for g in rows:
        key = gamematch.group_key(g["title"])
        if key and key not in seen:
            result.append(g)
            seen.add(key)
            if len(result) == 4:
                break
    return result


def _alive(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def interrupted():
    with db.get_connection() as conn:
        rows = conn.execute("""SELECT j.*,COALESCE(m.title,g.display_name,g.folder_name) AS title
            FROM install_jobs j JOIN active_games g ON g.id=j.game_id
            LEFT JOIN metadata m ON m.game_id=g.id ORDER BY started DESC""").fetchall()
    return [r for r in rows if not _alive(r["pid"])]


def dismiss(gid):
    with db.get_connection() as conn:
        row = conn.execute("SELECT pid FROM install_jobs WHERE game_id=?", (gid,)).fetchone()
        if row and not _alive(row[0]):
            conn.execute("DELETE FROM install_jobs WHERE game_id=? AND pid IS ?", (gid, row[0]))


def tracked_install(run, gid, options, callback):
    """Journal transitions only. Never resume an executable or clean a folder on startup."""
    game = db.get_game(gid)
    if not game:
        return run(gid, options, callback)
    folder = game["folder_name"]
    roots = db.get_install_paths()
    base = options.get("game_path") or (roots[0] if roots else str(Path.home() / "Games"))
    temp = db.get_setting("tmp_path", str(Path.home() / "Games" / ".tmp"))
    with db.get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        old = conn.execute("SELECT pid FROM install_jobs WHERE game_id=?", (gid,)).fetchone()
        if old and _alive(old[0]):
            return {"success": False, "error": "An install is already in progress.", "tmp_path": ""}
        conn.execute("""INSERT OR REPLACE INTO install_jobs(game_id,pid,stage,destination,temp)
            VALUES (?,?,?,?,?)""", (gid, os.getpid(), "Preparing", str(Path(base)/folder), str(Path(temp)/folder)))
    last = None

    def report(stage, pct, message):
        nonlocal last
        if stage != last:
            with db.get_connection() as conn:
                conn.execute("UPDATE install_jobs SET stage=? WHERE game_id=?", (str(stage), gid))
            last = stage
        if callback:
            callback(stage, pct, message)

    try:
        result = run(gid, options, report)
    except BaseException:
        with db.get_connection() as conn:
            conn.execute("UPDATE install_jobs SET pid=NULL WHERE game_id=?", (gid,))
        raise
    with db.get_connection() as conn:
        conn.execute("DELETE FROM install_jobs WHERE game_id=?", (gid,))
    return result
