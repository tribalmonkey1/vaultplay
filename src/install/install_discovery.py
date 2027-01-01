"""Read-only discovery. A match is a suggestion until the Locate dialog confirms it."""
import json
import os
import re
from pathlib import Path
from collections import defaultdict

from install import adopt_install
import db
from storage import dbsafety
from install import installer


def _key(value):
    return "".join(c for c in (value or "").casefold() if c.isalnum())


def _aliases(names):
    words = [re.findall(r"[^\W_]+", name or "") for name in names]
    return {_key("".join(w[0] for w in group)) for group in words if len(group) >= 3}


def _folders(root):
    try:
        return [p for p in Path(root).expanduser().iterdir()
                if not p.name.startswith(".") and p.is_dir()]
    except OSError:
        return []


def _has_game(path):
    # Stop at the first likely executable. Never follow symlinks into Wine drives.
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if not d.startswith(".") and
                   d not in ("dosdevices", "drive_c", "pfx") and not installer.SKIP_EXE_RE.search(d)]
        if any(f.lower().endswith(".exe") and not installer.SKIP_EXE_RE.search(f) for f in files):
            return True
    return False


def ignored_paths():
    try:
        return set(json.loads(db.get_setting("ignored_install_paths", "[]")))
    except (ValueError, TypeError):
        return set()


def discover(manual=None, include_ignored=False):
    games = [dict(g) for g in db.get_games_for_library() if g["platform_type"] == "pc"]
    available = [g for g in games if not g["is_installed"]]
    by_title = defaultdict(list)
    for g in available:
        for name in {_key(g[k]) for k in ("title", "display_name", "folder_name")} - {""}:
            by_title[name].append(g)
    with db.get_connection() as conn:
        known = {Path(row[0]).resolve() for row in conn.execute(
            "SELECT install_path FROM installs UNION SELECT game_path FROM installs") if row[0]}
        appids = dict(conn.execute("SELECT game_id,steam_app_id FROM metadata WHERE steam_app_id IS NOT NULL"))
    roots = db.get_install_paths()
    folders = [Path(manual)] if manual else [p for root in roots if root and Path(root).resolve() != Path("/")
                                             for p in _folders(root)]
    shortcuts = []
    for directory in (installer.APPS_DIR, Path.home() / "Desktop"):
        for file in directory.glob("*.desktop"):
            if not file.is_file():
                continue
            entry = dbsafety.parse_desktop(file)
            info = dbsafety.parse_exec(entry.get("Exec", ""))
            cwd = entry.get("Path", "")
            exe = adopt_install._desktop_exec_exe(info.get("exe", ""), cwd)
            exe = Path(exe).resolve() if exe and Path(exe).is_absolute() else None
            cwd = Path(cwd).resolve() if cwd and Path(cwd).is_absolute() else None
            shortcuts.append((file, _key(entry.get("Name", file.stem)), exe, cwd, info))
            if not manual and entry.get("X-VaultPlay", "").lower() == "true" and exe:
                folder = cwd if cwd and exe.is_relative_to(cwd) else exe.parent
                if not any(folder.is_relative_to(p) for p in folders):
                    folders.append(folder)
    prefix_root = db.get_setting("wine_prefix_root", "") or Path.home() / ".local/share/wineprefixes"
    prefixes = {p.resolve() for root in [prefix_root, *roots]
                for p in _folders(root) if adopt_install.prefix_initialized(p)}
    ignored = ignored_paths() if not include_ignored and not manual else set()
    found = []
    for path in sorted({p.expanduser().resolve() for p in folders}):
        if path in known or str(path) in ignored or not path.is_dir():
            continue
        if not manual and (path in prefixes or path in (Path.home(), Path("/")) or not _has_game(path)):
            continue
        key = _key(path.name)
        matches = by_title[key]
        game = matches[0] if len(matches) == 1 else {}
        names = [path.name, game.get("title"), game.get("display_name")]
        keys = {_key(n) for n in names if n}
        aliases = _aliases(names)
        direct, named = [], []
        for file, name, exe, cwd, info in shortcuts:
            if exe and exe.is_relative_to(path):
                direct.append((file, info))
            elif not exe and (cwd == path or name in keys):
                named.append((file, info))
        candidates = direct or named
        desktop, info = candidates[0] if len(candidates) == 1 else ("", {})
        prefix = adopt_install.normalize_prefix_root(info.get("compat") or info.get("wineprefix"))
        if not adopt_install.prefix_initialized(prefix):
            exact = [p for p in prefixes if _key(p.name) in keys]
            appid = appids.get(game.get("id"))
            steam = Path.home() / ".local/share/Steam/steamapps/compatdata" / str(appid)
            if appid and adopt_install.prefix_initialized(steam):
                exact.append(steam)
            options = exact or [p for p in prefixes if _key(p.name) in aliases]
            prefix = str(options[0]) if len(options) == 1 else ""
        found.append(dict(path=str(path), game_id=game.get("id"), prefix=prefix, desktop=str(desktop)))
    return available, found


def new_local_game(title, folder):
    """Insert only on confirmation. Never replace a same-named NAS entry."""
    with db.get_connection() as conn:
        name = Path(folder).name
        suffix = 1
        while conn.execute("SELECT 1 FROM games WHERE category='Local PC' AND folder_name=?", (name,)).fetchone():
            suffix += 1
            name = f"{Path(folder).name} ({suffix})"
        gid = conn.execute("""INSERT INTO games
            (folder_name, nas_path, display_name, file_type, size_bytes, install_tag, category, last_scanned)
            VALUES (?, ?, ?, 'local', 0, 'portable', 'Local PC', datetime('now'))""",
            (name, folder, title)).lastrowid
        conn.execute("INSERT INTO game_state (game_id) VALUES (?)", (gid,))
        return gid
