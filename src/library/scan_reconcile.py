"""
scan_reconcile.py — Non-destructive NAS scan wrapper for VaultPlay

A scan never clears the library. After scanner.scan_nas() has upserted every
game it found (keeping user state, keyed on folder_name), this flags games
whose NAS folder no longer exists (games.missing_from_nas) and un-flags ones
that are back. Switching NAS path therefore keeps shared games, adds new ones
and flags the missing ones.

Nothing is flagged when the NAS looks unreachable or the scan reported errors,
and games in blacklisted categories are never touched.
"""

import logging
import re
from collections import defaultdict
from pathlib import Path

import db
from library import scanner

log = logging.getLogger(__name__)


def _scoped_games(games, result):
    """Index the (possibly JSON-roundtripped) scope once per scan."""
    selected = result.get("selection")
    if selected is not None:
        selected = {tuple(key) for key in selected}
    skipped = {Path(p) for p in result.get("skipped", ())}
    target = Path(result["target"]) if result.get("target") else None
    for game in games:
        if game["file_type"] == "local":
            continue
        if selected is not None and (game["category"] or "", game["folder_name"]) not in selected:
            continue
        if target or skipped:
            path = Path(game["nas_path"] or "")
            if target and not path.is_relative_to(target):
                continue
            if skipped and (path in skipped or any(p in skipped for p in path.parents)):
                continue
        yield game


def reconcile_missing(nas_path: str, result: dict) -> dict:
    out = {"flagged": 0, "cleared": 0, "skipped_reason": ""}
    root = Path(nas_path) if nas_path else None
    if not root or not root.is_dir():
        out["skipped_reason"] = "NAS root not reachable"
        return out
    if result.get("errors"):
        out["skipped_reason"] = "scan reported errors"
        return out
    if result.get("total", 0) == 0:
        # An empty scan of a reachable root is more likely a flaky mount than
        # a genuinely emptied library; don't mass-flag on it.
        out["skipped_reason"] = "scan found no games"
        return out
    try:
        blacklisted = set(db.get_blacklisted_categories())
        games = list(_scoped_games(db.get_all_games(), result))
    except Exception as e:
        out["skipped_reason"] = f"db error: {e}"
        return out
    try:
        out["renamed"], out["ghosts_removed"] = _merge_renames(result, games, blacklisted)
        if out["renamed"] or out["ghosts_removed"]:
            games = list(_scoped_games(db.get_all_games(), result))
    except Exception as e:
        log.warning("reconcile: rename detection failed: %s", e)
        out["renamed"] = out["ghosts_removed"] = 0
        out["skipped_reason"] = "rename check failed"
        return out
    superseded = _retire_superseded(games, result, blacklisted, out)
    for g in games:
        if g["category"] in blacklisted or g["id"] in out["superseded_deleted_ids"]:
            continue
        p = g["nas_path"] or ""
        present = bool(p) and Path(p).exists() and g["id"] not in superseded
        was_missing = bool(g["missing_from_nas"]) if "missing_from_nas" in g.keys() else False
        try:
            if not present and not was_missing:
                db.set_game_missing_from_nas(g["id"], True)
                out["flagged"] += 1
            elif present and was_missing:
                db.set_game_missing_from_nas(g["id"], False)
                out["cleared"] += 1
        except Exception as e:
            log.warning("reconcile: could not update %s: %s", g["folder_name"], e)
    log.info("[SCAN] reconcile: %d flagged missing, %d restored",
             out["flagged"], out["cleared"])
    return out


_SUPERSEDED_DELETE_CAP = 50


