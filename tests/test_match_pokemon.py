import os as _os, sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
_SRC = _os.path.normpath(_os.path.join(_HERE, "..", "src"))
import sys,os,tempfile; t=tempfile.mkdtemp(); os.environ.update(VAULTPLAY_CONFIG_DIR=t,VAULTPLAY_DB_PATH=t+'/v.db',HOME=t)
sys.path.insert(0,_SRC); import db; db.init_db()
import metadata, scanner, gamematch
ok=True
def check(label, got, want):
    global ok
    good = got==want; ok &= good
    print(("PASS " if good else "FAIL ")+label, "" if good else f"got={got!r} want={want!r}")
# what an autocomplete returns: fan games / neighbours first, accented official titles
POOL=["Pokemon Ancestral X","Pokémon X","Pokémon Y","Pokémon Alpha Sapphire","Pokémon Omega Ruby","Pokémon Rumble Blast",
      "Pokémon Ultra Sun","Pokémon Ultra Moon","Pokémon Crystal Version","Pokémon HeartGold Version","Pokémon SoulSilver Version",
      "Pokémon Pearl Version","Pokémon Platinum Version","Pokémon Super Mystery Dungeon","Pokémon Mystery Dungeon: Gates to Infinity"]
def fake_ac(q, key):
    words=gamematch._match_tokens(q, False)
    hits=[n for n in POOL if any(w in gamematch._match_tokens(n, False) or any(w in x for x in gamematch._match_tokens(n, False)) for w in words[1:] or words)]
    return [{"id":i,"name":n} for i,n in enumerate(hits or POOL)]
metadata._sgdb_autocomplete=fake_ac
cases={"Pokemon - Alpha Sapphire (USA)":"Pokémon Alpha Sapphire","Pokemon - Omega Ruby (USA)":"Pokémon Omega Ruby",
       "Pokémon Rumble Blast (USA)":"Pokémon Rumble Blast","Pokemon Ultra Moon":"Pokémon Ultra Moon","Pokemon Y":"Pokémon Y",
       "Pokemon Crystal":"Pokémon Crystal Version","PokemonPearl":"Pokémon Pearl Version","PokemonSoulSilver":"Pokémon SoulSilver Version",
       "PokemonHeartGold":"Pokémon HeartGold Version","PokemonPlatinum":"Pokémon Platinum Version",
       "Pokémon Super Mystery Dungeon (USA)":"Pokémon Super Mystery Dungeon","Pokemon Ultra Sun":"Pokémon Ultra Sun","Pokemon X":"Pokémon X"}
for folder, want in cases.items():
    m=metadata.sgdb_search(scanner.clean_folder_name(folder),"k")
    check(f"{folder:38} -> {want}", m and m["name"], want)
# the existing wrong match gets flagged by the mismatch finder
check("'Pokemon X' tile titled 'Pokemon Ancestral X' is flagged", gamematch.title_match_score(scanner.clean_folder_name("Pokemon X"),"Pokemon Ancestral X") < gamematch.MATCH_THRESHOLD, True)
print("ALL PASS" if ok else "SOME FAILED")
