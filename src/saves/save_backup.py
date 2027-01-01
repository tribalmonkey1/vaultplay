"""
save_backup.py — Save Backup detection & move/symlink logic for VaultPlay

Implements Flow 1 ("first play after fresh install") from the Save Backup
feature spec: snapshot the Wine prefix's drive_c before launch, diff it
after the game closes, rank the changed folders as save-location
candidates, and move the chosen folder to a canonical path with a symlink
left behind so the game keeps reading/writing normally.

Flow 2 ("subsequent plays" — is the link still good) is implemented as a
detection-only check: check_link_status() tells the caller whether an
already-linked game's symlink is still intact. Flow 3 ("prefix was
deleted and recreated — re-link automatically") is implemented for the
common case: game_state still has save_source_path/save_path recorded,
but the symlink at save_source_path is gone, replaced with a plain
folder, or points somewhere unexpected — diagnose_source_path() tells
the caller which, and repair_link() fixes the first two automatically
(a plain folder's contents are merged into the canonical backup rather
than discarded — see repair_link()'s docstring for why that's safe).
A symlink pointing somewhere unexpected is NOT auto-repaired; per spec
that's surprising enough to ask the user first (see
ui/detail/game_detail.py's _maybe_snapshot_before_launch()).

NOT implemented: the "game_state itself was wiped" sub-case (the spec's
fallback to a vaultplay-library.json backup file, since that export/
import feature doesn't exist) and its "ask the user to make one test
save, diff, then delete just the test file" recovery flow. If a game's
save_source_path/save_path are both unset, Flow 1 just runs fresh, same
as a first install — there is no attempt to recover a prior link from
disk alone.

Cardinal rule: this module NEVER deletes or overwrites anything at the
canonical save path without explicit caller-confirmed permission.
move_and_link() only ever moves files INTO the canonical path, and raises
SaveMoveConflict instead of silently overwriting an existing backup.
"""

from core.utils import utcnow as _utcnow
import json
import logging
import re
import shutil
import tempfile
from pathlib import Path
from typing import Optional

from saves import save_layout

log = logging.getLogger(__name__)


# ── Pending snapshot storage ───────────────────────────────────────────────────
# A snapshot is taken right before a game launches and written to disk
# immediately (not just kept in memory) so it survives the app being
# closed before the user responds to the post-play prompt — the prompt
# can then simply be re-shown next session using the same persisted
# snapshot, rather than losing the baseline entirely.

from core.utils import config_dir as _config_dir


def _pending_saves_dir() -> Path:
    p = _config_dir() / "pending_saves"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _safe_filename(game_folder_name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]", "_", game_folder_name)


def _pending_snapshot_path(game_folder_name: str) -> Path:
    return _pending_saves_dir() / f"{_safe_filename(game_folder_name)}.json"


def save_pending_snapshot(game_folder_name: str, snapshot: dict,
                          actual_prefix_path: Path) -> None:
    """Persist a pre-launch snapshot to disk. Never raises — a failure here
    just means the post-play diff will find nothing and do nothing, which
    is safe (no data loss, just a missed backup opportunity for this
    session)."""
    data = {
        "taken_at":    _utcnow().isoformat(),
        "prefix_path": str(actual_prefix_path),
        "snapshot":    snapshot,
    }
    try:
        path = _pending_snapshot_path(game_folder_name)
        save_layout.write_atomic(path, json.dumps(data))
    except OSError as e:
        log.warning("[SAVE BACKUP] Could not persist pending snapshot for %s: %s",
                   game_folder_name, e)


def load_pending_snapshot(game_folder_name: str) -> Optional[dict]:
    """Return the persisted {taken_at, prefix_path, snapshot} dict, or None
    if no snapshot was taken for this game (e.g. the feature was off at
    launch time, or the game isn't installed via a tracked wine_prefix)."""
    path = _pending_snapshot_path(game_folder_name)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        log.warning("[SAVE BACKUP] Could not read pending snapshot for %s: %s",
                   game_folder_name, e)
        return None


def delete_pending_snapshot(game_folder_name: str) -> None:
    path = _pending_snapshot_path(game_folder_name)
    try:
        if path.exists():
            path.unlink()
    except OSError as e:
        log.debug("[SAVE BACKUP] Could not delete pending snapshot for %s: %s",
                  game_folder_name, e)


# ── Snapshot & diff ────────────────────────────────────────────────────────────

