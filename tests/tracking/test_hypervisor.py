"""HYPERVISOR flagged on a tracker page → a red HV by the version, on
library and wishlist games; cleared when a later release drops it."""
import os, sys, tempfile
os.environ["QT_QPA_PLATFORM"] = "offscreen"
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t)
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db; db.init_db()
from tracking import version_check as vc
ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")

page = lambda body, side="": (f"<html><head><title>Crimson Desert</title></head><body>"
                              f"<article><h1>{body}</h1><p>Repack info…</p></article>"
                              f"<aside class='sidebar'>{side}</aside></body></html>")
check("'#6615 Updated  HYPERVISOR  Crimson Desert …' → flagged",
      vc.detect_hypervisor(page("#6615 Updated&nbsp; HYPERVISOR &nbsp;Crimson Desert Enhanced: Deluxe Edition v2.00.00 + 4 DLCs/Bonuses")), True)
check("right after the number → flagged", vc.detect_hypervisor(page("#1234 HYPERVISOR Game v1.0")), True)
check("a few words later → flagged", vc.detect_hypervisor(page("#1234 New Updated Repack HYPERVISOR Game v1.0")), True)
check("no label → not flagged", vc.detect_hypervisor(page("#6615 Updated Crimson Desert v2.00.00")), False)
check("too far from the number → not flagged",
      vc.detect_hypervisor(page("#1234 one two three four five six seven eight HYPERVISOR")), False)
check("'hypervisor' in passing (lowercase) → not flagged",
      vc.detect_hypervisor(page("#1234 Game v1.0 — hypervisor removed")), False)
check("another game's sidebar entry → not flagged",
      vc.detect_hypervisor(page("#6615 Crimson Desert v2.0", "#7000 HYPERVISOR Other Game")), False)

h1 = lambda t: f'<html><body><h1 class="post-title entry-title">{t}</h1><p>…</p></body></html>'
check("second site: '(Hypervisor …)' in the post-title heading → flagged",
      [vc.detect_hypervisor(h1(t)) for t in ("Crimson Desert (Hypervisor Bypass)", "Game (HYPERVISOR)",
                                             "Game (hypervisor required) v1.2", "Game <span>(Hypervisor</span> Free)")],
      [True, True, True, True])
check("…not without the parentheses, or in another heading",
      (vc.detect_hypervisor(h1("Game Hypervisor Edition")),
       vc.detect_hypervisor('<h1 class="site-title">Repacks (Hypervisor)</h1>'),
       vc.detect_hypervisor(h1("Game (Deluxe Edition)"))), (False, False, False))

# check_tracker returns it
class _R:
    def __init__(self, text): self.text = text; self.status_code = 200; self.history = []; self.url = "https://s/x"
    headers = {"content-type": "text/html"}
    encoding = "utf-8"; apparent_encoding = "utf-8"
    def iter_content(self, chunk_size=65536, decode_unicode=False):
        yield self.text.encode()
    def close(self): pass
    def raise_for_status(self): pass
html = page("#6615 Updated HYPERVISOR Crimson Desert v2.00.00")
vc.SESSION.get = lambda *a, **k: _R(html)
r = vc.check_tracker({"id": None, "source_url": "https://s/x"}, is_formula_site=True)
check("check_tracker: version + hypervisor", (r["status"], r["dotted_version"], r["hypervisor"]), ("ok", "2.00.00", True))

# library: stored, shown on Latest, cleared by a later check
db.upsert_category("PC", "PC")
gid = db.upsert_game("Crimson Desert", "/nas/PC/CD", "Crimson Desert", "folder", None, 1, "portable", "PC")
site = db.get_or_create_version_site_by_base_url("https://s", "S")
trk = db.add_version_tracker(gid, site["id"], "/x")
db.update_version_tracker_result(tracker_id=trk["id"], status="ok", dotted_version="2.00.00", hypervisor=True)
best = db.get_best_versions_for_game(gid)
check("library: Latest knows its page flags HYPERVISOR", (best["dotted"], best["dotted_hypervisor"]), ("2.00.00", True))
db.update_version_tracker_result(tracker_id=trk["id"], status="error", error_msg="x")
check("an error leaves it", db.get_best_versions_for_game(gid)["dotted_hypervisor"], True)
db.update_version_tracker_result(tracker_id=trk["id"], status="ok", dotted_version="2.01.00", hypervisor=False)
check("a release without it clears it", db.get_best_versions_for_game(gid)["dotted_hypervisor"], False)

from PyQt6.QtWidgets import QApplication
app = QApplication([])
from ui.detail.widgets import _VersionRow
from PyQt6.QtWidgets import QLabel
row = _VersionRow("Latest (v)", "2.00.00", "https://s/x", None, hypervisor=True)
texts = " ".join(l.text() for l in row.findChildren(QLabel))
check("library page: red HV after the linked version", ('href="https://s/x"' in texts, ">HV</span>" in texts), (True, True))
row2 = _VersionRow("Latest (v)", "2.01.00", "https://s/x", None)
check("…and none without it", ">HV</span>" in " ".join(l.text() for l in row2.findChildren(QLabel)), False)

# only PC trackers' flags are kept
sw = db.get_or_create_version_site_by_base_url("https://sw", "SW")
db.set_site_platform(sw["id"], "switch")
trk_sw = db.add_version_tracker(gid, sw["id"], "/x")
db.update_version_tracker_result(tracker_id=trk_sw["id"], status="ok", dotted_version="9.0", hypervisor=True)
check("a Switch tracker's page never flags HV", db.get_best_versions_for_game(gid)["dotted_hypervisor"], False)

# wishlist: hit remembers it; tile, page and tooltip show it
from wishlist import wishlist_tracking as wt, wishlist_store as ws
db.set_setting("wishlist_path", tempfile.mkdtemp())
it = ws.add_item("Gears of War E-Day", release_date="2025")
S = {"base_url": "https://s", "label": "S", "platform": "pc"}
ws.update_tracker(it["id"], lambda tr: wt.apply_results(tr, [(S, "/gears", {"status": "ok", "dotted_version": "1.0.1",
                  "plain_version": None, "date_version": None, "source_url": "https://s/gears", "hypervisor": True})]))
g = ws.get_item(it["id"])
check("wishlist hit remembers HYPERVISOR", (wt.hit_hypervisor(g), wt.hit_lines(g)[0].startswith("PC: v1.0.1 · HYPERVISOR")), (True, True))
from ui.wishlist.wishlist_view import WishlistTile, sort_items
tile = WishlistTile(g, 150)
check("tile: version strip + HV", (tile._version, tile._hv), ("PC v1.0.1", True))
from ui.detail.load import _tracker_links_html
check("wishlist page row: red HV after the link",
      ">HV</span>" in _tracker_links_html(wt.platform_hits(g)["pc"], False), True)
ws.update_tracker(it["id"], lambda tr: wt.apply_results(tr, [(S, "/gears", {"status": "ok", "dotted_version": "1.0.2",
                  "plain_version": None, "date_version": None, "source_url": "https://s/gears", "hypervisor": False})]))
check("dropped in a later release → gone", wt.hit_hypervisor(ws.get_item(it["id"])), False)
# two PC sites: HV comes from the one whose version is shown
S2 = {"base_url": "https://s2", "label": "S2", "platform": "pc"}
it2 = ws.add_item("Two Sites", release_date="2025")
ok_ = lambda v, hv: {"status": "ok", "dotted_version": v, "plain_version": None, "date_version": None,
                      "source_url": "https://x/" + v, "hypervisor": hv}
ws.update_tracker(it2["id"], lambda tr: wt.apply_results(tr, [(S, "/a", ok_("1.0.0", True)), (S2, "/b", ok_("1.1.0", False))]))
g2 = ws.get_item(it2["id"])
check("older version on a flagged page, newer one shown without → no HV on the tile",
      (wt.hit_summary(g2), wt.hit_hypervisor(g2)), ("PC v1.1.0", False))
check("…the flagged site's own link still shows its HV",
      [l[3] for l in wt.platform_hits(g2)["pc"]["links"]], [True, False])
SWs = {"base_url": "https://sw2", "label": "SW2", "platform": "switch"}
it3 = ws.add_item("Switch Game", release_date="2025", platforms=["switch"])
ws.update_tracker(it3["id"], lambda tr: wt.apply_results(tr, [(SWs, "/s", ok_("2.0", True))]))
check("wishlist: a Switch tracker's flag isn't kept", wt.hit_hypervisor(ws.get_item(it3["id"])), False)

# release-date sort: no date / TBA / unreadable all last
items = [{"id": "blank", "title": "B", "release_date": ""}, {"id": "tba", "title": "T", "release_date": "TBA"},
         {"id": "bad", "title": "X", "release_date": "soon-ish"}, {"id": "out", "title": "O", "release_date": "Out now"},
         {"id": "2027", "title": "S", "release_date": "March 2027"}]
check("release sort: out, then by date, then no date / TBA / unreadable",
      [i["id"] for i in sort_items(items, "release")], ["out", "2027", "blank", "tba", "bad"])
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
