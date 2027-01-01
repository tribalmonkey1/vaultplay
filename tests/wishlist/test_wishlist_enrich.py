"""Wishlist items fetch their own metadata, art and trailer: right away when
added, again on a new title, every 2 weeks while something's missing — and
never over anything typed in."""
import os, sys, tempfile, datetime
os.environ["QT_QPA_PLATFORM"] = "offscreen"
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t)
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db; db.init_db()
from wishlist import wishlist_store as ws, wishlist_enrich as we
from catalog import metadata as md
from media import trailers
from catalog import steam_store
ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")

NOW = datetime.datetime(2026, 12, 4, 12, 0)
ago = lambda d: (NOW - datetime.timedelta(days=d)).isoformat(timespec="seconds")
db.set_setting("sgdb_api_key", "K")
db.set_setting("wishlist_path", tempfile.mkdtemp())

# ── when it's due ────────────────────────────────────────────────────────────
blank = {"id": "a", "title": "Game", "meta": {}}
check("new item → due", we.is_due(blank, NOW), True)
check("tried for this title 13 days ago → not; 14 → due",
      (we.is_due(dict(blank, meta={"tried_title": "Game", "tried_at": ago(13)}), NOW),
       we.is_due(dict(blank, meta={"tried_title": "Game", "tried_at": ago(14)}), NOW)), (False, True))
check("renamed → due right away", we.is_due(dict(blank, meta={"tried_title": "Old", "tried_at": ago(1)}), NOW), True)
full = dict(blank, cover_url="c", hero_url="h", description="d", developer="x", publisher="y",
            genres=["RPG"], release_date="2027", trailer_url="t")
check("nothing missing → never fetched", we.is_due(full, NOW), False)
check("a pinned 'no trailer'… (manual override) isn't fetched over",
      "trailer_url" in we.missing(dict(full, trailer_url="", trailer_manual_override=True)), False)
db.set_setting("trailer_auto_fetch", "false")
check("trailer auto-fetch off in Settings → not wanted", "trailer_url" in we.missing(dict(full, trailer_url="")), False)
db.set_setting("trailer_auto_fetch", "true")

# ── fetching: the library's steps, blanks only ───────────────────────────────
calls = []
def fake_sgdb(m, title, key, style, force, alt, year):
    calls.append(("sgdb", title, year))
    m.update(sgdb_id=42, title=title, cover_url="https://img/cover.png", hero_url="https://img/hero.png",
             logo_url="https://img/logo.png", steam_app_id=777)
    md._LAST_STEAM_NAME[777] = title            # Steam's name for it (the search caches it)
def fake_fill(m, title, cat, force):
    m.setdefault("description", "A sci-fi game."); m.setdefault("developer", "Studio")
    m.setdefault("publisher", "Pub"); m.setdefault("genres", ["Action"])
    m.setdefault("release_date", "March 14, 2027")
md._meta_from_sgdb = fake_sgdb
md._art_via_steam = lambda *a, **k: None
steam_store.fill_gaps = lambda m, sid: fake_fill(m, None, None, None)
trailers.detect_trailer_for_game = lambda sid, title, dev, pub, year: (
    calls.append(("trailer", sid, title)), {"url": "https://yt/abc", "source": "steam"})[1]
it = ws.add_item("Tides of Annihilation", release_date="", developer="My Studio Typed")
found = we.fetch(ws.get_item(it["id"]))
check("found art, details, trailer — but not over the typed developer",
      (found["cover_url"], found["hero_url"], "developer" in found, found["publisher"],
       found["release_date"], found["trailer_url"], found["sgdb_id"], found["steam_app_id"]),
      ("https://img/cover.png", "https://img/hero.png", False, "Pub", "March 14, 2027",
       "https://yt/abc", 42, 777))
check("trailer looked up with the Steam App ID found", ("trailer", 777, "Tides of Annihilation") in calls, True)
calls.clear()
it2 = ws.add_item("Dead Space", release_date="Winter 2029")
we.fetch(ws.get_item(it2["id"]))
check("the release date's year is passed as the match hint", calls[0], ("sgdb", "Dead Space", 2029))

# ── saving: blanks only, an edit made meanwhile wins ─────────────────────────
ws.update_item(it["id"], publisher="Typed Meanwhile")
filled = we.apply(it["id"], "Tides of Annihilation", found, NOW)
saved = ws.get_item(it["id"])
check("filled the blanks", sorted(filled),
      sorted(["cover_url", "hero_url", "description", "genres", "release_date", "trailer_url"]))
check("…not what was typed (before or during the fetch)",
      (saved["developer"], saved["publisher"]), ("My Studio Typed", "Typed Meanwhile"))
check("trailer marked as found, not pinned", (saved["trailer_source"], saved["trailer_manual_override"]), ("steam", False))
check("remembers what it filled and when", (sorted(saved["meta"]["auto"]), saved["meta"]["tried_title"],
      saved["meta"]["sgdb_id"]), (sorted(filled), "Tides of Annihilation", 42))
check("not due again (developer/publisher were typed, so nothing's missing)", we.is_due(saved), False)
ws.update_item(it2["id"], title="Dead Space Remake")
check("a fetch for the old title is thrown away", we.apply(it2["id"], "Dead Space", found, NOW), [])

# ── editing in the dialog ────────────────────────────────────────────────────
x = we.fields_after_edit(saved, {"title": "Tides of Annihilation", "genres": ["RPG"],
                                 "cover_url": saved["cover_url"]})
check("a field you change stops being auto (same title: nothing cleared)",
      ("genres" in x["meta"]["auto"], "cover_url" in x["meta"]["auto"], set(x) - {"meta"}), (False, True, set()))
x = we.fields_after_edit(saved, {"title": "Tides of Annihilation 2", "genres": ["RPG"],
                                 "cover_url": saved["cover_url"]})
check("new title: auto-filled fields cleared (not your genre edit), fetch reset",
      (x.get("cover_url"), x.get("trailer_url"), "genres" in x, x["meta"]["auto"], "tried_title" in x["meta"]),
      ("", "", False, [], False))

# ── the worker ───────────────────────────────────────────────────────────────
it3 = ws.add_item("Some Upcoming Game", release_date="TBA")
got = []
w = we.WishlistMetaWorker([it3["id"]]); w.finished.connect(lambda n: got.append(n)); w.run()
g3 = ws.get_item(it3["id"])
check("worker fetched and saved it", (got, g3["cover_url"], g3["description"]), ([1], "https://img/cover.png", "A sci-fi game."))
check("…kept your TBA (only blanks are filled)", g3["release_date"], "TBA")
md._meta_from_sgdb = lambda m, *a: None                          # still nothing out there
steam_store.fill_gaps = lambda *a: []
trailers.detect_trailer_for_game = lambda *a: None
it4 = ws.add_item("Unannounced Thing", release_date="")
we.WishlistMetaWorker([it4["id"]]).run()
g4 = ws.get_item(it4["id"])
check("nothing found: attempt recorded, retried in 2 weeks",
      (g4["meta"]["tried_title"], we.is_due(g4), we.is_due(g4, datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) + datetime.timedelta(days=15))),
      ("Unannounced Thing", False, True))
check("scheduled run picks up only due items", [i["title"] for i in we.items_due()], ["Dead Space Remake"])

# ── Refresh Metadata ─────────────────────────────────────────────────────────
md._meta_from_sgdb = lambda m, title, *a: m.update(sgdb_id=99, title=title, cover_url="https://img/right.png",
                                                    steam_app_id=555)
md._LAST_STEAM_NAME[555] = "Refresh Me"
steam_store.fill_gaps = lambda m, sid: m.setdefault("description", "The right game.")
trailers.detect_trailer_for_game = lambda *a: None
r = ws.add_item("Refresh Me", release_date="2027", developer="Typed Dev")
ws.update_item(r["id"], extra={"cover_url": "https://img/wrong.png", "description": "Wrong game.",
                               "publisher": "Wrong Pub", "trailer_url": "https://yt/wrong",
                               "trailer_source": "youtube",
                               "meta": {"auto": ["cover_url", "description", "publisher", "trailer_url"],
                                        "tried_title": "Refresh Me", "tried_at": ago(1), "sgdb_id": 1}})
check("not due on its own (tried yesterday) — refresh runs anyway", we.is_due(ws.get_item(r["id"]), NOW), False)
we.WishlistMetaWorker([r["id"]], force=True).run()
g = ws.get_item(r["id"])
check("refresh: auto-filled art/description replaced by the new match",
      (g["cover_url"], g["description"], g["meta"]["sgdb_id"]), ("https://img/right.png", "The right game.", 99))
check("refresh: auto fields the new match lacks are cleared (wrong publisher/trailer gone)",
      (g["publisher"], g["trailer_url"], "publisher" in g["meta"]["auto"]), ("", "", False))
check("refresh: typed developer untouched", g["developer"], "Typed Dev")
md._meta_from_sgdb = lambda m, *a: None                       # e.g. network down
steam_store.fill_gaps = lambda *a: []
we.WishlistMetaWorker([r["id"]], force=True).run()
check("a refresh that finds nothing changes nothing", ws.get_item(r["id"])["cover_url"], "https://img/right.png")
we._refreshing.add(r["id"])
check("already refreshing → not started twice", we.refresh([r["id"]]), None)
we._refreshing.clear()

# ── strict matching: a typed title means that exact game ─────────────────────
check("same title", [we.same_title("Divinity", x) for x in
      ("Divinity", "Divinity™", "Divinity: Original Sin - Enhanced Edition", "DIVINITY")], [True, True, False, True])
check("spelling differences are fine; a different subtitle isn't",
      (we.same_title("Baldurs Gate 3", "Baldur's Gate III"), we.same_title("Hades II", "Hades 2"),
       we.same_title("Crimson Desert", "Crimson Desert Deluxe Edition"),
       we.same_title("Elden Ring", "ELDEN RING NIGHTREIGN")), (True, True, True, False))
def sgdb_old_game(m, title, *a):
    m.update(sgdb_id=7, title="Divinity: Original Sin - Enhanced Edition", cover_url="https://img/dos.png",
             steam_app_id=373420)
md._meta_from_sgdb = sgdb_old_game
md._LAST_STEAM_NAME[373420] = "Divinity: Original Sin - Enhanced Edition"
from catalog import steam_store
steam_store.fill_gaps = lambda m, sid: (_ for _ in ()).throw(AssertionError("store page of a rejected match"))
trailers.detect_trailer_for_game = lambda sid, *a: {"url": "https://yt/dos", "source": "youtube"} if sid else None
dv_item = ws.add_item("Divinity", release_date="")
f = we.fetch(ws.get_item(dv_item["id"]))
check("'Divinity' doesn't take Original Sin's art, App ID or store page", f, {"_rejected": True})
ws.update_item(dv_item["id"], extra={"cover_url": "https://img/dos.png", "release_date": "October 27, 2015",
               "description": "Gather your party…", "meta": {"auto": ["cover_url", "release_date", "description"],
               "tried_title": "Divinity", "tried_at": ago(1)}})
we.WishlistMetaWorker([dv_item["id"]], force=True).run()
g = ws.get_item(dv_item["id"])
check("Refresh on an already-wrong match clears it", (g["cover_url"], g["release_date"], g["description"]), ("", "", ""))
# year: a typed date years after the match's release → an older game of that name
md._meta_from_sgdb = lambda m, title, *a: m.update(sgdb_id=8, title="Remnant", cover_url="https://img/r.png",
                                                    steam_app_id=1)
md._LAST_STEAM_NAME[1] = "Remnant"
steam_store.fill_gaps = lambda m, sid: m.update(release_date="August 20, 2019") or ["release_date"]
yr = ws.add_item("Remnant", release_date="2027")
check("typed 2027, match released 2019 → rejected", we.fetch(ws.get_item(yr["id"])), {"_rejected": True})
# Steam trailer: its still is kept for the page
md._meta_from_sgdb = lambda m, title, *a: m.update(sgdb_id=9, title=title, steam_app_id=2)
md._LAST_STEAM_NAME[2] = "Thumb Game"
steam_store.fill_gaps = lambda m, sid: []
trailers.detect_trailer_for_game = lambda *a: {"url": "https://cdn.steam/movie.webm",
                                               "thumbnail": "https://cdn.steam/movie.jpg", "source": "steam"}
th = ws.add_item("Thumb Game")
we.WishlistMetaWorker([th["id"]]).run()
gt = ws.get_item(th["id"])
check("Steam trailer saved with its still", (gt["trailer_url"], gt["trailer_thumbnail"]),
      ("https://cdn.steam/movie.webm", "https://cdn.steam/movie.jpg"))

# ── dialog + page ────────────────────────────────────────────────────────────
from PyQt6.QtWidgets import QApplication
app = QApplication([])
started = []
class _W:
    class finished:
        connect = staticmethod(lambda f: None)
we.start = lambda ids=None, force=False: (started.append(ids), _W())[1]
from ui.wishlist.wishlist_dialog import WishlistItemDialog
dlg = WishlistItemDialog(item=ws.get_item(it["id"]))
dlg._on_save()
s1 = ws.get_item(it["id"])
check("saving the dialog unchanged keeps the found trailer automatic",
      (s1["trailer_url"], s1["trailer_source"], s1["trailer_manual_override"]), ("https://yt/abc", "steam", False))
check("…keeps the found cover", s1["cover_url"], "https://img/cover.png")
check("…and asks for a fetch of whatever's still blank", started, [[it["id"]]])
dlg = WishlistItemDialog(item=s1)
dlg.title_edit.setText("Tides of Annihilation Remastered"); dlg._on_save()
s2 = ws.get_item(it["id"])
check("renamed in the dialog: old auto art cleared, typed developer kept",
      (s2["cover_url"], s2["hero_url"], s2["description"], s2["developer"]), ("", "", "", "My Studio Typed"))
from ui.detail.game_detail import GameDetailView
dv = GameDetailView(); dv.resize(1200, 800); dv.show()
ws.update_item(it["id"], extra={"description": "Fetched blurb."})
dv.load_wishlist_item(it["id"]); app.processEvents()
check("page shows the description under About", (dv.desc_label.text(), dv.desc_label.isVisibleTo(dv)), ("Fetched blurb.", True))
dv.load_wishlist_item(it4["id"]); app.processEvents()
check("no description → no About section", dv.desc_label.isVisibleTo(dv), False)
dv.load_wishlist_item(th["id"]); app.processEvents()
check("page shows the Steam trailer's still (not an empty frame)",
      (dv.media_gallery._items[0]["url"], dv.media_gallery._items[0]["thumbnail_url"]),
      ("https://cdn.steam/movie.webm", "https://cdn.steam/movie.jpg"))
check("wishlist trailer is in the same media gallery as library games",
      (dv.media_gallery.isVisibleTo(dv), dv._screenshots_title.isVisibleTo(dv)), (True, True))
check("page has Refresh Metadata in wishlist mode", dv.wishlist_refresh_btn.isVisibleTo(dv), True)
dv._on_wishlist_refresh_clicked()
check("clicking it refreshes this game and shows it's working",
      (started[-1], dv.wishlist_refresh_btn.text(), dv.wishlist_refresh_btn.isEnabled()),
      ([th["id"]], "🔄  Refreshing…", False))
from ui.wishlist.wishlist_view import WishlistView, sort_items, matches_search
from ui.library.library_view import LibraryView
lv = LibraryView(); wv = WishlistView(); wv.attach_library(lv); wv.resize(1200, 700); wv.show()
lv.show_status("Wishlist metadata 3/82 — Divinity")
check("progress shows in the same strip as the library's",
      (wv.status_bar.text(), wv.status_bar.isVisibleTo(wv)), ("Wishlist metadata 3/82 — Divinity", True))
lv._hide_status()
check("…and hides with it", wv.status_bar.isVisibleTo(wv), False)
check("the old filter-bar progress note is gone", wv._note.text(), WishlistView._NOTE)
db.add_notification("test", "t", "m", game_id=None, dedup=False); lv.refresh_notification_badge()
check("bell shows the library's unread count", wv.notification_bell._badge_text()
      if hasattr(wv.notification_bell, "_badge_text") else db.get_unread_count() > 0, True)
items_ = [{"id": "1", "title": "Zelda", "release_date": "TBA", "created_at": "2026-01-01"},
          {"id": "2", "title": "The Alpha", "release_date": "2025", "created_at": "2026-03-01"},
          {"id": "3", "title": "Baldur's Gate III", "release_date": "summer 2029", "created_at": "2026-02-01",
           "developer": "Larian"}]
check("sort A→Z, same rules as the library's", [i["title"] for i in sort_items(items_, "az")],
      ["Baldur's Gate III", "The Alpha", "Zelda"])
check("sort by release: out first, TBA last", [i["id"] for i in sort_items(items_, "release")], ["2", "3", "1"])
check("sort recently added", [i["id"] for i in sort_items(items_, "added")], ["2", "3", "1"])
check("search ignores punctuation and finds developers",
      (matches_search(items_[2], "baldurs gate 3"), matches_search(items_[2], "baldurs"),
       matches_search(items_[2], "larian"), matches_search(items_[0], "baldur")), (False, True, True, False))
wv.search_box.setText("refresh"); wv._rebuild()
check("search box filters the page", [i["title"] for i in wv._items], ["Refresh Me"])
check("no drag-reordering while searching", wv._can_reorder(), False)
wv.search_box.setText(""); wv.sort_combo.setCurrentIndex(wv.sort_combo.findData("az"))
check("sort choice is remembered", db.get_setting("wishlist_sort"), "az")
check("no drag-reordering in a sorted view", wv._can_reorder(), False)
wv.sort_combo.setCurrentIndex(wv.sort_combo.findData("manual"))
check("Your Order + All + no search → drag works", wv._can_reorder(), True)
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