def snapshot_prefix(actual_prefix_path: Path) -> dict:
    """
    Record {relative_path_str: mtime} for every file under
    actual_prefix_path/drive_c. Scoped to drive_c/ only — the other
    top-level prefix dirs (dosdevices, system.reg, etc.) never contain
    game saves and would only add noise to the diff.
    """
    snapshot: dict = {}
    drive_c = Path(actual_prefix_path) / "drive_c"
    if not drive_c.exists():
        return snapshot
    for f in drive_c.rglob("*"):
        if f.is_file():
            try:
                snapshot[str(f.relative_to(drive_c))] = f.stat().st_mtime
            except OSError:
                pass
    return snapshot


def diff_snapshot(actual_prefix_path: Path, old_snapshot: dict) -> list:
    """Return absolute Paths for files under drive_c/ that are new or have
    a newer mtime than what was recorded in old_snapshot."""
    changed = []
    drive_c = Path(actual_prefix_path) / "drive_c"
    if not drive_c.exists():
        return changed
    for f in drive_c.rglob("*"):
        if not f.is_file():
            continue
        try:
            rel   = str(f.relative_to(drive_c))
            mtime = f.stat().st_mtime
        except OSError:
            continue
        old_mtime = old_snapshot.get(rel)
        if old_mtime is None or mtime > old_mtime:
            changed.append(f)
    return changed


# ── Noise filtering ────────────────────────────────────────────────────────────
# Filters out changes that are real but never saves — shader/driver caches
# and Windows system files churn constantly during play and would otherwise
# dominate the candidate list.

_NOISE_PATH_TOKENS = (
    "shadercache", "shader_cache", "dxcache", "dx_cache",
    "gscache", "gs_cache", "vulkancache", "vulkan_cache",
    "d3dcompiler", "nvidia", "amd shader",
)
_NOISE_SUFFIXES = (".log",)


def _is_noise(path: Path, drive_c: Path) -> bool:
    try:
        rel_parts = [p.lower() for p in path.relative_to(drive_c).parts]
    except ValueError:
        return False
    if rel_parts and rel_parts[0] == "windows":
        return True
    collapsed = "".join(rel_parts)
    if any(token in collapsed for token in _NOISE_PATH_TOKENS):
        return True
    if path.suffix.lower() in _NOISE_SUFFIXES:
        return True
    return False


def filter_noise(paths: list, drive_c: Path) -> tuple:
    """
    Split paths into (kept, filtered). Filtered paths are never silently
    discarded from the log — the caller is expected to log them (see
    ui/window/main_window.py's _maybe_run_save_backup_flow) so a real save that
    ever gets misclassified as noise is visible for debugging, not just
    invisibly dropped.
    """
    kept, filtered = [], []
    for p in paths:
        (filtered if _is_noise(p, drive_c) else kept).append(p)
    return kept, filtered


# ── Always-Backed-Up Files (Achievements & Persistent Progress) ────────────
# Some files hold progress data that lives OUTSIDE whatever single folder
# the user picks in Flow 1 — most commonly a Goldberg-emulated Steam
# crack's achievements/stats/leaderboards files, which routinely sit in
# their own directory entirely separate from wherever the game's actual
# save data lands (confirmed real: Vampire Survivors' achievements.ini —
# see Bug History #21 — and reproduced again during Save Backup testing,
# where achievements.ini showed up as its own separate ranked candidate
# with no way to back it up alongside the real save, since the picker is
# single-select — see "One Save Folder Per Game (PC)" in the spec).
#
# Files matching this pattern are pulled OUT of the normal candidate pool
# before folders are ranked (see partition_always_backup_files()) and are
# instead detected/linked automatically and unconditionally — see
# find_extra_files() below — never competing with the main save folder
# for the single selection slot.
#
# Deliberately NOT included: settings.ini (Goldberg's local/hardware
# config — language, offline name, etc. — not progress data, and
# re-generated fresh in a new prefix anyway) and DLC/config files that
# ship with the crack itself (static, never change at runtime, so they'd
# never show up in a diff regardless).
ALWAYS_BACKUP_FILENAME_RE = re.compile(
    r"^(achievements?|stats?|leaderboards?)\.(ini|json|dat|bin)$",
    re.IGNORECASE
)


def partition_always_backup_files(changed_files: list) -> tuple:
    """
    Split a list of changed file Paths into (always_backup_files, remaining)
    based on ALWAYS_BACKUP_FILENAME_RE matching the filename alone,
    regardless of which folder it's in. Called BEFORE rank_candidate_folders()
    so these files never get folded into, or compete as, a normal
    save-folder candidate — they're handled separately (see
    find_extra_files() / move_and_link_file() below) and always backed up,
    not offered as a pick.
    """
    always_backup, remaining = [], []
    for f in changed_files:
        (always_backup if ALWAYS_BACKUP_FILENAME_RE.match(f.name) else remaining).append(f)
    return always_backup, remaining


