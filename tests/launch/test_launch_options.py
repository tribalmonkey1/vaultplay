"""Per-game launch settings, from both dialogs to the environment of a fake runner."""
import json
import os
from pathlib import Path
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

home = tempfile.TemporaryDirectory()
os.environ.update(HOME=home.name, VAULTPLAY_CONFIG_DIR=home.name,
                  VAULTPLAY_DB_PATH=home.name + "/library.db", QT_QPA_PLATFORM="offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from PyQt6.QtWidgets import QApplication, QMessageBox
from PyQt6.QtTest import QTest
import db
from storage import dbsafety
from install import installer
from launch import launch_options as lo
from launch import protondb
from install import steamdb
from ui.install.cogwheel_menu import ManageInstallDialog
from ui.detail.launch import GameDetailLaunchMixin
from ui.install.install_dialog import InstallDialog
from ui.install.launch_options_section import LaunchOptionsSection

app = QApplication([])
db.init_db()
db.upsert_category("PC")


class LaunchOptions(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(dir=home.name))
        self.prefix = self.base / "Prefix $5"
        self.prefix.mkdir()
        self.exe = self.base / "Game 100%.exe"
        self.exe.touch()
        self.runner = self.base / "Custom Runner" / "proton"
        self.runner.parent.mkdir()
        self.runner.write_text("""#!/usr/bin/env python3
import json, os, sys
print(json.dumps(dict(args=sys.argv[1:], env={k:os.environ.get(k) for k in
      ['DXVK_CONFIG', 'DXVK_HUD', 'PROTON_LOG', 'VKD3D_FRAME_RATE', 'CUSTOM', 'WINEPREFIX']})))
""")
        self.runner.chmod(0o755)
        self.gid = db.upsert_game(self.base.name, str(self.base / "source"), "Example",
                                  "folder", None, 1, "portable", "PC")
        db.record_install(self.gid, str(self.base), str(self.prefix),
                          exe_path=str(self.exe), proton_version="custom")
        versions = [{"value": "custom", "label": "Custom", "path": str(self.runner.parent)},
                    {"value": "system-wine", "label": "Wine", "path": "wine"}]
        self.enterContext(patch.object(protondb, "_get_cached_installed", return_value=versions))
        self.enterContext(patch.object(installer, "APPS_DIR", self.base / "apps"))
        self.enterContext(patch.object(steamdb, "get_redists_for_install", return_value={"auto": []}))
        for name in ("gamemode_installed", "mangohud_installed", "has_dual_gpu_nvidia",
                     "has_dual_gpu_amd_intel"):
            self.enterContext(patch.object(lo, name, return_value=False))

    def test_hardware_limits_prevent_clicks_and_stale_launch_flags(self):
        with patch.object(lo, "detect_gpus", return_value=[{"vendor": "intel"}]):
            section = LaunchOptionsSection(self.gid)
            section.set_is_proton(True)
            for cb in [section.nvidia_prime_cb, section.dri_prime_cb, section.switches["hide_nvidia"]]:
                self.assertFalse(cb.isEnabled())
                self.assertIn("hardware does not support", cb.toolTip())
                cb.click()
                self.assertFalse(cb.isChecked())
            env = lo.build_command({"hide_nvidia": True, "nvidia_prime": True}, is_proton=True)["env"]
            self.assertNotIn("PROTON_HIDE_NVIDIA_GPU", env)
            self.assertNotIn("__NV_PRIME_RENDER_OFFLOAD", env)
        with patch.object(lo, "detect_gpus", return_value=[]):
            self.assertEqual(lo.hardware_limits(), {})

    @patch.object(lo, "detect_gpus", return_value=[{"vendor": "nvidia"}])
    def test_every_switch_roundtrips_and_proton_options_stay_out_of_wine(self, _):
        self.assertTrue(protondb.uses_proton("custom"))
        section = LaunchOptionsSection(self.gid)
        section.set_is_proton(True)
        for cb in section.switches.values():
            cb.click()
        options = section.validated_options()
        lo.save_effective_options(self.gid, options)
        restored = LaunchOptionsSection(self.gid)
        self.assertEqual(restored.collect(), options)
        env = lo.build_command(options, is_proton=True)["env"]
        for switch in lo.PROTON_SWITCHES + lo.GRAPHICS_SWITCHES:
            self.assertEqual(env[switch.variable], switch.value)
        restored.set_is_proton(False)
        self.assertTrue(restored.proton_only_box.isHidden())
        env = lo.build_command(restored.collect(), is_proton=False)["env"]
        self.assertFalse(any(k.startswith("PROTON_") for k in env))
        self.assertEqual(env["VKD3D_CONFIG"], "nodxr")
        with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes):
            restored.reset_btn.click()
        self.assertTrue(db.get_launch_option_overrides(self.gid))
        self.assertFalse(lo.option_overrides(restored.collect()))

    def test_apply_and_execute_generated_command_and_shortcut(self):
        dialog = ManageInstallDialog(db.get_game(self.gid))
        section = dialog.launch_opts
        self.assertFalse(section.proton_only_box.isHidden())
        section.switches["proton_log"].click()
        section.limit_fps_cb.click()
        section.fps_limit.setValue(72)
        section.dxvk_hud_cb.click()
        section.hud_checks["hud_compiler"].click()
        section.engine_combo.setCurrentIndex(section.engine_combo.findData("unity"))
        section.engine_checks["-force-vulkan"].click()
        section.engine_checks["-force-d3d11"].click()
        self.assertFalse(section.engine_checks["-force-vulkan"].isChecked())
        literal = "a $HOME and 50% `example` 'quote' " + chr(92) + "test"
        section.env_vars_edit.setText(shlex.join(["CUSTOM=" + literal]))
        section.launch_args_edit.setText(shlex.join(["--title=" + literal, "-w", "800"]))
        with patch.object(installer, "rerun_redists") as redists:
            dialog.apply_btn.click()
            for _ in range(100):
                QTest.qWait(15)
                if dialog.apply_btn.isEnabled():
                    break
            self.assertIn("launch options applied", dialog._status_lbl.text())
            redists.assert_not_called()
        row = db.get_game(self.gid)
        desktop = Path(row["desktop_path"])
        self.assertEqual(installer.parse_wine_bin_from_cmd(row["launch_cmd"]), str(self.runner))
        self.assertEqual(db.get_launch_option_overrides(self.gid)["fps_limit"], 72)
        if shutil.which("desktop-file-validate"):
            subprocess.run(["desktop-file-validate", str(desktop)], check=True)
        for cmd in [row["launch_cmd"], dbsafety.parse_desktop(desktop)["Exec"]]:
            data = json.loads(subprocess.check_output(cmd, shell=True, text=True))
            self.assertEqual(data["args"], ["run", str(self.exe), "-force-d3d11",
                                           "--title=" + literal, "-w", "800"])
            self.assertEqual(data["env"]["PROTON_LOG"], "1")
            self.assertEqual(data["env"]["CUSTOM"], literal)
            self.assertEqual(data["env"]["WINEPREFIX"], str(self.prefix / "pfx"))
            self.assertIn("compiler", data["env"]["DXVK_HUD"])
            self.assertIn("maxFrameRate = 72", data["env"]["DXVK_CONFIG"])
            self.assertEqual(data["env"]["VKD3D_FRAME_RATE"], "72")
        section.limit_fps_cb.click()
        section.switches["proton_log"].click()
        installer.regenerate_launch(self.gid, "custom", launch_options=section.validated_options())
        cmd = db.get_game(self.gid)["launch_cmd"]
        self.assertNotIn("PROTON_LOG=1", cmd)
        self.assertNotIn("VKD3D_FRAME_RATE", cmd)

    def test_advanced_validation_and_precedence(self):
        for text in ("invalid", "not-a-key=1", 'NAME="unclosed'):
            with self.assertRaises(ValueError):
                lo.parse_advanced({"env_vars": text})
        with self.assertRaises(ValueError):
            lo.parse_advanced({"launch_args": "x '"})
        with patch.object(lo, "detect_audio_server", return_value="pipewire"):
            env = lo.build_command({"audio_latency_fix": True, "audio_latency_ms": 60,
                                    "proton_log": True, "env_vars": "PROTON_LOG=0"},
                                   is_proton=True)["env"]
        self.assertEqual(env["PIPEWIRE_LATENCY"], "2880/48000")
        self.assertEqual(env["PROTON_LOG"], "0")
        session = lo.resolve_defaults()
        session["engine_args"]["-gl"] = True
        self.assertFalse(lo.resolve_defaults()["engine_args"])

    def test_initial_install_has_lazy_options_and_defers_saving(self):
        dialog = InstallDialog(dict(db.get_game(self.gid)))
        self.assertIsNone(dialog.launch_opts)
        dialog.launch_options_toggle.click()
        dialog.proton_combo.setCurrentIndex(dialog.proton_combo.findData("custom"))
        self.assertFalse(dialog.launch_opts.proton_only_box.isHidden())
        dialog.launch_opts.switches["disable_ntsync"].click()
        dialog.proton_combo.setCurrentIndex(dialog.proton_combo.findData("system-wine"))
        self.assertTrue(dialog.launch_opts.proton_only_box.isHidden())
        dialog.proton_combo.setCurrentIndex(dialog.proton_combo.findData("custom"))
        with patch("ui.install.install_dialog.InstallWorker") as worker:
            dialog._start_install()
        options = worker.call_args.args[1]
        self.assertTrue(options["launch_options"]["disable_ntsync"])
        self.assertFalse(db.get_launch_option_overrides(self.gid))
        source = self.base / "source"
        source.mkdir()
        (source / "Example.exe").touch()
        options.update(game_path=str(self.base / "games"), redists=[], install_tag="portable")
        with patch.object(installer, "create_wine_prefix"), patch.object(installer, "_map_drives_if_auto"), \
             patch.object(installer, "_resolve_install_icon", return_value=""), \
             patch.object(installer, "_install_pending_addons", return_value={"failed": []}):
            result = installer.run_install(self.gid, options)
        self.assertTrue(result["success"], result)
        self.assertIn("PROTON_NO_NTSYNC=1", db.get_game(self.gid)["launch_cmd"])
        self.assertTrue(db.get_launch_option_overrides(self.gid)["disable_ntsync"])

    def test_intel_vga_is_not_mistaken_for_ati_in_compatible(self):
        output = ("00:02.0 VGA compatible controller: Intel Corporation Graphics\n"
                  "03:00.0 3D controller: AMD Radeon\n")
        with patch.object(lo, "_detect_cache", {}), patch.object(lo.shutil, "which", return_value="lspci"), \
             patch.object(lo.subprocess, "run", return_value=Mock(stdout=output)) as scan:
            self.assertEqual([gpu["vendor"] for gpu in lo.detect_gpus()], ["intel", "amd"])
            lo.detect_gpus()
            scan.assert_called_once()

    def test_bare_executable_fallback_uses_saved_options(self):
        lo.save_effective_options(self.gid, {"proton_log": True, "launch_args": "-windowed"})
        view = Mock(_game_id=self.gid)
        GameDetailLaunchMixin._launch_game(view)
        args, kwargs = view._spawn_process.call_args
        self.assertEqual(args[0], [str(self.runner), "run", str(self.exe), "-windowed"])
        self.assertEqual(kwargs["env"]["PROTON_LOG"], "1")

    def test_failed_apply_keeps_old_options(self):
        lo.save_effective_options(self.gid, {"disable_ntsync": True})
        db.update_install_fields(self.gid, wine_prefix="")
        result = installer.regenerate_launch(self.gid, "custom", launch_options={"limit_fps": True})
        self.assertFalse(result["success"])
        self.assertEqual(db.get_launch_option_overrides(self.gid), {"disable_ntsync": True})
        with self.assertRaises(sqlite3.IntegrityError):
            db.update_install_fields(self.gid, launch_overrides={}, install_path=None)
        self.assertEqual(db.get_launch_option_overrides(self.gid), {"disable_ntsync": True})


if __name__ == "__main__":
    unittest.main()
