"""db.installs — split from the former monolithic db.py (code unchanged)."""


import json
import logging
from typing import Optional


log = logging.getLogger(__name__)


from db.core import get_connection
from db.play_state import write_launch_overrides


def get_install_launches() -> list:
    """Only the fields needed to reattach to a running game at startup."""
    with get_connection() as conn:
        return conn.execute("""
            SELECT game_id AS id, exe_path, launch_cmd, wine_prefix
            FROM installs WHERE exe_path != '' AND game_id IN (SELECT id FROM active_games) ORDER BY game_id
        """).fetchall()


def record_install(game_id: int, install_path: str, wine_prefix: str,
                   install_method: str = "", exe_path: str = "",
                   game_path: str = "", launcher_type: str = "direct",
                   desktop_path: str = "", script_path: str = "",
                   launch_cmd: str = "", launch_cwd: str = "",
                   launch_icon: str = "", proton_version: str = "",
                   launch_overrides: Optional[dict] = None):
    """
    proton_version: the version key (e.g. "ge-proton-10.5") the user picked
    in the Install dialog. Persisted here — rather than left for the
    Cogwheel Menu to reverse-parse out of launch_cmd later via
    installer.parse_wine_bin_from_cmd() + protondb.find_version_value_for_binary()
    — so "Manage Install" always defaults its picker to what was actually
    chosen at install time, not a best-effort guess (which can miss, e.g.
    when a launch wrapper like gamemoderun is prepended to launch_cmd).
    """
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO installs
                (game_id, install_path, wine_prefix, install_method, exe_path,
                 game_path, launcher_type, desktop_path, script_path,
                 launch_cmd, launch_cwd, launch_icon, proton_version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(game_id) DO UPDATE SET
                install_path   = excluded.install_path,
                wine_prefix    = excluded.wine_prefix,
                install_method = excluded.install_method,
                exe_path       = excluded.exe_path,
                game_path      = excluded.game_path,
                launcher_type  = excluded.launcher_type,
                desktop_path   = excluded.desktop_path,
                script_path    = excluded.script_path,
                launch_cmd     = excluded.launch_cmd,
                launch_cwd     = excluded.launch_cwd,
                launch_icon    = excluded.launch_icon,
                proton_version = excluded.proton_version,
                installed_at   = datetime('now')
        """, (game_id, install_path, wine_prefix, install_method, exe_path,
              game_path, launcher_type, desktop_path, script_path,
              launch_cmd, launch_cwd, launch_icon, proton_version))
        if launch_overrides is not None:
            write_launch_overrides(conn, game_id, launch_overrides)


def remove_install(game_id: int):
    """Forget a game's install. Its add-ons (DLC, updates, crackfixes) went
    with it, so they're marked not installed too."""
    with get_connection() as conn:
        conn.execute("DELETE FROM installs WHERE game_id=?", (game_id,))
        conn.execute("UPDATE game_addons SET installed=0, installed_at=NULL WHERE game_id=?",
                     (game_id,))


# ── Cogwheel Menu helpers ─────────────────────────────────────────────────────

_INSTALL_UPDATABLE_COLS = frozenset({
    "install_path", "wine_prefix", "install_method", "exe_path", "game_path",
    "launcher_type", "desktop_path", "script_path", "launch_cmd", "launch_cwd",
    "launch_icon", "proton_version", "redists", "redists_failed",
})


def update_install_fields(game_id: int, *, launch_overrides=None, **fields):
    """
    Partial-update one or more columns on the `installs` row for a game.
    Only the field(s) passed are written — matching set_save_paths() /
    set_installed_version()'s partial-update contract elsewhere in this file.
    `redists` may be passed as a list (auto-serialized to JSON) or a raw string.
    No-op if there's no installs row for this game (nothing to update yet) or
    if no recognized fields were passed.

    Used by the Cogwheel Menu: changing Proton version, editing the
    redistributables list, and manually filling in exe/prefix/install paths
    for a game VaultPlay didn't detect (manual registration warning state)
    all go through this single call site.
    """
    updates = []
    params  = []
    for key, value in fields.items():
        if key not in _INSTALL_UPDATABLE_COLS:
            continue
        if key in ("redists", "redists_failed") and isinstance(value, (list, tuple)):
            value = json.dumps(list(value))
        updates.append(f"{key}=?")
        params.append(value)
    if not updates:
        return
    params.append(game_id)
    with get_connection() as conn:
        cursor = conn.execute(
            f"UPDATE installs SET {', '.join(updates)} WHERE game_id=?",
            params
        )
        if launch_overrides is not None and cursor.rowcount:
            write_launch_overrides(conn, game_id, launch_overrides)


def get_install_redists(game_id: int) -> list:
    """Return the stored redists list for a game's install, or [] if unset/unparseable."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT redists FROM installs WHERE game_id=?", (game_id,)
        ).fetchone()
    if not row or not row["redists"]:
        return []
    try:
        data = json.loads(row["redists"])
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


def register_manual_install(game_id: int, exe_path: str = "",
                            wine_prefix: str = "", install_path: str = "") -> None:
    """
    Register a game as installed outside VaultPlay's own install flow (e.g.
    installed by hand, or via Lutris/Steam directly). Creates the `installs`
    row with install_method='manual' if one doesn't already exist, so
    is_installed becomes true and the Cogwheel Menu's warning state can be
    used to fill in / correct the paths afterward.

    Blank fields are allowed — this can be called with nothing filled in yet
    just to flip is_installed on, matching the Cogwheel spec's "game IS
    installed but app doesn't detect it" case where the user registers first
    and fills in details after.
    """
    with get_connection() as conn:
        existing = conn.execute(
            "SELECT id FROM installs WHERE game_id=?", (game_id,)
        ).fetchone()
    if existing:
        update_install_fields(
            game_id,
            exe_path=exe_path, wine_prefix=wine_prefix, install_path=install_path,
        )
        return
    record_install(
        game_id=game_id,
        install_path=install_path,
        wine_prefix=wine_prefix,
        install_method="manual",
        exe_path=exe_path,
    )


# ── current_version_* which represents "best version seen on the NAS") ────────

def set_installed_version(game_id: int, dotted: Optional[str] = None,
                          plain: Optional[str] = None,
                          date: Optional[str] = None):
    """
    Update the installed_version_* columns on `installs` after a base install
    or a successful update apply. Only touches the column(s) actually passed
    (None = leave that column unchanged) — callers pass whichever single
    field the winning detection populated, per detect_version()'s "at most
    one of dotted/plain/date" contract.
    No-op if there's no installs row for this game (nothing to update yet).
    """
    updates = []
    params  = []
    if dotted is not None:
        updates.append("installed_version_dotted=?"); params.append(dotted)
    if plain is not None:
        updates.append("installed_version_plain=?"); params.append(plain)
    if date is not None:
        updates.append("installed_version_date=?"); params.append(date)
    if not updates:
        return
    params.append(game_id)
    with get_connection() as conn:
        cursor = conn.execute(
            f"UPDATE installs SET {', '.join(updates)} WHERE game_id=?",
            params
        )
        if launch_overrides is not None and cursor.rowcount:
            write_launch_overrides(conn, game_id, launch_overrides)


def get_installed_version(game_id: int) -> dict:
    """
    Return {"dotted": str|None, "plain": str|None, "date": str|None} for
    whatever's currently installed. All None if the game isn't installed,
    or if it was installed before this feature existed and nothing has
    triggered a re-detection yet.
    """
    with get_connection() as conn:
        row = conn.execute("""
            SELECT installed_version_dotted, installed_version_plain,
                   installed_version_date
            FROM installs WHERE game_id=?
        """, (game_id,)).fetchone()
    if not row:
        return {"dotted": None, "plain": None, "date": None}
    return {
        "dotted": row["installed_version_dotted"],
        "plain":  row["installed_version_plain"],
        "date":   row["installed_version_date"],
    }