def find_extra_files(drive_c: Path) -> list:
    """
    Scan drive_c for any file matching ALWAYS_BACKUP_FILENAME_RE, anywhere
    in the tree — no snapshot/diff needed, since these files are
    unambiguous by name alone and should be tracked the moment they exist,
    whether that's session one or session one hundred. This is what lets
    achievements get linked even for a game whose main save was already
    linked before this feature existed (Flow 1's one-time diff has already
    been consumed for the save folder, but this scan needs no diff at all).
    Cheap relative to a full snapshot diff — just a filtered rglob. Returns
    absolute Paths; may be empty. Never raises.
    """
    found = []
    if not drive_c.exists():
        return found
    try:
        for f in drive_c.rglob("*"):
            try:
                if f.is_file() and ALWAYS_BACKUP_FILENAME_RE.match(f.name):
                    found.append(f)
            except OSError:
                pass
    except Exception:
        log.debug("find_extra_files: ignored error", exc_info=True)
    return found


# ── Move + symlink + diagnose + repair for individual "always backup"
# files ─────────────────────────────────────────────────────────────────
# File-level equivalents of move_and_link()/diagnose_source_path()/
# repair_link() above, since achievements/stats/leaderboards are lone
# files, not folders. Same cardinal rule: canonical is only ever written
# to via an explicit move (never silently discarded), and a conflict at
# the canonical path without confirmation raises rather than overwrites.

def _move_and_link(source, canonical, recovery, directory, overwrite):
    """Keep the old backup and roll back both moves if the link fails."""
    if source.is_symlink() or not (source.is_dir() if directory else source.is_file()):
        raise ValueError(f"Invalid save source: {source}")
    with save_layout.staged_link(source, canonical, directory) as link:
        previous = None
        canonical.parent.mkdir(parents=True, exist_ok=True)
        if canonical.exists():
            if not overwrite and (not canonical.is_dir() or any(canonical.iterdir())):
                raise SaveMoveConflict(str(canonical))
            previous = save_layout.safety_dir(recovery) / canonical.name
            shutil.move(str(canonical), str(previous))
        moved = False
        try:
            shutil.move(str(source), str(canonical))
            moved = True
            if source.exists() or source.is_symlink():
                raise FileExistsError(f"Save reappeared during backup: {source}")
            link.replace(source)
        except Exception:
            if moved and not source.exists() and not source.is_symlink():
                shutil.move(str(canonical), str(source))
            if previous and not canonical.exists() and not canonical.is_symlink():
                shutil.move(str(previous), str(canonical))
            raise
    return canonical


def move_and_link_file(source_file: Path, save_root: Path, game_folder_name: str,
                       drive_c: Path, overwrite_confirmed: bool = False) -> Path:
    """Mirror each extra file's path under drive_c, separate from the main save."""
    source = Path(source_file)
    rel = source.relative_to(drive_c)
    if ".." in rel.parts:
        raise ValueError("Invalid extra save path")
    canonical = save_layout.extras_dir(save_root, game_folder_name) / rel
    return _move_and_link(source, canonical, save_layout.replaced_dir(save_root, game_folder_name),
                          directory=False, overwrite=overwrite_confirmed)


def diagnose_extra_file(source_path, canonical_path) -> str:
    """
    File-level equivalent of diagnose_source_path(). Returns one of:
      "unset"             — source_path/canonical_path not recorded yet.
      "canonical_missing" — the backed-up file itself is gone (user
                             deleted it directly) — nothing to restore
                             from, leave alone.
      "ok"                — source_path is a symlink correctly pointing
                             at canonical_path.
      "missing"            — nothing at all exists at source_path (e.g.
                             right after a Wine prefix was deleted and
                             recreated). Safe to auto-repair.
      "plain_file"         — a real file exists at source_path instead of
                             a symlink (the game already wrote a fresh
                             one in the recreated prefix). Safe to
                             auto-repair — the fresh file is moved over
                             the canonical copy before symlinking, so
                             newer progress data is never discarded.
      "wrong_symlink"      — a symlink exists but resolves somewhere else
                             (including a dangling target). NOT
                             auto-repaired.
    """
    if not source_path or not canonical_path:
        return "unset"
    canonical = Path(canonical_path)
    if not canonical.exists():
        return "canonical_missing"
    source = Path(source_path)
    if source.is_symlink():
        try:
            if source.resolve() == canonical.resolve():
                return "ok"
        except OSError:
            pass
        return "wrong_symlink"
    if not source.exists():
        return "missing"
    return "plain_file"


