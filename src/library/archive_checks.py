"""Explicit, non-extracting integrity tests. Cache only conclusive results."""
from contextlib import nullcontext
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import time
import zipfile
import zlib

import db
from storage import network_cache

GOOD = "Verified"
BAD = "Corrupted"
PART = "Missing archive part"
LOCKED = "Password required"
UNKNOWN = "Verification unavailable"


def volumes(archive):
    """Return ordered volumes and whether there is a gap in the numbering."""
    name = archive.name
    pattern = None
    match = re.fullmatch(r"(.+\.part)\d+\.rar", name, re.I)
    if match:
        pattern = re.escape(match[1]) + r"(\d+)\.rar"
    elif match := re.fullmatch(r"(.+\.7z\.)\d+", name, re.I):
        pattern = re.escape(match[1]) + r"(\d+)"
    elif archive.suffix.lower() == ".rar":
        pattern = re.escape(archive.stem) + r"\.r(\d\d)"
    if not pattern:
        return [archive], False
    pieces = sorted((int(m[1]), p) for p in archive.parent.iterdir()
                    if (m := re.fullmatch(pattern, p.name, re.I)))
    start = 1 if match else 0
    missing = any(num != i for i, (num, _) in enumerate(pieces, start))
    return ([] if match else [archive]) + [p for _, p in pieces], missing


def signature(paths):
    if not paths or any(p.is_symlink() or not p.is_file() for p in paths):
        raise FileNotFoundError("Archive unavailable or linked")
    stats = [(p.name, s.st_size, s.st_mtime_ns) for p in paths for s in (p.stat(),)]
    return hashlib.sha256(json.dumps(stats).encode()).hexdigest()


def test(archive):
    if archive.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(archive) as z:
                if any(f.flag_bits & 1 for f in z.infolist()):
                    return LOCKED
                return BAD if z.testzip() else GOOD
        except (zipfile.BadZipFile, EOFError, zlib.error):
            return BAD
        except (NotImplementedError, RuntimeError):
            return UNKNOWN
    binary = shutil.which("7z") or shutil.which("7zz") or shutil.which("7za")
    if not binary:
        return UNKNOWN + " · install 7-Zip"
    try:
        proc = subprocess.run([binary, "t", "-bd", "-bb0", "--", str(archive)],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=7200)
    except subprocess.TimeoutExpired:
        return UNKNOWN + " · timed out"
    if proc.returncode == 0:
        return GOOD
    msg = (proc.stdout + proc.stderr).decode(errors="replace").lower()
    if "password" in msg or "encrypted" in msg:
        return LOCKED
    if "missing volume" in msg or "cannot find volume" in msg:
        return PART
    if any(s in msg for s in ("crc failed", "data error", "headers error", "unexpected end of archive")):
        return BAD
    return UNKNOWN + f" · 7-Zip exit {proc.returncode}"


def check(game_id, *, run=False, force=False):
    game = db.get_game(game_id)
    if not game or not game["archive_name"]:
        return "No archive"
    name = game["archive_name"]
    if Path(name).name != name or name in (".", ".."):
        return UNKNOWN
    root = Path(game["nas_path"])
    archive = root / name if root.is_dir() else root
    paths, missing = volumes(archive)
    if missing:
        return PART
    sig = signature(paths)
    ident = [game["category"], game["folder_name"], name]
    with db.get_connection() as conn:
        row = conn.execute("SELECT * FROM archive_checks WHERE game_id=?", (game_id,)).fetchone()
    if network_cache.configured():
        lookup = network_cache.slot("integrity", ident) if run else nullcontext(network_cache.read("integrity", ident))
    else:
        lookup = nullcontext(None)
    with lookup as record:
        result, when = None, 0
        if row and row["signature"] == sig:
            result, when = row["result"], row["checked_at"]
        if (record and record.data and record.data.get("signature") == sig
                and record.data.get("result") in (GOOD, BAD) and record.stamp >= when):
            result, when = record.data["result"], record.stamp
        if not run and not result:
            return "Files changed · verify again" if row or (record and record.data) else "Never verified"
        if run and (force or not result):
            result = test(paths[0])
            if result not in (GOOD, BAD):
                return result
            if signature(volumes(archive)[0]) != sig:
                return "Changed during verification · retry"
            when = int(time.time())
            if record:
                record.write(dict(signature=sig, result=result), when)
        if not row or (row["signature"], row["result"], row["checked_at"]) != (sig, result, when):
            with db.get_connection() as conn:
                conn.execute("INSERT OR REPLACE INTO archive_checks VALUES (?,?,?,?)",
                             (game_id, sig, result, when))
        return f"{result} · {datetime.fromtimestamp(when):%Y-%m-%d %H:%M}"
