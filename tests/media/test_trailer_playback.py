"""In-app trailer playback: trailers play in place of the gallery preview
(library games AND wishlist items use the same gallery), autoplay /
mute-on-autoplay settings, the wishlist's stored media gallery, and the
yt-dlp helpers. Uses the real libmpv when it's installed (plays
tests/data/trailer_sample.mp4); without it, checks the external-open
fallback instead."""
import os, sys, tempfile, time
os.environ["QT_QPA_PLATFORM"] = "offscreen"
t = tempfile.mkdtemp()
os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t,
                  XDG_DATA_HOME=t + "/share")
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
SAMPLE = str(Path(__file__).resolve().parents[1] / "data" / "trailer_sample.mp4")
import db; db.init_db()
from PyQt6.QtWidgets import QApplication
app = QApplication([])
ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")

def pump(sec=0.3, until=None):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents(); time.sleep(0.02)
        if until is not None and until():
            return True
    return until() if until else None

# ── shared gallery list ─────────────────────────────────────────────────────
from ui.detail.load import build_gallery_items
g = build_gallery_items([{"type": "video", "url": "S1", "source": "steam"},
                         {"type": "image", "url": "I1", "thumbnail_url": "I1t"}],
                        "https://youtu.be/abc", "youtube", None)
check("primary trailer first, stored gallery after", [i["url"] for i in g],
      ["https://youtu.be/abc", "S1", "I1"])
g = build_gallery_items('[{"type": "video", "url": "S1"}]', "S1", "steam", "S1.jpg")
check("trailer already in the gallery isn't duplicated", ([i["url"] for i in g], g[0]["thumbnail_url"]),
      (["S1"], "S1.jpg"))
g = build_gallery_items(None, "", None, None, '["a.jpg", "b.jpg"]')
check("no gallery → IGDB screenshots", [i["url"] for i in g], ["a.jpg", "b.jpg"])
check("wishlist item with only a trailer still gets a gallery",
      [i["url"] for i in build_gallery_items(None, "T", "steam", "T.jpg")], ["T"])

# ── wishlist media gallery (wishlist_enrich) ────────────────────────────────
from wishlist import wishlist_store as ws, wishlist_enrich as we
from catalog import metadata as md
from media import trailers
from catalog import steam_store
db.set_setting("sgdb_api_key", "K")
db.set_setting("wishlist_path", tempfile.mkdtemp())
md._meta_from_sgdb = lambda m, title, *a: m.update(sgdb_id=5, title=title, steam_app_id=55,
                                                    cover_url="https://img/c.png")
md._LAST_STEAM_NAME[55] = "Gallery Game"
md._art_via_steam = lambda *a, **k: None
steam_store.fill_gaps = lambda m, sid: []
trailers.detect_trailer_for_game = lambda *a: {"url": "https://cdn/m1.m3u8", "source": "steam",
                                               "thumbnail": "https://cdn/m1.jpg"}
built = []
def fake_gallery(sid, shots, primary):
    built.append((sid, primary))
    return [{"type": "video", "url": "https://cdn/m1.m3u8", "thumbnail_url": "https://cdn/m1.jpg",
             "source": "steam", "label": "Trailer"},
            {"type": "video", "url": "https://cdn/m2.m3u8", "thumbnail_url": "https://cdn/m2.jpg",
             "source": "steam", "label": "Trailer 2"},
            {"type": "image", "url": "https://cdn/s1.jpg", "thumbnail_url": "https://cdn/s1t.jpg",
             "source": "steam", "label": "Screenshot 1"}]
trailers.build_media_gallery = fake_gallery
it = ws.add_item("Gallery Game")
found = we.fetch(ws.get_item(it["id"]))
check("fetch builds the gallery from the Steam match (trailer not baked in)", built[-1], (55, None))
we.apply(it["id"], "Gallery Game", found)
saved = ws.get_item(it["id"])
check("gallery saved on the shared wishlist item", len(saved.get("media_gallery") or []), 3)
check("…marked as built for this title", saved["meta"].get("gallery_tried_title"), "Gallery Game")
check("…and as auto-filled (a Refresh can replace it)", "media_gallery" in saved["meta"]["auto"], True)
check("gallery no longer missing afterwards", "media_gallery" in we.missing(saved), False)
old = dict(saved, media_gallery=[], meta={"steam_app_id": 55, "tried_title": "Gallery Game"})
check("item matched before galleries existed → due once for one", "media_gallery" in we.missing(old), True)
check("…but not again once tried", "media_gallery" in
      we.missing(dict(old, meta=dict(old["meta"], gallery_tried_title="Gallery Game"))), False)
