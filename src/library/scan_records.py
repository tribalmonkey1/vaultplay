"""Mount-independent archive classification. Only filesystem facts cross PCs."""
import json
import logging
from pathlib import Path

import db
from storage import network_cache
from emulation import platforms
from library import scanner


def _inspect(folder, counters):
    platform = counters.get("platform")
    info = scanner.classify_folder(folder, platform, counters.get("rom_exts"))
    arc = info["archive_name"]
    version = scanner.detect_base_version_from(arc, folder.name)
    if arc and platforms.is_pc(platform) and not scanner._version_fields(version):
        version = scanner.detect_base_version_from(
            arc, folder.name, scanner._peek_archive_exes(folder / arc))
    addons = []
    scanner._scan_addons_for_game(folder, None, arc, platforms.is_console(platform), collect=addons)
    for item in addons:
        item["path"] = str(Path(item["path"]).relative_to(folder))
    return dict(info=info, version=version, addons=addons)


def _valid_record(data, folder):
    def valid_name(name):
        return name is None or (isinstance(name, str) and name not in ("", ".", "..")
                                and Path(name).name == name and "\0" not in name)

    def valid_size(size):
        return type(size) is int and 0 <= size < 2**63

    def version(v):
        return all(v[k] is None or isinstance(v[k], (str, int)) for k in ("dotted", "plain", "date"))

    try:
        info = data["info"]
        if (info.get("corrupted") or not valid_name(info["archive_name"])
                or info["file_type"] not in ("loose", "zip", "rar", "7zip")
                or info["install_tag"] not in ("emulator", "installer", "portable", "iso")
                or not valid_size(info["size_bytes"]) or not version(data["version"])):
            return False
        if info["archive_name"]:
            archive = folder / info["archive_name"]
            if archive.is_symlink() or not archive.is_file():
                return False
        for a in data["addons"]:
            rel = Path(a["path"])
            if (not rel.parts or rel.is_absolute() or ".." in rel.parts
                    or not (folder / rel).resolve().is_relative_to(folder.resolve())
                    or not (folder / rel).exists() or not valid_name(a["archive"])
                    or a["kind"] not in ("loose", "zip", "rar", "7zip")
                    or a["role"] not in ("update", "installable_dlc", "bonus", "crackfix")
                    or not valid_size(a["size"]) or not version(a["version"])):
                return False
        return True
    except (KeyError, TypeError, ValueError, AttributeError, OSError, RuntimeError):
        return False


def describe(folder, category, counters, sig, force):
    if not sig or not counters.get("network"):
        return _inspect(folder, counters)
    identity = [category, folder.name, counters["platform"]]
    with network_cache.slot("scans", identity) as record:
        if record and not force and record.data and record.data.get("signature") == sig:
            if _valid_record(record.data, folder):
                return record.data
        facts = _inspect(folder, counters)
        if record and _valid_record(facts, folder):
            if scanner._fp_signature(folder, counters) != sig:
                raise OSError("Folder changed during classification. Retry the scan.")
            record.write(dict(facts, signature=sig))
        return facts


def apply(game_id, folder, facts, signature, platform):
    arc = facts["info"]["archive_name"]
    v = facts["version"]
    db.record_scanned_nas_version(game_id, f"{folder.name}/{arc or ''}", v["dotted"],
                                  v["plain"], v["date"], v.get("dlc_count"))
    keep = set()
    for item in facts["addons"]:
        v = item["version"]
        keep.add(db.upsert_addon(game_id, item["role"], str(folder / item["path"]),
                                 item["archive"], item["kind"], item["size"],
                                 v["dotted"], v["plain"], v["date"]))
    # Timestamps only have one-second resolution, so use actual membership.
    with db.get_connection() as conn:
        rows = conn.execute("SELECT id FROM game_addons WHERE game_id=?", (game_id,)).fetchall()
        conn.executemany("DELETE FROM game_addons WHERE id=?", [(r[0],) for r in rows if r[0] not in keep])

        if signature and not facts["info"].get("corrupted"):
            conn.execute("INSERT OR REPLACE INTO scan_facts VALUES (?,?,?,?)",
                         (game_id, signature, platform, json.dumps(facts)))
        else:
            conn.execute("DELETE FROM scan_facts WHERE game_id=?", (game_id,))


def seed():
    """Connect an already-scanned local library without opening archives again."""
    with db.get_connection() as conn:
        rows = conn.execute("""SELECT g.category,g.folder_name,s.signature,s.platform,s.facts,
                v.result,v.checked_at,v.signature AS verification
            FROM scan_facts s JOIN active_games g ON g.id=s.game_id
            LEFT JOIN archive_checks v ON v.game_id=g.id WHERE g.missing_from_nas=0""").fetchall()
    errors = 0
    for r in rows:
        try:
            data = json.loads(r["facts"])
            key = [r["category"], r["folder_name"]]
            with network_cache.slot("scans", [*key, r["platform"]]) as record:
                if record and not record.data:
                    record.write(dict(data, signature=r["signature"]))
            if r["verification"]:
                with network_cache.slot("integrity", [*key, data["info"]["archive_name"]]) as record:
                    if record and not record.data:
                        record.write(dict(signature=r["verification"], result=r["result"]), r["checked_at"])
        except (OSError, ValueError, TypeError, KeyError):
            logging.getLogger(__name__).warning("Unable to share scan for %s", r["folder_name"])
            errors += 1
    return errors
