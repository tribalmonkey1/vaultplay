# VaultPlay tests

Headless regression tests. Each builds a throw-away config, database and fake
NAS in a temp folder, runs Qt offscreen, and blocks the network and launched
processes, so your real library is never touched.

```
python3 tests/run_all.py              # run everything (about a minute)
python3 tests/run_all.py steamdb      # just tests whose name contains "steamdb"
python3 tests/run_all.py -v search    # with full output
```

A test fails if it exits non-zero or prints `FAIL …`, a traceback,
`ERRORS: n` / `TOTAL WRONG: n` with n > 0, or `SOME FAILED`.

| Helper | What it is |
|---|---|
| `_app_harness.py` | Real `MainWindow` over a fake NAS (PC + PS1 games). Exec'd by the UI tests; gives `app`, `w`, `nas`, `tmp`, `pump()`, `errors`. |
| `_bench_harness.py` | Same idea with N generated games, for size/performance checks. |

Areas covered: start-up and every page (`smoke_app`, `deep_paths`), sidebar and
filters (`sidebar_b`, `missing_filter`, `updates_filter`, `remove_all_missing`),
NAS status (`nas_live`), title matching (`match_*`, `rematch`, `search`),
scanning and 3DS add-ons (`scan_3ds_fix`, `install_3ds_dlc`, `rename`),
the game page header over the banner, its Title Background settings, the
header's controller navigation and the tile size slider (`detail_header`),
the first-run setup wizard (`setup_wizard`), in-app trailer playback, autoplay settings and the wishlist media gallery
(`trailer_playback` — plays `data/trailer_sample.mp4` through libmpv when it's
installed), versions and trackers (`versions_db`, `tracker_reading`, `steamdb_*`,
`pacing`), cache cleanup (`cache_prune`), tile sizing, focus ring, .desktop
entries.
