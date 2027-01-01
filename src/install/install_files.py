"""Keep the working copy available while a game is being reinstalled."""

import logging
import shutil
import tempfile
from pathlib import Path
from typing import Callable, Optional

from install.uninstall_guard import block_reason

log = logging.getLogger(__name__)


def put_folder(dest: Path, game_id: int,
               populate: Callable[[Path], Optional[str]]) -> Optional[str]:
    """Populate a new folder directly, or stage a replacement on the same disk.

    The callback returns an error message on failure. A failed swap must never
    delete the previous copy, even if another process prevents rollback.
    """
    if dest.is_symlink():
        return f"Cannot replace a symbolic link at {dest}."
    if not dest.exists():
        return populate(dest)
    if not dest.is_dir():
        return f"Expected a game folder at {dest}."
    reason = block_reason(str(dest), game_id)
    if reason:
        return reason

    staging = Path(tempfile.mkdtemp(prefix=".vaultplay-replace-", dir=dest.parent))
    new, old = staging / "new", staging / "previous"
    try:
        error = populate(new)
        if error:
            return error
        if new.is_symlink() or not new.is_dir() or not any(new.iterdir()):
            return "The replacement game folder is empty or invalid."
        reason = block_reason(str(dest), game_id)
        if reason:
            return reason
        dest.rename(old)
        try:
            new.rename(dest)
        except OSError:
            try:
                old.rename(dest)
            except OSError as exc:
                return f"Could not restore the previous installation. It is saved in {old}. {exc}"
            raise
        shutil.rmtree(old, ignore_errors=True)
    finally:
        if not old.exists():
            shutil.rmtree(staging, ignore_errors=True)
        else:
            log.warning("Previous game folder retained at %s", old)
    return None
