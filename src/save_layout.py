"""
save_layout.py - where PC save backups live inside the Save Backup location.

    <Save Backup location>/
        PC/
            Saves/<game>/            the saves themselves
            _extras/PC/<game>/...    achievements / stats / leaderboards
            _manifests/PC/<game>.json
            _replaced/PC/<game>/<time>/
        Switch/nand                  (console saves - see console_saves.py)

Everything that belongs to PC saves sits under PC/, so console backups next to
it are not mixed in with PC bookkeeping folders.

Older installs had Saves directly in PC/<game> and _extras, _manifests and
_replaced at the top level. migrate() moves them once, re-points the links
inside the Wine prefixes and updates the database. It is safe to re-run.
"""
import logging
import os
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

LEGACY_TOP = ("_extras", "_manifests", "_replaced")
SETTING = "save_layout_migrated_root"


def pc_root(root) -> Path:
    return Path(root) / "PC"


def saves_root(root) -> Path:
    return pc_root(root) / "Saves"


def main_dir(root, game: str) -> Path:
    return saves_root(root) / game


def extras_dir(root, game: str) -> Path:
    return pc_root(root) / "_extras" / "PC" / game


def replaced_dir(root, game: str) -> Path:
    return pc_root(root) / "_replaced" / "PC" / game


def manifests_dir(root) -> Path:
    return pc_root(root) / "_manifests" / "PC"


def remap(path, root) -> Optional[str]:
    """Old-layout path -> new-layout path, or None if it isn't an old path."""
    if not path:
        return None
    for r in {str(root), os.path.realpath(str(root))}:
        try:
            parts = Path(path).relative_to(r).parts
        except ValueError:
            continue
        if not parts:
            return None
        base = Path(r)
        if parts[0] in LEGACY_TOP:
            return str(base / "PC" / Path(*parts))
        if parts[0] == "PC" and len(parts) >= 2:
            if parts[1] == "Saves" or parts[1] in LEGACY_TOP:
                return None
            return str(base / "PC" / "Saves" / Path(*parts[1:]))
    return None


def _relink(source, old, new, errors) -> None:
    """Point the link at `source` (inside a Wine prefix) at `new`."""
    if not source:
        return
    s = Path(source)
    if not s.is_symlink():
        return        # missing / plain: the normal repair flow handles it
    cur = os.readlink(s)
    if os.path.normpath(cur) == os.path.normpath(new):
        return
    if os.path.normpath(cur) != os.path.normpath(old or "") and remap(cur, _ROOT[0]) != new:
        errors.append(f"{s} points somewhere else ({cur}); left alone")
        return
    tmp = s.with_name(s.name + ".vp-tmp")
    try:
        if os.path.lexists(tmp):
            os.unlink(tmp)
        os.symlink(new, tmp)
        os.replace(tmp, s)
    except OSError as e:
        errors.append(f"could not re-point {s}: {e}")


_ROOT = [""]


def migrate(root, db) -> dict:
    """One-time move to the layout above. {"moved", "repointed", "errors", "skipped"}"""
    res = {"moved": [], "repointed": 0, "errors": [], "skipped": False}
    root = Path(os.path.expanduser(str(root)))
    _ROOT[0] = str(root)
    if not root.is_dir() or db.get_setting(SETTING, "") == str(root):
        res["skipped"] = True
        return res

    pc, saves = root / "PC", root / "PC" / "Saves"
    tmp = root / "PC.vaultplay-migrating"
    try:
        if tmp.exists():                                   # resume after a crash
            if saves.exists():
                res["errors"].append(f"{tmp} and {saves} both exist; nothing moved")
                return res
            pc.mkdir(exist_ok=True)
            os.rename(tmp, saves)
            res["moved"].append("PC/<games> -> PC/Saves")
        elif pc.is_dir() and not saves.exists():
            os.rename(pc, tmp)
            pc.mkdir()
            os.rename(tmp, saves)
            res["moved"].append("PC/<games> -> PC/Saves")
        for name in LEGACY_TOP:
            src, dst = root / name, pc / name
            if not os.path.lexists(src):
                continue
            if os.path.lexists(dst):
                res["errors"].append(f"{dst} already exists; {src} left where it is")
                continue
            pc.mkdir(exist_ok=True)
            os.rename(src, dst)
            res["moved"].append(f"{name} -> PC/{name}")
    except OSError as e:
        res["errors"].append(f"could not move folders: {e}")
        return res

    try:
        games = list(db.get_all_games())
    except Exception as e:
        res["errors"].append(f"could not read the game list: {e}")
        return res

    for g in games:
        gid = g["id"]
        try:
            paths = db.get_save_paths(gid) or {}
            sp, ss = paths.get("save_path"), paths.get("save_source_path")
            new = remap(sp, root)
            if new and os.path.lexists(new):
                _relink(ss, sp, new, res["errors"])
                db.set_save_paths(gid, save_path=new, save_source_path=ss)
                res["repointed"] += 1
            elif new:
                res["errors"].append(f"{new} not found; database left unchanged")
            for e in db.get_save_extra_paths(gid) or []:
                c = e.get("canonical_path")
                n = remap(c, root)
                if n and os.path.lexists(n):
                    _relink(e.get("source_path"), c, n, res["errors"])
                    db.add_save_extra_path(gid, e.get("source_path"), n)
                    res["repointed"] += 1
                elif n:
                    res["errors"].append(f"{n} not found; database left unchanged")
        except Exception as e:
            res["errors"].append(f"game {gid}: {e}")

    if not res["errors"]:
        db.set_setting(SETTING, str(root))
    return res


def run_startup_migration() -> str:
    """Called once at app start. Returns a short message ('' if nothing to say)."""
    import db
    root = db.get_setting("save_backup_root",
                          str(Path.home() / "Documents" / "Game Saves"))
    res = migrate(root, db)
    if res["skipped"]:
        return ""
    for e in res["errors"]:
        log.warning("[SAVE LAYOUT] %s", e)
    if res["moved"] or res["repointed"]:
        log.info("[SAVE LAYOUT] moved %s; re-pointed %d record(s)",
                 res["moved"], res["repointed"])
    if res["errors"]:
        return ("Save backup folders: some could not be reorganised "
                "(see log). Nothing was lost.")
    if res["moved"]:
        return "✓ Save backups reorganised: all PC backups are now under PC/"
    return ""