def _retire_superseded(games, result: dict, blacklisted: set, out: dict) -> set:
    """Tiles this scan no longer produces although their file or folder is
    still there — e.g. "3ds/Game/" was once one game and was later split into
    one tile per archive, or the reverse (a DLC archive beside a game now
    counts as its add-on, so the folder is one game again). Without this the
    old tile lingers forever: it never looks missing, because its path
    exists. One with no user data (playtime, saves, install, collections, …)
    is deleted; one with user data is flagged missing so you can remove it
    from its detail page. Returns the flagged ids."""
    out.setdefault("superseded_deleted_ids", set())
    seen = {tuple(x) for x in result.get("seen") or []}
    scanned = set(result.get("categories") or [])
    if not seen or not scanned:
        return set()
    flagged = set()
    candidates = []
    for g in games:
        cat = g["category"] or ""
        if cat not in scanned or cat in blacklisted or (cat, g["folder_name"]) in seen:
            continue
        p = g["nas_path"] or ""
        if p and Path(p).exists():           # gone entirely: the normal check handles it
            candidates.append(g)
    # Safety net: a scanner change that suddenly stops producing many games
    # must never delete them in bulk — above the cap, only flag.
    may_delete = len(candidates) <= _SUPERSEDED_DELETE_CAP
    if not may_delete:
        log.warning("reconcile: %d tiles no longer produced by the scan — more than %d, "
                    "so they are only flagged missing, not removed",
                    len(candidates), _SUPERSEDED_DELETE_CAP)
    for g in candidates:
        try:
            if not may_delete or not db.delete_unused_game(g["id"]):
                flagged.add(g["id"])
                log.info("reconcile: '%s' is no longer produced by the scan — "
                         "flagged missing (it has user data)", g["folder_name"])
            else:
                out["superseded_deleted_ids"].add(g["id"])
                log.info("reconcile: removed '%s' — the scan no longer produces it",
                         g["folder_name"])
        except Exception as e:
            log.warning("reconcile: could not retire %s: %s", g["folder_name"], e)
    out["superseded_removed"] = len(out["superseded_deleted_ids"])
    out["superseded_flagged"] = len(flagged)
    return flagged


def _title_key(folder_name: str) -> str:
    """Exact title once version/build/dump tags are stripped ("Alan Wake
    Remastered v2.4" -> "alan wake remastered"). Deliberately stricter than
    gamematch.group_key, which also drops edition words like "Remastered" —
    too loose for deciding that two folders are the same game."""
    t = scanner.folder_display_name(folder_name or "").lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


_ARCHIVE_EXTS = (".rar", ".7z", ".zip")


def _is_archive_file(g) -> bool:
    """The game is a single archive file itself (not a folder holding one)."""
    p = (g["nas_path"] or "").lower()
    return p.endswith(_ARCHIVE_EXTS) or bool(re.search(r"\.(7z|zip|r\d\d)\.\d{3}$|\.part\d+\.rar$", p))


def _renames_by_contents(gone: dict, fresh: dict, taken_old: set, taken_new: set) -> list:
    """Vanished/new pairs in the same category whose CONTENTS are unchanged:
      - a folder: the same main archive name and the same total size;
      - a game that IS one archive file, renamed ("FF3_AFFEGD_00_trim.rar" →
        "Final Fantasy III.rar") or moved into a folder of its own (and maybe
        renamed too): the same exact size — compressed files practically never
        share an exact byte size;
      - a lone uncompressed file (ROM, .xci, .iso): the same size and a
        similar name (≥ 0.5) — those sizes repeat (cartridge ROMs).
    A pair counts only when each side has exactly one such partner."""
    from catalog import gamematch
    olds = [g for gs in gone.values() for g in gs if id(g) not in taken_old]
    news = [g for gs in fresh.values() for g in gs if g["id"] not in taken_new]

    def same_contents(o, n):
        if (o["category"] or "") != (n["category"] or ""):
            return False
        size = o["size_bytes"] or 0
        if size <= 0 or size != (n["size_bytes"] or 0):
            return False
        if _is_archive_file(o) or _is_archive_file(n):
            return True          # renamed archive, or one moved into its own folder
        oa, na = (o["archive_name"] or "").lower(), (n["archive_name"] or "").lower()
        if oa and na:
            return oa == na
        return gamematch.title_match_score(
            scanner.folder_display_name(o["folder_name"]),
            scanner.folder_display_name(n["folder_name"])) >= 0.5

    # Only compare titles or archive names among equal-sized games on the
    # same platform. A large directory rename otherwise scans every pair.
    by_size = defaultdict(list)
    for n in news:
        by_size[(n["category"] or "", n["size_bytes"])].append(n)
    cands = {o["id"]: [n for n in by_size[(o["category"] or "", o["size_bytes"])]
                       if same_contents(o, n)] for o in olds}
    partners_of_new = defaultdict(int)
    for ns in cands.values():
        for n in ns:
            partners_of_new[n["id"]] += 1
    return [(o, cands[o["id"]][0]) for o in olds
            if len(cands[o["id"]]) == 1 and partners_of_new[cands[o["id"]][0]["id"]] == 1]


