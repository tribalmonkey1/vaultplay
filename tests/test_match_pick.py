import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
import sys,os,tempfile; t=tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t,VAULTPLAY_DB_PATH=t+'/v.db',HOME=t)
sys.path.insert(0,_SRC); import db; db.init_db()
import metadata, scanner
ok=True
def check(label, got, want):
    global ok
    good = got==want; ok &= good
    print(("PASS " if good else "FAIL ")+label, "" if good else f"got={got!r} want={want!r}")
# fake SGDB autocomplete: wrong game first, like the real misses
SG={
 "baldurs gate dark alliance": ["Baldur's Gate: Dark Alliance II","Baldur's Gate: Dark Alliance","Baldur's Gate"],
 "baldurs gate iii": ["Baldur's Gate II: Enhanced Edition","Baldur's Gate 3","Baldur's Gate 3 Toolkit"],
 "command and conquer generals deluxe edition": ["Command & Conquer and The Covert Operations","Command & Conquer: Red Alert"],
 "command and conquer generals": ["Command & Conquer and The Covert Operations","Command & Conquer: Generals","Command & Conquer: Generals - Zero Hour"],
 "command and conquer 4 tiberian twilight": ["Command & Conquer and The Covert Operations","Command & Conquer 4: Tiberian Twilight"],
 "crysis warhead": ["College Crisis: The Tuition Survival Game","Crysis Warhead","Crysis"],
 "totally unknown thing": ["Something Else","Another Game"],
}
queries=[]
def fake_ac(q, key):
    queries.append(q); return [{"id":hash(n)%10**6,"name":n} for n in SG.get(q.lower(),[])]
metadata._sgdb_autocomplete=fake_ac
for folder,want in [("Baldurs.Gate.Dark.Alliance-(52568)","Baldur's Gate: Dark Alliance"),
                    ("game-baldurs.gate.iii-(89470)","Baldur's Gate 3"),
                    ("command and conquer generals deluxe edition","Command & Conquer: Generals"),
                    ("command and conquer 4 tiberian twilight","Command & Conquer 4: Tiberian Twilight"),
                    ("game-crysis.warhead-(2.0.0.5)","Crysis Warhead"),
                    ("totally unknown thing",None)]:
    queries.clear()
    m=metadata.sgdb_search(scanner.clean_folder_name(folder),"key")
    check(f"{folder} -> {want}  (searched {queries})", m and m["name"], want)
# Steam: wrong first, picks the right one; rejects when nothing fits
class R:
    def __init__(s,items): s.items=items
    def raise_for_status(s): pass
    def json(s): return {"items": s.items}
    def close(s): pass
def fake_get(url, params=None, **kw):
    names={"Baldur's Gate: Dark Alliance":[(2,"Baldur's Gate: Dark Alliance II"),(1,"Baldur's Gate: Dark Alliance")],
           "Command & Conquer: Generals":[(9,"Command & Conquer and The Covert Operations"),(2229870,"Command & Conquer™ Generals")],
           "Nope":[(5,"Unrelated Title")]}[params["term"]]
    return R([{"id":i,"name":n} for i,n in names])
metadata.SESSION.get=fake_get
check("Steam: Dark Alliance -> app 1", metadata.steam_search_app_id("Baldur's Gate: Dark Alliance"), 1)
check("Steam: Generals (™ in name) -> 2229870", metadata.steam_search_app_id("Command & Conquer: Generals", also="command and conquer generals deluxe edition"), 2229870)
check("Steam: nothing fits -> None", metadata.steam_search_app_id("Nope"), None)
print("ALL PASS" if ok else "SOME FAILED")
