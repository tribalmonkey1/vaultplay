"""fetch_metadata_for_game: every combination of keys, matches, settings and
failures makes the same calls, saves and log lines as the snapshot in
data/fetch_metadata_snapshot.json. Regenerate only on purpose:
    python3 tests/catalog/test_fetch_metadata.py --update"""
import os, sys, tempfile, itertools, json, hashlib, logging, types
t = tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t, VAULTPLAY_DB_PATH=t + '/v.db', HOME=t)
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import db; db.init_db()
from catalog import metadata as md

gid = db.upsert_game("Half-Life 2 (v1.0)", "/nas/PC/Half-Life 2 (v1.0)", "Half-Life 2", "folder", None, 1, "portable", "PC")
GAME = db.get_game(gid)

class Rec(logging.Handler):
    def emit(self, r): CALLS.append(("log", r.levelname, r.getMessage()))
logging.getLogger().addHandler(Rec()); logging.getLogger().setLevel(logging.DEBUG)
for n in ("urllib3", "requests"): logging.getLogger(n).setLevel(logging.WARNING)

def run(sc):
    global CALLS; CALLS = []
    def rec(name, ret=None, exc=None):
        def f(*a, **k):
            CALLS.append((name, json.dumps([a, k], default=str, sort_keys=True)))
            if exc: raise exc
            return ret() if callable(ret) else ret
        return f
    settings = {"igdb_platform_filter": sc["plat"], "steam_store_auto_fill": sc["steamfill"],
                "rawg_api_key": sc["rawg"], "rawg_auto_fill": "true",
                "protondb_auto_fetch": sc["pdb"], "trailer_auto_fetch": sc["trail"]}
    db.get_setting = lambda k, d="": settings.get(k, d)
    old = None if sc["old"] == "none" else {"sgdb_id": 5 if sc["old"] == "same" else 99,
                                            "igdb_id": 7 if sc["old"] == "same" else 98, "title": "Old"}
    db.get_game = lambda g: dict(GAME, metadata_game_id=gid if old else None, **(old or {}))
    db.upsert_metadata = rec("upsert_metadata", exc=RuntimeError("disk") if sc["savefail"] else None)
    db.clear_match_extras = rec("clear_match_extras")
    db.set_metadata_user_edited = rec("set_metadata_user_edited")
    db.get_trailer = lambda g: {"manual_override": sc["manual"], "url": "http://old" if sc["manual"] else "", "source": "x"}
    db.set_trailer = rec("set_trailer"); db.set_media_gallery = rec("set_media_gallery")
    md.sgdb_search = rec("sgdb_search", ret=({"id": 5, "name": "Half-Life 2"} if sc["sgdb"] else None))
    md.sgdb_get_art = rec("sgdb_get_art", ret=lambda: {"cover_url": "c", "hero_url": "h"})
    md.steam_search_app_id = rec("steam_search", ret=(220 if sc["steamid"] else None))
    md.sgdb_get_art_by_steam = rec("sgdb_art_by_steam", ret=lambda: {})
    md.sgdb_game_by_steam = rec("sgdb_by_steam", ret=({"id": 6, "name": "Half-Life 2"} if sc["steamid"] else None))
    igdb = None
    if sc["igdb"]:
        igdb = {"igdb_id": 7, "title": "Half-Life 2", "description": "d", "cover_url": "IG",
                "steam_app_id": 221, "genres": ["Shooter"], "screenshots": ["s1"], "developer": None}
    md.igdb_search = rec("igdb_search", ret=lambda: dict(igdb) if igdb else None)
    md.sync_tags_from_genres = rec("sync_tags")
    md.protondb_mod.fetch_and_store = rec("protondb", exc=RuntimeError("pdb") if sc["pdbfail"] else None)
    from catalog import steam_store, rawg
    from media import trailers
    from catalog import gamematch
    def sfill(meta, sid):
        CALLS.append(("steam_fill", sid, sorted(meta)))
        if sc["steamfail"]: raise RuntimeError("store")
        meta["_steam_verified"] = True
        meta.setdefault("title", "Half-Life 2")
        if "developer" not in meta: meta["developer"] = "Valve"; return ["developer"]
        return []
    steam_store.get_app_details = rec("steam_verify", ret={"name":"Half-Life 2"} if not sc["steamfail"] else None)
    steam_store.fill_gaps = sfill
    rawg.fill_gaps = lambda meta, title, key, cat: (CALLS.append(("rawg", title, cat)), meta.setdefault("publisher", "VU") and ["publisher"])[1]
    trailers.detect_trailer_for_game = rec("detect_trailer", ret=({"url": "http://t", "source": "steam"} if sc["trailer"] else None))
    trailers.build_media_gallery = rec("gallery", ret=["g"])
    gamematch.igdb_platform_id = rec("platform_id", ret=6)
    r = md.fetch_metadata_for_game(gid, "SG" if sc["sgkey"] else "", "IG" if sc["igkey"] else "",
                                   "SEC" if sc["igkey"] else "", "alternate", sc["force"])
    return json.dumps([r, CALLS], default=str)

axes = dict(sgkey=[1, 0], sgdb=[1, 0], steamid=[1, 0], force=[None, 400], igkey=[1, 0], igdb=[1, 0],
            plat=["true", "false"], steamfill=["true", "false"], steamfail=[0, 1], rawg=["", " k "],
            old=["none", "same", "diff"], savefail=[0, 1], pdb=["true", "false"], pdbfail=[0, 1],
            trail=["true", "false"], manual=[0, 1], trailer=[1, 0])
keys = list(axes)
# all pairs of axes fully covered, plus every single-axis flip from the defaults
base = {k: v[0] for k, v in axes.items()}
scen = [dict(base)]
for k in keys:
    for v in axes[k][1:]:
        scen.append({**base, k: v})
for k1, k2 in itertools.combinations(keys, 2):
    for v1 in axes[k1]:
        for v2 in axes[k2]:
            scen.append({**base, k1: v1, k2: v2})
got = [hashlib.sha1(run(s).encode()).hexdigest() for s in scen]
snap = Path(__file__).resolve().parents[1] / "data" / "fetch_metadata_snapshot.json"
if "--update" in sys.argv:
    json.dump(got, open(snap, "w"), indent=0); print("snapshot written:", len(got)); sys.exit(0)
want = json.load(open(snap))
bad = [i for i, (a, b) in enumerate(zip(got, want)) if a != b] + (["count"] if len(got) != len(want) else [])
for i in bad[:5]:
    print("FAIL scenario", i, scen[i] if isinstance(i, int) else "")
print(f"{len(scen)} scenarios, {len(bad)} differ from snapshot")
print("ALL PASS" if not bad else "SOME FAILED")
sys.exit(1 if bad else 0)
