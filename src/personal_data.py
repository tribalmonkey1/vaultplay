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
back backed-up saves (save_restore — never overwrites). A game whose files
aren't on this PC can't be installed by an import: its install record is
dropped so it shows as not installed (installing it restores its saves).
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
_SKIP_SETTINGS_PREFIX = ("migr_", "update_available_")
_SKIP_SETTINGS = {"update_check_last_at", "version_check_last_run_at",
                  "wishlist_pending_matches", "cache_path"}

_GAME_CORE = ("folder_name", "nas_path", "display_name", "file_type", "archive_name",
              "size_bytes", "install_tag", "category", "first_seen", "update_patch_mode")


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
        from ui.settings_view import SettingsView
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
    Path(path).write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    return summarize(data)


def _export_library(conn, keys: dict) -> dict:
    games = []
    gcols = set(_cols(conn, "games"))
    meta_edit_where = " OR ".join(
        f"{c}=1" for c in ("user_edited", "trailer_manual_override", "nas_version_manual")
        if c in set(_cols(conn, "metadata"))) or "0"
    state = {r["game_id"]: _strip(r, "game_id")
             for r in _rows(conn, "SELECT * FROM game_state")}
    meta = {r["game_id"]: _strip(r, "game_id", "fetched_at")
            for r in _rows(conn, f"SELECT * FROM metadata WHERE {meta_edit_where}")}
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
        collections.append(dict(_strip(c, "id"), games=[
            [*keys[m["game_id"]], m["sort_order"]] for m in members if m["game_id"] in keys]))
    return {
        "games": games,
        "save_extras": extras,
        "categories": [_strip(r, "id") for r in _rows(conn, "SELECT * FROM categories")],
        "tags": [_strip(t, "id") for t in tags],
        "tag_renames": _rows(conn, "SELECT original, canonical FROM tag_renames"),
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
        "installs": [dict(_strip(i, "id", "game_id"), game=keys[i["game_id"]])
                     for i in _rows(conn, "SELECT * FROM installs") if i["game_id"] in keys],
        "emulator_config": (_rows(conn, "SELECT * FROM emulator_config")
                            if _has_table(conn, "emulator_config") else []),
        "addons_installed": [
            {"game": keys[a["game_id"]], "nas_path": a["nas_path"],
             "archive_name": a["archive_name"], "installed_at": a["installed_at"]}
            for a in _rows(conn, "SELECT game_id, nas_path, archive_name, installed_at "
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

def import_data(data: dict, sections=SECTIONS) -> dict:
    """Merge the chosen sections into this PC's database. Returns a report:
    {"sections": [...], "games_added": n, "installs": [game_id, ...] (for
    restore_installs), "restart_needed": bool, "counts": {...}}."""
    sections = [s for s in SECTIONS if s in sections and data.get(s) is not None]
    rep = {"sections": sections, "games_added": 0, "installs": [], "restart_needed": False,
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
        if "library" in sections:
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
        if not g.get("folder_name") or not g.get("nas_path"):
            continue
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

    if lib.get("save_extras"):
        from db.play_state import _ensure_save_extras_table
        _ensure_save_extras_table(conn)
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
    for cat, folder, name in lib.get("game_tags", []):
        gid = ids.get((cat, folder))
        if gid is not None and name in tag_id:
            conn.execute("INSERT OR IGNORE INTO game_tags (game_id, tag_id) VALUES (?, ?)",
                         (gid, tag_id[name]))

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


def _import_installs(conn, ins: dict, ids: dict) -> tuple:
    gids = []
    for i in ins.get("installs", []):
        gid = ids.get(tuple(i["game"]))
        if gid is None:
            continue
        _upsert(conn, "installs", dict(_strip(i, "game"), game_id=gid), ("game_id",))
        gids.append(gid)
    if _has_table(conn, "emulator_config"):
        for e in ins.get("emulator_config", []):
            _upsert(conn, "emulator_config", e, ("platform_type",))
    for a in ins.get("addons_installed", []):
        gid = ids.get(tuple(a["game"]))
        if gid is not None:
            conn.execute("UPDATE game_addons SET installed=1, installed_at=? "
                         "WHERE game_id=? AND nas_path=? AND archive_name IS ?",
                         (a.get("installed_at"), gid, a["nas_path"], a.get("archive_name")))
    return gids, len(gids)


# ── after import: prefixes, launchers, saves ──────────────────────────────────

def _install_row(game_id: int) -> Optional[dict]:
    with db.get_connection() as conn:
        r = conn.execute("SELECT * FROM installs WHERE game_id=?", (game_id,)).fetchone()
    return dict(r) if r else None


def _title(game_id: int) -> str:
    g = db.get_game(game_id)
    if not g:
        return f"game {game_id}"
    return g["title"] or g["display_name"] or g["folder_name"]


def _files_present(row: dict) -> bool:
    exe = (row.get("exe_path") or "").strip()
    if exe:
        return Path(exe).exists()
    p = (row.get("game_path") or row.get("install_path") or "").strip()
    return bool(p) and Path(p).exists()


def restore_installs(game_ids: list, progress: Optional[Callable] = None) -> dict:
    """For each imported install: re-create a missing Wine prefix (drive
    mapping + redistributables), rebuild the launcher, restore saves.

    progress(done, total, text). Returns
      {"prefixes_created": [title], "launchers": [title], "saves": [title],
       "saves_need_confirm": [title], "missing_files": [title], "errors": [str]}
    """
    import installer
    rep = {"prefixes_created": [], "launchers": [], "saves": [], "saves_need_confirm": [],
           "missing_files": [], "errors": []}
    total = len(game_ids)
    for n, gid in enumerate(game_ids):
        row = _install_row(gid)
        if not row:
            continue
        title = _title(gid)
        if progress:
            progress(n, total, title)
        try:
            prefix = (row.get("wine_prefix") or "").strip()
            files_ok = _files_present(row)
            if not files_ok:
                # can't be installed by an import: show it as not installed
                # (installing it later re-uses the prefix and restores saves)
                db.remove_install(gid)
                rep["missing_files"].append(title)
                continue
            if prefix:
                created = _ensure_prefix(gid, row, installer)
                if created:
                    rep["prefixes_created"].append(title)
                desktop = (row.get("desktop_path") or "").strip()
                if created or not desktop or not Path(desktop).exists():
                    r = installer.regenerate_launch(gid, row.get("proton_version") or "")
                    if r.get("success"):
                        rep["launchers"].append(title)
                    elif r.get("error"):
                        rep["errors"].append(f"{title}: {r['error']}")
                _restore_saves(gid, title, rep)
        except Exception as e:
            log.warning("restore_installs: %s failed", title, exc_info=True)
            rep["errors"].append(f"{title}: {e}")
    if progress:
        progress(total, total, "")
    return rep


def _ensure_prefix(gid: int, row: dict, installer) -> bool:
    """Create the prefix if it's gone; True if it was created."""
    prefix_path = Path(row["wine_prefix"]).expanduser()
    pv = (row.get("proton_version") or "") or db.get_setting("default_proton_version", "")
    wine_bin = "wine"
    try:
        import protondb
        vp = protondb.get_version_path(pv) if pv else ""
        wine_bin = installer._resolve_wine_bin(vp) if vp else "wine"
    except Exception:
        log.debug("restore_installs: proton lookup failed", exc_info=True)
    proton = Path(wine_bin).name == "proton"
    reg = prefix_path / "pfx" / "system.reg" if proton else prefix_path / "system.reg"
    if reg.exists() or (prefix_path / "pfx" / "system.reg").exists():
        return False
    if not installer.create_wine_prefix(prefix_path, wine_bin=wine_bin):
        raise RuntimeError("couldn't create the Wine prefix")
    if db.get_setting("wine_drive_mapping", "auto") == "auto":
        try:
            installer.map_all_drives(installer._resolve_actual_prefix(prefix_path, wine_bin))
        except Exception:
            log.debug("restore_installs: drive mapping failed", exc_info=True)
    try:
        redists = json.loads(row.get("redists") or "[]")
    except Exception:
        redists = []
    if redists:
        installer.rerun_redists(gid, redists, force=False)
    return True


def _restore_saves(gid: int, title: str, rep: dict):
    import save_restore
    res = save_restore.auto_restore_after_install(gid)
    st = res.get("status")
    if st == "restored":
        rep["saves"].append(title)
    elif st == "needs_confirm":
        rep["saves_need_confirm"].append(title)
    for e in res.get("errors") or []:
        rep["errors"].append(f"{title}: {e}")