def repair_extra_file_link(source_path: str, canonical_path: str, recovery=None) -> bool:
    """Keep the prior achievement file recoverable when the game recreated it."""
    source, canonical = Path(source_path), Path(canonical_path)
    try:
        if not canonical.is_file():
            return False
        if source.exists() and not source.is_symlink():
            _move_and_link(source, canonical, recovery or canonical.parent / "_replaced",
                           directory=False, overwrite=True)
        else:
            with save_layout.staged_link(source, canonical, False) as link:
                link.replace(source)
        return True
    except Exception as e:
        log.error("[SAVE BACKUP] repair_extra_file_link failed for %s → %s: %s",
                  source, canonical, e)
        return False


# Older releases stored achievements inside the game's main save directory.
# Migrate only the expected symlink. Regular files go through normal repair.
def _migrate_legacy_extra_canonical(canonical_path: Path, source_path: str,
                                    save_root: Path, game_folder_name: str) -> Path:
    """
    If canonical_path points at the old, buggy nested location, physically
    move the file to the new <save_root>/_extras/PC/... location and
    recreate the in-prefix symlink to point at it (the old symlink would
    otherwise be left dangling, pointing at a path that no longer exists).
    Returns the (possibly unchanged) canonical Path the caller should use
    from here on. Never raises — a failed migration just leaves the entry
    at its old location for a future attempt, logged as a warning.
    """
    old_root = save_layout.main_dir(save_root, game_folder_name) / "_extras"
    try:
        rel = canonical_path.relative_to(old_root)
    except ValueError:
        return canonical_path   # already new-style, or something else entirely

    new_canonical = save_layout.extras_dir(save_root, game_folder_name) / rel
    if (".." in rel.parts or new_canonical.is_symlink() or canonical_path.is_symlink()
            or (canonical_path.exists() and new_canonical.exists())):
        return canonical_path
    if not canonical_path.is_file() and not new_canonical.is_file():
        return canonical_path

    def relocate():
        if canonical_path.is_file():
            new_canonical.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(canonical_path), str(new_canonical))

    try:
        source = Path(source_path) if source_path else None
        if source is None or (source.exists() and not source.is_symlink()):
            relocate()
        elif source.is_symlink() and source.resolve() != canonical_path.resolve():
            return canonical_path
        else:
            with save_layout.staged_link(source, new_canonical, False) as link:
                moved = canonical_path.is_file()
                relocate()
                try:
                    link.replace(source)
                except OSError:
                    if moved:
                        shutil.move(str(new_canonical), str(canonical_path))
                    raise
        return new_canonical
    except Exception as e:
        log.warning("[SAVE BACKUP] Could not migrate %s: %s", canonical_path, e)
        return canonical_path


def _cleanup_legacy_extras_root(save_root: Path, game_folder_name: str):
    """Remove empty directories only, including after an interrupted migration."""
    old_root = save_layout.main_dir(save_root, game_folder_name) / "_extras"
    if not old_root.is_dir() or old_root.is_symlink():
        return
    for folder in [*reversed(sorted(old_root.rglob("*"))), old_root]:
        if folder.is_dir() and not folder.is_symlink():
            try:
                folder.rmdir()
            except OSError:
                pass  # still in use


