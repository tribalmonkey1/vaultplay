"""
console_assist.py - games that must be installed INTO their emulator.

Azahar (3DS .cia) and Vita3K (Vita .vpk) keep installed games in their own folders and
install them from their menus. VaultPlay copies/extracts the file, you install it in the
emulator (File > Install CIA / Install .vpk), and VaultPlay then finds the installed title
and launches that. The title ID is read from the file itself, so "already installed" is
detected exactly and nothing has to be guessed from folder names.
"""
import logging
import os
import struct
import zipfile
from pathlib import Path
from typing import List, Optional

import db
from emulation import emulators

log = logging.getLogger(__name__)

ASSIST_EXTS = {"3ds": (".cia",), "vita": (".vpk",)}


def supports(platform: str) -> bool:
    return platform in ASSIST_EXTS


def is_assist_file(platform: str, path) -> bool:
    return supports(platform) and str(path).lower().endswith(ASSIST_EXTS[platform])


def find_assist_files(platform: str, root) -> List[Path]:
    """Install files in `root` (a file, or a folder searched up to 5 levels deep)."""
    root = Path(root)
    if not supports(platform):
        return []
    if root.is_file():
        return [root] if is_assist_file(platform, root) else []
    out = []
    for dp, dn, files in os.walk(root):
        if len(Path(dp).relative_to(root).parts) > 5:
            dn[:] = []
            continue
        out += [Path(dp) / f for f in sorted(files) if is_assist_file(platform, f)]
    return sorted(out, key=lambda p: (len(p.relative_to(root).parts), str(p).lower()))


# ── reading the title ID out of the file ──────────────────────────────────────

def _align(n: int, a: int = 64) -> int:
    return (n + a - 1) // a * a


_SIG_PAD = {0x10000: 0x200 + 0x3C, 0x10001: 0x100 + 0x3C, 0x10002: 0x3C + 0x40,
            0x10003: 0x200 + 0x3C, 0x10004: 0x100 + 0x3C, 0x10005: 0x3C + 0x40}


def read_cia_title(path) -> Optional[int]:
    """64-bit title ID from a CIA's TMD, or None."""
    try:
        with open(path, "rb") as f:
            head = f.read(0x20)
            hdr_size, _type, _ver, cert, tik, tmd = struct.unpack("<IHHIII", head[:20])
            if hdr_size < 0x20 or hdr_size > 0x4000 or not (0 < tmd < 0x100000):
                return None
            tmd_off = _align(_align(_align(hdr_size) + cert) + tik)
            f.seek(tmd_off)
            blob = f.read(0x400)
        sig = struct.unpack(">I", blob[:4])[0]
        pad = _SIG_PAD.get(sig)
        if pad is None:
            return None
        base = 4 + pad
        return struct.unpack(">Q", blob[base + 0x4C: base + 0x54])[0]
    except (OSError, struct.error):
        return None


def _psf(data: bytes) -> dict:
    """Minimal PARAM.SFO reader: {key: value}."""
    out = {}
    if data[:4] != b"\0PSF":
        return out
    kt, dt, n = struct.unpack("<III", data[8:20])
    for i in range(n):
        ko, fmt, ln, _mx, do = struct.unpack("<HHIII", data[20 + 16 * i: 36 + 16 * i])
        end = data.index(b"\0", kt + ko)
        key = data[kt + ko:end].decode("ascii", "replace")
        raw = data[dt + do: dt + do + ln]
        out[key] = raw.split(b"\0")[0].decode("utf-8", "replace") if fmt in (0x0004, 0x0204) \
            else (struct.unpack("<I", raw[:4])[0] if len(raw) >= 4 else 0)
    return out


def read_vpk_info(path) -> Optional[dict]:
    try:
        with zipfile.ZipFile(path) as z:
            name = next((n for n in z.namelist() if n.lower() == "sce_sys/param.sfo"), None)
            if not name:
                return None
            vals = _psf(z.read(name))
        return {"title_id": vals.get("TITLE_ID", ""), "category": vals.get("CATEGORY", ""),
                "name": vals.get("TITLE", "")}
    except (OSError, zipfile.BadZipFile, ValueError, struct.error):
        return None


# ── where the emulator keeps installed titles ─────────────────────────────────

def _roots(platform: str) -> List[Path]:
    """Candidate data folders, existing ones first. 3DS: Azahar's data dir.
    Vita: the ux0 folder."""
    from emulation import console_saves
    out, seen = [], set()
    for p, why in console_saves.candidates(platform):
        if why == "set by you":
            continue
        p = Path(p).parents[2] if platform == "vita" else Path(p)
        if p not in seen:
            seen.add(p)
            out.append(p)
    return sorted(out, key=lambda p: not p.exists())


def _3ds_title_dirs(high: str, low: str) -> List[Path]:
    hits = []
    for root in _roots("3ds"):
        base = root / "sdmc" / "Nintendo 3DS"
        try:
            for id0 in base.iterdir():
                for id1 in id0.iterdir() if id0.is_dir() else ():
                    d = id1 / "title" / high / low
                    if d.is_dir():
                        hits.append(d)
        except OSError:
            continue
    return hits