def _merge_renames(result: dict, games, blacklisted) -> tuple:
    """
    A renamed folder/file looks to the scan like one game vanishing and a new
    one appearing. When exactly one vanished game and exactly one new game in
    the same category share a title — or, for a name that changed, have the
    same contents (_renames_by_contents) — it's a rename: the original row (and all
    the user's data on it) takes over the new name/path and the duplicate is
    dropped. Ambiguous cases are left alone.

    Also cleans up duplicates left by renames before this existed: a vanished
    game whose title matches a game that's present in the same category is
    removed — only if it has no user data (not installed, played, favorited,
    status set, or in a collection); otherwise it stays flagged missing.
    Returns (renamed, ghosts_removed).
    """
    new_ids = set(result.get("new_game_ids") or [])

    def present(g):
        p = g["nas_path"] or ""
        return bool(p) and Path(p).exists()

    gone, fresh, here = defaultdict(list), defaultdict(list), defaultdict(list)
    for g in games:
        if g["category"] in blacklisted:
            continue
        key = (g["category"] or "", _title_key(g["folder_name"]))
        if not key[1]:
            continue
        if g["id"] in new_ids:
            fresh[key].append(g)
        elif not present(g):
            gone[key].append(g)
        else:
            here[key].append(g)

    pairs = []
    for key, olds in gone.items():
        news = fresh.get(key, [])
        if len(olds) == 1 and len(news) == 1:
            pairs.append((olds[0], news[0]))
    # A rename that changed the name itself (a typo fixed, a title written
    # differently): recognised by its unchanged contents instead.
    pairs += _renames_by_contents(gone, fresh, {id(o) for o, _n in pairs},
                                  {n["id"] for _o, n in pairs})

    def merge(old, new, why):
        nas = db.get_nas_version_info(new["id"])
        with db.get_connection() as conn:
            row = conn.execute("SELECT nas_version_source FROM metadata WHERE game_id=?",
                               (new["id"],)).fetchone()
        source = row["nas_version_source"] if row else None
        if not db.merge_renamed_game(old["id"], new["id"]):
            return False
        if source:
            db.record_scanned_nas_version(old["id"], source, nas["dotted"], nas["plain"],
                                          nas["date"], nas["dlc_count"])
        # The duplicate was removed. A corruption alert must open the retained game.
        for archive in result.get("corrupted_games", []):
            if archive["game_id"] == new["id"]:
                archive["game_id"] = old["id"]
        new_ids.discard(new["id"])
        if new["id"] in (result.get("new_game_ids") or []):
            result["new_game_ids"].remove(new["id"])
            result["new"] = max(0, result.get("new", 0) - 1)
        gone[(old["category"] or "", _title_key(old["folder_name"]))].remove(old)
        existing = here.get((new["category"] or "", _title_key(new["folder_name"])))
        if existing and new in existing:
            existing.remove(new)
        log.info("[SCAN] %s: '%s' -> '%s' (kept game id %d)",
                 why, old["folder_name"], new["folder_name"], old["id"])
        return True

    renamed = 0
    for old, new in pairs:
        renamed += merge(old, new, "rename")

    # Duplicates left by earlier renames that changed the name (before
    # contents were compared): the old tile is flagged missing, the new one
    # is present but no longer "new". Same contents → fold the new tile into
    # the old one, but only when the new tile has no user data of its own
    # (it's the old tile that holds the playtime, favorites, …).
    gone_sizes = {(g["category"] or "", g["size_bytes"] or 0)
                  for gs in gone.values() for g in gs if (g["size_bytes"] or 0) > 0}
    spare = [h for hs in here.values() for h in hs
             if ((h["category"] or ""), h["size_bytes"] or 0) in gone_sizes
             and not db.game_has_user_data(h["id"])]
    for old, new in _renames_by_contents(gone, {"": spare}, set(), set()):
        renamed += merge(old, new, "rename (earlier duplicate)")

    ghosts = 0
    for key, olds in gone.items():
        if not olds or not here.get(key):
            continue
        for g in olds:
            if not db.delete_unused_game(g["id"]):
                continue
            log.info("[SCAN] removed duplicate '%s' (folder gone, '%s' is present)",
                     g["folder_name"], here[key][0]["folder_name"])
            ghosts += 1
    return renamed, ghosts


def scan_and_reconcile(nas_path: str, progress_callback=None, target=None, selected=None) -> dict:
    result = scanner.scan_nas(nas_path, progress_callback, target, selected=selected) if target else scanner.scan_nas(nas_path, progress_callback)
    try:
        result["reconcile"] = reconcile_missing(nas_path, result)
    except Exception as e:
        log.warning("reconcile failed: %s", e)
    if not target and result.get("total") and not result.get("errors"):
        from storage import shared_library
        shared_library.try_sync()
    return result