check("no Steam match → no gallery fetch of its own", "media_gallery" in
      we.missing(dict(old, meta={"tried_title": "Gallery Game"})), False)
trailers.build_media_gallery = lambda sid, shots, primary: [
    {"type": "video", "url": "https://cdn/m1.m3u8", "source": "steam"}]
it2 = ws.add_item("Gallery Game")
f2 = we.fetch(ws.get_item(it2["id"]))
check("a gallery that's just the trailer isn't stored", "media_gallery" in f2, False)

# ── settings ────────────────────────────────────────────────────────────────
from ui.widgets import SettingsToggle
tg = SettingsToggle(True); tg.setEnabled(False); tg.toggle()
check("a disabled toggle can't be flipped", tg.isChecked(), True)
from ui.settings.settings_view import SettingsView
sv = SettingsView(); sv.resize(1100, 800)
db.set_setting("trailer_autoplay", "false")
sv.load_settings()
check("mute-on-autoplay is disabled while autoplay is off", sv.autoplay_muted_toggle.isEnabled(), False)
sv._autoplay_toggle.toggle()
check("…enabled once autoplay is turned on",
      (db.get_setting("trailer_autoplay"), sv.autoplay_muted_toggle.isEnabled()), ("true", True))
sv._autoplay_toggle.toggle()
check("…and disabled again", sv.autoplay_muted_toggle.isEnabled(), False)
check("defaults: click to play, muted autoplay, software decoding",
      (db.get_setting("trailer_autoplay"), db.get_setting("trailer_autoplay_muted"),
       db.get_setting("trailer_hw_decoding")), ("false", "true", "false"))

# ── yt-dlp helpers ──────────────────────────────────────────────────────────
from media import ytdlp_support as yd
check("YouTube/GOG pages need resolving, Steam streams don't",
      (yd.is_resolvable("https://www.youtube.com/watch?v=x"),
       yd.is_resolvable("https://video.akamai.steamstatic.com/store_trailers/1/2/hls_264_master.m3u8?t=1")),
      (True, False))
info = yd._streams_from_info({"requested_formats": [
    {"url": "V", "vcodec": "avc1.640028", "acodec": "none", "height": 1080,
     "http_headers": {"User-Agent": "UA"}},
    {"url": "A", "vcodec": "none", "acodec": "mp4a.40.2"}]})
check("split 1080p video + audio streams", (info["video"], info["audio"], info["height"]), ("V", "A", 1080))
check("yt-dlp error trimmed for the UI",
      yd.short_error("ERROR: [youtube] abc: Video unavailable (caused by X); please report this"),
      "Video unavailable")
check("auto-update dir is user-writable, outside the AppImage",
      str(yd.user_lib_dir()).startswith(t), True)

# ── the gallery plays in place ──────────────────────────────────────────────
from media import mpv_loader
from ui.detail import detail_media
from ui.detail.detail_media import MediaGalleryWidget
opened = []
detail_media._open_video = lambda url: opened.append(url)
items = [{"type": "video", "url": SAMPLE, "thumbnail_url": None, "source": "steam", "label": "Trailer"},
         {"type": "image", "url": "file:///nonexistent.jpg", "thumbnail_url": None, "label": "Shot"}]
