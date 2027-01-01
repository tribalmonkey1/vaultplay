"""Per-install menu launchers that use the normal Play flow, including save protection."""
from pathlib import Path
import re
import shlex
import sys
import uuid

import db
from core.paths import SOURCE_DIR


def token_for(game_id):
    with db.get_connection() as conn:
        row = conn.execute("SELECT profile_token FROM installs WHERE game_id=?", (game_id,)).fetchone()
        return row[0] if row else None


def command(token):
    from core.desktop_integration import current_appimage
    image = current_appimage()
    argv = [image] if image else [sys.executable, str(SOURCE_DIR / "main.py")]
    return shlex.join([*argv, "--launch-profile", token])


def configure(game_id, enabled):
    """Only change the menu entry. The saved runner command remains the source of truth."""
    from install import installer
    from saves import save_profiles
    with save_profiles._locked(game_id) as (original, active, source, data):
        save_profiles._check_stopped(game_id)
        game = db.get_game(game_id)
        if not game or not game["is_installed"] or not game["launch_cmd"]:
            raise ValueError("Set up a game launcher in Manage Install first.")
        if enabled:
            save_profiles._validate_link(source, save_profiles._folder(original, active))
            if not save_profiles.managed(original):
                save_profiles._persist(original, data)
        token = (token_for(game_id) or uuid.uuid4().hex) if enabled else ""
        path = installer.create_direct_desktop(
            game["title"] or game["display_name"] or game["folder_name"], game["launch_cmd"],
            game["launch_cwd"] or "", game["launch_icon"] or "", game_id=game_id, profile_token=token)
        with db.get_connection() as conn:
            changed = conn.execute("""UPDATE installs SET desktop_path=?,profile_token=?
                WHERE game_id=? AND launch_cmd=?""", (path, token or None, game_id, game["launch_cmd"]))
            if not changed.rowcount:
                raise ValueError("The installation changed. Reopen Save profiles.")


def launch(window, token):
    """Only accept a local, active installation. Never execute arguments from a shortcut."""
    from saves import save_profiles
    from PyQt6.QtWidgets import QApplication, QMessageBox
    if not re.fullmatch("[0-9a-f]{32}", token):
        return
    try:
        if QApplication.activeModalWidget() or window._currently_playing_game_id is not None:
            raise ValueError("Finish the current dialog or game before launching another profile.")
        with db.get_connection() as conn:
            row = conn.execute("""SELECT i.game_id FROM installs i JOIN active_games g ON g.id=i.game_id
                                  WHERE i.profile_token=?""", (token,)).fetchone()
        if not row:
            raise ValueError("This shortcut is no longer active. Recreate it in Save profiles.")
        gid = row[0]
        if not save_profiles.managed(db.get_save_paths(gid)["save_path"]):
            raise ValueError("The profile index is unavailable. Check the backup location.")
        save_profiles._check_stopped(gid)
        window._show_game_detail(gid)
        if window.detail_view._game_id == gid:
            window.detail_view._on_launch_clicked()
    except (ValueError, OSError) as exc:
        QMessageBox.warning(window, "Save profile unavailable", str(exc))


def forward(token):
    """Send just the local install token to an already running VaultPlay."""
    from PyQt6.QtNetwork import QLocalSocket
    socket = QLocalSocket()
    socket.connectToServer(str(db.CONFIG_DIR / "profile.sock"))
    if not socket.waitForConnected(400):
        return False
    socket.write(token.encode("ascii") + b"\n")
    socket.flush()
    if socket.bytesToWrite():
        socket.waitForBytesWritten(1000)
    socket.disconnectFromServer()
    return True


def listen(window):
    """User-only local socket. Accept one bounded launch request per connection."""
    from PyQt6.QtCore import QTimer, QLockFile
    from PyQt6.QtNetwork import QLocalServer
    path = str(db.CONFIG_DIR / "profile.sock")
    lock = QLockFile(path + ".lock")
    if not lock.tryLock(0):
        return
    server = QLocalServer(window)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if Path(path).is_socket() and not Path(path).is_symlink():
        QLocalServer.removeServer(path)
    if not server.listen(path):
        lock.unlock()
        return
    from PyQt6.QtCore import QCoreApplication
    QCoreApplication.instance().aboutToQuit.connect(server.close)
    QCoreApplication.instance().aboutToQuit.connect(lock.unlock)
    window._profile_server = server
    window._profile_server_lock = lock

    def connected():
        sock = server.nextPendingConnection()
        sock.setReadBufferSize(34)

        def receive():
            if not sock.canReadLine() and sock.bytesAvailable() < 33:
                return
            line = bytes(sock.read(34))
            sock.disconnectFromServer()
            if re.fullmatch(rb"[a-f0-9]{32}\n", line):
                window.show()
                window.raise_()
                window.activateWindow()
                launch(window, line[:-1].decode("ascii"))

        sock.disconnected.connect(sock.deleteLater)
        sock.readyRead.connect(receive)
        QTimer.singleShot(3000, sock.abort)
        receive()

    server.newConnection.connect(connected)
