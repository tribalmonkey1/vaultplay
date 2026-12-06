"""The version a tracker page names in its own post title wins over a
higher number elsewhere, and versions of bundled tools/scripts are never
the game's ("VBS.cmd script v1.9 added" on FINAL FANTASY RESONANCE, whose
title says v1.0.1.0)."""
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

FEAT_FULL = ("<h3>Features</h3><ul><li>Game version: v1.0.1.0; 3 DLCs (Digital Deluxe Upgrade, Magitek "
             "Airship &amp; Squire Starter Pack, Squire Kickstart Pack) are included</li>"
             "<li>VBS.cmd script v1.9 added</li></ul>")
FEAT_BARE = "<h3>Features</h3><ul><li>VBS.cmd script v1.9 added</li><li>Works offline</li></ul>"
TITLE = "#7266  HYPERVISOR  FINAL FANTASY RESONANCE: Digital Deluxe Edition v1.0.1.0 + 3 DLCs"
def page(head_title, h1, body):
    return (f"<html><head><title>{head_title}</title></head><body><article>{h1}"
            f"<div class='entry-content'>{body}</div></article></body></html>")
H1 = f'<h1 class="post-title entry-title">{TITLE}</h1>'

def best(html):
    m = vc.find_versions(html); b = vc.highest_per_format(m)
    for f, v in vc.title_versions(html).items():
        b[f] = v
    return b.get("dotted")

check("title in <h1 post-title>, Features names both", best(page("Site", H1, FEAT_FULL)), "1.0.1.0")
check("…Features with only the script line", best(page("Site", H1, FEAT_BARE)), "1.0.1.0")
check("no classed <h1>: the tab <title> (site name cut off)",
      best(page(f"{TITLE} - Tracker Site", "<h1>Post</h1>", FEAT_BARE)), "1.0.1.0")
check("no version in any title: script's v1.9 still never taken",
      best(page("FINAL FANTASY RESONANCE - Site", "<h1>FINAL FANTASY RESONANCE</h1>",
                FEAT_FULL.replace("Game version: v1.0.1.0; ", ""))), None)
check("…and the Features 'Game version' is used", best(page("FF - Site", "<h1>FF</h1>", FEAT_FULL)), "1.0.1.0")

tools = ["VBS.cmd script v1.9 added", "Launcher v2.3 included", "unlocker.exe v1.4", "Uses DXVK 2.3.1",
         "Crack v1.0.2 by Team", "Script version 1.9", "ReShade 5.9.2 preset"]
check("tool / script versions skipped", {s: vc.find_versions(f"<p>{s}</p>") for s in tools}, {s: [] for s in tools})
games = {"Game v1.2.3 repack": "1.2.3", "Update v1.9 added": "1.9", "Version 2.0.1": "2.0.1"}
check("game versions still found", {s: vc.highest_per_format(vc.find_versions(f"<p>{s}</p>")).get("dotted") for s in games},
      games)
check("a title with no version leaves the page's own reading",
      vc.title_versions(page("Game - Site", '<h1 class="entry-title">Game</h1>', "<p>v1.4</p>")), {})
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
