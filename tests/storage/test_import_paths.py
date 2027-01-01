"""Relocate an exported library into a second database with a moved Wine prefix."""
from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

tmp = tempfile.TemporaryDirectory()
base = Path(tmp.name)
os.environ.update(HOME=tmp.name, VAULTPLAY_CONFIG_DIR=tmp.name, VAULTPLAY_DB_PATH=str(base/"one.db"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db
from install import installer
from storage import import_paths as paths
from storage import personal_data as pd
from saves import save_layout
from PyQt6.QtWidgets import QApplication
from ui.settings.import_paths import PathReview

app = QApplication([])


class Paths(unittest.TestCase):
    def test_boundaries_and_preview(self):
        old = base/"old"
        dest = base/"target"
        other = base/"elsewhere"
        dest.mkdir()
        other.mkdir()
        rules = [(str(old), str(dest)), (str(old/"saves"), str(other))]
        data = {"settings":{"install_paths":json.dumps([str(old/"game"),str(base/"older")]),
                           "save_backup_root":str(old/"saves"/"one"), "steam_key":str(old/"key")}}
        new, changes, _, _ = paths.plan(data, ["settings"], rules)
        self.assertEqual(new["settings"]["save_backup_root"], str(other/"one"))
        self.assertEqual(new["settings"]["steam_key"], str(old/"key"))
        self.assertEqual(json.loads(new["settings"]["install_paths"]), [str(dest/"game"),str(base/"older")])
        self.assertEqual(len(changes), 2)
        self.assertIn("old/saves",data["settings"]["save_backup_root"])
        with self.assertRaises(ValueError):
            paths.plan(data, ["settings"], [("/",str(dest))])
        with self.assertRaises(ValueError):
            paths.plan(data, ["settings"], rules + [(str(old),str(other))])
        review = PathReview(None, data, ["settings"], rules)
        review.preview()
        self.assertTrue(review.apply.isEnabled())
        review.table.cellWidget(0,1).setText("bad")
        self.assertFalse(review.apply.isEnabled())

    @patch.dict(os.environ, VAULTPLAY_DB_PATH=str(base/"preflight.db"))
    def test_preflight_keeps_install_addons_and_saves(self):
        db.init_db()
        folder = base / "keep"
        folder.mkdir()
        exe = folder / "keep.exe"
        exe.touch()
        gid = db.upsert_game("Keep", str(folder), "Keep", "folder", None, 1, "portable", "PC")
        db.record_install(gid, str(folder), str(folder/"prefix"), exe_path=str(exe))
        db.set_save_paths(gid, save_path=str(folder/"backup"), save_source_path=str(folder/"saves"))
        db.mark_addon_installed(db.upsert_addon(gid, "update", str(folder), "update.zip", "zip"))
        data = pd.export_data()
        before = pd._install_row(gid)
        for bad in ({"exe_path":str(folder/"missing.exe")}, {"wine_prefix":str(exe)},
                    {"proton_version":"unavailable-runner-xyz"}, {"launch_cmd":"unclosed '"}):
            data["installs"]["installs"][0].update(bad)
            data["library"]["games"][0]["state"]["save_path"] = "/incorrect"
            rep = pd.import_data(data)
            self.assertTrue(rep["skipped_installs"])
            self.assertNotIn(gid, rep["installs"])
            self.assertEqual(pd._install_row(gid), before)
            self.assertEqual(db.get_save_paths(gid)["save_path"], str(folder/"backup"))
            self.assertTrue(db.get_addons_for_game(gid)[0]["installed"])
            data = pd.export_data()
        other = folder / "other.exe"
        other.touch()
        data["installs"]["installs"][0]["exe_path"] = str(other)
        rep = pd.import_data(data)
        other.unlink()
        with self.assertLogs(pd.log, level="WARNING"):
            result = pd.restore_installs(rep["installs"], previous=rep["previous"])
        self.assertIn("Kept previous installation", result["errors"][0])
        self.assertEqual(pd._install_row(gid), before)
        self.assertTrue(db.get_addons_for_game(gid)[0]["installed"])

    @patch.dict(os.environ, VAULTPLAY_DB_PATH=str(base/"desktop.db"))
    def test_distinct_shortcuts(self):
        db.init_db()
        with patch.object(installer, "APPS_DIR", base/"duplicates"):
            def shortcut(cmd, gid=None):
                return Path(installer.create_direct_desktop("Same Game", cmd, game_id=gid))
            a, b = shortcut("first", 1), shortcut("second", 2)
            self.assertNotEqual(a, b)
            self.assertIn("first", a.read_text())
            self.assertEqual(shortcut("changed", 1), a)
            self.assertIn("second", b.read_text())
            self.assertNotEqual(shortcut("first"), shortcut("second"))
            a.write_text("[Desktop Entry]\nExec=vendor\n")
            self.assertNotEqual(shortcut("retry", 1), a)
            self.assertIn("vendor", a.read_text())

    def test_repair(self):
        db.init_db()
        old = base/"old mount"
        new = base/"new mount"
        backup = base/"user saves"
        backup.mkdir()
        prefix = new/"prefixes/Example"
        source = prefix/"drive_c/Game/Saves"
        dest = save_layout.main_dir(backup,"Example")
        for folder in (source.parent, dest, prefix/"dosdevices",new/"games",new/"library/PC/Example"):
            folder.mkdir(parents=True)
        (prefix/"system.reg").touch()
        moved_desktop = new/"launch.desktop"
        moved_desktop.write_text("[Desktop Entry]\nName=Example\nX-VaultPlay=true\nExec=OLD\n")
        moved_desktop.chmod(0o755)
        (new/"games/game.exe").touch()
        (dest/"slot").write_text("keep")
        (prefix/"dosdevices/d:").symlink_to(old)
        source.symlink_to(save_layout.main_dir(old/"backup","Example"))
        db.set_setting("nas_path", str(old/"library"))
        db.set_setting("save_backup_enabled", "true")
        db.set_setting("save_backup_root", str(old/"backup"))
        gid = db.upsert_game("Example", str(old/"library/PC/Example"), "Example","folder",None,1,"portable","PC")
        db.record_install(gid,str(old/"games"),str(old/"prefixes/Example"),exe_path=str(old/"games/game.exe"),
                          desktop_path=str(old/"launch.desktop"),launch_cmd="wine OLD",proton_version="system-wine")
        db.set_save_paths(gid,save_path=str(save_layout.main_dir(old/"backup","Example")),
                          save_source_path=str(old/source.relative_to(new)))
        db.add_save_extra_path(gid, str(old/"prefixes/Example/drive_c/Game/file"), str(old/"backup/file"))
        data = pd.export_data()
        os.environ["VAULTPLAY_DB_PATH"] = str(base/"other.db")
        db.init_db()
        db.upsert_game("Example",str(old/"library/PC/Example"),"Example","folder",None,1,"portable","PC")
        rules = [(str(old),str(new)),(str(old/"backup"),str(backup))]
        pd.import_data(data)
        rep = pd.import_data(data,mappings=rules)
        gid, = rep["installs"]
        self.assertEqual(db.get_game(gid)["nas_path"],str(new/"library/PC/Example"))
        self.assertEqual(db.get_save_paths(gid)["save_path"],str(dest))
        self.assertEqual(db.get_save_extra_paths(gid), [
            dict(source_path=str(prefix/"drive_c/Game/file"),canonical_path=str(backup/"file"))])
        with patch.object(installer,"APPS_DIR",base/"shortcuts"), patch.object(installer,"extract_exe_icon",return_value=""):
            repaired = pd.restore_installs([gid],mappings=rules,rebuild=rep["rebuild"])
        self.assertFalse(repaired["errors"],repaired)
        self.assertTrue(source.is_symlink() and source.samefile(dest),repaired)
        self.assertTrue((prefix/"dosdevices/d:").samefile(new))
        desk = Path(db.get_game(gid)["desktop_path"]).read_text()
        self.assertIn("new mount",desk)
        self.assertNotIn("old mount",desk)
        self.assertEqual(moved_desktop.read_text(), desk)
        self.assertTrue(os.access(moved_desktop, os.X_OK))
        vendor = "[Desktop Entry]\nName=Example\nExec=vendor\n"
        moved_desktop.write_text(vendor)
        paths.repair_launcher(moved_desktop, db.get_game(gid)["desktop_path"], rules)
        self.assertEqual(moved_desktop.read_text(), vendor)
        source.unlink()
        source.mkdir()
        (source/"local").write_text("do not touch")
        with patch.object(installer,"APPS_DIR",base/"shortcuts"):
            again = pd.restore_installs([gid],mappings=rules)
        self.assertTrue(again["saves_need_confirm"])
        self.assertEqual((source/"local").read_text(),"do not touch")
        self.assertEqual((dest/"slot").read_text(),"keep")


if __name__ == "__main__":
    unittest.main()
