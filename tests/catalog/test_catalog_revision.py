"""End-to-end catalog corrections, network reuse, targeted scans and feed dismissals."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

tmp = tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name, VAULTPLAY_CONFIG_DIR=tmp.name, QT_QPA_PLATFORM="offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from PyQt6.QtWidgets import QApplication
import db
from catalog import metadata
from storage import shared_library
from catalog import steam_store
from catalog import store_extras
from tracking import tracker_rss
from library import scanner
from library import scan_reconcile
from install import installer
from ui.catalog.edit_metadata_dialog import EditMetadataDialog

app = QApplication([])
DETAILS = {"name":"Example", "developers":["One","Two"], "genres":[{"description":"Racing"}],
           "supported_languages":"English", "platforms":{"linux":True},
           "header_image":"https://cdn.steamstatic.com/cover.jpg",
           "categories":[{"description":"Shared/Split Screen Co-op"}]}


class Catalog(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(dir=tmp.name))
        self.gid = self.pc("one")
        net = patch("requests.Session.request",side_effect=AssertionError("unexpected web request"))
        self.net = net.start()
        self.addCleanup(net.stop)

    def tearDown(self):
        self.net.assert_not_called()

    def pc(self, name):
        os.environ["VAULTPLAY_DB_PATH"] = str(self.base/(name+".db"))
        steam_store._cache.clear()
        db.init_db()
        db.set_setting("trailer_auto_fetch","false")
        db.set_setting("protondb_auto_fetch","false")
        return db.upsert_game("Example",str(self.base/name/"PC/Example"),"Example","folder",None,1,"portable","PC")

    def fetch(self, **kw):
        return metadata.fetch_metadata_for_game(self.gid,"","","","alternate",**kw)

    def tags(self):
        return {r["name"]:r for r in db.get_tags_for_game(self.gid)}

    def test_refresh(self):
        gid=self.gid
        with patch.object(steam_store,"get_app_details",return_value=DETAILS):
            self.assertTrue(self.fetch(force_steam_app_id=100))
        self.assertEqual(db.get_game(gid)["developer"],"One, Two")
        self.assertIsNone(db.get_game(gid)["ip_holder"])
        self.assertEqual(self.tags()["Racing"]["personal"],0)
        db.add_tag_to_game(gid,db.get_or_create_tag("Weekend")["id"])
        row = dict(db.get_game(gid))
        with patch.object(steam_store,"get_app_details",return_value=None):
            self.assertFalse(self.fetch(force_steam_app_id=999))
            with patch.object(metadata, "_steam_search_items", return_value=[]):
                self.assertFalse(self.fetch(rematch=True))
            self.assertEqual(row,dict(db.get_game(gid)))
        details = {"name":"New", "genres":[{"description":"Puzzle"}]}
        with patch.object(steam_store,"get_app_details",return_value=details):
            preview = self.fetch(force_steam_app_id=101,preview=True)
            self.assertEqual(row,dict(db.get_game(gid)))
            self.assertTrue(metadata.apply_candidate(preview))
            self.assertEqual(set(self.tags()),{"Weekend","Puzzle"})
            db.remove_tag_from_game(gid,self.tags()["Puzzle"]["id"])
            self.fetch()
            self.assertEqual(set(self.tags()),{"Weekend"})
            db.add_tag_to_game(gid,db.get_or_create_tag(" puzzle ")["id"])
            self.assertEqual(set(self.tags()),{"Weekend","Puzzle"})
            first = self.fetch(preview=True)
            dialog=EditMetadataDialog(gid)
            dialog.title_edit.setText("Private")
            dialog._on_save()
            self.assertFalse(metadata.apply_candidate(first))
            self.assertEqual(db.get_game(gid)["title"],"Private")
            details["developers"]=["Studio"]
            self.assertTrue(self.fetch())
            self.assertEqual(db.get_game(gid)["title"],"Private")
            self.assertEqual(db.get_game(gid)["developer"],"Studio")
            dialog=EditMetadataDialog(gid)
            dialog._unlock["title"].setChecked(True)
            dialog._on_save()
            self.fetch()
            self.assertEqual(db.get_game(gid)["title"],"New")

    def test_shared_store(self):
        mount=self.base/"share"
        mount.mkdir()
        shared_library.connect(mount)
        with patch.object(steam_store,"_request_details",return_value=DETAILS) as api:
            self.assertTrue(self.fetch(force_steam_app_id=100))
            self.gid=self.pc("two")
            shared_library.connect(mount)
            self.assertEqual(shared_library.sync()["imported"],1)
            row=dict(db.get_game(self.gid))
            self.assertEqual(row["cover_url"],DETAILS["header_image"])
            self.assertEqual(json.loads(row["store_features"])["Languages"],"English")
            self.assertIn("local co-op", self.tags())
            self.assertTrue(self.fetch())
            api.assert_called_once_with(100)
            self.assertEqual(len(db.preview_collection({"linux":"Yes","all_tags":["local co-op","split-screen"]})),1)
            self.assertFalse(db.preview_collection({"exclude_tags":["local co-op"]}))
            self.assertTrue(db.preview_collection({"any_tags":["absent","racing"]}))

    def test_private_edits_publish_only_provider_values(self):
        mount = self.base / "store"
        mount.mkdir()
        shared_library.connect(mount)
        db.upsert_metadata(self.gid,dict(title="My private title",cover_url="https://cdn.steamstatic.com/private.jpg",
            steam_app_id=42),protected={"title","cover_url"})
        with patch.object(steam_store,"get_app_details",return_value=DETAILS):
            self.assertTrue(self.fetch())
        self.assertEqual(db.get_game(self.gid)["title"],"My private title")
        self.gid = self.pc("two")
        shared_library.connect(mount)
        self.assertEqual(shared_library.sync()["imported"],1)
        row = db.get_game(self.gid)
        self.assertEqual(row["title"],"Example")
        self.assertEqual(row["cover_url"],DETAILS["header_image"])
        self.assertEqual(json.loads(row["store_features"])["Languages"],"English")
        self.assertNotIn("private",next((shared_library.location()/"games").glob("*.json")).read_text())

    def test_release_stays_private_until_replaced(self):
        mount = self.base / "network"
        mount.mkdir()
        shared_library.connect(mount)
        db.upsert_metadata(self.gid, dict(title="Example", developer="Private", steam_app_id=100),
                           protected={"developer"})
        dlg = EditMetadataDialog(self.gid)
        dlg._unlock["developer"].setChecked(True)
        dlg._on_save()
        shared_library.sync()
        with patch.object(steam_store, "get_app_details", return_value={"name":"Example"}):
            self.assertTrue(self.fetch())
        self.assertEqual(db.get_game(self.gid)["developer"], "Private")
        self.assertTrue(db.get_game(self.gid)["user_edited"])
        self.assertNotIn("Private", next((shared_library.location()/"games").glob("*.json")).read_text())
        with patch.object(steam_store, "get_app_details", return_value=DETAILS):
            self.assertTrue(self.fetch())
        self.assertEqual(db.get_game(self.gid)["developer"], "One, Two")
        self.assertFalse(db.get_game(self.gid)["user_edited"])

    def test_backfill_revision(self):
        db.upsert_metadata(self.gid, dict(title="Example",steam_app_id=1))
        def changed(_):
            db.upsert_metadata(self.gid, dict(title="Other",steam_app_id=2))
            return DETAILS
        with patch.object(steam_store, "get_app_details", side_effect=changed):
            self.assertFalse(metadata.fill_missing_from_steam(self.gid, 1))
        self.assertFalse(db.get_game(self.gid)["developer"])
        self.assertFalse(self.tags())
        with patch.object(steam_store, "get_app_details", return_value=DETAILS):
            self.assertIn("cover_url", metadata.fill_missing_from_steam(self.gid, 2))
        self.assertEqual(db.get_game(self.gid)["cover_url"], DETAILS["header_image"])
        self.assertIn("Racing", self.tags())

    def test_shared_art_options(self):
        mount = self.base / "art"
        mount.mkdir()
        shared_library.connect(mount)
        with patch.object(metadata.SESSION, "get") as get:
            get.return_value.json.return_value = dict(success=True, data=[
                {"id":1, "url":"https://cdn.steamgriddb.com/one.jpg", "style":"alternate"},
                {"id":2, "url":"https://cdn.steamgriddb.com/two.jpg", "style":"official"}])
            first = metadata.sgdb_get_art(44, "secret-one")
            self.gid = self.pc("two")
            shared_library.connect(mount)
            other = metadata.sgdb_get_art(44, "secret-two", "official")
            options = metadata.sgdb_get_art_options("cover", "secret-two", sgdb_id=44)
            self.assertNotEqual(first["cover_url"], other["cover_url"])
            self.assertEqual(len(options["images"]), 2)
            self.assertEqual(get.call_count, 3)
            for record in (shared_library.location()/"public").glob("*.json"):
                self.assertNotIn("secret-", record.read_text())

    def test_gog_link_on_first_steam_match(self):
        db.upsert_metadata(self.gid, dict(title="Other", gog_product_id=5555, description="Old"))
        with patch.object(steam_store, "get_app_details", return_value=DETAILS):
            with patch.object(store_extras, "gog_details", return_value={"title":"Example"}):
                preview = self.fetch(force_steam_app_id=42, preview=True)
                self.assertEqual(preview[1]["gog_product_id"], 5555)
            with patch.object(store_extras, "gog_details", return_value={"title":"Other"}):
                preview = self.fetch(force_steam_app_id=42, preview=True)
                self.assertTrue(preview[3])
                self.assertFalse(preview[1].get("description"))
                self.assertEqual(db.get_game(self.gid)["gog_product_id"], 5555)
                self.assertTrue(metadata.apply_candidate(preview))
                self.assertIsNone(db.get_game(self.gid)["gog_product_id"])

    def test_critic(self):
        db.upsert_metadata(self.gid,dict(title="Game",steam_app_id=1,store_features={"OpenCritic":78}))
        db.set_setting("opencritic_enabled","true")
        with patch.object(steam_store,"get_app_details",return_value=DETAILS), patch.object(store_extras,"critic_score",return_value=None):
            metadata.fill_missing_from_steam(self.gid,1)
            self.assertEqual(metadata.fill_missing_from_steam(self.gid,1),[])
        self.assertEqual(json.loads(db.get_game(self.gid)["store_features"])["OpenCritic"],78)

    def test_chooser(self):
        with patch.object(metadata,"_steam_search_items",side_effect=[[],[{"id":42,"name":"Game"}]]) as get:
            self.assertEqual(metadata.steam_search_results("Game Complete Edition")[0]["id"],42)
            self.assertEqual(get.call_count,2)
        with patch.object(metadata,"_steam_search_items",side_effect=OSError) as get:
            with self.assertRaises(OSError):
                metadata.steam_search_results("Game Complete Edition",strict=True)
            self.assertEqual(get.call_count,1)
        self.assertIsNone(store_extras.gog_hint(dict(category="GOG",folder_name="Example-(2020)")))

    def test_feed(self):
        gid=self.gid
        site=db.get_or_create_version_site_by_base_url("https://example.test",rss_url="https://example.test/rss")
        tracker=db.add_version_tracker(gid,site["id"],"/example")
        db.record_scanned_nas_version(gid,"Example v1.0","1.0",None,None,None)
        db.update_version_tracker_result(tracker["id"],"ok",dotted_version="2.0")
        tracker_rss.save_match(tracker["id"],("Saved URL","Example"))
        self.assertIn(gid,db.get_game_update_ids()["tracker"])
        tracker_rss.dismiss(tracker_rss.matches(gid)[0])
        self.assertNotIn(gid,db.get_game_update_ids()["tracker"])
        db.update_version_tracker_result(tracker["id"],"ok",dotted_version="3.0")
        self.assertIn(gid,db.get_game_update_ids()["tracker"])

    def test_scan_and_installer(self):
        root=self.base/"library"
        cat=root/"PC"
        for name in ("Alpha","Beta","Skip"):
            folder=cat/name
            folder.mkdir(parents=True)
            (folder/"setup.exe").touch()
        (cat/"Skip/.vaultplayignore").touch()
        preview=scanner.scan_nas(str(root),target=str(cat),preview=True)
        self.assertEqual(preview["new"],[("PC","Alpha"),("PC","Beta")])
        scan_reconcile.scan_and_reconcile(str(root),target=str(cat),selected={("PC","Alpha")})
        self.assertEqual({g["folder_name"] for g in db.get_all_games()},{"Example","Alpha"})
        setup=cat/"Alpha"
        (setup/"install.exe").touch()
        self.assertEqual(installer.find_installer_exe(setup,lambda root,choices: choices[0]),setup/"install.exe")
        self.assertIsNone(installer.find_installer_exe(setup,lambda root,choices: None))


if __name__ == "__main__":
    unittest.main()
