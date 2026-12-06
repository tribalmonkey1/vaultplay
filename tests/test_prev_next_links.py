"""A tracker page's "Previous Post / Next Post" links name the neighbouring
posts — with their games' versions — and must never be read as this game's
version (Stupid Never Dies caught v44.0 that way)."""
import os, sys, tempfile
os.environ["QT_QPA_PLATFORM"] = "offscreen"
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + "/v.db", HOME=t)
sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")))
import version_check as vc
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
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
