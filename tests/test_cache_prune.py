import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
import sys,os,tempfile,time,json; t=tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t,VAULTPLAY_DB_PATH=t+'/v.db',HOME=t,VAULTPLAY_CACHE_DIR=t+'/cache')
sys.path.insert(0,_SRC); import db; db.init_db()
import metadata as md
from pathlib import Path
ok=True
def check(label, got, want):
    global ok
    good = got==want; ok &= good
    print(("PASS " if good else "FAIL ")+label, "" if good else f"got={got!r} want={want!r}")
cache=Path(t)/"cache"; cache.mkdir(exist_ok=True)
old=time.time()-3*86400
def put(url, age=old):
    p=md._cache_path_for_url(url); p.write_bytes(b"x"*1000); os.utime(p,(age,age)); db.cache_art(url, str(p)); return p
g=db.upsert_game("G","/nas/PC/G","G","folder",None,1,"portable","PC")
db.upsert_metadata(g,{"title":"G","cover_url":"http://x/cover.png","screenshots":["http://x/s1.jpg"]})
used=put("http://x/cover.png"); shot=put("http://x/s1.jpg")
gone=put("http://x/GAME-cover.png"); gone2=put("http://x/GAME-hero.png")
fresh=put("http://x/just-downloaded.png", age=time.time())
other=cache/"notes.txt"; other.write_text("mine"); os.utime(other,(old,old))
# wishlist in a folder
wl=Path(t)/"wl"; wl.mkdir(); db.set_setting("wishlist_path", str(wl))
import wishlist_store
wishlist_store.add_item("Wanted Game", cover_url="http://x/wish.png")
wish=put("http://x/wish.png")
res=md.prune_unused_cache()
check("removed the 2 unused, old images", res and res[0], 2)
check("kept: in-use cover + screenshot + wishlist cover", (used.exists(), shot.exists(), wish.exists()), (True,True,True))
check("kept: image downloaded <24h ago", fresh.exists(), True)
check("kept: a file that isn't VaultPlay's", other.exists(), True)
check("removed files' art_cache rows gone", db.get_cached_art("http://x/GAME-cover.png"), None)
# wishlist folder unreachable -> nothing pruned
import shutil; shutil.rmtree(wl); put("http://x/GAME-logo.png")
check("wishlist unreachable -> skipped", md.prune_unused_cache(), None)
# corrupt wishlist file -> skipped
wl.mkdir(); (wl/"wishlist.json").write_text("{not json")
check("wishlist unreadable -> skipped", md.prune_unused_cache(), None)
# weekly throttle
(wl/"wishlist.json").unlink()
md.maybe_prune_cache_weekly(); first=db.get_setting("cache_pruned_at","")
put("http://x/another-unused.png"); md.maybe_prune_cache_weekly()
check("weekly: ran once and stamped", bool(first), True)
check("weekly: second run within 7 days does nothing", md._cache_path_for_url("http://x/another-unused.png").exists(), True)
print("ALL PASS" if ok else "SOME FAILED")
