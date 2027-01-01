"""Dependency hints and storage estimates shared by installer and launch diagnostics."""
from datetime import datetime
from pathlib import Path
import re
import shutil
import tempfile

import db
from install import installer
from install import steamdb
from core.utils import config_dir

GIB = 1024 ** 3


def dependencies(game):
    game = dict(game)
    appid = game.get("steam_app_id")
    if not appid or db.get_setting("auto_detect_redists", "true") != "true":
        return steamdb.BASELINE_REDISTS[:], "baseline"
    result = steamdb.get_redists_for_install(appid, game.get("title") or game.get("display_name") or "")
    return installer.normalize_redists(result["auto"]), result.get("source", "Steam")


def estimate(game, tag, destination, prefix, addon_bytes=0):
    """Budget for the installed game, new prefix, and temporary extraction on each device."""
    groups = {}
    size = max(0, int(game.get("size_bytes") or 0))
    compressed = game.get("file_type") in ("rar", "7zip", "zip")
    payload = size * (2 if compressed else 1)
    prefix = Path(prefix).expanduser()
    tmp = db.get_setting("tmp_path", "") or str(Path.home() / "Games" / ".tmp")

    def reserve(where, amount):
        if not amount:
            return
        path = Path(where).expanduser()
        while not path.exists() and path.parent != path:
            path = path.parent
        device = path.stat().st_dev
        if device not in groups:
            groups[device] = {"paths": [], "need": 0, "free": shutil.disk_usage(path).free}
        row = groups[device]
        row["paths"].append(str(where))
        row["need"] += amount

    reserve(destination if tag == "portable" else prefix, payload + addon_bytes)
    if not prefix.is_dir():
        reserve(prefix, GIB)
    reserve(tmp, (payload if compressed and tag != "portable" else 0) + addon_bytes)
    return list(groups.values())


def space_summary(rows):
    return "\n".join(f"{r['paths'][0]}  ·  ~{r['need']/GIB:.1f} GiB needed  ·  "
                     f"{r['free']/GIB:.1f} GiB free" for r in rows) or "Install size unknown"


# Only keep the library names. Command lines and environments may contain credentials.
_MISSING = re.compile(r"(?i)(?:library\s+|failed to load\s+|error while loading shared libraries:\s*)"
                      r"[\"']?([\w.+-]+\.(?:dll|so(?:\.\d+)*))[\"']?"
                      r".*?(?:not found|cannot open|failed|missing)")


def missing_libraries(lines):
    for line in lines:
        match = _MISSING.search(line)
        if match:
            yield match[1].lower()


def diagnostic(game, findings, source):
    title = game["title"] or game["display_name"] or game["folder_name"]
    summary = f"{title} — {source} — " + ", ".join(sorted(set(findings)))
    root = Path(config_dir()) / "game_logs"
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=root, delete=False,
                                     prefix=f"dependencies-{game['id']}-", suffix=".log") as f:
        f.write(datetime.now().astimezone().isoformat() + "\n" + summary + "\n")
        for field in ("steam_app_id", "proton_version", "exe_path", "wine_prefix"):
            f.write(f"{field} = {dict(game).get(field) or 'unknown'}\n")
    return summary, f.name
