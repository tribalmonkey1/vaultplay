# VaultPlay

VaultPlay is a Linux game launcher for local and network libraries. Browse games,
manage PC and console installations, track updates, and back up saves.

## Run from a checkout

Use Python 3.12 to match the release build. Run these commands from the repository root.

```sh
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 src/main.py
```

The app keeps local configuration and the SQLite database in `~/.config/vaultplay/`.
Use the [headless tests](tests/README.md) to exercise the app with temporary data.
In-app trailers need the system libmpv library. Controller support uses PySDL2
and SDL2. Install Wine, Proton or emulators separately for the games you play.

## Guides

- [Library setup, shared data, imports and save recovery](docs/library-workflows.md)
- [Trackers and RSS feeds](docs/tracker-rss.md)
- [Launch options](docs/launch-options.md)

## Find the code

[src/main.py](src/main.py) starts the application. Feature logic lives in Python
packages under `src/`. Each screen has its own folder under [src/ui/](src/ui/).
The UI root holds reusable widgets, styles, scaling and input helpers.

| Area | Logic | Screens and dialogs |
| --- | --- | --- |
| Library scans, archives and collections | [library](src/library/) | [library](src/ui/library/) |
| Store matches, metadata and art | [catalog](src/catalog/) | [catalog](src/ui/catalog/) |
| Installation and dependencies | [install](src/install/), [emulation](src/emulation/) | [install](src/ui/install/) |
| Launching games, Proton and playtime | [launch](src/launch/) | [game details](src/ui/detail/) |
| Trailers and previews | [media](src/media/) | [gallery](src/ui/detail/detail_media.py) |
| Save profiles and history | [saves](src/saves/) | [saves](src/ui/saves/) |
| Version checks and RSS | [tracking](src/tracking/) | [tracking](src/ui/tracking/) |
| Wishlist | [wishlist](src/wishlist/) | [wishlist](src/ui/wishlist/) |
| SQLite, sharing, import and export | [db](src/db/), [storage](src/storage/) | [settings and setup](src/ui/settings/) |
| Application startup, desktop and background work | [core](src/core/) | [main window](src/ui/window/) |

## Tests and packaging

```sh
python3 tests/run_all.py
python3 tests/run_all.py steam_picker
python3 tests/run_all.py integration
```

Both AppImage builders use [requirements.txt](requirements.txt) and
[scripts/stage_app.py](scripts/stage_app.py). The staging step preserves Python
package paths, [assets](assets/) and [VERSION](VERSION) under `AppDir/usr/bin/`.
Keep controller glyphs in [assets/controller/](assets/controller/).

- [build_appimage.sh](scripts/build_appimage.sh) builds the release AppImage.
- [install_local.sh](scripts/install_local.sh) builds and installs a local copy on Arch Linux.
- [release.yml](.github/workflows/release.yml) builds a draft GitHub release for a version tag.
