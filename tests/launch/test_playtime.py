"""No real games, processes, Wine, or wall-clock waits."""
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

home = tempfile.TemporaryDirectory()
os.environ.update(HOME=home.name, VAULTPLAY_CONFIG_DIR=home.name,
                  VAULTPLAY_DB_PATH=home.name + "/v.db")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from launch import playtime


class PlaytimeTests(unittest.TestCase):
    def test_one_process_scan_uses_whole_arguments_and_unambiguous_names(self):
        commands = {
            "100": b"/local/anothergame.exe",
            "101": b"sh\0-c\0wine game.exe -flag",
            "102": b"game.exe\0",
            "103": b"wine64\0Z:\\local\\A\\GAME.exe\0",
            "104": b"C:\\Games\\Demo.exe\0",
            "105": b"emulator\0/local/Example.rom\0",
        }
        def read(path, mode):
            self.assertEqual(mode, "rb")
            return BytesIO(commands[path.split("/")[2]])

        paths = ["/local/A/game.exe", "/local/B/game.exe",
                 "/prefix/drive_c/Games/Demo.exe", "/local/Example.rom"]
        with patch.object(playtime.os, "listdir", return_value=list(commands)) as scan, \
             patch.object(playtime.os, "getpid", return_value=333), \
             patch("builtins.open", side_effect=read) as files:
            found = playtime.running_game_pids(paths)
        scan.assert_called_once_with("/proc")
        self.assertEqual(files.call_count, len(commands))
        self.assertEqual(found, {paths[0]: 103, paths[2]: 104, paths[3]: 105})

    def test_timing_uses_elapsed_at_attach_and_monotonic_duration(self):
        watcher = playtime.PlaytimeWatcher(22, Mock(), "wine", "", elapsed_seconds=65)
        with patch.object(playtime.db, "add_playtime") as record, \
             patch.object(watcher, "_wait_wine"), \
             patch.object(playtime.time, "monotonic", side_effect=[10, 75]):
            watcher.run()
        record.assert_called_once_with(22, 2)

    def test_tracking_timeout_never_kills_the_game(self):
        proc = Mock()
        proc.wait.side_effect = subprocess.TimeoutExpired("game", 0.5)
        watcher = playtime.PlaytimeWatcher(7, proc, "", "")
        with patch.object(playtime.time, "monotonic", side_effect=[0, 86401]):
            watcher._wait_proc()
        proc.kill.assert_not_called()
        with patch.object(playtime.subprocess, "run") as wine:
            watcher.request_kill()
        proc.kill.assert_called_once()
        wine.assert_not_called()

    def test_old_watcher_does_not_unregister_a_relaunch(self):
        from ui.window.playtime import MainWindowPlaytimeMixin
        manager = Mock(_playtime_watchers={})
        first, second = Mock(), Mock()
        for watcher in (first, second):
            MainWindowPlaytimeMixin._register_watcher(manager, 42, watcher, None)
        first.finished.connect.call_args_list[0].args[0]()
        self.assertIs(manager._playtime_watchers[42], second)
        second.finished.connect.call_args_list[0].args[0]()
        self.assertFalse(manager._playtime_watchers)


if __name__ == "__main__":
    unittest.main()
