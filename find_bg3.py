import sqlite3, os
db = os.path.expanduser("~/.config/vaultplay/vaultplay.db")
c = sqlite3.connect(f"file:{db}?mode=ro", uri=True); c.row_factory = sqlite3.Row
q = """SELECT g.id, g.category, g.folder_name, g.display_name, m.title, g.nas_path,
              g.missing_from_nas AS missing, s.is_hidden AS hidden,
              (SELECT group_concat(cl.name) FROM collection_games cg JOIN collections cl ON cl.id=cg.collection_id
                WHERE cg.game_id=g.id) AS collections
       FROM games g LEFT JOIN metadata m ON m.game_id=g.id LEFT JOIN game_state s ON s.game_id=g.id
       WHERE g.nas_path LIKE '%aldur%' OR g.folder_name LIKE '%aldur%'
          OR g.display_name LIKE '%aldur%' OR m.title LIKE '%aldur%' OR m.title LIKE '%BG3%'"""
for r in c.execute(q):
    print(dict(r))
print("--- add-ons under that folder:")
for r in c.execute("SELECT game_id, addon_type, archive_name, nas_path FROM game_addons WHERE nas_path LIKE '%aldur%'"):
    print(dict(r))
print("--- PC category:", [dict(r) for r in c.execute("SELECT folder_name, blacklisted, platform_type FROM categories WHERE folder_name='PC'")])