def sync_extra_files(game_id: int) -> list:
    """
    Scan this game's Wine prefix for achievements/stats/leaderboards files
    (see find_extra_files()) and link/repair any that aren't already
    correctly linked. No dialog, no snapshot/diff needed — scans the
    CURRENT state of drive_c directly, so this also works retroactively
    for a game whose main save was already linked before this feature
    existed.

    Returns the list of canonical Paths newly linked by THIS call (empty
    if nothing new was found, the feature is disabled in Settings, or the
    prefix can't be resolved). Never raises — callers can call this
    fire-and-forget from either a background post-session flow or a
    direct UI button click.

    Also transparently migrates any extra file still linked at the old,
    buggy nested canonical location from before 2026-09-13 (see
    _migrate_legacy_extra_canonical()) — this runs unconditionally on
    every call, independent of whether the scan below finds anything new.
    """
    import db

    if db.get_setting("save_backup_enabled", "false") != "true":
        return []

    game = db.get_game(game_id)
    if not game:
        return []

    wine_prefix = (game["wine_prefix"] or "").strip()
    if not wine_prefix or not Path(wine_prefix).exists():
        return []

    try:
        from install import installer as install_mod
        wine_bin = install_mod.parse_wine_bin_from_cmd(game["launch_cmd"] or "")
        actual_prefix = install_mod._resolve_actual_prefix(Path(wine_prefix), wine_bin)
        drive_c = actual_prefix / "drive_c"

        existing   = db.get_save_extra_paths(game_id)
        save_root  = Path(db.get_setting(
            "save_backup_root", str(Path.home() / "Documents" / "Game Saves")))

        # One-time migration for anything still linked at the old, buggy
        # nested location — see _migrate_legacy_extra_canonical()'s
        # docstring. Runs BEFORE the scan-based early-return below (a
        # record's symlink target may already be broken at the old
        # location, in which case find_extra_files() below won't discover
        # it at all — migration must not depend on that scan succeeding)
        # and before diagnose_extra_file() further down, so diagnosis is
        # always checked against the correct, current canonical path.
        migrated = False
        for entry in existing:
            old_canonical = entry.get("canonical_path")
            if not old_canonical:
                continue
            new_canonical = _migrate_legacy_extra_canonical(
                Path(old_canonical), entry.get("source_path"),
                save_root, game["folder_name"])
            if str(new_canonical) != old_canonical:
                entry["canonical_path"] = str(new_canonical)
                db.add_save_extra_path(game_id, entry.get("source_path"), str(new_canonical))
                migrated = True
        if migrated:
            _cleanup_legacy_extras_root(save_root, game["folder_name"])

        found = find_extra_files(drive_c)
        if not found:
            return []

        linked_now = []
        by_source = {e.get("source_path"): e for e in existing}

        for f in found:
            record = by_source.get(str(f))

            if record:
                diag = diagnose_extra_file(
                    record.get("source_path"), record.get("canonical_path"))
                if diag == "ok":
                    continue
                if diag in ("missing", "plain_file"):
                    if repair_extra_file_link(
                            record["source_path"], record["canonical_path"],
                            save_layout.replaced_dir(save_root, game["folder_name"])):
                        continue
                    # Repair failed — fall through and try a fresh link below.
                elif diag == "wrong_symlink":
                    # Surprising enough to leave alone automatically — same
                    # caution repair_link() uses for the main save's
                    # folder-level equivalent. No per-file UI exists yet to
                    # ask the user about it.
                    continue
                elif diag == "canonical_missing":
                    continue  # user deleted their own backup — leave it alone

            # Not tracked yet at all, or its repair above failed — do the
            # initial move+symlink now.
            try:
                canonical = move_and_link_file(f, save_root, game["folder_name"], drive_c)
                db.add_save_extra_path(game_id, str(f), str(canonical))
                linked_now.append(canonical)
            except SaveMoveConflict as conflict:
                # A backup of this file already exists (typical on a fresh
                # prefix where the game wrote a new default). Keep the backup:
                # link the live file to it, with the live copy moved to
                # <save_root>/_replaced/ — never deleted.
                try:
                    from saves import save_restore
                    r = save_restore.restore_extra(
                        conflict.canonical_path, f, save_root, game["folder_name"])
                    if r.get("ok"):
                        db.add_save_extra_path(
                            game_id, str(f), str(conflict.canonical_path))
                        linked_now.append(Path(conflict.canonical_path))
                        log.info("[SAVE BACKUP] Extra file %s adopted existing "
                                 "backup (live copy moved aside: %s)",
                                 f, r.get("moved_aside"))
                    else:
                        log.warning("[SAVE BACKUP] Extra file conflict for %s "
                                    "(game_id=%d): %s", f, game_id, r.get("error"))
                except Exception as e2:
                    log.warning("[SAVE BACKUP] Extra file conflict for %s "
                                "(game_id=%d) could not be resolved: %s", f, game_id, e2)
            except Exception as e:
                log.warning("[SAVE BACKUP] Could not link extra file %s "
                           "(game_id=%d): %s", f, game_id, e)

        if linked_now:
            names = ", ".join(p.name for p in linked_now)
            log.info("[SAVE BACKUP] Auto-linked %d extra file(s) for "
                     "game_id=%d: %s", len(linked_now), game_id, names)
        return linked_now
    except Exception as e:
        log.warning("[SAVE BACKUP] Extras sync failed for game_id=%d: %s",
                   game_id, e)
        return []


# ── Known-location fast path ──────────────────────────────────────────────────
# Checked before falling back to a full diff — if the game's save folder
# is sitting in one of these conventional spots, there's no need to make
# the user pick from a diff-derived candidate list at all.

_KNOWN_LOCATION_GLOBS = [
    "AppData/LocalLow/*/*",
    "AppData/Local/*/*",
    "AppData/Roaming/*/*",
    "Saved Games/*",
    "Documents/My Games/*",
]
_PUBLIC_ONLY_GLOBS = ["Documents/*/*"]


