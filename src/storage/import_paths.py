"""Plan a VaultPlay import using component-aware mappings, without editing the backup."""
import copy
import json
import os
from pathlib import Path

ROOTS = ("nas_path", "install_path", "tmp_path", "wine_prefix_root", "save_backup_root", "wishlist_path")
INSTALL = ("install_path", "wine_prefix", "exe_path", "game_path", "desktop_path", "script_path",
           "launch_cwd", "launch_icon")
SAVE = ("save_path", "save_source_path", "canonical_path", "source_path")


def _root(value):
    p = Path(value).expanduser()
    if (not p.is_absolute() or p == Path(p.anchor) or ".." in p.parts or
            any(ord(c) < 32 for c in str(p))):
        raise ValueError(f"Choose an absolute folder other than the filesystem root. Check {value!r}.")
    return p


def normalize(pairs):
    """Most specific mapping wins. Do not cascade nested or swapped mount points."""
    roots = {}
    for old, new in pairs:
        if not old and not new:
            continue
        if not old or not new:
            raise ValueError("Choose both the old and new location.")
        a, b = _root(old), _root(new)
        if a == b:
            continue
        if not b.is_dir() or b.resolve() == Path("/"):
            raise ValueError(f"Mount or create the destination folder before importing: {b}")
        if a in roots and roots[a] != b:
            raise ValueError(f"Two destinations were selected for {a}.")
        roots[a] = b
    return sorted(roots.items(), key=lambda item: len(item[0].parts), reverse=True)


def mapped(value, roots):
    if not isinstance(value, str) or not value.startswith(("/", "~/")):
        return value
    p = Path(value).expanduser()
    for old, new in roots:
        if p.is_relative_to(old):
            _root(value)
            return str(new / p.relative_to(old))
    return value


def suggestions(data):
    settings = data.get("settings", {})
    values = [settings.get(k) for k in ROOTS]
    values += json.loads(settings.get("install_paths") or "[]")
    values += [c.get("games_path") for c in data.get("library", {}).get("categories", [])]
    for item in data.get("installs", {}).get("installs", []):
        for field in ("install_path", "wine_prefix"):
            if value := item.get(field):
                values.append(str(Path(value).parent))
    values += [str(Path(r["game"]["nas_path"]).parent.parent)
               for r in data.get("library", {}).get("games", []) if r.get("game", {}).get("nas_path")]
    return sorted({str(Path(v).expanduser()) for v in values if v and v.startswith(("/", "~/")) and v != "/"})


