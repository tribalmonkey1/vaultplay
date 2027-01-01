"""db.settings — split from the former monolithic db.py (code unchanged)."""


import logging
import os


log = logging.getLogger(__name__)


from db.core import get_connection


# Optional fields only. A title match always counts.
SEARCH_FIELDS = {"developer": "true", "publisher": "true", "tags": "false", "description": "false"}


def enabled_search_fields():
    with get_connection() as conn:
        settings = dict(conn.execute("SELECT key,value FROM settings WHERE key GLOB 'search_scope_*'"))
    return [field for field, default in SEARCH_FIELDS.items()
            if settings.get("search_scope_" + field, default) == "true"]


# ── Settings helpers ──────────────────────────────────────────────────────────

def get_setting(key: str, fallback: str = "") -> str:
    with get_connection() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else fallback


def set_setting(key: str, value: str):
    with get_connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (key, value)
        )


def get_all_settings() -> dict:
    with get_connection() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        return {row["key"]: row["value"] for row in rows}


def get_install_paths() -> list:
    """Return the list of configured install paths."""
    import json
    raw = get_setting("install_paths", '["~/Games"]')
    try:
        paths = json.loads(raw)
        return [os.path.expanduser(p) for p in paths]
    except Exception:
        return [os.path.expanduser("~/Games")]


def set_install_paths(paths: list):
    import json
    set_setting("install_paths", json.dumps(paths))