def scan_known_locations(actual_prefix_path: Path, game_display_name: str) -> list:
    """
    Fast-path scan across every user directory under drive_c/users/ (not
    hardcoded to one username — covers <username>, Public, steamuser, and
    anything else present) for a folder whose name looks like this game.
    Returns a list of matching Path candidates (may be empty) — no
    ranking needed here, these are already high-confidence by construction.
    """
    users_dir = Path(actual_prefix_path) / "drive_c" / "users"
    if not users_dir.exists():
        return []

    name_key = re.sub(r"[^a-z0-9]", "", game_display_name.lower())
    if not name_key:
        return []

    matches = []
    try:
        user_dirs = [d for d in users_dir.iterdir() if d.is_dir()]
    except OSError:
        return []

    for user_dir in user_dirs:
        globs = list(_KNOWN_LOCATION_GLOBS)
        if user_dir.name.lower() == "public":
            globs = globs + _PUBLIC_ONLY_GLOBS
        for pattern in globs:
            try:
                for candidate in user_dir.glob(pattern):
                    if not candidate.is_dir():
                        continue
                    candidate_key = re.sub(r"[^a-z0-9]", "", candidate.name.lower())
                    if candidate_key and (name_key in candidate_key or candidate_key in name_key):
                        matches.append(candidate)
            except OSError:
                continue

    seen, unique = set(), []
    for m in matches:
        s = str(m)
        if s not in seen:
            seen.add(s)
            unique.append(m)
    return unique


def candidates_from_known_locations(matches: list, drive_c: Path,
                                    game_display_name: str) -> list:
    """
    Build ranked-dialog-shaped candidate dicts from known-location matches,
    scored through the SAME _score_candidate_folder() signals the diff
    path uses (see rank_candidate_folders()) rather than a flat "always
    highest confidence" score. A known-location match is still a genuinely
    useful signal — matching against curated, well-known save-adjacent
    directory patterns — so it gets a modest bonus (_KNOWN_LOCATION_BONUS)
    on top, but it no longer unconditionally outranks a diff-based
    candidate that shows much stronger save-specific signals of its own
    (a literal "savedata" folder, a cracker's cloud-save mirror directory,
    etc.) — confirmed real: a Unity engine's own native
    LocalLow/<studio>/<game> log folder (no save-like signals at all
    beyond matching the game's title) was outranking a Goldberg/RUNE
    crack's actual ".../<appid>/remote/savedata" folder before this fix.
    """
    results = []
    for folder in matches:
        try:
            files = [f for f in folder.rglob("*") if f.is_file()]
        except OSError:
            files = []
        score = _score_candidate_folder(
            folder, files, drive_c, game_display_name,
            bonus=_KNOWN_LOCATION_BONUS)
        results.append({
            "path":         folder,
            "file_count":   len(files),
            "sample_files": [f.name for f in files[:5]],
            "score":        score,
        })
    results.sort(key=lambda r: (-r["score"], -r["file_count"]))
    return results


# ── Ranking (diff fallback path) ──────────────────────────────────────────────

# Known cracker/emulator names whose own directory structure is a strong
# signal for "this folder holds save data" — either because the crack
# names its own folder after itself (EMPRESS, HOODLUM), or because it's a
# Goldberg-family Steamworks emulator that mirrors Steam Cloud saves under
# its own directory (Goldberg itself, OnlineFix, RUNE, SmartSteamEmu/SSE).
# "rune" added 2026-09-14 after a real Vampire Survivors save at
# ".../Steam/RUNE/<appid>/remote/savedata" scored zero on every signal
# and got buried behind an unrelated, higher-scored known-location match.
_CRACKER_NAMES   = ("empress", "goldberg", "onlinefix", "hoodlum", "rune",
                    "smartsteamemu", "sse")
_SAVE_EXTENSIONS = (".sav", ".dat", ".bin")
# Bonus applied on top of the shared scoring signals for a known-location
# match — reflects that curated location patterns are still a meaningful
# signal, without letting them categorically outrank a diff candidate with
# stronger save-specific signals of its own (see candidates_from_known_locations()).
_KNOWN_LOCATION_BONUS = 3


def _score_candidate_folder(folder: Path, files: list, drive_c: Path,
                            game_display_name: str, bonus: int = 0) -> int:
    """
    Shared scoring logic for both candidate sources (known-location and
    diff-based) — higher score = more likely to be the actual save
    folder. Signals, each additive:
      +5  folder path contains the game's own name
      +4  a PATH COMPONENT (not just a substring of the collapsed path)
          is itself save-related — matches "save", "saves", "savedata",
          "savegame", "savegames", "savefile", etc. by checking for the
          substring "save" in each individual path segment under drive_c,
          so a segment merely containing "save" as a coincidental
          substring of an unrelated word still counts (accepted false-
          positive risk is low and the intent — "things named save,
          savedata, and the like should rank near the top" — matters more
          here than precision)
      +3  a known cracker/emulator name appears in the path (see
          _CRACKER_NAMES)
      +2  any file in the group has a save-like extension (.sav/.dat/.bin)
      +2  any file in the group has "save" in its own filename, regardless
          of extension (catches e.g. "PlayerSave.json")
      +bonus  caller-supplied flat addition (see _KNOWN_LOCATION_BONUS)
    """
    score = bonus
    name_key = re.sub(r"[^a-z0-9]", "", (game_display_name or "").lower())
    folder_key = re.sub(r"[^a-z0-9]", "", str(folder).lower())

    if name_key and name_key in folder_key:
        score += 5
    if any(cracker in folder_key for cracker in _CRACKER_NAMES):
        score += 3

    try:
        path_parts = [p.lower() for p in folder.relative_to(drive_c).parts]
    except ValueError:
        path_parts = [p.lower() for p in folder.parts]
    if any("save" in part for part in path_parts):
        score += 4

    if any(f.suffix.lower() in _SAVE_EXTENSIONS for f in files):
        score += 2
    if any("save" in f.stem.lower() for f in files):
        score += 2

    return score


