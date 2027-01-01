"""Two disposable PCs with different database IDs and mount paths, no internet."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch, MagicMock

tmp = tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name, VAULTPLAY_CONFIG_DIR=tmp.name)
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db
from storage import shared_library as share
from catalog import metadata
from media import trailer_frames

COVER = "https://cdn2.steamgriddb.com/grid/test.png"
PICTURE = "https://shared.akamai.steamstatic.com/example.jpg?t=456"
VIDEO = "https://video.akamai.steamstatic.com/store_trailers/game.mp4"
CUSTOM = "https://cdn2.steamgriddb.com/grid/my-custom.png"
AUTO = dict(title="Game", steam_app_id=123, developer="Studio", genres=["RPG"],
            cover_url=COVER, screenshots=[PICTURE])


class Shared(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(dir=tmp.name))
        self.mount = self.base / "mounted"
        self.mount.mkdir()
        self.a = self.pc("a")
        self.root = share.connect(self.mount)
        db.upsert_metadata(self.a, AUTO)
        db.set_trailer(self.a, VIDEO, "steam")
        db.set_media_gallery(self.a, [dict(url=VIDEO, thumbnail_url=PICTURE, type="video", source="steam")])

    def pc(self, name, setup=True):
        os.environ["VAULTPLAY_DB_PATH"] = str(self.base / (name + ".db"))
        os.environ["VAULTPLAY_CACHE_DIR"] = str(self.base / (name + "-cache"))
        db.init_db()
        if not setup:
            return
        if name == "b":
            db.upsert_game("Other", "/tmp/Other", "Other", "local", None, 1, "portable", "Local PC")
        return db.upsert_game("Example", "/" + name + "/PC/Example", "Example", "folder", None, 20, "portable", "PC")

    def test_two_pcs_share_details_art_and_previews_without_credentials(self):
        db.set_setting("sgdb_api_key", "private API key")
        db.set_notes(self.a, "private notes")
        db.set_favorite(self.a, True)
        db.set_save_paths(self.a, "/private/Warrior", "/private/prefix")
        db.set_default_save_profile(self.a, "private-profile")
        db.set_launch_option_overrides(self.a, {"env_vars": "TOKEN=private"})
        image = metadata._cache_path_for_url(COVER)
        image.write_bytes(b"art")
        db.cache_art(COVER, str(image))
        frame = trailer_frames.cached_path(VIDEO)
        frame.parent.mkdir()
        frame.write_bytes(b"preview")
        stats = share.sync(seed=True)
        self.assertEqual((stats["published"], stats["copies"]), (1, 2))
        raw = next((self.root / "games").glob("*.json")).read_text()
        self.assertNotIn("private", raw)
        self.assertNotIn("/a/PC/", raw)
        b = self.pc("b")
        self.assertNotEqual(self.a, b)
        self.assertIsNone(share.location())
        share.connect(self.mount)
        with patch.object(metadata, "fetch_metadata_for_game", side_effect=AssertionError("online")), \
                patch.object(metadata.SESSION, "get", side_effect=AssertionError("online")):
            self.assertEqual(metadata.fetch_all_missing(), 1)
            self.assertEqual(Path(metadata.download_art(COVER)).read_bytes(), b"art")
            self.assertEqual(Path(trailer_frames.frame_for(VIDEO)).read_bytes(), b"preview")
        game = db.get_game(b)
        self.assertEqual((game["title"], game["steam_app_id"], game["developer"]), ("Game", 123, "Studio"))
        self.assertEqual(json.loads(game["screenshots"]), [PICTURE])
        self.assertEqual(db.get_media_gallery(b)[0]["url"], VIDEO)
        self.assertFalse(game["is_favorite"])
        self.assertFalse(db.get_save_paths(b)["save_path"])
        self.assertFalse(metadata._cache_path_for_url(COVER).exists())
        self.assertEqual(db.get_setting("sgdb_api_key"), "")

    def test_newer_records_sync_while_edits_and_pins_remain_local(self):
        share.sync()
        b = self.pc("b")
        share.connect(self.mount)
        self.assertEqual(share.sync()["imported"], 1)
        self.pc("a", False)
        with db.get_connection() as conn:
            conn.execute("UPDATE metadata SET developer='Updated', fetched_at='2030-01-01 00:00:01'")
        share.sync()
        self.pc("b", False)
        self.assertEqual(share.sync()["imported"], 1)
        self.assertEqual(db.get_game(b)["developer"], "Updated")
        db.upsert_metadata(b, dict(AUTO, cover_url=CUSTOM, title="My own title"))
        db.set_metadata_user_edited(b, True)
        db.set_trailer(b, "https://www.youtube.com/watch?v=secret", "youtube", True)
        self.assertEqual(share.sync()["published"], 0)
        self.assertEqual(db.get_game(b)["cover_url"], CUSTOM)
        raw = next((self.root / "games").glob("*.json")).read_text()
        self.assertNotIn("My own", raw)
        self.assertNotIn("secret", raw)
        self.assertNotIn(CUSTOM, raw)
        self.assertIsNone(share._eligible(CUSTOM))

    def test_large_payload_stays_on_share_and_edits_win(self):
        db.upsert_metadata(self.a, dict(AUTO, description="Example description", publisher="Studio",
                                        release_date="2023"))
        db.set_media_gallery(self.a, [dict(url=VIDEO, thumbnail_url=PICTURE, type="video",
                                          source="steam", label="Trailer")])
        share.sync()
        with db.get_connection() as conn:
            row = conn.execute("SELECT description, screenshots, media_gallery FROM metadata").fetchone()
            self.assertEqual(tuple(row), (None, None, None))
        self.assertEqual(db.get_game(self.a)["description"], "Example description")
        self.assertEqual(db.get_media_gallery(self.a)[0]["url"], VIDEO)
        self.assertFalse(db.get_games_missing_details())
        self.assertFalse(db.get_games_missing_steam_details())
        self.assertFalse(db.fill_metadata_gaps(self.a, {"description":"Different"}))
        self.assertEqual(share.sync(seed=True)["current"], 1)
        self.assertEqual(json.loads(db.get_game(self.a)["screenshots"]), [PICTURE])
        db.upsert_metadata(self.a, dict(AUTO, description="My description", screenshots=[CUSTOM]))
        db.set_metadata_user_edited(self.a, True)
        share.sync()
        self.assertEqual(db.get_game(self.a)["description"], "My description")
        self.assertNotIn("My description", next((self.root / "games").glob("*.json")).read_text())

    def test_media_download_reused_and_verified_cleanup(self):
        share.sync()
        resp = MagicMock()
        resp.iter_content.return_value = [b"image"]
        with patch.object(metadata.SESSION, "get", return_value=resp) as get:
            first = Path(metadata.download_art(PICTURE))
            self.assertTrue(first.is_relative_to(self.root))
            self.assertEqual(metadata.download_art(PICTURE), str(first))
            get.assert_called_once()

        local = metadata._cache_path_for_url(PICTURE)
        local.write_bytes(b"different")
        self.assertEqual(share.free_local_copies(), (0, 0))
        local.write_bytes(b"image")
        self.assertEqual(share.free_local_copies(), (1, 5))
        self.assertFalse(local.exists())
        self.assertTrue(first.exists())
        with patch("requests.get") as get:
            self.assertEqual(share.playback_url(VIDEO), VIDEO)
            get.assert_not_called()
            db.set_setting("shared_library_videos", "true")
            movie = get.return_value.__enter__.return_value
            movie.status_code = 200
            movie.headers = {"Content-Type": "video/mp4", "Content-Length": "4"}
            movie.iter_content.return_value = [b"data"]
            path = share.playback_url(VIDEO)
            self.assertEqual(Path(path).read_bytes(), b"data")
            self.assertEqual(share.playback_url(VIDEO), path)
            self.assertEqual(share.playback_url(VIDEO + ".m3u8"), VIDEO + ".m3u8")
            get.assert_called_once()

    def test_unchanged_scans_do_not_reopen_records_and_competing_readers_share_files(self):
        share.sync()
        with patch.object(share, "_read", side_effect=AssertionError("unnecessary read")):
            self.assertEqual(share.sync()["current"], 1)
        calls = []
        def write(path):
            calls.append(path)
            path.write_bytes(b"picture")
        with ThreadPoolExecutor(max_workers=4) as pool:
            paths = list(pool.map(lambda _: share.materialize(COVER, "images", write), range(8)))
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(set(paths)), 1)
        self.assertEqual(Path(paths[0]).read_bytes(), b"picture")

    def test_offline_keeps_local_cache_and_never_recreates_mount(self):
        share.sync()
        self.mount.rename(self.base / "offline")
        local = metadata._cache_path_for_url(COVER)
        local.write_bytes(b"offline")
        db.cache_art(COVER, str(local))
        with self.assertLogs(share.log, level="WARNING"):
            self.assertEqual(share.try_sync(), 0)
        self.assertEqual(metadata.download_art(COVER), str(local))
        self.assertFalse(self.mount.exists())
        self.assertEqual(db.get_game(self.a)["title"], "Game")

    def test_merge_two_stale_clients_and_tied_updates(self):
        def set_facts(values, stamp):
            with db.get_connection() as conn:
                conn.execute("UPDATE metadata SET store_features=?, fetched_at=?",
                             (json.dumps(values), "2030-01-01 00:00:0" + str(stamp)))
        def facts(gid):
            return json.loads(db.get_game(gid)["store_features"])

        original = {"Languages":"English", "OpenCritic":70}
        set_facts(original, 1)
        share.sync()
        b = self.pc("b")
        share.connect(self.mount)
        share.sync()
        self.pc("a", False)
        set_facts(dict(original, OpenCritic=87), 2)
        share.sync()
        self.pc("b", False)
        set_facts(dict(original, Metacritic=82), 4)
        share.sync()
        self.assertEqual(facts(b), dict(original, OpenCritic=87, Metacritic=82))
        self.pc("a", False)
        set_facts({"Achievements":0}, 4)
        share.sync()
        self.assertEqual(facts(self.a), dict(original, OpenCritic=87, Metacritic=82, Achievements=0))
        self.assertEqual(share.sync()["current"], 1)

    def test_review_stale_and_resolved_ids(self):
        share.sync()
        b = self.pc("b")
        share.connect(self.mount)
        db.upsert_metadata(b, dict(AUTO, steam_app_id=999))
        first, = share.sync()["reviews"]
        db.upsert_metadata(b, dict(AUTO, steam_app_id=1001))
        with self.assertRaises(ValueError):
            share.resolve_conflict(first, "local")
        current, = share.sync()["reviews"]
        self.assertEqual(share.resolve_conflict(current, "local"), "published")
        self.pc("a", False)
        review, = share.sync()["reviews"]
        self.assertEqual(share.resolve_conflict(review, "shared"), "imported")
        self.assertEqual(db.get_game(self.a)["steam_app_id"], 1001)

    def test_bad_records_and_conflicts_do_not_replace_local_data(self):
        share.sync()
        path = next((self.root / "games").glob("*.json"))
        before = path.read_text()
        b = self.pc("b")
        share.connect(self.mount)
        db.upsert_metadata(b, dict(AUTO, steam_app_id=999))
        self.assertEqual(share.sync()["conflicts"], 1)
        self.assertEqual(db.get_game(b)["steam_app_id"], 999)
        self.assertEqual(path.read_text(), before)
        path.write_text("{")
        with self.assertLogs(share.log, level="WARNING"):
            self.assertEqual(share.sync()["errors"], 1)
        self.assertEqual(db.get_game(b)["title"], "Game")
        self.assertFalse(share._public("file:///tmp/secret"))
        self.assertFalse(share._public("https://steamstatic.com.example.com/a.jpg"))
        self.assertFalse(share._public(COVER + "?token=private"))
        self.assertFalse(share._public("https://user:password@steamstatic.com/file"))
        with self.assertRaises(ValueError):
            db.maintenance._empty_cache_dir(self.mount)

if __name__ == "__main__":
    unittest.main()
