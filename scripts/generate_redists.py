#!/usr/bin/env python3
"""
generate_redists.py — VaultPlay redistributable data generator

Reads all steam_app_id values from VaultPlay's SQLite database, queries
SteamCMD for each game's declared redistributable depots, and writes the
results to assets/redists.json in the project folder.

Run this on your machine whenever you want to update the bundled redist data.
Both AppImage builders include the generated file through scripts/stage_app.py.

Usage:
    python3 scripts/generate_redists.py                    # auto-find DB + write to assets/
    python3 scripts/generate_redists.py --db /path/to/db   # explicit DB path
    python3 scripts/generate_redists.py --dry-run           # print results, don't write file
    python3 scripts/generate_redists.py --app-id 1017900   # single game (for testing)

Requirements:
    steamcmd must be installed (pacman -S steamcmd)
"""

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "src"))
from install.redist_depots import query_steamcmd

ASSETS_DIR   = PROJECT_DIR / "assets"
OUTPUT_FILE  = ASSETS_DIR / "redists.json"
DEFAULT_DB   = Path.home() / ".config" / "vaultplay" / "vaultplay.db"


def load_games_from_db(db_path: Path) -> list[dict]:
    """
    Return list of {game_id, folder_name, display_name, title, steam_app_id}
    for all games that have a steam_app_id.
    Games without a steam_app_id are included with steam_app_id=None
    so we can report on them.
    """
    if not db_path.exists():
        print("ERROR: Database not found at " + str(db_path))
        sys.exit(1)

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("""
        SELECT
            g.id            AS game_id,
            g.folder_name,
            g.display_name,
            COALESCE(m.title, g.display_name, g.folder_name) AS title,
            m.steam_app_id
        FROM games g
        LEFT JOIN metadata m ON m.game_id = g.id
        LEFT JOIN categories c ON c.folder_name = g.category
        WHERE COALESCE(c.platform_type, 'pc') = 'pc'
        ORDER BY COALESCE(m.title, g.display_name, g.folder_name) COLLATE NOCASE
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db",      type=Path, default=DEFAULT_DB,
                        help="Path to vaultplay.db (default: " + str(DEFAULT_DB) + ")")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print results without writing the output file")
    parser.add_argument("--app-id",  type=int, default=None,
                        help="Query a single Steam app ID (for testing)")
    parser.add_argument("--delay",        type=float, default=1.5,
                        help="Seconds to wait between SteamCMD calls (default: 1.5)")
    parser.add_argument("--retry-missing", action="store_true",
                        help="Only query app IDs in DB that are completely absent from redists.json "
                             "(i.e. errored out in a previous run). Skips already-processed entries.")
    args = parser.parse_args()

    print("\n=== VaultPlay Redistributable Data Generator ===\n")

    # Check SteamCMD
    steamcmd = shutil.which("steamcmd")
    if not steamcmd:
        print("ERROR: steamcmd not found in PATH.")
        print("Install with: sudo pacman -S steamcmd")
        sys.exit(1)
    print("SteamCMD: " + steamcmd)
    print("Database: " + str(args.db))
    print("Output:   " + str(OUTPUT_FILE))
    print()

    # Single app ID test mode
    if args.app_id:
        print("=== Single app ID test: " + str(args.app_id) + " ===\n")
        verbs = query_steamcmd(args.app_id, steamcmd)
        print("\nResult: " + str(verbs))
        return

    # Load existing file so we can merge/update rather than clobber
    existing_data = {}
    if OUTPUT_FILE.exists():
        try:
            with open(OUTPUT_FILE) as f:
                existing_data = json.load(f)
            print("Loaded existing redists.json (" + str(len(existing_data)) + " entries)")
        except Exception as e:
            print("Warning: could not load existing file: " + str(e))
    else:
        print("No existing redists.json — creating fresh")
    print()

    # Load games from DB
    games = load_games_from_db(args.db)
    with_steam_id    = [g for g in games if g["steam_app_id"]]
    without_steam_id = [g for g in games if not g["steam_app_id"]]

    print("Games in database:        " + str(len(games)))
    print("With Steam App ID:        " + str(len(with_steam_id)))
    print("Without Steam App ID:     " + str(len(without_steam_id)) + " (skipped)")
    print()

    if without_steam_id:
        print("Skipped (no Steam App ID):")
        for g in without_steam_id[:10]:
            print("  - " + g["title"])
        if len(without_steam_id) > 10:
            print("  ... and " + str(len(without_steam_id) - 10) + " more")
        print()

    with_steam_id = list({g["steam_app_id"]: g for g in with_steam_id}.values())
    # Query SteamCMD once per app
    results = dict(existing_data)  # start from existing data

    # --retry-missing: filter to only app IDs completely absent from the file
    # (empty list [] means we checked and found nothing — that's not a missing entry)
    if args.retry_missing:
        before = len(with_steam_id)
        with_steam_id = [
            g for g in with_steam_id
            if str(g["steam_app_id"]) not in results
        ]
        print("--retry-missing: " + str(before) + " games with Steam IDs, " +
              str(len(with_steam_id)) + " absent from redists.json, " +
              str(before - len(with_steam_id)) + " already processed (skipped)")
        print()
        if not with_steam_id:
            print("Nothing to retry — all Steam App IDs are already in redists.json")
            print("(Empty lists [] mean we checked and found no common redist depots)")
            return

    new_count     = 0
    updated_count = 0
    no_data_count = 0
    error_count   = 0

    for i, game in enumerate(with_steam_id):
        app_id    = game["steam_app_id"]
        app_id_str = str(app_id)
        title     = game["title"]

        progress = "[" + str(i+1) + "/" + str(len(with_steam_id)) + "]"
        print(progress + " " + title + " (app_id=" + str(app_id) + ")")

        verbs = query_steamcmd(app_id, steamcmd)
        if verbs is None:
            print("  FAILED — keeping existing data if any")
            error_count += 1
        else:
            if verbs:
                old = results.get(app_id_str, [])
                if sorted(old) != sorted(verbs):
                    if old:
                        print("  Updated: " + str(old) + " -> " + str(verbs))
                        updated_count += 1
                    else:
                        new_count += 1
                results[app_id_str] = verbs
            else:
                # Game has no common redist depots — store empty list
                # so we know we checked it (not the same as never checked)
                results[app_id_str] = []
                no_data_count += 1

        # Respect SteamCMD — don't hammer it
        if i < len(with_steam_id) - 1:
            time.sleep(args.delay)

    print()
    print("=" * 55)
    print("SUMMARY")
    print("=" * 55)
    print("New entries:     " + str(new_count))
    print("Updated entries: " + str(updated_count))
    print("No redist data:  " + str(no_data_count) + " (stored as empty list)")
    print("Errors:          " + str(error_count))
    print("Total in file:   " + str(len(results)))
    print()

    # Show a sample of what we found
    with_verbs = {k: v for k, v in results.items() if v}
    print("Sample entries with redists (" + str(len(with_verbs)) + " total):")
    for app_id_str, verbs in list(with_verbs.items())[:10]:
        print("  " + app_id_str + ": " + str(verbs))
    if len(with_verbs) > 10:
        print("  ... and " + str(len(with_verbs) - 10) + " more")
    print()

    if args.dry_run:
        print("DRY RUN — not writing file")
        return

    # Write output
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_FILE, "w") as f:
        json.dump(results, f, indent=2, sort_keys=True)
    print("Written: " + str(OUTPUT_FILE))
    size_kb = OUTPUT_FILE.stat().st_size / 1024
    print("Size: " + str(round(size_kb, 1)) + " KB")
    print()
    print("Commit this file and rebuild the AppImage to bundle the updated data.")


if __name__ == "__main__":
    main()