def rank_candidate_folders(changed_files: list, drive_c: Path,
                           game_display_name: str) -> list:
    """
    Group changed files by containing directory and score each group via
    _score_candidate_folder() — see that function for the full signal
    list. Returns candidate dicts sorted by score, then file count,
    descending.
    """
    groups: dict = {}
    for f in changed_files:
        groups.setdefault(f.parent, []).append(f)

    results = []
    for folder, files in groups.items():
        score = _score_candidate_folder(folder, files, drive_c, game_display_name)
        results.append({
            "path":         folder,
            "file_count":   len(files),
            "sample_files": [f.name for f in files[:5]],
            "score":        score,
        })
    results.sort(key=lambda r: (-r["score"], -r["file_count"]))
    return results


# ── Move + symlink ────────────────────────────────────────────────────────────

class SaveMoveConflict(Exception):
    """
    Raised by move_and_link() when the canonical save path already has
    files in it and overwrite_confirmed was not set — the caller must
    warn the user and re-call with overwrite_confirmed=True. VaultPlay
    never silently overwrites a previously backed-up save.
    """
    def __init__(self, canonical_path: str):
        super().__init__(canonical_path)
        self.canonical_path = canonical_path


def move_and_link(source_folder: Path, save_root: Path, game_folder_name: str,
                  overwrite_confirmed: bool = False, *, game_id=None) -> Path:
    """
    Move source_folder's contents to the canonical save path
    (<save_root>/PC/<game_folder_name>/), then replace source_folder with
    a symlink pointing at the canonical path so the game keeps reading
    and writing saves from the same location it always has.

    Raises SaveMoveConflict if the canonical path already contains files
    and overwrite_confirmed is False.

    Cardinal rule (see module docstring): only ever moves files INTO the
    canonical path. The canonical path is never deleted or touched outside
    of an explicitly-confirmed overwrite.
    """
    source_folder = Path(source_folder)
    from saves import save_profiles
    canonical = save_profiles.selected_backup(game_id, save_layout.main_dir(save_root, game_folder_name))
    save_profiles.check_writable(canonical, game_id)
    if save_profiles.ROOT in source_folder.resolve().parts or source_folder.resolve().is_relative_to(
            save_layout.saves_root(save_root).resolve()):
        raise ValueError("Choose the game's original save location, outside the backup folders.")

    _move_and_link(source_folder, canonical, save_layout.replaced_dir(save_root, game_folder_name),
                   directory=True, overwrite=overwrite_confirmed)

    # Remember WHERE in the prefix this save lives so a fresh install can
    # restore it automatically (see save_restore.py).
    try:
        from saves import save_restore
        save_restore.write_manifest(save_root, game_folder_name, source_folder)
    except Exception as e:
        log.warning("[SAVE BACKUP] Could not write restore manifest: %s", e)
    return canonical


def diagnose_source_path(save_source_path: Optional[str],
                         save_path: Optional[str]) -> str:
    """
    Fine-grained diagnosis of a linked game's source path. Used by Flow 3
    to decide whether a broken link can be auto-repaired or needs to ask
    the user first. Returns one of:

      "unset"             — not linked yet (Flow 1 territory).
      "canonical_missing" — save_path itself no longer exists on disk
                             (e.g. the user deleted the backup folder
                             directly). Nothing to restore from — per
                             spec this means "launch normally," not a
                             fresh Flow 1 re-detection.
      "ok"                — save_source_path is a symlink correctly
                             pointing at save_path. Nothing to do.
      "missing"            — nothing at all exists at save_source_path.
                             Most common right after a Wine prefix is
                             deleted and recreated, before the game has
                             run again in the new prefix. Safe to
                             auto-repair (see repair_link()).
      "plain_folder"       — a real file/folder exists at save_source_path
                             instead of a symlink — the game already ran
                             once in the recreated prefix and wrote a
                             fresh, unlinked save there. Safe to
                             auto-repair; its contents are merged into
                             the canonical backup rather than discarded.
      "wrong_symlink"      — a symlink exists at save_source_path but
                             resolves somewhere other than save_path
                             (including a dangling symlink to a target
                             that no longer exists). NOT auto-repaired —
                             per spec this is surprising enough to ask
                             the user before touching it.
    """
    if not save_source_path or not save_path:
        return "unset"

    canonical = Path(save_path)
    if not canonical.exists():
        return "canonical_missing"

    source = Path(save_source_path)
    if source.is_symlink():
        try:
            if source.resolve() == canonical.resolve():
                return "ok"
        except OSError:
            pass
        return "wrong_symlink"

    if not source.exists():
        return "missing"

    return "plain_folder"