def plan(data, sections, pairs):
    roots = normalize(pairs)
    out = copy.deepcopy(data)
    changes, rebuild, relocated = [], set(), {}
    if not roots:
        return out, changes, rebuild, relocated

    def update(row, fields):
        start = len(changes)
        for field in fields:
            old = row.get(field)
            new = mapped(old, roots)
            if new != old:
                row[field] = new
                changes.append((field, old, new))
        return len(changes) != start

    if "settings" in sections:
        settings = out.get("settings", {})
        update(settings, ROOTS)
        update(settings, [k for k in settings if k.startswith("console_install_path.")])
        for key in ("install_paths", "ignored_install_paths", "wine_excluded_mounts"):
            if not settings.get(key):
                continue
            lines = key == "wine_excluded_mounts"
            values = settings[key].splitlines() if lines else json.loads(settings[key])
            if not isinstance(values, list):
                raise ValueError(f"Invalid directory list for {key}")
            for i, value in enumerate(values):
                row = {key: value}
                update(row, [key])
                values[i] = row[key]
            settings[key] = "\n".join(values) if lines else json.dumps(values)

    lib = out.get("library", {}) if "library" in sections else {}
    installs = out.get("installs", {}) if "installs" in sections else {}
    for rec in lib.get("games", []) + installs.get("games", []):
        key = tuple(rec["key"])
        if update(rec.get("game", {}), ["nas_path"]):
            relocated[key] = rec["game"]["nas_path"]
        if update(rec.get("state", {}), SAVE):
            rebuild.add(key)
        md = rec.get("metadata", {})
        update(md, ("cover_url", "hero_url", "logo_url", "trailer_url"))
        if md.get("screenshots"):
            urls = json.loads(md["screenshots"])
            for i, url in enumerate(urls):
                row = {"screenshot":url}
                update(row, ["screenshot"])
                urls[i] = row["screenshot"]
            md["screenshots"] = json.dumps(urls)
    for row in lib.get("categories", []):
        update(row, ["games_path"])
    for row in lib.get("save_extras", []):
        if update(row, SAVE):
            rebuild.add(tuple(row["game"]))
    for row in installs.get("emulator_config", []):
        update(row, ("emulator_path", "pkg_tool_path", "save_path_template"))
    for row in installs.get("addons_installed", []):
        update(row, ["nas_path"])
    targets = {}
    for row in installs.get("installs", []):
        key = tuple(row["game"])
        prefix = row.get("wine_prefix")
        changed = update(row, INSTALL)
        if prefix:
            dest = str(Path(row["wine_prefix"]).expanduser().resolve())
            if targets.setdefault(dest, prefix) != prefix:
                raise ValueError(f"Two different prefixes would use {dest}. Choose separate destinations.")
        if changed or key in rebuild or key in relocated or any(str(a) in (row.get("launch_cmd") or "") for a, _ in roots):
            rebuild.add(key)
            # Commands are regenerated by the installer, never rewritten as shell text.
            row["launch_cmd"] = ""
    return out, changes, rebuild, relocated


def repair_prefix(prefix, pairs):
    """Retarget only known drive letter links within this prefix, including Proton's pfx."""
    from install import installer
    roots = normalize(pairs)
    base = Path(prefix)
    actual = base / "pfx" if (base / "pfx/drive_c").exists() else base
    drives = actual / "dosdevices"
    if not drives.is_dir():
        return
    if not drives.resolve().is_relative_to(base.resolve()) or drives.is_symlink():
        raise ValueError(f"Review linked drive directory: {drives}")
    import tempfile
    for link in drives.iterdir():
        if not link.is_symlink() or len(link.name) != 2 or link.name[1] != ":":
            continue
        value = os.readlink(link)
        new = mapped(value, roots)
        if value == new or new in installer.excluded_mounts():
            continue
        target = Path(new)
        if not target.is_dir():
            raise ValueError(f"Missing drive mapping target: {target}")
        with tempfile.TemporaryDirectory(dir=drives) as tmp:
            replacement = Path(tmp) / "drive"
            replacement.symlink_to(target, target_is_directory=True)
            if link.is_symlink() and os.readlink(link) == value:
                replacement.replace(link)


def repair_launcher(previous, generated, pairs):
    """Update a relocated copy only if it is this game's VaultPlay launcher."""
    from storage import dbsafety
    import tempfile
    import stat
    if not previous or not generated:
        return
    path, fresh = Path(previous), Path(generated)
    if (not path.is_absolute() or path == fresh or path.suffix != ".desktop" or
            path.is_symlink() or not path.is_file() or not fresh.is_file()):
        return
    if not any(path.resolve().is_relative_to(new.resolve()) for _, new in normalize(pairs)):
        return
    original, updated = dbsafety.parse_desktop(path), dbsafety.parse_desktop(fresh)
    if (original.get("X-VaultPlay") != "true" or updated.get("X-VaultPlay") != "true"
            or (original.get("X-VaultPlay-Owner") and
                original["X-VaultPlay-Owner"] != updated.get("X-VaultPlay-Owner"))
            or not updated.get("Name") or original.get("Name") != updated["Name"]):
        return
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        copy = Path(tmp) / "launcher"
        copy.write_bytes(fresh.read_bytes())
        copy.chmod(stat.S_IMODE(path.stat().st_mode) & 0o777)
        if not path.is_symlink() and dbsafety.parse_desktop(path) == original:
            copy.replace(path)
