"""Hardware matching, conservative recommendations and shared lookup cache."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

tmp = tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name, VAULTPLAY_CONFIG_DIR=tmp.name)
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import db
from launch import compatibility as compat
from launch import launch_options as lo
from launch import protondb

GPU = {"name": "NVIDIA Corporation AD104 [GeForce RTX 4070] [10de:0000]", "vendor": "nvidia"}
CPU = "AMD Ryzen 7 7800X3D 8-Core Processor"


def report(uid, gpu="NVIDIA GeForce RTX 4070", runner="GE-Proton11-3", verdict="yes",
           flags="gamemoderun %command% --launcher-skip"):
    return {"timestamp": "1788888888", "contributor": {"id": uid},
            "device": {"hardwareType": "pc", "inferred": {"steam": {
                "gpu": gpu, "cpu": CPU, "gpuDriver": "NVIDIA 600", "os": "Ubuntu"}}},
            "responses": {"verdict": verdict, "protonVersion": "10.0-5",
                          "answerToWhatGame": "42", "launchOptions": flags,
                          "variant": "notListed", "customProtonVersion": runner}}


class Reports(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(dir=tmp.name))
        os.environ["VAULTPLAY_DB_PATH"] = str(self.base / "test.db")
        db.init_db()
        self.game = db.upsert_game("Test", str(self.base), "Test", "folder", None, 12, "portable", "PC")
        db.upsert_metadata(self.game, {"title": "Test", "steam_app_id": 42})
        self.reports = [report(1), report(2), report(3, verdict="no"),
                        *[report(i, "AMD Radeon RX 7900 XT", "Proton 9.0-4") for i in range(4, 13)]]

    def test_personalized_choice_and_failure_evidence(self):
        self.reports[0]["responses"]["graphicalFaults"] = "yes"
        rows = compat.summarize(self.reports)
        self.assertEqual(protondb.top_version(protondb.count_versions(self.reports)[0]), "9.0")
        choice = compat.recommend(rows, GPU, CPU)
        self.assertEqual((choice["level"], choice["layer"], choice["total"]), (5, "GE-Proton 11", 3))
        self.assertEqual(choice["failed"]["GE-Proton 11"], 1)
        self.assertEqual(choice["issues"], 1)
        self.assertEqual(choice["layer_issues"]["GE-Proton 11"], 1)
        self.assertEqual(choice["option_issues"]["skip_launcher"], 1)
        self.assertEqual(choice["options"], {"gamemode": 2, "skip_launcher": 2})
        self.assertEqual(choice["losses"]["skip_launcher"], 1)
        self.assertEqual(compat.recommend(rows, {"name": "Unrecognized", "vendor": "other"}, CPU)["layer"], "")
        self.assertEqual(compat.recommend(rows[:1], GPU, CPU)["options"], {})
        self.assertNotIn("contributor", rows[0])

    def test_distinct_contributors_and_ties(self):
        sample = [report(1), report(1), report(2, verdict="no")]
        self.assertEqual(len(compat.summarize(sample)), 2)
        self.assertFalse(compat.recommend(compat.summarize(sample), GPU, CPU)["layer"])
        sample = [report(1), report(2), report(3, runner="Proton 9.0"), report(4, runner="Proton 9.0")]
        self.assertFalse(compat.recommend(compat.summarize(sample), GPU, CPU)["layer"])
        sample[2]["device"]["hardwareType"] = "steamDeck"
        self.assertEqual(compat.recommend(compat.summarize(sample), GPU, CPU)["total"], 3)

    def test_repeated_clean_runs_outweigh_issue_only_reports(self):
        sample = [report(i, runner="Proton 10.0") for i in range(3, 6)]
        for row in sample:
            row["responses"]["stabilityFaults"] = "yes"
        sample.extend([report(1, runner="Proton 9.0"), report(2, runner="Proton 9.0")])
        analysis = compat.recommend(compat.summarize(sample), GPU, CPU)
        self.assertEqual(analysis["layer"], "9.0")
        self.assertEqual(analysis["layer_issues"]["10.0"], 3)

    def test_model_family_and_missing_hardware(self):
        rows = compat.summarize([report(1, "NVIDIA GeForce RTX 4070 Laptop GPU"), report(2, "GeForce RTX 4080")])
        self.assertEqual(compat.recommend(rows, GPU, CPU)["level"], 3)
        gpu = {"name": "AMD Radeon RX 7900 XT (radeonsi, gfx1100)", "vendor": "amd"}
        other = compat.summarize([report(1, "AMD Radeon RX 7900 XTX")])[0]
        self.assertEqual(compat.similarity(other, gpu, CPU), 3)
        self.assertEqual(compat.similarity(rows[0], gpu, CPU), 0)
        self.assertEqual(compat.similarity(compat.summarize([{}])[0], gpu, CPU), 0)
        igpu = {"name": "Granite Ridge [Radeon 610M]", "vendor": "amd"}
        self.assertEqual(compat.similarity(dict(other, gpu="AMD Radeon 610M"), igpu, CPU), 5)
        self.assertEqual(compat._cpu_family("Intel(R) Core(TM) i7-13700K"), "corei7")
        self.assertIn("Broad match", compat.match_description(1))

    def test_no_command_import_and_respect_manual_overrides(self):
        flags = "LD_PRELOAD=/evil MALICIOUS=1 PROTON_NO_D3D11=1 %command% --launcher-skip ; another"
        self.assertEqual(compat.recognized_options(flags), ["disable_d3d11", "skip_launcher"])
        self.assertFalse(compat.recognized_options("PROTON_NO_D3D11=1oops %command% --launcher-skip-other"))
        self.assertFalse(compat.recognized_options("%command% PROTON_NO_D3D11=1"))
        initial = {"env_vars": "MY_FLAG=1", "launch_args": "-windowed", "limit_fps": True}
        updated = compat.stage(initial, ["disable_d3d11", "skip_launcher"], True)
        self.assertEqual(compat.stage(updated, ["skip_launcher"], True), updated)
        self.assertEqual(updated["env_vars"], "MY_FLAG=1")
        self.assertTrue(updated["limit_fps"])
        self.assertEqual(updated["launch_args"], "-windowed --launcher-skip")
        self.assertEqual(initial["launch_args"], "-windowed")
        with self.assertRaises(ValueError):
            compat.stage(initial, ["disable_d3d11"], False)
        with patch.object(lo, "detect_gpus", return_value=[{"vendor": "amd"}]), self.assertRaises(ValueError):
            compat.stage(initial, ["hide_nvidia"], True)
        with self.assertRaises(ValueError):
            compat.stage({"env_vars": "PROTON_USE_SDL=0"}, ["sdl"], True)
        with self.assertRaises(ValueError):
            compat.stage({"env_vars": "WINE_FULLSCREEN_FSR=0"}, ["fsr"], True)

    def test_one_request_cached_offline_and_reset_on_rematch(self):
        with patch.object(protondb, "fetch_summary", return_value={"tier": "gold", "total_reports": 20}), \
                patch.object(protondb, "fetch_reports", return_value=self.reports) as fetch:
            protondb.fetch_and_store(self.game, {"reports": 1, "timestamp": 1})
            rows, timestamp = compat.cached(self.game)
            self.assertEqual(len(rows), len(self.reports))
            self.assertTrue(timestamp)
            self.assertEqual(fetch.call_count, 1)
            fetch.return_value = None
            self.assertFalse(protondb.fetch_and_store(self.game)["reports_updated"])
            self.assertEqual(compat.cached(self.game), (rows, timestamp))
            fetch.return_value = []
            self.assertFalse(protondb.fetch_and_store(self.game)["reports_updated"])
            self.assertEqual(compat.cached(self.game), (rows, timestamp))
            self.assertEqual(protondb.recommendations(db.get_game(self.game))[2], "9.0")
        db.upsert_metadata(self.game, {"title": "Another", "steam_app_id": 43})
        self.assertEqual(compat.cached(self.game), ([], ""))
        self.assertFalse(db.update_protondb(self.game, "gold", "9.0", expected_app_id=42,
                                            compatibility_sample=rows))
        self.assertEqual(compat.cached(self.game), ([], ""))

    def test_local_result_does_not_affect_protondb(self):
        db.record_install(self.game, str(self.base), str(self.base / "pfx"), proton_version="GE-Proton11-2")
        db.set_launch_option_overrides(self.game, {"env_vars": "PRIVATE_TOKEN=secret", "disable_d3d11": True})
        compat.record_test(db.get_game(self.game), GPU, {"cpu": CPU, "os": "Linux", "kernel": "6.12"},
                           "Works with issues", "Intro stutters")
        row = compat.local_tests(self.game)[0]
        self.assertEqual(row["runner"], "GE-Proton11-2")
        self.assertNotIn("secret", row["options"])
        self.assertIn("Direct3D 11", row["options"])
        self.assertEqual(compat.cached(self.game), ([], ""))


if __name__ == "__main__":
    unittest.main()
