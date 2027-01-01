"""Every tracker's version on a game's / wishlist item's info card, newest
first, collapsed to the newest; a tie puts the page without HV on top."""
import os, sys, tempfile
os.environ["QT_QPA_PLATFORM"] = "offscreen"
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t)
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db; db.init_db()
ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")

labels = lambda es: [e["label"] for e in es]
E = lambda label, **k: dict(label=label, **k)

check("newest version first",
      labels(db.sort_tracker_versions([E("A", dotted="1.2.0"), E("B", dotted="1.10.0"), E("C", dotted="1.3")])),
      ["B", "C", "A"])
check("tie: the page without HV on top (either order in)",
      [labels(db.sort_tracker_versions(es)) for es in (
          [E("HV", dotted="2.0", hypervisor=True), E("Clean", dotted="2.0")],
          [E("Clean", dotted="2.0"), E("HV", dotted="2.0", hypervisor=True)])],
      [["Clean", "HV"], ["Clean", "HV"]])
check("…but a newer HV release still beats an older clean one",
      labels(db.sort_tracker_versions([E("Clean", dotted="2.0"), E("HV", dotted="2.1", hypervisor=True)])),
      ["HV", "Clean"])
check("same version, newer build first",
      labels(db.sort_tracker_versions([E("A", dotted="1.0", plain="100"), E("B", dotted="1.0", plain="120")])),
      ["B", "A"])
check("build-only page with a build linked to a newer version",
      labels(db.sort_tracker_versions([E("A", dotted="1.0"), E("B", plain="500")],
                                      ({"500": "1.1"}, {"1.1": "500"}))),
      ["B", "A"])
check("trackers with nothing found go last",
      labels(db.sort_tracker_versions([E("None", status="no_match"), E("A", dotted="0.1")])),
      ["A", "None"])

# library game: real trackers
db.upsert_category("PC", "PC")
gid = db.upsert_game("Game", "/nas/PC/G", "Game", "folder", None, 1, "portable", "PC")
def track(base, label, **res):
    s = db.get_or_create_version_site_by_base_url(base, label)
    tr = db.add_version_tracker(gid, s["id"], "/g")
    db.update_version_tracker_result(tracker_id=tr["id"], **res)
track("https://a", "SiteA", status="ok", dotted_version="1.4.0", hypervisor=True)
track("https://b", "SiteB", status="ok", dotted_version="1.4.0")
track("https://c", "SiteC", status="ok", dotted_version="1.2.0")
track("https://d", "SiteD", status="no_match")
tv = db.get_tracker_versions_for_game(gid)
check("library: all trackers, newest first, HV tie below",
      labels(tv), ["SiteB", "SiteA", "SiteC", "SiteD"])
check("…with page URL, HV and status",
      (tv[0]["url"], tv[1]["hypervisor"], tv[3]["status"]), ("https://b/g", True, "no_match"))

from PyQt6.QtWidgets import QApplication
app = QApplication([])
from ui.detail.load import _tracker_entry
from ui.detail.widgets import TrackerList, _EXPANDED_TRACKERS
ents = [_tracker_entry(x, "pc") for x in tv]
check("lines: version text, HV only where flagged, muted 'Not found'",
      [(e["text"], e["hv"], e["muted"]) for e in ents],
      [("v1.4.0", False, False), ("v1.4.0", True, False), ("v1.2.0", False, False), ("Not found", False, True)])
check("…note names the site and when it was checked",
      ents[0]["note"], "SiteB · checked today")

tl = TrackerList("Latest", ents, key="game:1")
tl.show()
check("collapsed by default: only the newest", (tl.toggle_btn.isChecked(), tl.more.isVisible()), (False, False))
tl.toggle_btn.click()
check("chevron drops down the other three", (tl.more.isVisible(), tl.more.layout().count()), (True, 3))
tl2 = TrackerList("Latest", ents, key="game:1"); tl2.show()
check("stays open when the same page reloads", tl2.more.isVisible(), True)
tl2.toggle_btn.click()
check("…and closes again", ("game:1" in _EXPANDED_TRACKERS, tl2.more.isVisible()), (False, False))
one = TrackerList("Latest", ents[:1], key="x")
check("one tracker: no chevron", one.toggle_btn, None)
none = TrackerList("Latest", [], key="y")
check("no trackers: 'Unknown', no chevron", none.toggle_btn, None)

# wishlist item: per platform, same order
from wishlist import wishlist_tracking as wt
item = {"id": "w1", "platforms": ["pc"],
        "tracker": {"checked_at": "2026-12-01T00:00:00", "hits": {
            "https://a": {"label": "SiteA", "url": "https://a/w", "dotted": "1.0", "platform": "pc", "hypervisor": True},
            "https://b": {"label": "SiteB", "url": "https://b/w", "dotted": "1.0", "platform": "pc"},
            "https://c": {"label": "SiteC", "url": "https://c/w", "dotted": "1.1", "platform": "pc"}}}}
check("wishlist: newest first, HV tie below", labels(wt.platform_entries(item)["pc"]), ["SiteC", "SiteB", "SiteA"])

print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
