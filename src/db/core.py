"""db.core — config paths and the SQLite connection factory."""

import logging
import sqlite3
import os
from pathlib import Path

log = logging.getLogger(__name__)


# Use environment variables set by main.py at startup.
# This guarantees the same absolute path in every thread and every module,
# regardless of cwd, AppImage mount, or Python's idea of home directory.
def _resolve_config_dir() -> Path:
    from core.utils import config_dir
    return config_dir()

def _resolve_db_path() -> Path:
    env = os.environ.get("VAULTPLAY_DB_PATH")
    if env:
        return Path(env)
    return _resolve_config_dir() / "vaultplay.db"

CONFIG_DIR = _resolve_config_dir()
DB_PATH    = _resolve_db_path()


class _Connection(sqlite3.Connection):
    """Each 'with get_connection()' owns a fresh connection. SQLite's default
    context manager ends the transaction but leaves the file open until GC."""

    def __exit__(self, *exc):
        try:
            return super().__exit__(*exc)
        finally:
            self.close()


def get_connection() -> sqlite3.Connection:
    """
    Always open a fresh connection using the env-var path.
    Safe to call from any thread.
    """
    db_path = _resolve_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(db_path),
        factory=_Connection,
        timeout=30,
        check_same_thread=False
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn
