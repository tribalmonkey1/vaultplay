"""Wishlist tracker checks: release dates read in every format, the 2-week /
monthly schedule, results saved to the shared file, a week of "new", one
bell notification per PC, trackers carried to the library game, and the
wishlist page / dialog / sidebar showing it."""
import os, sys, tempfile, datetime, json
os.environ["QT_QPA_PLATFORM"] = "offscreen"
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t)
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db; db.init_db()
from catalog import release_dates as rd
from wishlist import wishlist_store as ws, wishlist_tracking as wt
ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")

D = datetime.date
# ── reading dates ────────────────────────────────────────────────────────────
cases = {
    "12/4/2026": D(2026, 12, 4), "4/12/26": D(2026, 4, 12), "13/4/26": D(2026, 4, 13),
    "December 4, 2026": D(2026, 12, 4), "Dec 4th 2026": D(2026, 12, 4),
    "4th December, 2026": D(2026, 12, 4), "4 of Dec 2026": D(2026, 12, 4),
    "the 1st of March, 2027": D(2027, 3, 1), "Sept 2nd 2027": D(2027, 9, 2),
    "4-Dec-2026": D(2026, 12, 4), "2027-03-14": D(2027, 3, 14),
    "March 2027": D(2027, 3, 1), "3/2027": D(2027, 3, 1),
    "Summer 2029": D(2029, 6, 21), "spring 2028": D(2028, 3, 20), "Fall 2027": D(2027, 9, 22),
    "autumn 2027": D(2027, 9, 22), "Winter 2029": D(2029, 12, 21), "late summer 2029": D(2029, 6, 21),
    "Q3 2028": D(2028, 7, 1), "3rd quarter 2028": D(2028, 7, 1), "2028 Q4": D(2028, 10, 1),
    "H2 2028": D(2028, 7, 1), "first half of 2028": D(2028, 1, 1),
    "early 2027": D(2027, 1, 1), "mid 2027": D(2027, 5, 1), "late 2027": D(2027, 9, 1),
    "end of 2027": D(2027, 10, 1), "holiday 2027": D(2027, 11, 1), "2028": D(2028, 1, 1),
}
bad = [(s, rd.read(s).start) for s, want in cases.items() if rd.read(s).start != want]
check(f"all {len(cases)} date formats read to the right start day", bad, [])
check("kinds: TBA / coming soon / out now / blank / gibberish",
      [rd.read(s).kind for s in ("TBA", "Coming soon", "Out now", "", "soon-ish", "June", "2/30/2027")],
      ["unknown", "unknown", "out", "blank", "bad", "bad", "bad"])
check("ambiguous numbers say how they were read",
      (rd.read("4/12/26").note, rd.read("13/4/26").note, rd.read("12/12/26").note),
      ("read as month/day", "read as day/month", ""))
T = D(2026, 12, 4)
check("live preview: summer 2029", rd.describe(rd.read("summer 2029"), T)[1],
      "Tracker checks start Jun 21, 2029 (the earliest it could mean), then every 2 weeks.")
check("live preview: unreadable → red, not checked", rd.describe(rd.read("soon-ish"), T)[2], "red")
check("tile chips stay short", [rd.tile_chip(s, T) for s in ("Winter 2029", "soon-ish", "TBA", "", "2025")],
      [("Winter 2029", "muted"), ("Can't read date", "red"), ("TBA · not checked", "muted"),
       ("No date · checking", "blue"), ("Out · checking", "blue")])

# ── schedule ─────────────────────────────────────────────────────────────────
NOW = datetime.datetime(2026, 12, 4, 12, 0)
ago = lambda days: (NOW - datetime.timedelta(days=days)).isoformat()
it = lambda date, **tr: {"id": "x", "title": "Game", "release_date": date, "tracker": tr}
check("not out yet → not checked", wt.is_due(it("summer 2029"), NOW), False)
check("TBA / unreadable → not checked", (wt.is_due(it("TBA"), NOW), wt.is_due(it("soon-ish"), NOW)),
      (False, False))
check("out, never checked → due", wt.is_due(it("March 2026"), NOW), True)
check("blank date → due", wt.is_due(it(""), NOW), True)
check("checked 13 days ago → not due; 14 → due",
      (wt.is_due(it("", checked_at=ago(13)), NOW), wt.is_due(it("", checked_at=ago(14)), NOW)), (False, True))
old = dict(checked_at=ago(20), first_checked_at=ago(200))
check("out 6+ months, never found → monthly (20 days: not due)", wt.is_due(it("2025", **old), NOW), False)
check("…31 days → due", wt.is_due(it("2025", checked_at=ago(31), first_checked_at=ago(200)), NOW), True)
check("released 7 months ago but first checked last month → still 2 weeks",
      wt.interval_days(it("May 2026", checked_at=ago(15), first_checked_at=ago(30)), NOW), 14)
check("found → stays every 2 weeks", wt.interval_days(it("2025", hits={"h": {}}, **old), NOW), 14)

# ── recording results ────────────────────────────────────────────────────────
S1 = {"base_url": "https://a.example/", "label": "Site A"}
okres = {"status": "ok", "dotted_version": "1.0.3", "plain_version": None, "date_version": None,
         "source_url": "https://a.example/game"}
tr = {}
check("all sites errored → not marked checked",
      (wt.apply_results(tr, [(S1, None, {"status": "error"})], NOW), tr.get("checked_at")), ([], None))
check("first hit → its platform", wt.apply_results(tr, [(S1, "/game", okres)], NOW), ["pc"])
check("hit saved", (tr["hits"]["https://a.example/"]["dotted"], tr["first_hit_at"][:10]), ("1.0.3", "2026-12-04"))
later = NOW + datetime.timedelta(days=14)
check("a later hit isn't 'first' again", wt.apply_results(tr, [(S1, "/game", dict(okres, dotted_version="1.0.4"))], later), [])
check("version updated, first-hit time kept", (tr["hits"]["https://a.example/"]["dotted"], tr["first_hit_at"][:10]),
      ("1.0.4", "2026-12-04"))
S1b = {"base_url": "https://A.example", "label": "Site A"}       # another PC's spelling
wt.apply_results(tr, [(S1b, "/game", dict(okres, dotted_version="1.0.5"))], later)
check("same site written differently on another PC → same hit", (len(tr["hits"]), wt.latest_version({"tracker": tr})),
      (1, "v1.0.5"))
check("'new' lasts a week", (wt.is_new({"tracker": tr}, NOW + datetime.timedelta(days=6)),
                             wt.is_new({"tracker": tr}, NOW + datetime.timedelta(days=8))), (True, False))

# ── the worker, against the shared file ─────────────────────────────────────
wl = tempfile.mkdtemp()
db.set_setting("wishlist_path", wl)
site = db.get_or_create_version_site_by_base_url("https://a.example/", "Site A")
import sqlite3
with db.get_connection() as c:
    c.execute("UPDATE version_sites SET auto_track_new_games=1 WHERE id=?", (site["id"],))
silk = ws.add_item("Hollow Knight: Silksong", release_date="September 4, 2025")
hades = ws.add_item("Hades II", release_date="")
witch = ws.add_item("The Witcher IV", release_date="summer 2029")
tba = ws.add_item("Kingdom Hearts IV", release_date="TBA")
from tracking import version_checker as vck
calls = []
def fake_formula(names, s, **k):
    calls.append(("formula", names[0]))
    if names[0].startswith("Hollow"):
        return dict(okres, source_url="https://a.example/hollow-knight-silksong"), "/hollow-knight-silksong"
    return {"status": "no_match"}, "/x"
vck.check_formula_site = fake_formula
vck.vc.check_tracker = lambda row, **k: (calls.append(("recheck", row["source_url"])),
                                         dict(okres, dotted_version="1.0.4"))[1]
due = vck.wishlist_items_due()
check("due: the released game and the blank-date one only",
      sorted(i["title"] for i in due), ["Hades II", "Hollow Knight: Silksong"])
w = vck.WishlistTrackWorker(due); got = []
w.finished.connect(lambda *a: got.append(a)); w.run()
check("worker: 1 first hit, 2 checks", got, [(1, 2, 0)])
saved = {i["title"]: i for i in ws.get_items()}
check("hit saved to the shared file", wt.latest_version(saved["Hollow Knight: Silksong"]), "v1.0.3")
check("no-match item marked checked, no hit",
      (bool(saved["Hades II"]["tracker"].get("checked_at")), wt.has_hit(saved["Hades II"])), (True, False))
check("nothing due right after", vck.wishlist_items_due(), [])
# two weeks on: the known page is re-read, not searched again
for title in ("Hollow Knight: Silksong", "Hades II"):
    ws.update_tracker(saved[title]["id"], lambda tr: tr.update(checked_at=ago(15)))
calls.clear()
vck.WishlistTrackWorker().run()
check("2 weeks later: found game re-read at its page; the other searched",
      sorted(calls), [("formula", "Hades II"), ("recheck", "https://a.example/hollow-knight-silksong")])
check("version updated in the file", wt.latest_version(ws.get_item(silk["id"])), "v1.0.4")

# ── bell notification, once per PC ──────────────────────────────────────────
items = ws.get_items()
check("first time: notified", wt.notify_new_hits(items), 1)
n = db.get_notifications()[0]
check("notification text", (n["type"], n["title"], n["message"]),
      ("wishlist_tracker_hit", "Hollow Knight: Silksong is on a tracker for PC",
       "Latest PC v1.0.4 · open it in your Wishlist"))
check("not repeated on this PC", wt.notify_new_hits(items), 0)
db.set_setting("wishlist_tracker_notified", "")      # the other PC, which never showed it
check("…but the other PC gets its own", wt.notify_new_hits(items), 1)
_nowiso = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat()
ws.update_tracker(hades["id"], lambda tr: tr.update(hits={"https://a.example/": {"dotted": "1.0", "found_at": _nowiso}},
                                                      first_hit_at=_nowiso))
ws.update_tracker(witch["id"], lambda tr: tr.update(hits={"https://a.example/": {"dotted": "0.1", "found_at": _nowiso}},
                                                      first_hit_at=_nowiso))
db.set_setting("wishlist_tracker_notified", "")
check("several at once → one grouped notification", (wt.notify_new_hits(ws.get_items()),
      db.get_notifications()[0]["title"]), (3, "3 wishlist games found on trackers"))
ws.update_tracker(witch["id"], lambda tr: tr.update(first_hit_at=ago(60),
    hits={"https://a.example/": {"dotted": "0.1", "found_at": ago(60)}}))
db.set_setting("wishlist_tracker_notified", "")
check("a hit over a month old isn't announced on a PC opened after a long break",
      wt.notify_new_hits(ws.get_items()), 2)

# ── carried to the library game ──────────────────────────────────────────────
db.upsert_category("PC", "PC")
gid = db.upsert_game("Hollow Knight Silksong", "/nas/PC/HKS", "Hollow Knight Silksong", "folder", None, 1, "portable", "PC")
check("carried: 1 tracker", wt.carry_to_game(ws.get_item(silk["id"]), gid), 1)
trk = db.get_trackers_for_game(gid)
check("library game has the page and version", (trk[0]["path"], trk[0]["dotted_version"]),
      ("/hollow-knight-silksong", "1.0.4"))
check("not added twice", wt.carry_to_game(ws.get_item(silk["id"]), gid), 0)

# ── UI ──────────────────────────────────────────────────────────────────────
from PyQt6.QtWidgets import QApplication
app = QApplication([])
from ui.wishlist.wishlist_view import WishlistView, WishlistTile, item_group
ws.update_tracker(witch["id"], lambda tr: tr.clear())          # back to "not out yet"
groups = sorted(item_group(i) for i in ws.get_items())
check("groups", groups, ["hits", "hits", "unchecked", "waiting"])
v = WishlistView(); v.resize(1100, 700); v.show(); app.processEvents(); v.refresh()
labels = {k: b.text() for k, (b, _l) in v._filter_btns.items()}
check("filter labels with counts and a dot for new hits",
      (labels["all"], labels["hits"], labels["waiting"], labels["unchecked"]),
      ("All  4", "●  Tracker hits  2", "Not out yet  1", "Not checked  1"))
v.set_filter("hits")
check("Tracker hits filter shows those two", sorted(i["title"] for i in v._items),
      ["Hades II", "Hollow Knight: Silksong"])
tile = v._tiles[silk["id"]]
check("tile: NEW + version strip names the platform", (tile._new, tile._version), (True, "PC v1.0.4"))
wt_tile = WishlistTile(ws.get_item(witch["id"]), 150)
check("tile: waiting chip fits; tooltip says when checks start",
      (wt_tile._chip, "Tracker checks start Jun 21, 2029" in wt_tile.toolTip()), ("Summer 2029", True))
v.set_filter("all")
from ui.wishlist.wishlist_dialog import WishlistItemDialog, release_hint_html
dlg = WishlistItemDialog(item=ws.get_item(witch["id"]))
check("dialog shows the reading live", "Read as: Summer 2029" in dlg.release_hint.text(), True)
dlg.release_edit.setText("Q3 2028")
check("…and updates while typing", "Read as: Q3 2028" in dlg.release_hint.text(), True)
from ui.window.sidebar import SidebarItem
row = SidebarItem("Wishlist", "wishlist", 4)
row.update_count(4, "2 new"); check("sidebar pill: '2 new'", (row.count_w.text(), row.count_w.isVisibleTo(row)), ("2 new", True))
row.update_count(4, ""); check("sidebar pill off → item count", row.count_w.text(), "4")
row.active = True; row.update_count(4, "1 new")
row.active = False
check("pill survives restyling (hover/selection)", row.count_w.text(), "1 new")
# ── platforms ────────────────────────────────────────────────────────────────
from emulation import platforms as plat
sw = db.get_or_create_version_site_by_base_url("https://sw.example/", "Switch Site")
db.set_site_platform(sw["id"], "switch")
with db.get_connection() as c:
    c.execute("UPDATE version_sites SET auto_track_new_games=1 WHERE id=?", (sw["id"],))
both = ws.add_item("Two Platform Game", release_date="2025", platforms=["switch", "pc"])
pconly = ws.add_item("PC Only Game", release_date="2025")
check("no platforms set → PC", wt.item_platforms(ws.get_item(pconly["id"])), ["pc"])
asked = []
def fake_formula2(names, s, **k):
    asked.append((names[0], s["label"]))
    if s["label"] == "Switch Site" and names[0] == "Two Platform Game":
        return dict(okres, dotted_version="1.1", source_url="https://sw.example/two"), "/two"
    return {"status": "no_match"}, "/x"
vck.check_formula_site = fake_formula2
due2 = [i for i in vck.wishlist_items_due() if i["id"] in (both["id"], pconly["id"])]
vck.WishlistTrackWorker(due2).run()
check("a Switch tracker is never asked about a PC-only game",
      sorted(asked), [("PC Only Game", "Site A"), ("Two Platform Game", "Site A"),
                      ("Two Platform Game", "Switch Site")])
g2 = ws.get_item(both["id"])
check("hit records its platform", (wt.hit_summary(g2), wt.new_platforms(g2)), ("Switch v1.1", ["switch"]))
db.set_setting("wishlist_tracker_notified", "")
before = len(db.get_notifications())
wt.notify_new_hits([g2])
check("notification says Switch", db.get_notifications()[0]["title"],
      "Two Platform Game is on a tracker for Switch")
# two weeks later the PC release turns up
ws.update_tracker(both["id"], lambda tr: [h.update(found_at=ago(10)) for h in tr["hits"].values()])
ws.update_tracker(both["id"], lambda tr: tr.update(checked_at=ago(15)))
def fake_formula3(names, s, **k):
    if names[0] == "Two Platform Game" and s["label"] == "Site A":
        return dict(okres, dotted_version="1.0", source_url="https://a.example/two"), "/two"
    return {"status": "no_match"}, "/x"
vck.check_formula_site = fake_formula3
vck.vc.check_tracker = lambda row, **k: dict(okres, dotted_version="1.1", source_url=row["source_url"])
got2 = []
w2 = vck.WishlistTrackWorker([ws.get_item(both["id"])]); w2.finished.connect(lambda *a: got2.append(a)); w2.run()
g2 = ws.get_item(both["id"])
check("PC found later counts as a new hit", (got2[0][0], wt.new_platforms(g2)), (1, ["pc"]))
check("both shown, platform by platform", (wt.hit_summary(g2), [l.split(" (")[0] for l in wt.hit_lines(g2)]),
      ("Switch + PC", ["Switch: v1.1", "PC: v1.0"]))
wt.notify_new_hits([g2])
check("…and gets its own notification (Switch isn't repeated)", db.get_notifications()[0]["title"],
      "Two Platform Game is on a tracker for PC")
check("nothing more to announce", wt.notify_new_hits([g2]), 0)
db.set_setting("wishlist_tracker_notified", json.dumps({both["id"]: "2026-01-01T00:00:00"}))
check("older per-item record: what was found then isn't re-announced", wt.notify_new_hits([g2]), 0)
ws.update_item(both["id"], platforms=["pc"])
g2 = ws.get_item(both["id"])
check("platform taken off → its hit no longer shows", wt.hit_summary(g2), "PC v1.0")
ws.update_item(both["id"], platforms=["switch", "pc"])
sw_game = db.upsert_game("Two Platform Game", "/nas/Switch/TPG", "Two Platform Game", "folder", None, 1, "portable", "PC")
check("library copy on PC gets only the PC tracker", (wt.carry_to_game(ws.get_item(both["id"]), sw_game),
      [t["site_id"] for t in db.get_trackers_for_game(sw_game)]), (1, [site["id"]]))
from ui.wishlist.wishlist_dialog import PlatformPicker
pp = PlatformPicker([])
check("picker: new item starts on PC", (pp.selected(), pp.text()), (["pc"], "PC"))
pp._actions["switch"].trigger()
check("picker: tick Switch → listed in platform order", (pp.selected(), pp.text()), (["pc", "switch"], "PC, Switch"))
pp._actions["pc"].trigger(); pp._actions["switch"].trigger()
check("picker: untick everything → back to PC", pp.selected(), ["pc"])
dlg2 = WishlistItemDialog(item=ws.get_item(both["id"]))
check("dialog shows the item's platforms", dlg2.platforms_btn.text(), "PC, Switch")

from ui.detail.load import _tracker_links_html
from ui.style import COLORS
info = wt.platform_hits(ws.get_item(both["id"]))["switch"]
html_ = _tracker_links_html(info, True)
check("wishlist page: version + site link to the tracker page, NEW in gold",
      ('href="https://sw.example/two"' in html_, "v1.1 · Switch Site</a>" in html_, html_.startswith('<span style="color:' + COLORS["accent"])),
      (True, True, True))
check("…not NEW → just the link", _tracker_links_html(info, False).startswith("<a href="), True)

# ── strict redirects: a site's "closest guess" is never the wishlist game ────
from tracking import version_check as vcm
check("redirect to a longer title = different game",
      vcm._redirected_to_other_title("https://f.site/divinity/", "https://f.site/divinity-original-sin-enhanced-edition/"), True)
check("same title with edition words / numerals isn't",
      (vcm._redirected_to_other_title("https://f.site/hades-ii/", "https://f.site/hades-2-deluxe-edition/"),
       vcm._redirected_to_other_title("https://f.site/game/", "https://f.site/game")), (False, False))
T = vcm._redirected_to_other_title
check("download-site words after the full title aren't another game",
      (T("https://gamepciso.com/thief-the-dark-project-remastered",
         "https://gamepciso.com/thief-the-dark-project-remastered-download-free/"),
       T("https://s/hades-ii", "https://s/hades-ii-free-download-pc-full-version/"),
       T("https://s/hades-ii", "https://s/hades-2-deluxe-edition-repack/")), (False, False, False))
check("…but extra title words still are, even with filler after them",
      (T("https://s/thief", "https://s/thief-the-dark-project-download-free/"),
       T("https://s/divinity", "https://s/divinity-original-sin-free-download/"),
       T("https://s/born-free", "https://s/born-download/")), (True, True, True))
trd = {"hits": {"https://a.example": {"label": "Site A", "platform": "pc", "dotted": "1.12.1",
                                       "url": "https://a.example/divinity/", "found_at": ago(1)}}}
check("a hit saved before strict checking → checked again now",
      wt.is_due({"id": "d", "title": "Divinity", "release_date": "", "tracker": dict(trd, checked_at=ago(1))}, NOW), True)
wt.apply_results(trd, [(S1, "/divinity", {"status": "no_match"})], NOW)
check("…and when that page turns out to be another game, the hit goes", trd["hits"], {})
tr_err = {"hits": {"https://a.example": {"platform": "pc", "dotted": "1.0", "found_at": ago(1), "strict": True}}}
wt.apply_results(tr_err, [(S1, "/x", {"status": "error"})], NOW)
check("an error doesn't drop a hit", len(tr_err["hits"]), 1)
seen_strict = []
def fake_formula4(names, s, **k):
    seen_strict.append(k.get("strict")); return {"status": "no_match"}, "/x"
vck.check_formula_site = fake_formula4
z = ws.add_item("Strict Game", release_date="2025")
vck.WishlistTrackWorker([ws.get_item(z["id"])]).run()
check("wishlist lookups are made strict", set(seen_strict), {True})

# ── hand-off in the main window: library pass → wishlist check, never a loop ──
from ui.window.updates import MainWindowUpdatesMixin
from tracking import version_checker as vck2
class _LV:
    def __init__(self): self.msgs = []
    def show_status(self, m, timeout=0): self.msgs.append(m)
    def refresh_notification_badge(self): pass
class FakeMW(MainWindowUpdatesMixin):
    def __init__(self):
        self._version_worker_running = False; self._version_worker = None
        self._pending_new_game_ids = []; self.library_view = _LV(); self.started = []
        self.settings_view = object(); self.stack = type("S", (), {"currentIndex": lambda s: 0})()
    def _arm_version_check_timer(self): pass
    def _load_library(self, **k): pass
    def _refresh_wishlist_sidebar(self): pass
    def _compute_games_with_version_updates(self): return []
mw = FakeMW()
class _NoStart(vck2.WishlistTrackWorker):
    def start(self): mw.started.append("wishlist")
real_cls = vck2.WishlistTrackWorker
vck2.WishlistTrackWorker = _NoStart
for i in ws.get_items():                                     # make two items due again
    ws.update_tracker(i["id"], lambda tr: tr.update(checked_at=ago(30)))
from wishlist import wishlist_enrich as _we
_we.start = lambda *a, **k: None                       # (metadata isn't under test here)
mw._version_worker = vck2.VersionCheckWorker(); mw._version_worker_running = True
mw._on_version_worker_done(0, 5, 0)
app.processEvents()
check("after a library tracker pass, due wishlist items get checked", mw.started, ["wishlist"])
mw._version_worker_running = True; mw.started.clear(); mw._wishlist_worker = None
for i in ws.get_items():
    ws.update_tracker(i["id"], lambda tr: tr.update(checked_at=ago(30)))
mw._start_wishlist_tracking()
check("doesn't wait for a running library check (its own slot)", mw.started, ["wishlist"])
mw.started.clear()
mw._start_wishlist_tracking()
check("but never two wishlist checks at once", mw.started, [])
mw._start_wishlist_tracking([both["id"]])
check("a Refresh during a run is queued…", mw._wishlist_track_pending, [both["id"]])
mw._on_wishlist_track_done(1, 2, 0)
check("…and runs when that check ends", mw.started, ["wishlist"])
check("status line", mw.library_view.msgs[-1], "✓ Wishlist trackers checked — 1 new hit(s)")
mw._wishlist_worker = None; mw.started.clear()
for i in ws.get_items():                                   # nothing due on schedule…
    ws.update_tracker(i["id"], lambda tr: tr.update(checked_at=ago(0)))
mw._start_wishlist_tracking([both["id"]])
check("…but Refresh Metadata checks that game's trackers now anyway", mw.started, ["wishlist"])
fut = ws.add_item("Future Game", release_date="summer 2031")
check("(not one that isn't out yet)", vck2.wishlist_items_now([fut["id"]]), [])
vck2.WishlistTrackWorker = real_cls
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
