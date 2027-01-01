"""
personal_data.py — Export / import your own VaultPlay data (Settings → About
→ Your Data).

One JSON file, in sections the user picks:

  library   per-game state (favorite, hidden, completion, playtime, last
            played, sort name, notes, launch options, save links), manual
            metadata edits / chosen trailer / NAS version, categories
            (names, blacklist, order, platform), tags and tag renames,
            collections and their game order
  settings  every setting, API keys included (tell the user: keep the file
            private)
  trackers  version-tracker sites, each game's trackers and the build ↔
            version pairs
  installs  install records and launch setup (prefix, exe, Proton version,
            redists, launch command), emulator setup, which add-ons are
            installed

Art and caches are never exported — they're re-downloaded.

Games are matched by (category, folder_name) — the IDs differ between
machines. A game the file knows but this library doesn't yet is added (the
next scan fills in the rest), so importing works before the first scan too.

Import merges: playtime and last-played keep the larger value, tags and
collection members are added to, everything else takes the file's value.

After an import with installs, restore_installs() (run in the background)
re-creates every Wine prefix that's missing (with its drive mapping and
redistributables), rebuilds the launch command / desktop entry, and puts
back backed-up saves. Replacements are validated first. If setup fails, the
worker can recover the prior installation from the import report. Missing
files on a fresh PC leave that game uninstalled.
"""
from __future__ import annotations

import datetime
import json
import logging
from pathlib import Path
from typing import Callable, Optional

import db

log = logging.getLogger(__name__)

FORMAT = "vaultplay-personal-data"
VERSION = 1
SECTIONS = ("library", "settings", "trackers", "installs")
SECTION_LABELS = {
    "library":  "Library data",
    "settings": "Settings + API keys",
    "trackers": "Version trackers",
    "installs": "Installs and launch setup",
}

# settings that describe this run / this PC's caches, not the user's choices
_SKIP_SETTINGS_PREFIX = ("migr_", "update_available_", "tmp_complete:")
_SKIP_SETTINGS = {"scan_ignored", "update_check_last_at", "version_check_last_run_at",
                  "wishlist_pending_matches", "cache_path", "first_run_complete", "last_scan_time",
                  "last_scan_result", "scan_last_full", "scan_force_full", "shared_library_path",
                  "last_proton_recheck", "notif_version_update_ids"}

_GAME_CORE = ("folder_name", "nas_path", "display_name", "file_type", "archive_name",
              "size_bytes", "install_tag", "category", "first_seen", "update_patch_mode", "removed_at", "proton_excluded")


# ── helpers ────────────────────────────────────────────────────────────────────

def _cols(conn, table: str) -> list:
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def _has_table(conn, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                        (table,)).fetchone() is not None


def _rows(conn, sql: str, args=()) -> list:
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def _game_keys(conn) -> dict:
    """{game_id: [category, folder_name]}"""
    return {r["id"]: [r["category"] or "", r["folder_name"]]
            for r in conn.execute("SELECT id, category, folder_name FROM games")}


def _game_ids(conn) -> dict:
    """{(category, folder_name): game_id}"""
    return {(r["category"] or "", r["folder_name"]): r["id"]
            for r in conn.execute("SELECT id, category, folder_name FROM games")}


def _strip(d: dict, *keys) -> dict:
    return {k: v for k, v in d.items() if k not in keys}


def _upsert(conn, table: str, row: dict, conflict: tuple):
    """INSERT … ON CONFLICT(conflict) DO UPDATE — only columns the table has."""
    have = set(_cols(conn, table))
    row = {k: v for k, v in row.items() if k in have}
    cols = list(row)
    upd = [c for c in cols if c not in conflict]
    sql = (f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})"
           f" ON CONFLICT({', '.join(conflict)}) DO "
           + (f"UPDATE SET {', '.join(f'{c}=excluded.{c}' for c in upd)}" if upd else "NOTHING"))
    conn.execute(sql, [row[c] for c in cols])


def _app_version() -> str:
    try:
        from ui.settings.settings_view import SettingsView
        return SettingsView.APP_VERSION
    except Exception:
        return ""


# ── export ─────────────────────────────────────────────────────────────────────

def export_data(sections=SECTIONS) -> dict:
    sections = [s for s in SECTIONS if s in sections]
    out = {"format": FORMAT, "version": VERSION,
           "exported_at": datetime.datetime.now().isoformat(timespec="seconds"),
           "app_version": _app_version(), "sections": sections}
    with db.get_connection() as conn:
        keys = _game_keys(conn)
        if "library" in sections:
            out["library"] = _export_library(conn, keys)
        if "settings" in sections:
            out["settings"] = {
                r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings")
                if r["key"] not in _SKIP_SETTINGS
                and not r["key"].startswith(_SKIP_SETTINGS_PREFIX)}
        if "trackers" in sections:
            out["trackers"] = _export_trackers(conn, keys)
        if "installs" in sections:
            out["installs"] = _export_installs(conn, keys)
    return out