def check_link_status(save_source_path: Optional[str],
                      save_path: Optional[str]) -> str:
    """
    Flow 2 — cheap sanity check for display purposes (e.g. the Save
    Backup row on the game detail page). A simplified three-state view
    over diagnose_source_path(): "unset", "ok", or "broken" (collapsing
    canonical_missing/missing/plain_folder/wrong_symlink, all of which
    read as "something's wrong" at this level of detail). For the
    fine-grained states Flow 3 needs to decide how to react, call
    diagnose_source_path() directly instead.
    """
    diag = diagnose_source_path(save_source_path, save_path)
    if diag in ("unset", "ok"):
        return diag
    return "broken"


def current_symlink_target(path: str) -> Optional[str]:
    """
    Return the resolved target of a symlink at path, or None if path
    isn't a symlink. Used only for building a clear message when asking
    the user about a "wrong_symlink" state — never used for logic.
    """
    p = Path(path)
    if not p.is_symlink():
        return None
    try:
        return str(p.resolve())
    except OSError:
        return None


def merge_into_canonical(source_folder: Path, canonical_path: Path) -> dict:
    """Merge a recreated save, archiving conflicts and leaving the source intact."""
    new_files, overwritten = [], []
    archive = None
    if canonical_path.parent.name == "Saves" and canonical_path.parent.parent.name == "PC":
        recovery = save_layout.replaced_dir(canonical_path.parents[2], canonical_path.name)
    else:
        recovery = canonical_path.parent / "_replaced" / canonical_path.name

    def copy_save(src, dst):
        nonlocal archive
        src, dst = Path(src), Path(dst)
        rel = src.relative_to(source_folder)
        if (src.is_symlink() or dst.is_symlink()
                or not dst.resolve().is_relative_to(canonical_path.resolve())):
            raise ValueError(f"Unexpected save symlink: {rel}")
        if dst.exists():
            archive = archive or save_layout.safety_dir(recovery)
            old = archive / rel
            old.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dst, old)
            overwritten.append(str(rel))
        else:
            new_files.append(str(rel))
        with tempfile.TemporaryDirectory(dir=dst.parent) as tmp:
            staged = Path(tmp) / "save"
            shutil.copy2(src, staged)
            staged.replace(dst)

    # Fail closed on unreadable directories or links. rglob may silently skip
    # unreadable subtrees, making it unsafe to remove the live copy afterwards.
    def visit(folder):
        dest = canonical_path / folder.relative_to(source_folder)
        if dest.is_symlink():
            raise ValueError(f"Unexpected backup symlink: {dest}")
        dest.mkdir(exist_ok=True)
        for item in folder.iterdir():
            if item.is_symlink():
                raise ValueError(f"Unexpected save symlink: {item}")
            if item.is_dir():
                visit(item)
            else:
                copy_save(item, dest / item.name)

    visit(source_folder)
    return {"new_files": new_files, "overwritten_files": overwritten}


def repair_link(save_source_path: str, save_path: str) -> bool:
    """Relink a missing save or merge a recreated folder before linking."""
    source, canonical = Path(save_source_path), Path(save_path)
    try:
        from saves import save_profiles
        save_profiles.check_writable(canonical)
        if not canonical.is_dir():
            return False
        with save_layout.staged_link(source, canonical, True) as link:
            if source.is_symlink() or not source.exists():
                link.replace(source)
                return True
            summary = merge_into_canonical(source, canonical)
            # Keep the live folder available until the final rename succeeds.
            hold = Path(tempfile.mkdtemp(dir=source.parent)) / "original"
            source.rename(hold)
            try:
                link.replace(source)
            except OSError:
                if not source.exists() and not source.is_symlink():
                    hold.rename(source)
                    hold.parent.rmdir()
                raise
            shutil.rmtree(hold.parent)
            log.info("[SAVE BACKUP] Relinked %s, merge: %s", source, summary)
        return True
    except Exception as e:
        log.error("[SAVE BACKUP] repair_link failed for %s → %s: %s", source, canonical, e)
        return False
