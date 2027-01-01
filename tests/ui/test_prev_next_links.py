"""A tracker page's "Previous Post / Next Post" links name the neighbouring
posts — with their games' versions — and must never be read as this game's
version (Stupid Never Dies caught v44.0 that way)."""
import os, sys, tempfile
os.environ["QT_QPA_PLATFORM"] = "offscreen"
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t)
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from tracking import version_check as vc
ok = True
def check(label, got, want):
    global ok
    good = got == want; ok &= good
    print(("PASS " if good else "FAIL ") + label, "" if good else f"got={got!r} want={want!r}")

nav = '''<nav class="navigation post-navigation"><div class="nav-links">
<div class="nav-previous"><a href="https://site/other-game" rel="prev">
<span class="meta-nav">Previous Post</span> Other Game v44.0 + 3 DLCs</a></div>
<div class="nav-next"><a href="https://site/third" rel="next">
<span class="meta-nav">Next Post</span> Third Game Build 15541</a></div></div></nav>'''
page = lambda body, after=nav: (f"<html><head><title>Stupid Never Dies</title></head><body><article>"
                                f"<h1>Stupid Never Dies</h1><p>{body}</p></article>{after}</body></html>")
def v(html):
    fv = vc.find_versions(html)
    first = lambda b: next((raw for raw, f in fv if f == b), None)
    return first("dotted"), first("plain")
check("no version on the page: the neighbours' v44.0 / Build 15541 aren't taken",
      v(page("Repack of the game. Size: 4 GB")), (None, None))
check("the page's own version still found", v(page("Stupid Never Dies v1.2.0 repack")), ("1.2.0", None))
bare = '<div><a href="x" rel="prev">Previous Post Other Game v44.0</a><a href="y" rel="next nofollow">Next Post Game v9.9</a></div>'
check("bare rel=prev / rel=\"next nofollow\" links, no nav-links wrapper", v(page("Repack", bare)), (None, None))
check("page title check doesn't see the neighbour's title",
      vc.page_mentions(page("Repack", nav.replace("</nav>", "</nav>")).replace("<article>", "<article><main>").replace("</article>", "</main></article>"),
                       "Other Game"), False)


# Sizes: the same page then caught "21.1 to 15.5 GB" and "21.5 GB" (unit
# put on its own line by the markup)
sizes = {
    "Repack Size: from 21.1 to 15.5 GB": (None, None),
    "Repack Size: 21.1 – 15.5 GB": (None, None),
    "Repack Size: 21.1-15.5GB": (None, None),
    "Size: <strong>21.1</strong> to <strong>15.5 GB</strong>": (None, None),
    "Size: <span>21.1</span><br>to<br><span>15.5</span><br>GB": (None, None),
    "Original Size: <strong>21.5</strong><br>GB": (None, None),
    "Original Size: <div>21.5</div><div>GB</div>": (None, None),
    "Original Size: 21.5 GB": (None, None),
    "Stupid Never Dies v1.2 – 4.5 GB": ("1.2", None),
    "Stupid Never Dies v1.2.3<br>Size: 21.1 to 15.5 GB": ("1.2.3", None),
}
for body, want in sizes.items():
    check(f"size: {body!r}", v(page(body)), want)

# The game's page with no version on it still counts as found: "?" linked
class _R:
    def __init__(self, text): self.text = text; self.status_code = 200; self.history = []; self.url = "https://s/stupid-never-dies"
    headers = {"content-type": "text/html"}
    encoding = "utf-8"; apparent_encoding = "utf-8"
    def iter_content(self, chunk_size=65536, decode_unicode=False):
        yield self.text.encode()
    def close(self): pass
    def raise_for_status(self): pass
vc.SESSION.get = lambda *a, **k: _R(page("Repack Size: from 21.1 to 15.5 GB"))
r = vc.check_tracker({"id": None, "source_url": "https://s/stupid-never-dies"}, is_formula_site=True,
                     must_mention="Stupid Never Dies", strict=True)
check("no version on the game's own page → no_match, but page_found", (r["status"], r.get("page_found")), ("no_match", True))
vc.SESSION.get = lambda *a, **k: _R(page("Repack").replace("Stupid Never Dies", "Other Game"))
r2 = vc.check_tracker({"id": None, "source_url": "https://s/x"}, is_formula_site=True,
                      must_mention="Stupid Never Dies", strict=True)
check("…a page about another game isn't 'found'", (r2["status"], r2.get("page_found")), ("no_match", None))

import db; db.init_db()
from wishlist import wishlist_tracking as wt
tr = {}
site = {"base_url": "https://s", "label": "SiteS", "platform": "pc"}
wt.apply_results(tr, [(site, "/stupid-never-dies", r)])
item = {"id": "w", "title": "Stupid Never Dies", "platforms": ["pc"], "tracker": tr}
ents = wt.platform_entries(item).get("pc") or []
check("wishlist keeps the page as a hit", [(e["label"], e["url"]) for e in ents], [("SiteS", "https://s/stupid-never-dies")])
check("tile strip: 'PC ?'", wt.hit_summary(item), "PC ?")
from PyQt6.QtWidgets import QApplication
app = QApplication([])
from ui.detail.load import _tracker_entry
e = _tracker_entry(ents[0], "pc")
check("info card: '?' linked to the page, not greyed", (e["text"], e["url"], e["muted"]),
      ("?", "https://s/stupid-never-dies", False))
wt.apply_results(tr, [(site, "/stupid-never-dies", r2)])
check("a later check that finds another game drops it", wt.platform_entries(item), {})
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