def write_export(path, sections=SECTIONS) -> dict:
    data = export_data(sections)
    # The settings section may contain credentials. Publish atomically, owner only.
    import tempfile
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stage = Path(stream.name)
    try:
        stage.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
        stage.replace(path)
    finally:
        stage.unlink(missing_ok=True)
    return summarize(data)


def _export_library(conn, keys: dict) -> dict:
    games = []
    gcols = set(_cols(conn, "games"))
    meta_edit_where = " OR ".join(
        f"{c}=1" for c in ("user_edited", "trailer_manual_override", "nas_version_manual")
        if c in set(_cols(conn, "metadata"))) or "0"
    state = {r["game_id"]: _strip(r, "game_id")
             for r in _rows(conn, "SELECT * FROM game_state")}
    meta = {r["game_id"]: _strip(r, "game_id", "fetched_at", "revision")
            for r in _rows(conn, f"SELECT * FROM metadata WHERE {meta_edit_where} OR gog_product_id IS NOT NULL")}
    for g in _rows(conn, "SELECT * FROM games"):
        rec = {"key": keys[g["id"]],
               "game": {c: g.get(c) for c in _GAME_CORE if c in gcols}}
        if g["id"] in state:
            rec["state"] = state[g["id"]]
        if g["id"] in meta:
            rec["metadata"] = meta[g["id"]]
        games.append(rec)

    extras = []
    if _has_table(conn, "game_save_extras"):
        for r in _rows(conn, "SELECT * FROM game_save_extras"):
            if r.get("game_id") in keys:
                extras.append(dict(_strip(r, "game_id", "id"), game=keys[r["game_id"]]))

    tags = _rows(conn, "SELECT id, name, suppressed FROM tags")
    tag_name = {t["id"]: t["name"] for t in tags}
    collections = []
    for c in _rows(conn, "SELECT * FROM collections ORDER BY sort_order, id"):
        members = _rows(conn, "SELECT game_id, sort_order FROM collection_games "
                              "WHERE collection_id=? ORDER BY sort_order", (c["id"],))
        rule = conn.execute("SELECT rules FROM smart_collections WHERE collection_id=?", (c["id"],)).fetchone()
        collections.append(dict(_strip(c, "id"), rules=rule[0] if rule else None, games=[
            [*keys[m["game_id"]], m["sort_order"]] for m in members if m["game_id"] in keys]))
    return {
        "games": games,
        "save_extras": extras,
        "compatibility_tests": [dict(_strip(r, "id", "game_id"), game=keys[r["game_id"]])
                                for r in _rows(conn, "SELECT * FROM compatibility_tests")
                                if r["game_id"] in keys],
        "categories": [_strip(r, "id") for r in _rows(conn, "SELECT * FROM categories")],
        "tags": [_strip(t, "id") for t in tags],
        "tag_renames": _rows(conn, "SELECT original, canonical FROM tag_renames"),
        "tag_sources": [[*keys[r["game_id"]], tag_name[r["tag_id"]],r["personal"],r["sources"]]
                        for r in _rows(conn, "SELECT * FROM game_tags")
                        if r["game_id"] in keys and r["tag_id"] in tag_name],
        "ignored_tags": [[*keys[r["game_id"]], tag_name[r["tag_id"]]]
                         for r in _rows(conn, "SELECT * FROM ignored_tags")
                         if r["game_id"] in keys and r["tag_id"] in tag_name],
        "game_tags": [[*keys[r["game_id"]], tag_name[r["tag_id"]]]
                      for r in _rows(conn, "SELECT game_id, tag_id FROM game_tags")
                      if r["game_id"] in keys and r["tag_id"] in tag_name],
        "collections": collections,
    }


def _export_trackers(conn, keys: dict) -> dict:
    sites = _rows(conn, "SELECT * FROM version_sites")
    site_ref = {s["id"]: [s["label"], s["base_url"]] for s in sites}
    plats = {}
    if _has_table(conn, "version_site_platforms"):
        for r in conn.execute("SELECT site_id, platform FROM version_site_platforms"):
            plats.setdefault(r["site_id"], []).append(r["platform"])
    return {
        "sites": [dict(_strip(s, "id"), platforms=plats.get(s["id"], [])) for s in sites],
        "trackers": [dict(_strip(t, "id", "game_id", "site_id"),
                          game=keys[t["game_id"]], site=site_ref[t["site_id"]])
                     for t in _rows(conn, "SELECT * FROM version_trackers")
                     if t["game_id"] in keys and t["site_id"] in site_ref],
        "equivalences": [dict(_strip(e, "game_id"), game=keys[e["game_id"]])
                         for e in _rows(conn, "SELECT * FROM version_equivalences")
                         if e["game_id"] in keys],
    }


