"""Dated, verified snapshots alongside a linked save folder. Never follow save symlinks."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import shutil
import tempfile
from threading import Lock

_guard = Lock()
KEEP = 10


def _paths(folder):
    live = Path(folder)
    if not live.is_absolute() or live.is_symlink() or not live.is_dir() or live == live.parent:
        raise ValueError("Choose an existing, unlinked backup directory.")
    history = live.parent / ".vaultplay-history" / live.name
    if history.is_symlink() or history.parent.is_symlink() or history.parent == live:
        raise ValueError("Unsafe history directory.")
    return live, history


def _inventory(root):
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Invalid snapshot folder.")
    result = {}

    def walk(directory):
        for path in sorted(directory.iterdir()):
            name = path.relative_to(root).as_posix()
            if path.is_symlink():
                raise ValueError(f"Save contains a symbolic link: {name}")
            if path.is_dir():
                result[name] = None
                walk(path)
            elif path.is_file():
                digest = sha256()
                with path.open("rb") as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(block)
                result[name] = [path.stat().st_size, digest.hexdigest()]
            else:
                raise ValueError(f"Unsupported save entry: {name}")
    walk(root)
    return result


def versions(folder):
    _, history = _paths(folder)
    if not history.exists():
        return []
    rows = []
    for item in sorted(history.glob("20*T*Z"), reverse=True):
        try:
            created = datetime.strptime(item.name, "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
            manifest = item / "manifest.json"
            if item.is_symlink() or manifest.is_symlink():
                continue
            data = json.loads(manifest.read_text())
            if data["format"] != 1 or not isinstance(data["files"], dict):
                continue
            rows.append(dict(id=item.name, date=created.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z"),
                             size=sum(v[0] for v in data["files"].values() if v), files=data["files"]))
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            continue
    return rows


def verified_copy(live, destination, expected=None):
    files = _inventory(live) if expected is None else expected
    shutil.copytree(live, destination, symlinks=True)
    if _inventory(destination) != files or _inventory(live) != files:
        raise OSError("Save changed during backup. Try again after the game closes.")


def _snapshot(live, history, *, force=False):
    files = _inventory(live)
    if not force and not any(files.values()):
        return None
    previous = versions(live)
    if not force and previous and previous[0]["files"] == files:
        return None
    history.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    with tempfile.TemporaryDirectory(dir=history) as tmp:
        stage = Path(tmp) / "version"
        verified_copy(live, stage / "data", files)
        (stage / "manifest.json").write_text(json.dumps({"format": 1, "files": files}))
        stage.rename(history / stamp)
    return stamp


def _trim(live, history):
    for old in versions(live)[KEEP:]:
        shutil.rmtree(history / old["id"])


def snapshot(folder):
    with _guard:
        live, history = _paths(folder)
        stamp = _snapshot(live, history)
        if stamp:
            _trim(live, history)
        return stamp


def restore(folder, version):
    """Verify the requested copy and checkpoint current progress before swapping."""
    with _guard:
        live, history = _paths(folder)
        chosen = next((v for v in versions(live) if v["id"] == version), None)
        if not chosen:
            raise ValueError("Save version is no longer available.")
        source = history / version / "data"
        if _inventory(source) != chosen["files"]:
            raise ValueError("Save version failed verification. Current saves are unchanged.")
        with tempfile.TemporaryDirectory(dir=live.parent) as tmp:
            incoming = Path(tmp) / "data"
            shutil.copytree(source, incoming, symlinks=True)
            if _inventory(incoming) != chosen["files"]:
                raise OSError("Could not verify the restored copy.")
            safety = _snapshot(live, history, force=True)
            # Keep the original outside temporary cleanup if even renaming it back fails.
            previous = history / (".rollback-" + safety)
            saved = history / safety / "manifest.json"
            expected = json.loads(saved.read_text())["files"]
            live.rename(previous)
            try:
                if _inventory(previous) != expected:
                    raise OSError("Progress changed while restoring. Close the game and try again.")
                incoming.rename(live)
            except Exception:
                previous.rename(live)
                raise
            shutil.rmtree(previous)
            _trim(live, history)
            return safety
