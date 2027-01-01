"""db.emulator_cfg — split from the former monolithic db.py (code unchanged)."""


import json
import logging
from typing import Optional

from emulation import emulators

log = logging.getLogger(__name__)


from db.core import get_connection


# -- Emulator config (Settings -> Emulation) ----------------------------------
# One row per non-PC platform. See the emulator_config table in _migrate_db().

_EMULATOR_TEXT_COLS = frozenset({
    "emulator_path", "pkg_tool_path", "args_template",
    "save_path_template", "save_notes",
})


def _emulator_cfg_from_row(platform_type: str, row) -> dict:
    """Row -> plain dict, with sane fallbacks for a missing row or NULL cells."""
    cfg = {
        "platform_type":      platform_type,
        "emulator_id":        "",
        "emulator_path":      "",
        "pkg_tool_path":      "",
        "args_template":      emulators.DEFAULT_ARGS,
        "rom_extensions":     emulators.default_extensions(platform_type),
        "save_path_template": "",
        "save_notes":         "",
    }
    if row is None:
        return cfg
    for col in _EMULATOR_TEXT_COLS:
        if row[col] is not None:
            cfg[col] = row[col]
    try:
        if row["emulator_id"] is not None:
            cfg["emulator_id"] = row["emulator_id"]
    except (IndexError, KeyError):
        pass
    raw = row["rom_extensions"]
    if raw is not None:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                cfg["rom_extensions"] = emulators.parse_extensions(parsed)
        except (json.JSONDecodeError, TypeError):
            pass   # corrupt cell -> keep the defaults, never crash the caller
    return cfg


def get_emulator_config(platform_type: str) -> Optional[dict]:
    """Config dict for one platform, or None for PC / an unknown platform."""
    if platform_type not in emulators.EMULATOR_PLATFORMS:
        return None
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM emulator_config WHERE platform_type=?", (platform_type,)
        ).fetchone()
    return _emulator_cfg_from_row(platform_type, row)


def get_all_emulator_configs() -> list:
    """Config dicts for every non-PC platform, in dropdown order (including
    platforms with no emulator yet)."""
    with get_connection() as conn:
        rows = {r["platform_type"]: r
                for r in conn.execute("SELECT * FROM emulator_config").fetchall()}
    return [_emulator_cfg_from_row(pid, rows.get(pid))
            for pid in emulators.EMULATOR_PLATFORMS]


def set_emulator_config(platform_type: str, **fields):
    """
    Partial update of one platform's emulator config - only the fields passed
    are written. Accepted: emulator_path, pkg_tool_path, args_template,
    rom_extensions (a list, or text like ".gba, .gb"), save_path_template,
    save_notes. Raises ValueError for PC / an unknown platform or field.
    """
    if platform_type not in emulators.EMULATOR_PLATFORMS:
        raise ValueError(f"No emulator config for platform: {platform_type!r}")
    updates, params = [], []
    for key, value in fields.items():
        if key == "rom_extensions":
            value = json.dumps(emulators.parse_extensions(value))
        elif key == "emulator_id":
            value = (value or "").strip()
            if not emulators.is_valid_choice(platform_type, value):
                raise ValueError(
                    f"Unknown emulator {value!r} for platform {platform_type!r}")
        elif key in _EMULATOR_TEXT_COLS:
            value = (value or "").strip()
        else:
            raise ValueError(f"Unknown emulator_config field: {key!r}")
        updates.append(f"{key}=?")
        params.append(value)
    if not updates:
        return
    with get_connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO emulator_config (platform_type) VALUES (?)",
            (platform_type,)
        )
        params.append(platform_type)
        conn.execute(
            f"UPDATE emulator_config SET {', '.join(updates)} WHERE platform_type=?",
            params
        )


def get_rom_extensions(platform_type: str) -> list:
    """The platform's accepted ROM extensions (e.g. ['.gba', '.gb']); [] for PC."""
    cfg = get_emulator_config(platform_type)
    if not cfg:
        return []
    exts = list(cfg["rom_extensions"])
    return exts + [x for x in emulators.install_only_extensions(platform_type) if x not in exts]