def _export_installs(conn, keys: dict) -> dict:
    return {
        "games": [{"key": keys[g["id"]], "game": {k:g.get(k) for k in _GAME_CORE}}
                  for g in _rows(conn, "SELECT g.* FROM games g JOIN installs i ON i.game_id=g.id")],
        "installs": [dict(_strip(i, "id", "game_id", "profile_token"), game=keys[i["game_id"]])
                     for i in _rows(conn, "SELECT * FROM installs") if i["game_id"] in keys],
        "emulator_config": (_rows(conn, "SELECT * FROM emulator_config")
                            if _has_table(conn, "emulator_config") else []),
        "addons_installed": [
            dict(_strip(a, "id", "game_id"), game=keys[a["game_id"]])
            for a in _rows(conn, "SELECT * "
                                 "FROM game_addons WHERE installed=1")
            if a["game_id"] in keys],
    }


# ── reading a file ─────────────────────────────────────────────────────────────

def read_file(path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ValueError("This isn't a VaultPlay personal data file.")
    if int(data.get("version", 0)) > VERSION:
        raise ValueError("This file was made by a newer VaultPlay — update to import it.")
    return data


def summarize(data: dict) -> dict:
    """Counts per section, for the dialogs."""
    s = {}
    lib = data.get("library")
    if lib:
        s["library"] = {
            "games": sum(1 for g in lib.get("games", []) if g.get("state") or g.get("metadata")),
            "tags": len(lib.get("tags", [])),
            "collections": len(lib.get("collections", [])),
            "categories": len(lib.get("categories", [])),
        }
    if "settings" in data:
        s["settings"] = {"settings": len(data["settings"])}
    tr = data.get("trackers")
    if tr:
        s["trackers"] = {"sites": len(tr.get("sites", [])),
                         "trackers": len(tr.get("trackers", []))}
    ins = data.get("installs")
    if ins:
        s["installs"] = {"installs": len(ins.get("installs", [])),
                         "emulators": sum(1 for e in ins.get("emulator_config", [])
                                          if e.get("emulator_path"))}
    return s


# ── import ─────────────────────────────────────────────────────────────────────

def import_data(data: dict, sections=SECTIONS, *, mappings=()) -> dict:
    """Merge the chosen sections into this PC's database. Returns a report:
    {"sections": [...], "games_added": n, "installs": [game_id, ...] (for
    restore_installs), "restart_needed": bool, "counts": {...}}."""
    sections = [s for s in SECTIONS if s in sections and data.get(s) is not None]
    from storage import import_paths
    original = data
    data, changes, rebuild, relocated = import_paths.plan(data, sections, mappings)
    if changes:
        from storage import dbsafety
        if not dbsafety.backup_now("before_path_import"):
            raise RuntimeError("Unable to make a safety copy of the database before remapping.")
    rep = {"changes": changes, "rebuild": [], "sections": sections, "games_added": 0, "installs": [], "restart_needed": False,
           "counts": {}}
    with db.get_connection() as conn:
        if "settings" in sections:
            n = 0
            for k, v in data["settings"].items():
                if k in _SKIP_SETTINGS or k.startswith(_SKIP_SETTINGS_PREFIX):
                    continue
                if k == "ui_scale":
                    cur = conn.execute("SELECT value FROM settings WHERE key='ui_scale'").fetchone()
                    if str(v) != (cur["value"] if cur else "100"):
                        rep["restart_needed"] = True
                conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                             "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
                n += 1
            rep["counts"]["settings"] = n
        # every section that names games may need them to exist
        rep["games_added"] = _ensure_games(conn, data, sections)
        ids = _game_ids(conn)
        skipped = {}
        rep["previous"] = {}
        if "installs" in sections:
            skipped = _preflight_replacements(conn, data["installs"], ids, rep["previous"])
            # plan() made a private copy. Keep existing save locations together
            # with the install when an imported replacement cannot run.
            for rec in data.get("library", {}).get("games", []):
                if tuple(rec["key"]) in skipped:
                    for field in (*import_paths.SAVE, "launch_options", "default_save_profile"):
                        (rec.get("state") or {}).pop(field, None)
        rep["skipped_installs"] = [f"{key[1]} · {why}" for key, why in skipped.items()]
        for key, new_path in relocated.items():
            if key in ids and key not in skipped:
                conn.execute("UPDATE games SET nas_path=?,missing_from_nas=0 WHERE id=?", (new_path, ids[key]))
        rep["rebuild"] = [ids[key] for key in rebuild if key in ids and key not in skipped]
        if "library" in sections:
            if changes:
                # Drop only a previous copy of this exact link. Preserve unrelated local saves.
                for old, new in zip(original["library"].get("save_extras", []),
                                    data["library"].get("save_extras", [])):
                    if tuple(old["game"]) not in skipped and old["source_path"] != new["source_path"]:
                        conn.execute("""DELETE FROM game_save_extras WHERE game_id=?
                                     AND source_path=? AND canonical_path=?""",
                                     (ids.get(tuple(old["game"])), old["source_path"], old["canonical_path"]))
            if skipped:
                lib = data["library"]
                lib["save_extras"] = [e for e in lib.get("save_extras", []) if tuple(e["game"]) not in skipped]
            rep["counts"]["library"] = _import_library(conn, data["library"], ids)
        if "trackers" in sections:
            rep["counts"]["trackers"] = _import_trackers(conn, data["trackers"], ids)
        if "installs" in sections:
            rep["installs"], rep["counts"]["installs"] = _import_installs(
                conn, data["installs"], ids)
    try:
        from ui import scaling
        scaling.reset_cache()
    except Exception:
        pass
    return rep


def _ensure_games(conn, data: dict, sections) -> int:
    """Add games the file knows and this library doesn't (from the library
    section's records; the next scan updates or prunes them)."""
    lib = data.get("library") if "library" in sections else None
    if not lib and "installs" in sections:
        lib = data.get("installs")
    if not lib:
        return 0
    ids = _game_ids(conn)
    have_cols = set(_cols(conn, "games"))
    cats = {r["folder_name"] for r in conn.execute("SELECT folder_name FROM categories")}
    added = 0
    for rec in lib.get("games", []):
        key = tuple(rec["key"])
        if key in ids:
            continue
        g = {k: v for k, v in (rec.get("game") or {}).items() if k in have_cols}
        folder = g.get("folder_name")
        if not folder or not g.get("nas_path"):
            continue
        if (folder in (".", "..") or Path(folder).name != folder or "\0" in folder
                or key != (g.get("category") or "", folder)):
            raise ValueError("Invalid game folder or identifier in the export.")
        cols = list(g)
        conn.execute(f"INSERT INTO games ({', '.join(cols)}) VALUES "
                     f"({', '.join('?' * len(cols))})", [g[c] for c in cols])
        added += 1
        cat = g.get("category")
        if cat and cat not in cats:
            conn.execute("INSERT OR IGNORE INTO categories (folder_name, display_name) "
                         "VALUES (?, ?)", (cat, cat))
            cats.add(cat)
    return added


def _later(a, b):
    return max(x for x in (a, b) if x) if (a or b) else None


def _import_library(conn, lib: dict, ids: dict) -> int:
    for c in lib.get("categories", []):
        _upsert(conn, "categories", c, ("folder_name",))

    n = 0
    state_cols = set(_cols(conn, "game_state"))
    for rec in lib.get("games", []):
        gid = ids.get(tuple(rec["key"]))
        if gid is None:
            continue
        g = rec.get("game") or {}
        if "proton_excluded" in g:
            conn.execute("UPDATE games SET proton_excluded=? WHERE id=?", (bool(g["proton_excluded"]), gid))
        if g.get("update_patch_mode"):
            conn.execute("UPDATE games SET update_patch_mode=? WHERE id=?",
                         (g["update_patch_mode"], gid))
        st = rec.get("state")
        if st:
            cur = conn.execute("SELECT playtime_minutes, last_played FROM game_state "
                               "WHERE game_id=?", (gid,)).fetchone()
            st = {k: v for k, v in st.items() if k in state_cols}
            if cur:
                st["playtime_minutes"] = max(int(cur["playtime_minutes"] or 0),
                                             int(st.get("playtime_minutes") or 0))
                st["last_played"] = _later(cur["last_played"], st.get("last_played"))
            _upsert(conn, "game_state", dict(st, game_id=gid), ("game_id",))
            n += 1
        md = rec.get("metadata")
        if md:
            _upsert(conn, "metadata", dict(md, game_id=gid), ("game_id",))
            if "description" in md:
                from db.games import index_description
                index_description(conn, gid, md["description"])

    if lib.get("save_extras"):
        have = set(_cols(conn, "game_save_extras"))
        for e in lib["save_extras"]:
            gid = ids.get(tuple(e["game"]))
            if gid is None:
                continue
            row = {k: v for k, v in _strip(e, "game").items() if k in have}
            row["game_id"] = gid
            cols = list(row)
            conn.execute(f"INSERT OR REPLACE INTO game_save_extras ({', '.join(cols)}) "
                         f"VALUES ({', '.join('?' * len(cols))})", [row[c] for c in cols])

    for t in lib.get("tags", []):
        conn.execute("INSERT INTO tags (name, suppressed) VALUES (?, ?) "
                     "ON CONFLICT(name) DO UPDATE SET suppressed=excluded.suppressed",
                     (t["name"], t.get("suppressed", 0)))
    for r in lib.get("tag_renames", []):
        conn.execute("INSERT INTO tag_renames (original, canonical) VALUES (?, ?) "
                     "ON CONFLICT(original) DO UPDATE SET canonical=excluded.canonical",
                     (r["original"], r["canonical"]))
    tag_id = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM tags")}
    sources = {(cat, folder, name):(int(bool(personal)),str(tags)) for cat, folder, name, personal, tags
               in lib.get("tag_sources", [])}
    for cat, folder, name in lib.get("ignored_tags", []):
        gid = ids.get((cat, folder))
        if gid and name in tag_id:
            conn.execute("INSERT OR IGNORE INTO ignored_tags VALUES (?,?)", (gid, tag_id[name]))
    for cat, folder, name in lib.get("game_tags", []):
        gid = ids.get((cat, folder))
        if gid is not None and name in tag_id:
            personal, origin = sources.get((cat, folder, name), (1, ""))
            conn.execute("""INSERT INTO game_tags(game_id,tag_id,personal,sources) VALUES (?,?,?,?)
                            ON CONFLICT(game_id,tag_id) DO UPDATE SET personal=max(personal,excluded.personal)""",
                         (gid, tag_id[name], personal, origin))

    for test in lib.get("compatibility_tests", []):
        gid = ids.get(tuple(test["game"]))
        if gid is None:
            continue
        fields = ("recorded_at", "result", "runner", "hardware", "options", "notes")
        vals = (gid, *(test[k] for k in fields))
        if not conn.execute("""SELECT 1 FROM compatibility_tests WHERE game_id=? AND recorded_at=?
                AND result=? AND runner=? AND hardware=? AND options=? AND notes=?""", vals).fetchone():
            conn.execute("""INSERT INTO compatibility_tests
                (game_id, recorded_at,result,runner,hardware,options,notes) VALUES (?,?,?,?,?,?,?)""", vals)
    for c in lib.get("collections", []):
        row = conn.execute("SELECT id FROM collections WHERE name=?", (c["name"],)).fetchone()
        if row:
            cid = row["id"]
            conn.execute("UPDATE collections SET game_order_locked=? WHERE id=?",
                         (c.get("game_order_locked", 0), cid))
        else:
            cid = conn.execute(
                "INSERT INTO collections (name, sort_order, game_order_locked) VALUES (?, ?, ?)",
                (c["name"], c.get("sort_order", 0), c.get("game_order_locked", 0))).lastrowid
        if c.get("rules"):
            rules = json.loads(c["rules"])
            if not isinstance(rules, dict):
                raise ValueError("Invalid Smart Collection rules")
            _upsert(conn, "smart_collections", {"collection_id": cid, "rules": c["rules"]},
                    ("collection_id",))
        for cat, folder, order in c.get("games", []):
            gid = ids.get((cat, folder))
            if gid is not None:
                conn.execute("INSERT INTO collection_games (collection_id, game_id, sort_order) "
                             "VALUES (?, ?, ?) ON CONFLICT(collection_id, game_id) "
                             "DO UPDATE SET sort_order=excluded.sort_order", (cid, gid, order))
    return n


def _import_trackers(conn, tr: dict, ids: dict) -> int:
    site_id = {}
    for s in tr.get("sites", []):
        row = conn.execute("SELECT id FROM version_sites WHERE label=? AND base_url=?",
                           (s["label"], s["base_url"])).fetchone()
        rec = _strip(s, "platforms")
        if row:
            sid = row["id"]
            have = set(_cols(conn, "version_sites"))
            upd = {k: v for k, v in rec.items() if k in have and k not in ("label", "base_url")}
            if upd:
                conn.execute(f"UPDATE version_sites SET {', '.join(f'{k}=?' for k in upd)} "
                             "WHERE id=?", [*upd.values(), sid])
        else:
            have = set(_cols(conn, "version_sites"))
            rec = {k: v for k, v in rec.items() if k in have}
            cols = list(rec)
            sid = conn.execute(f"INSERT INTO version_sites ({', '.join(cols)}) VALUES "
                               f"({', '.join('?' * len(cols))})",
                               [rec[c] for c in cols]).lastrowid
        site_id[(s["label"], s["base_url"])] = sid
        if _has_table(conn, "version_site_platforms"):
            plats = s.get("platforms") or []
            if plats:
                conn.execute("DELETE FROM version_site_platforms WHERE site_id=?", (sid,))
            for p in plats:
                conn.execute("INSERT OR IGNORE INTO version_site_platforms (site_id, platform) "
                             "VALUES (?, ?)", (sid, p))
    n = 0
    for t in tr.get("trackers", []):
        gid = ids.get(tuple(t["game"]))
        sid = site_id.get(tuple(t["site"]))
        if gid is None or sid is None:
            continue
        _upsert(conn, "version_trackers",
                dict(_strip(t, "game", "site"), game_id=gid, site_id=sid),
                ("game_id", "site_id"))
        n += 1
    for e in tr.get("equivalences", []):
        gid = ids.get(tuple(e["game"]))
        if gid is None:
            continue
        _upsert(conn, "version_equivalences", dict(_strip(e, "game"), game_id=gid),
                ("game_id", "plain_value"))
    return n


def _preflight_replacements(conn, ins, ids, previous):
    """Reject unusable replacements before writing install, add-on or save records."""
    from install import installer
    from launch import protondb
    import shlex
    existing = {r["game_id"]:dict(r) for r in conn.execute("SELECT * FROM installs")}
    setting = conn.execute("SELECT value FROM settings WHERE key='wine_prefix_root'").fetchone()
    prefix_root = Path(setting[0]).expanduser() if setting and setting[0] else installer._WINE_PREFIX_ROOT_DEFAULT
    skipped = {}
    for row in ins.get("installs", []):
        key = tuple(row["game"])
        if ids.get(key) not in existing:
            continue
        try:
            exe = row.get("exe_path") or ""
            prefix = row.get("wine_prefix") or ""
            if (not _files_present(row) or (exe and not Path(exe).is_absolute())
                    or (not exe and existing[ids[key]]["exe_path"])):
                raise ValueError(f"Check the game files at {exe or row.get('game_path') or row.get('install_path')}")
            command = row.get("launch_cmd") or ""
            if command and ("\0" in command or not shlex.split(command)):
                raise ValueError("Check the imported launch command.")
            if prefix:
                path = Path(prefix).expanduser()
                if (not path.is_absolute() or ".." in path.parts or path.resolve() == Path("/")
                        or (path.exists() and not path.is_dir()) or (path.is_symlink() and not path.exists())
                        or not exe):
                    raise ValueError(f"Check the executable and Wine prefix at {prefix}")
            elif exe.lower().endswith(".exe"):
                name = installer.make_prefix_name(key[1]) or f"game_{ids[key]}"
                target = prefix_root / name
                if target.exists() or target.is_symlink():
                    raise ValueError(f"Select a prefix manually at {target}")
            version = row.get("proton_version")
            if version and version != "system-wine":
                folder = protondb.get_version_path(version)
                if not folder or not protondb.runner_executable(Path(folder)):
                    raise ValueError(f"Install the saved runner {version} and retry.")
        except (OSError, ValueError, RuntimeError) as exc:
            skipped[key] = str(exc)
            continue
        gid = ids[key]
        if _files_present(existing[gid]):
            state = conn.execute("""SELECT save_path, save_source_path, launch_options, default_save_profile
                                    FROM game_state WHERE game_id=?""", (gid,)).fetchone()
            previous[gid] = dict(
                install=existing[gid], expected=exe,
                state=tuple(state) if state else (None,) * 4,
                extras=_rows(conn, "SELECT * FROM game_save_extras WHERE game_id=?", (gid,)),
                addons=[tuple(r) for r in conn.execute(
                    "SELECT id, installed, installed_at FROM game_addons WHERE game_id=?", (gid,))])
    if skipped:
        for part in ("installs", "addons_installed"):
            ins[part] = [r for r in ins.get(part, []) if tuple(r["game"]) not in skipped]
    return skipped


def _import_installs(conn, ins: dict, ids: dict) -> tuple:
    gids = []
    for i in ins.get("installs", []):
        gid = ids.get(tuple(i["game"]))
        if gid is None:
            continue
        _upsert(conn, "installs", dict(_strip(i, "game", "id", "game_id", "profile_token"), game_id=gid), ("game_id",))
        gids.append(gid)
    if _has_table(conn, "emulator_config"):
        for e in ins.get("emulator_config", []):
            _upsert(conn, "emulator_config", e, ("platform_type",))
    for a in ins.get("addons_installed", []):
        gid = ids.get(tuple(a["game"]))
        if gid is not None:
            if a.get("addon_type") and not conn.execute(
                    "SELECT 1 FROM game_addons WHERE game_id=? AND nas_path=? AND archive_name IS ?",
                    (gid, a["nas_path"], a.get("archive_name"))).fetchone():
                _upsert(conn, "game_addons", dict(_strip(a, "game", "id"), game_id=gid),
                        ("game_id", "nas_path", "archive_name"))
            conn.execute("UPDATE game_addons SET installed=1, installed_at=? "
                         "WHERE game_id=? AND nas_path=? AND archive_name IS ?",
                         (a.get("installed_at"), gid, a["nas_path"], a.get("archive_name")))
    return gids, len(gids)


# ── after import: prefixes, launchers, saves ──────────────────────────────────

def _install_row(game_id: int) -> Optional[dict]:
    with db.get_connection() as conn:
        r = conn.execute("SELECT * FROM installs WHERE game_id=?", (game_id,)).fetchone()
    return dict(r) if r else None


def _files_present(row: dict) -> bool:
    exe = (row.get("exe_path") or "").strip()
    if exe:
        return Path(exe).is_file()
    p = (row.get("game_path") or row.get("install_path") or "").strip()
    return bool(p) and Path(p).exists()


def _recover_install(gid, prior):
    """Undo this game's setup records if the mount or runner failed after preflight."""
    with db.get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute("SELECT id,exe_path FROM installs WHERE game_id=?", (gid,)).fetchone()
        if not current or current["id"] != prior["install"]["id"] or (current["exe_path"] or "") != prior["expected"]:
            return False  # Installation changed during setup.
        _upsert(conn, "installs", prior["install"], ("game_id",))
        conn.execute("UPDATE game_state SET save_path=?,save_source_path=?,launch_options=?,"
                     "default_save_profile=? WHERE game_id=?", (*prior["state"], gid))
        conn.execute("DELETE FROM game_save_extras WHERE game_id=?", (gid,))
        conn.executemany("INSERT INTO game_save_extras(game_id,source_path,canonical_path) VALUES(?,?,?)",
                         [(gid, r["source_path"], r["canonical_path"]) for r in prior["extras"]])
        conn.execute("UPDATE game_addons SET installed=0,installed_at=NULL WHERE game_id=?", (gid,))
        conn.executemany("UPDATE game_addons SET installed=?,installed_at=? WHERE id=? AND game_id=?",
                         [(flag, stamp, aid, gid) for aid,flag,stamp in prior["addons"]])
        return True


def restore_installs(game_ids: list, progress: Optional[Callable] = None, *,
                     mappings=(), rebuild=(), previous=None) -> dict:
    """For each imported install: re-create a missing Wine prefix (drive
    mapping + redistributables), rebuild the launcher, restore saves.

    progress(done, total, text). Returns
      {"prefixes_created": [title], "launchers": [title], "saves": [title],
       "saves_need_confirm": [title], "missing_files": [title], "errors": [str]}
    """
    from install import installer
    rep = {"prefixes_created": [], "launchers": [], "saves": [], "saves_need_confirm": [],
           "missing_files": [], "errors": []}
    total = len(game_ids)
    for n, gid in enumerate(game_ids):
        row = _install_row(gid)
        game = db.get_game(gid)
        if not row or not game:
            # A removed game keeps its records for undo, without rebuilding
            # launchers or changing its files.
            continue
        title = game["title"] or game["display_name"] or game["folder_name"]
        if progress:
            progress(n, total, title)
        prior = (previous or {}).get(gid)
        try:
            remapped = gid in rebuild or bool(row.get("profile_token"))
            previous_desktop = row.get("desktop_path")
            prefix = (row.get("wine_prefix") or "").strip()
            files_ok = _files_present(row)
            if not files_ok:
                if prior:
                    raise FileNotFoundError("Game files went missing during setup.")
                # can't be installed by an import: show it as not installed
                # (installing it later re-uses the prefix and restores saves)
                db.remove_install(gid)
                rep["missing_files"].append(title)
                continue
            if not prefix and Path(row.get("exe_path") or "").suffix.lower() == ".exe":
                from emulation import platforms
                if platforms.is_pc(game["platform_type"]) and game["install_tag"] != "emulator":
                    # Old exports may contain only the Windows executable.
                    name = installer.make_prefix_name(game["folder_name"]) or f"game_{gid}"
                    target = installer._wine_prefix_root() / name
                    if target.exists() or target.is_symlink():
                        raise ValueError(f"Select a prefix manually. The proposed location already exists at {target}")
                    row["wine_prefix"] = prefix = str(target)
                    db.update_install_fields(gid, wine_prefix=prefix)
            if prefix:
                warnings = []
                created = _ensure_prefix(gid, row, installer, warnings)
                rep["errors"].extend(f"{title}: {warning}" for warning in warnings)
                if created:
                    rep["prefixes_created"].append(title)
                desktop = (row.get("desktop_path") or "").strip()
                if mappings:
                    from storage import import_paths
                    try:
                        import_paths.repair_prefix(prefix, mappings)
                    except (ValueError, OSError) as exc:
                        rep["errors"].append(f"{title}: {exc}")
                if remapped or created or not desktop or not Path(desktop).is_file() or not row.get("launch_cmd"):
                    kw = {"ignore_shortcuts": True} if remapped else {}
                    r = installer.regenerate_launch(gid, row.get("proton_version") or "", **kw)
                    if r.get("desktop_error"):
                        raise OSError(r["desktop_error"])
                    elif r.get("success"):
                        rep["launchers"].append(title)
                        if remapped and mappings:
                            try:
                                import_paths.repair_launcher(previous_desktop, db.get_game(gid)["desktop_path"], mappings)
                            except (ValueError, OSError) as exc:
                                rep["errors"].append(f"{title}: {exc}")
                    else:
                        raise ValueError(r.get("error") or "Could not build the launcher.")
                prior = None  # Never revert an install after save relinking has started.
                _restore_saves(gid, title, rep, mappings)
            elif remapped:
                # Console launches are generated from the ROM and emulator fields.
                from emulation import platforms
                import shlex
                if platforms.is_pc(game["platform_type"]):
                    exe = Path(row.get("exe_path") or "")
                    if not exe.is_absolute() or not exe.is_file():
                        raise ValueError("Select the executable to rebuild the launcher.")
                    cwd = row.get("launch_cwd") or str(exe.parent)
                    command = shlex.quote(str(exe))
                    desktop = installer.create_direct_desktop(title, command, cwd, row.get("launch_icon") or "", game_id=gid)
                    db.update_install_fields(gid, desktop_path=desktop, launch_cmd=command, launch_cwd=cwd)
                    rep["launchers"].append(title)
                    prior = None
                    if mappings:
                        from storage import import_paths
                        import_paths.repair_launcher(previous_desktop, desktop, mappings)
        except Exception as e:
            log.warning("restore_installs: %s failed: %s", title, e,
                        exc_info=not isinstance(e, (OSError, ValueError, RuntimeError)))
            if prior and _recover_install(gid, prior):
                rep["errors"].append(f"{title} · Kept previous installation. {e}")
                continue
            rep["errors"].append(f"{title}: {e}")
    if progress:
        progress(total, total, "")
    return rep


def _ensure_prefix(gid: int, row: dict, installer, warnings) -> bool:
    """Create the prefix if it's gone; True if it was created."""
    prefix_path = Path(row["wine_prefix"]).expanduser()
    if not prefix_path.is_absolute() or prefix_path.resolve() == Path("/") or ".." in prefix_path.parts:
        raise ValueError("Check the saved Wine prefix path.")
    if str(prefix_path) != row["wine_prefix"]:
        row["wine_prefix"] = str(prefix_path)
        db.update_install_fields(gid, wine_prefix=str(prefix_path))
    existing = any((prefix_path / path).is_file() for path in ("system.reg", "pfx/system.reg"))
    pv = row.get("proton_version") or ""
    if not pv and not existing:
        pv = db.get_setting("default_proton_version", "")
    wine_bin = "wine"
    if pv and pv != "system-wine":
        from launch import protondb
        vp = protondb.get_version_path(pv)
        if vp and protondb.runner_executable(Path(vp)):
            wine_bin = installer._resolve_wine_bin(vp)
        elif row.get("proton_version"):
            raise RuntimeError(f"Install the saved runner {pv} and retry the import.")
    if existing:
        return False
    if not installer.create_wine_prefix(prefix_path, wine_bin=wine_bin):
        raise RuntimeError("couldn't create the Wine prefix")
    if not row.get("proton_version") and wine_bin != "wine":
        # Keep redists and the regenerated desktop on the same runner that
        # initialized the new prefix.
        row["proton_version"] = pv
        db.update_install_fields(gid, proton_version=pv)
    if db.get_setting("wine_drive_mapping", "auto") == "auto":
        try:
            installer.map_all_drives(installer._resolve_actual_prefix(prefix_path, wine_bin))
        except Exception as exc:
            warnings.append(f"Drive mapping failed: {exc}")
    try:
        redists = json.loads(row.get("redists") or "[]")
    except Exception:
        redists = []
    if redists:
        result = installer.rerun_redists(gid, redists, force=False)
        if result.get("error"):
            warnings.append(result["error"])
        if result.get("failed"):
            warnings.append("Dependencies failed: " + ", ".join(result["failed"]))
    return True


def _restore_saves(gid: int, title: str, rep: dict, mappings=()):
    from saves import save_restore
    # Older backups can have a recorded prefix link but no portable manifest.
    # Only reuse a source inside this exact prefix and the known backup tree.
    from saves import save_layout, save_profiles
    game = db.get_game(gid)
    paths = db.get_save_paths(gid)
    if game and paths["save_path"] and paths["save_source_path"] and game["wine_prefix"]:
        folder = game["folder_name"]
        root = save_restore._save_root_path()
        source = Path(paths["save_source_path"])
        prefix = Path(game["wine_prefix"])
        drive = (prefix / "pfx" if (prefix / "pfx/drive_c").exists() else prefix) / "drive_c"
        if (db.get_setting("save_backup_enabled", "false") == "true"
                and Path(folder).name == folder and folder not in (".", "..")
                and not save_restore.manifest_path(root, folder).exists()
                and source.is_relative_to(drive) and source.parent.resolve().is_relative_to(drive.resolve())
                and ".." not in source.parts and drive.is_dir()):
            canonical = save_profiles.selected_backup(gid, save_layout.main_dir(root, folder))
            if canonical.is_dir() and canonical.resolve() == Path(paths["save_path"]).resolve():
                save_restore.write_manifest(root, folder, source)
    res = save_restore.auto_restore_after_install(gid, mappings=mappings)
    st = res.get("status")
    if st == "restored":
        rep["saves"].append(title)
    elif st in ("needs_confirm", "needs_placement"):
        rep["saves_need_confirm"].append(title)
    elif paths["save_path"] and st in ("none", "disabled", "no_prefix"):
        from saves import save_backup
        if save_backup.diagnose_source_path(paths["save_source_path"], paths["save_path"]) != "ok":
            rep["saves_need_confirm"].append(title)
    for e in res.get("errors") or []:
        rep["errors"].append(f"{title}: {e}")