def _3ds_launch(tid: int) -> Optional[Path]:
    high, low = f"{tid >> 32:08x}", f"{tid & 0xFFFFFFFF:08x}"
    for d in _3ds_title_dirs(high, low):
        apps = sorted((d / "content").glob("*.app")) if (d / "content").is_dir() else []
        if apps:
            return apps[0]
    return None


def _vita_app(title_id: str) -> Optional[Path]:
    for ux0 in _roots("vita"):
        d = ux0 / "app" / title_id
        if d.is_dir():
            return d
    return None


# ── one install file ──────────────────────────────────────────────────────────

def describe(platform: str, path) -> Optional[dict]:
    """{file, title_id, role: 'game'|'extra', label, target} for one install file."""
    path = Path(path)
    if platform == "3ds":
        tid = read_cia_title(path)
        if tid is None:
            return {"file": path, "title_id": "", "role": "game", "label": path.name, "target": None,
                    "unreadable": True}
        high = tid >> 32
        game = high in (0x00040000, 0x00040010)
        kind = {0x0004000E: "update", 0x0004008C: "DLC"}.get(high, "")
        target = _3ds_launch(tid if game else (0x00040000 << 32 | (tid & 0xFFFFFFFF)))
        if not game:
            tdirs = _3ds_title_dirs(f"{high:08x}", f"{tid & 0xFFFFFFFF:08x}")
            return {"file": path, "title_id": f"{tid:016X}", "role": "extra",
                    "label": f"{path.name} ({kind or 'extra content'})",
                    "target": tdirs[0] if tdirs else None, "launch": target}
        return {"file": path, "title_id": f"{tid:016X}", "role": "game", "label": path.name,
                "target": target}
    if platform == "vita":
        info = read_vpk_info(path)
        if not info or not info["title_id"]:
            return {"file": path, "title_id": "", "role": "game", "label": path.name, "target": None,
                    "unreadable": True}
        app = _vita_app(info["title_id"])
        game = info["category"] in ("gd", "")
        return {"file": path, "title_id": info["title_id"], "role": "game" if game else "extra",
                "label": path.name + ("" if game else " (patch)"), "target": app if game else None,
                "launch": app}
    return None


def prepare(platform: str, dest) -> Optional[dict]:
    """None when the game needs no emulator-side install. Otherwise
    {"platform", "items": [...], "emulator": [argv...], "name"}; items[i]["target"] is set once installed."""
    files = find_assist_files(platform, dest)
    if not files:
        return None
    items = [describe(platform, f) for f in files]
    cfg = db.get_emulator_config(platform) or {}
    name = (emulators.get_entry(platform, cfg.get("emulator_id") or "") or {}).get("name") or "the emulator"
    return {"platform": platform, "items": items, "name": name,
            "emulator": emulators.split_command((cfg.get("emulator_path") or "").strip())}


def refresh(assist: dict) -> dict:
    assist["items"] = [describe(assist["platform"], it["file"]) for it in assist["items"]]
    return assist


def main_item(assist: dict) -> Optional[dict]:
    games = [i for i in assist["items"] if i["role"] == "game"]
    return games[0] if games else None


def complete(game_id: int, assist: dict, dest) -> dict:
    """Record the install once the main title is in the emulator."""
    refresh(assist)
    main = main_item(assist)
    if main is None:
        # The game launches from its own file (launch_file, set when only
        # extras like DLC need the emulator), else from the installed title.
        launch = assist.get("launch_file") or next(
            (i.get("launch") for i in assist["items"] if i.get("launch")), None)
    else:
        launch = main.get("target")
    if not launch:
        what = main["label"] if main else "the game"
        return {"success": False, "install_path": str(dest), "exe_path": "", "warning": "",
                "error": f"{what} isn't installed in {assist['name']} yet."}
    db.record_install(game_id=game_id, install_path=str(dest), wine_prefix="",
                      install_method="emulator", exe_path=str(launch),
                      game_path=str(dest), launcher_type="emulator")
    missing = [i["label"] for i in assist["items"] if i is not main and not i.get("target")
               and i["role"] == "extra" and i.get("title_id")]
    warn = ("Installed. Not found in the emulator yet: " + ", ".join(missing)) if missing else ""
    return {"success": True, "error": None, "install_path": str(dest),
            "exe_path": str(launch), "warning": warn}


# ── launching ─────────────────────────────────────────────────────────────────

def launch_args(platform: str, rom: str, tokens: list) -> Optional[list]:
    """Vita3K starts an installed title by ID (-r); everything else launches the path."""
    if platform != "vita":
        return None
    p = Path(rom)
    if p.parent.name.lower() == "app" and p.parent.parent.name.lower() == "ux0":
        return [t for t in tokens if "{rom}" not in t] + ["-r", p.name]
    return None