db.set_setting("trailer_autoplay", "false")
gal = MediaGalleryWidget(); gal.resize(854, 600); gal.show()
gal.set_items(items); pump(0.3)
check("click-to-play by default: nothing autoplays", gal.is_playing_video(), False)
gal._on_preview_clicked()
if mpv_loader.available():
    check("clicking the preview plays IN PLACE (player replaces the preview)",
          (gal._stage_lay.currentWidget() is gal._player_holder, gal.player.is_active()), (True, True))
    check("a clicked trailer plays with sound",
          pump(5, lambda: gal.player._state == "playing") and not gal.player._player.mute, True)
    check("frames are rendered into the widget", pump(5, lambda: gal.player._has_frame), True)
    gal.player.toggle_pause(); pump(0.5)
    check("pause", gal.player._state, "paused")
    gal._select(1); pump(0.2)
    check("picking another item stops the trailer and brings the preview back",
          (gal.is_playing_video(), gal._stage_lay.currentWidget() is gal.preview), (False, True))
    db.set_setting("trailer_autoplay", "true"); db.set_setting("trailer_autoplay_muted", "true")
    gal._select(0)
    check("autoplay starts the selected trailer — muted",
          pump(5, lambda: gal.player._state == "playing") and gal.player._player.mute, True)
    db.set_setting("trailer_autoplay_muted", "false")
    gal.set_items(items)
    check("autoplay with mute off plays with sound",
          pump(5, lambda: gal.player._state == "playing") and not gal.player._player.mute, True)
    check("B on a controller stops it", (gal.stop_video(), gal.is_playing_video()), (True, False))
    db.set_setting("trailer_autoplay", "false"); db.set_setting("trailer_autoplay_muted", "true")
    gal._on_preview_clicked(); pump(5, lambda: gal.player._state == "playing")
    gal.player.set_fullscreen(True); pump(0.3)
    check("fullscreen moves the player to its own window",
          (gal.player.is_fullscreen(), gal.player.window() is not gal.window()), (True, True))
    gal.player.set_fullscreen(False); pump(0.3)
    check("…and back into the gallery, still playing",
          (gal.player.parentWidget() is gal._player_holder, gal.player._state), (True, "playing"))
    # timeline: a click jumps there (not just a page step toward it)
    from PyQt6.QtTest import QTest
    from PyQt6.QtCore import Qt as _Qt, QPoint
    gal.player._show_bar(stay=True); pump(0.2)
    sk = gal.player._bar.seek
    sk.setValue(0)
    QTest.mouseClick(sk, _Qt.MouseButton.LeftButton, _Qt.KeyboardModifier.NoModifier,
                     QPoint(int(sk.width() * 0.8), sk.height() // 2))
    check("clicking the timeline jumps to that spot", 700 <= sk.value() <= 900, True)
    pl = gal.player
    check("close button sits in the video's top-right corner",
          (pl.close_btn.isVisibleTo(pl), pl.close_btn.geometry().right() > pl.width() - 30,
           pl.close_btn.geometry().top() < 30), (True, True, True))
    bar_lay = pl._bar.layout()
    check("fullscreen is the last (bottom-right) control in the bar",
          bar_lay.itemAt(bar_lay.count() - 1).widget() is pl._bar.fs_btn, True)
    gal.player.play("/nonexistent/trailer.mp4")
    check("a broken video shows an error with an external-player button",
          pump(5, lambda: gal.player._state == "error") and gal.player._ext_btn.isVisibleTo(gal.player),
          True)
    gal.player._ext_btn.click(); pump(0.2)
    check("…which opens it externally", opened[-1:], ["/nonexistent/trailer.mp4"])
    gal.clear()
    check("loading another game stops playback", gal.is_playing_video(), False)
    # black thumbnail (Steam's first frame of a fade-in) → a real frame
    from media import trailer_frames
    from PyQt6.QtGui import QImage, QPixmap
    blk = os.path.join(t, "black.jpg")
    im = QImage(64, 36, QImage.Format.Format_RGB32); im.fill(0); im.save(blk)
    shot = os.path.join(t, "shot.jpg")
    im2 = QImage(64, 36, QImage.Format.Format_RGB32); im2.fill(0xff3366aa); im2.save(shot)
    check("black detection", (trailer_frames.is_dark(QImage(blk)), trailer_frames.is_dark(QImage(shot))),
          (True, False))
    gal.set_items([{"type": "video", "url": SAMPLE, "thumbnail_url": "https://cdn/black.jpg",
                    "source": "steam", "label": "Trailer"},
                   {"type": "image", "url": "https://cdn/shot.jpg", "thumbnail_url": "https://cdn/shot.jpg"}])
    gal._on_loaded("https://cdn/shot.jpg", shot)
    gal._on_loaded("https://cdn/black.jpg", blk)
    check("while the frame is grabbed, the screenshot stands in (not black)",
          trailer_frames.is_dark(gal.preview._pix), False)
    check("a frame from the video itself replaces the black thumbnail",
          pump(30, lambda: SAMPLE in gal._frame_pix), True)
    check("…and it's not black (skipped the dark opening)",
          (trailer_frames.is_dark(gal._frame_pix[SAMPLE]), gal.preview._pix is gal._frame_pix[SAMPLE]),
          (False, True))
    check("…cached for next time", trailer_frames.cached_path(SAMPLE).is_file(), True)
    from ui.detail.video_player import shutdown_all
    shutdown_all()
else:
    print("(libmpv not installed — checking the fallback only)", mpv_loader.error())
    check("no libmpv → falls back to the external player", opened, [SAMPLE])

print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
