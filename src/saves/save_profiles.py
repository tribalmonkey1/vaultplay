"""An installed game's save link selects one independent, versioned backup.

Switching leaves every directory in place. Names and notes travel with the backup,
outside all playable data. The active link and default preference belong to this
PC. The shared metadata catalog never reads or writes save files.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import re
import shutil
import tempfile
import uuid

import db
from launch import playtime
from saves import save_history
from saves import save_layout

ROOT = ".vaultplay-profiles"
ORIGINAL = "original"


def catalog_dir(original):
    original = Path(original)
    return original.parent / ROOT / original.name


def _split(path):
    path = Path(path)
    if path.parent.parent.name == ROOT:
        if not re.fullmatch("[0-9a-f]{32}", path.name):
            raise ValueError("Invalid save profile folder.")
        return path.parents[2] / path.parent.name, path.name
    return path, ORIGINAL


def _check_root(original):
    root = catalog_dir(original)
    if (not original.is_absolute() or original.name in ("", ".", "..", ROOT, ".vaultplay-history")
            or ".." in original.parts or original.is_symlink() or root.parent.is_symlink()
            or root.is_symlink() or (root / "index.json").is_symlink()):
        raise ValueError("Unsafe save profile location.")
    return root


def _read(original):
    root = _check_root(original)
    index = root / "index.json"
    if not index.exists():
        return {ORIGINAL: dict(name="Original save", notes="", created="")}
    data = json.loads(index.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not data:
        raise ValueError("Invalid save profile index.")
    for key, item in data.items():
        if (key != ORIGINAL and not re.fullmatch("[0-9a-f]{32}", key)
                or not isinstance(item, dict) or not isinstance(item.get("name"), str)
                or not isinstance(item.get("notes"), str)
                or not isinstance(item.get("protected", False), bool)):
            raise ValueError("Invalid save profile entry.")
    return data


def _folder(original, key):
    path = original if key == ORIGINAL else catalog_dir(original) / key
    if path.is_symlink() or not path.is_dir():
        raise ValueError(f"Profile folder missing or unexpectedly linked: {path}")
    return path


def selected_backup(game_id, original):
    """Resolve an active non-default profile on restore, including after a folder rename."""
    if not game_id:
        return original
    stored = db.get_save_paths(game_id)["save_path"]
    if not stored:
        return original
    _, key = _split(stored)
    if key == ORIGINAL:
        return original
    if key not in _read(original):
        raise ValueError("Active save profile unavailable. Check the backup drive and profile index.")
    return _folder(original, key)


def _state(game_id):
    paths = db.get_save_paths(game_id)
    if not paths["save_path"] or not paths["save_source_path"]:
        raise ValueError("Back up and link this game's save folder first.")
    original, active = _split(paths["save_path"])
    source = Path(paths["save_source_path"])
    data = _read(original)
    if active not in data:
        raise ValueError("The active profile is missing from the index.")
    return original, active, source, data


def profiles(game_id):
    original, active, _, data = _state(game_id)
    default = _usable_default(game_id, original, data)
    result = []
    for key, item in data.items():
        path = original if key == ORIGINAL else catalog_dir(original) / key
        manual = item.get("protected", False)
        automatic = bool(default and key != default)
        result.append(dict(id=key, name=item["name"], notes=item["notes"], created=item.get("created", ""),
                           path=path, active=key == active, protected=manual or automatic,
                           manual=manual, automatic=automatic, default=key == default,
                           available=not path.is_symlink() and path.is_dir()))
    return result


def active_name(game_id, *, include_protection=False):
    original, key, _, data = _state(game_id)
    if key == ORIGINAL and not (catalog_dir(original) / "index.json").exists():
        return ""
    prefix = "Protected · " if include_protection and data[key].get("protected") else ""
    return prefix + data[key]["name"]


def default_profile(game_id):
    state = db.get_game_state(game_id)
    return state["default_save_profile"] if state else None


def _usable_default(game_id, original, data):
    """A missing or manually locked default must not lock out the other characters."""
    key = default_profile(game_id)
    if key in data and not data[key].get("protected"):
        try:
            _folder(original, key)
            return key
        except ValueError:
            pass
    return None


def _require_writable(data, key, *, game_id=None, original=None):
    if key not in data:
        raise ValueError("Unknown save profile.")
    if data[key].get("protected"):
        raise ValueError(f"“{data[key]['name']}” is protected. Open Save profiles to duplicate it "
                         "or remove protection before making changes.")
    if game_id:
        default = _usable_default(game_id, original, data)
        if default and key != default:
            raise ValueError("This profile is protected by your default. Change the default or "
                             "choose “Ask which profile to use” in Save profiles first.")


def check_writable(path, game_id=None):
    """Guard older import/repair paths that only have a backup directory."""
    if managed(path):
        original, key = _split(path)
        _require_writable(_read(original), key, game_id=game_id, original=original)


def playable(row):
    return row["available"] and not row["protected"]


def launch_choices(game_id):
    """Return the profile list and automatic selection. An empty list skips the picker."""
    if not managed(db.get_save_paths(game_id)["save_path"]):
        return [], None
    rows = profiles(game_id)
    choices = {row["id"] for row in rows if playable(row)}
    if not choices:
        raise ValueError("No playable save profiles. Open Save profiles to duplicate a protected "
                         "character, start fresh or check the backup drive.")
    if len(rows) == 1:
        return rows, rows[0]["id"]
    return rows, next((row["id"] for row in rows if row["default"]), None)


def _check_stopped(game_id):
    game = db.get_game(game_id)
    if not game:
        raise ValueError("This game is no longer in the library.")
    if playtime.running_game_pids([game["exe_path"]]):
        raise ValueError("Close the game before switching or restoring save profiles.")


@contextmanager
def _locked(game_id):
    original, _, _, _ = _state(game_id)
    root = _check_root(original)
    if not original.parent.is_dir():
        raise ValueError("The save drive is unavailable.")
    root.mkdir(parents=True, exist_ok=True)
    # Serialize changes across VaultPlay instances without holding a DB transaction during copying.
    lock = root / ".lock"
    if lock.is_symlink():
        raise ValueError("Unsafe profile lock.")
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = _state(game_id)
        if current[0] != original:
            raise ValueError("The save location changed. Reopen profiles.")
        yield current


def _persist(original, data):
    save_layout.write_atomic(catalog_dir(original) / "index.json", json.dumps(data, indent=2))


def set_default(game_id, key):
    with _locked(game_id) as (original, active, source, data):
        if key is not None:
            _require_writable(data, key)
            target = _folder(original, key)
            if active != key:
                current = _folder(original, active)
                _check_stopped(game_id)
                _validate_link(source, current)
                save_history.snapshot(current)
                _select(game_id, source, current, target, default=key)
                return
        db.set_default_save_profile(game_id, key)


def set_protected(game_id, key, enabled):
    """Protection travels with the backup. A playable copy always starts unlocked."""
    with _locked(game_id) as (original, _, _, data):
        if key not in data:
            raise ValueError("Unknown save profile.")
        _check_stopped(game_id)
        if enabled:
            save_history.snapshot(_folder(original, key))
        data[key]["protected"] = bool(enabled)
        _persist(original, data)
        if enabled and default_profile(game_id) == key:
            db.set_default_save_profile(game_id, None)


def _write(original, data, key, name, notes):
    name = name.strip()
    if not name or len(name) > 80 or any(c in name for c in "\r\n\0"):
        raise ValueError("Enter a profile name of 1 to 80 characters.")
    if any(row["name"].casefold() == name.casefold() for k, row in data.items() if k != key):
        raise ValueError("A profile already uses this name.")
    data[key].update(name=name, notes=notes.strip())
    _persist(original, data)


def edit(game_id, key, name, notes):
    with _locked(game_id) as (original, _, _, data):
        if key not in data:
            raise ValueError("Unknown save profile.")
        _write(original, data, key, name, notes)


def delete(game_id, key, *, expected_name, expected_path):
    """Remove the confirmed inactive profile and its own dated snapshots."""
    with _locked(game_id) as (original, active, source, data):
        _require_writable(data, key, game_id=game_id, original=original)
        if key == active or key == default_profile(game_id) or len(data) == 1:
            raise ValueError("Switch profiles and clear the default before deleting this save.")
        target = _folder(original, key)
        if target != Path(expected_path) or data[key]["name"] != expected_name:
            raise ValueError("The profile changed. Review it before deleting.")
        _check_stopped(game_id)
        _validate_link(source, _folder(original, active))
        with save_history._guard:
            live, history = save_history._paths(target)
            if history.exists() and not history.is_dir():
                raise ValueError("Unexpected profile history location.")
            # Stage on the same filesystem. Keep the files recoverable until
            # the new index has been published, even if writing it fails.
            staged = []
            try:
                for path in (live, history):
                    if path == live or path.exists():
                        moved = path.rename(path.with_name(".deleting-" + uuid.uuid4().hex))
                        staged.append((path, moved))
                del data[key]
                _persist(original, data)
            except Exception:
                for path, moved in reversed(staged):
                    moved.rename(path)
                raise
            for _, moved in staged:
                try:
                    shutil.rmtree(moved)
                except OSError as exc:
                    raise OSError(f"Profile removed. Some files remain at {moved}.") from exc


def _validate_link(source, current):
    if not source.is_absolute() or not source.is_symlink() or source.resolve() != current.resolve():
        raise ValueError("The save link has changed. Check Save Files → Restore from Backup before switching.")


def _select(game_id, source, current, other, *, default=None):
    """Publish the prepared link atomically. Keep a second link ready for rollback."""
    _check_stopped(game_id)
    _validate_link(source, current)
    with save_layout.staged_link(source, other, True) as incoming, \
            save_layout.staged_link(source, current, True) as rollback:
        _validate_link(source, current)
        incoming.replace(source)
        try:
            db.set_save_paths(game_id, save_path=str(other), default_profile=default)
        except Exception:
            rollback.replace(source)
            raise


def switch(game_id, key):
    with _locked(game_id) as (original, active, source, data):
        _require_writable(data, key, game_id=game_id, original=original)
        if key == active:
            return
        current, other = _folder(original, active), _folder(original, key)
        _check_stopped(game_id)
        _validate_link(source, current)
        save_history.snapshot(current)
        _select(game_id, source, current, other)


def create(game_id, name, notes="", *, copy_from=None):
    """Create a blank profile or a verified copy. Keep a configured default linked."""
    with _locked(game_id) as (original, active, source, data):
        current = _folder(original, active)
        _check_stopped(game_id)
        _validate_link(source, current)
        if copy_from is not None and copy_from not in data:
            raise ValueError("Unknown source profile.")
        key = uuid.uuid4().hex
        root = catalog_dir(original)
        other = root / key
        save_history.snapshot(current)
        with tempfile.TemporaryDirectory(dir=root) as temp:
            folder = Path(temp) / "data"
            if copy_from is None:
                folder.mkdir()
            else:
                save_history.verified_copy(_folder(original, copy_from), folder)
            folder.rename(other)
        data[key] = dict(created=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        try:
            _write(original, data, key, name, notes)
        except Exception:
            # Only this call's unlinked, unpublished copy can be discarded.
            shutil.rmtree(other)
            raise
        # A failed activation leaves a named profile that can be selected again.
        if not _usable_default(game_id, original, data):
            _select(game_id, source, current, other)
        return key


def restore_version(game_id, key, version):
    with _locked(game_id) as (original, active, source, data):
        _require_writable(data, key, game_id=game_id, original=original)
        _check_stopped(game_id)
        if key == active:
            _validate_link(source, _folder(original, active))
        return save_history.restore(_folder(original, key), version)


def managed(path):
    if not path:
        return False
    original, key = _split(path)
    return key != ORIGINAL or (catalog_dir(original) / "index.json").exists()


def relink(game_id, expected_source, expected_backup):
    """Keep unrecognized progress separate, even if a game recreated its save directory."""
    from saves import save_restore
    with _locked(game_id) as (original, active, source, _):
        _check_stopped(game_id)
        current = _folder(original, active)
        if source != Path(expected_source) or current != Path(expected_backup):
            raise ValueError("The profile changed. Reopen the Save Files menu.")
        if not source.is_absolute() or original.parent.parts[-2:] != ("PC", "Saves"):
            raise ValueError("Check the game and backup locations before relinking.")
        result = save_restore.restore_main(current, source, original.parents[2], original.name)
        if not result["ok"]:
            raise OSError(result["error"])
        return result["moved_aside"]


def check_launch(game_id, expected=None):
    """Prevent an interrupted switch or unavailable drive from silently changing characters."""
    if not managed(db.get_save_paths(game_id)["save_path"]):
        if expected is not None:
            raise ValueError("The selected save profile is no longer available.")
        return
    original, active, source, data = _state(game_id)
    if expected is not None and active != expected:
        raise ValueError("The active save profile changed. Choose your character again.")
    _require_writable(data, active, game_id=game_id, original=original)
    _validate_link(source, _folder(original, active))
