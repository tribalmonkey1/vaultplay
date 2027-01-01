# VaultPlay library and recovery guide

## Choose a library database

Choose **Fully local** or **Shared on network** on the first **Library** page of setup or in **Settings → NAS Connection → Database and media**. This choice is independent of the games folder, wishlist folder and save backup location. For example, both PCs can scan games from the same NAS while keeping their library databases fully local.

* **Fully local** is the default for a new installation. Each PC stores game details, provider lookups and media locally and schedules its own RSS checks. No shared catalog folder is required.
* **Shared on network** uses a mounted folder for common data. Keep it available while using VaultPlay. Each PC retains a small SQLite library index, personal settings, installation records, playtime, custom artwork, hardware preferences, local test results and tracker history. Save profiles stay in the configured backup folder. Give each PC its own save backup location.
* To return to local storage, select **Fully local** and click **Switch to fully local**. Keep the share mounted until the copy finishes. VaultPlay restores linked descriptions, screenshot galleries, cached images and previews, community reports, SteamCMD information and current RSS listings. Shared files remain available to the other PCs. Full trailer videos remain on the share and stream from their original sources in local mode. If a linked game record is unreadable, repair it and retry.

### Connect a shared library

1. Start on the PC with the most complete library. Select **Shared on network** and choose an existing trusted folder. The mount must support file locking and atomic rename, with read and write access for each participating account.
2. Choose **Connect and sync** in Settings, or finish setup. VaultPlay creates a hidden `.vaultplay-library-v1` directory. Other PCs can use different mount points for the same folder. Game records match by category, platform and game folder name.
3. **Sync now** compares game records, seeds existing public downloads and imports available report summaries. Library scans also look for updates. Updates from different providers merge field by field. When IDs disagree, choose **Review matches…** after syncing. Compare the two records, then choose **Use shared match** to update this PC or **Publish this PC’s match** to replace the shared entry. Cancel leaves both intact. Local edits and pinned trailers stay private. Automatic store facts can still sync for games with matching IDs. Shared records work without an API key on each PC.
4. **Free local copies** compares the contents of generated images and previews and removes matching local copies. Files used as installed game icons are retained. **Cache direct trailers** optionally stores eligible MP4 and WebM videos up to 512 MiB on the share. YouTube, adaptive streams and signed URLs still use their original service.

Shared data includes automatic game facts, artwork, screenshots, galleries, supported trailer links, community ProtonDB samples, recognized dependencies, tracker readings and [daily RSS listings](tracker-rss.md). Hardware matching and installed dependency checks run separately on each PC. The shared catalog contains no local launch commands, API keys or save files. Everyone with access to the shared folder can see the published game and feed listings.

Store search results, Steam result thumbnails, app details, SteamGridDB artwork choices, IGDB, GOG, RAWG and critic lookups use the shared folder when enabled. The first PC to request a particular lookup fills its cache. Other PCs reuse it while fresh. Different search phrases or platform filters can require independent requests. Failed requests can be retried. Custom art, personal tags and local corrections remain on the PC that made them.

## Set up multiple locations

Choose a primary library on the first page of setup. Its immediate subfolders are categories. Under **Categories → + Add games directory**, pick another folder containing games, such as `/mnt/second-drive/RPGs`. Each added folder becomes a category. Check its platform and name. VaultPlay numbers duplicate folder names in the order added. Use the same names and platform choices on each PC.

Under **This PC**, add each local install destination. These are also the folders checked for previously installed games. The first one is the default. The review page lists the paths before the initial scan.

## Scan and verify archives

A normal scan compares relative names, file sizes, modification times and platform rules. Connected PCs still read directory listings and file attributes. For a matching game folder they reuse the shared archive classification, version and add-on list without opening the archives again. The first scan after upgrading may have to build this information. Use **Connect and sync** on the first PC to share existing scan results.

* **Settings → Scan & Cache → Scan Folder** previews a category, subfolder or game directory. Review category groups and individual games, then choose **Scan selected**. Untick to skip once or tick **Ignore** to exclude a game on this PC until you use **Reset ignored games**. Cancel leaves the library unchanged.
* Use **Folder depth** and **Excluded folders** to control discovery. Enter comma-separated patterns or place a `.vaultplayignore` or `.gamevaultignore` file inside a folder to exclude it. **Review unmatched titles** previews name changes without renaming files.
* **Full Rescan** bypasses saved classifications. Use it after replacing files while preserving their names, sizes and timestamps, or to correct a classification. The scan distinguishes installer, portable, disc image and emulator sources and considers add-ons separately.
* **Verify Archive** on a game page checks the primary archive without installing the game. To check several games, select them and choose **Verify Archives** from the selection menu. ZIP checking uses Python. Install 7-Zip for 7z and RAR. Missing parts, password prompts and unsupported formats can prevent verification.
* A scan fingerprint does not validate file contents. Verification reads the archive and checks its internal integrity. Results for unchanged volumes can be reused across PCs. Choose **Force retest** to read them again. **Stop after current** lets the current archive finish.

## Review duplicates, removals and interrupted installs

Open **Settings → Scan & Cache**.

* **Possible duplicates** groups matching Steam IDs, GOG IDs and similar titles. Compare editions, platform, version and paths. A name or size match alone cannot prove two files are identical.
* **Recently Removed** keeps library data for undo. Scanning skips these entries until you restore them or forget them permanently. Permanent removal deletes the record and personal library data. If the files are still present a later scan can rediscover the game as new. Neither action uninstalls the game or deletes its save profiles.
* **Interrupted installations** shows the last recorded stage and folders. Check for a still-running installer before retrying. Use **Locate game** for an already completed install. **Retry** opens the installer again. Incomplete extraction folders stay available for inspection. **Dismiss** clears only the recovery entry.
* **Log viewer** shows up to the last 512 KiB of a selected app, crash, dependency or launch log. Search, filter by severity, refresh, copy or export the filtered text. Common keys and credentials are masked. Check for personal information before sharing it.

## Restore from an export on this PC

1. In **Settings → About → Your Data**, export all four sections for the most complete restore. Keep the JSON private because the Settings section includes API keys. The export includes collection rules, compatibility tests, tag choices, per-game preferences, tracker configurations, installed add-on records and save paths.
2. Preserve the installed games and the entire save backup tree separately, including hidden profile directories and version history. Keep custom art and the wishlist file separately too. The JSON only records locations. It contains no game files, Wine prefix contents, cached media or runners.
3. Mount the drives and install the required runners. Choose **Import a VaultPlay backup** in setup or import through **Settings → About → Your Data**. Select the sections you want. Keep **Library data**, **Settings + API keys** and **Installs and launch setup** selected to bring over the paths, save records and installation details together. Choose local or shared database mode separately.
4. If paths changed, choose **Remap directories…**. Enter an old root or choose one from the list, then browse to its new location. For example, map `/mnt/old` to `/run/media/Games` and add a second rule for `/mnt/old/Saves` to `/home/me/Backups`. The longest matching directory wins. VaultPlay applies each path once. Use **Preview changes → Apply**, then confirm the import. Files must already be in place. VaultPlay takes a database safety copy before importing changed paths.
5. For available Windows games, VaultPlay reuses existing prefixes or initializes missing ones, applies drive mappings and recorded dependencies to new prefixes, repairs known Wine drive links and regenerates affected launchers. VaultPlay leaves third-party shortcuts alone. With save backups enabled, it reconnects known save locations including the selected profile. Review the report for missing files, runners and conflicting saves before launching.
6. If the proposed installation fails validation, the report identifies the game and the path or runner to check. The existing installation and its add-ons stay in place. A working save link to another location requires confirmation. VaultPlay can automatically repair a broken link when the directory mapping identifies the intended backup.
7. If an executable was inside a lost prefix, reinstall the game. For an individual installation outside the mapped folders, use **Add Installed**. Import takes effect immediately, even before finishing the wizard.

## Verify a game match

For a PC game with Steam metadata enabled, VaultPlay checks for a nearby `steam_appid.txt` and verifies the store title and release year when available. A placeholder or conflicting ID falls back to the regular search. A folder name such as `Dead Space (2008)` helps distinguish games with the same title. Exact years take priority over nearby regional release dates.

Use **Settings → Scan & Cache → Find Mismatched Games** to review title conflicts, unexpected add-ons and conflicting years. When a title explicitly includes an edition year, that year takes priority over a later store release date. An automatic match between identical Steam titles without a year is marked for review. Hand edits, ambiguous releases and year conflicts start unticked. Choose **Choose…** beside a mismatch or open **Edit Metadata → Pick from Steam**. Type a title to see Steam suggestions. Press Enter to search a short title or try alternative spellings after an empty result. **Broaden search** tries additional phrases. Compare artwork, App IDs and, for duplicate names, release dates and developers where available. **View** opens the store page without selecting the row. Select a result or enter an App ID, then choose **Use & Preview**. Check the proposed changes and confirm with **Apply**. Cancelling or failing verification keeps the old record. A chosen Steam ID takes priority for artwork, and details linked to a different Steam game are skipped.

Editing a field protects it from automatic replacement. Reopen the editor to release individual fields for a later refresh. **Clear match** removes automatic details separately. The last refresh report under **Settings → Scan & Cache → Last results…** lets you check individual outcomes, pick a match, search the logs or retry failed lookups.

VaultPlay can identify GOG titles from product markers or GOG-labelled names. Use **Set GOG product ID** on the game page to confirm a match or clear an incorrect link. Steam and GOG IDs are independent.

For existing Steam matches, choose **Settings → Scan & Cache → Fill Missing Details from Steam**. Depending on available data, the game page can show achievements, controller support, Metacritic, system requirements and play modes. Multiplayer, local co-op, split-screen and other supported play modes are available as tag filters. **More Like This** suggests up to four unplayed titles with overlapping tags. OpenCritic lookup is optional and sends game titles to that service.

## Browse using tags and store details

* Enable **Steam review summaries** and **Steam community tags** under **Settings → Scan & Cache** if wanted. Both are off initially and use additional requests. Shared results are cached for seven days.
* Hover over a tag to see its sources. Click it to filter the library or use its removal menu to hide it on this game, suppress it everywhere or keep it as a personal tag. Existing tags with unknown origins remain personal. Use **Settings → Tags** to choose which sources appear in the sidebar and sort by use.
* Enable tag or description search in **Settings → Appearance**. In **Smart Collection**, use **Use current library filters** or enter your own rules. Combine required tags, alternatives and exclusions with installation, playtime, Linux and ProtonDB filters. Review the matching games before saving. Copying the search also saves the optional search fields enabled at that moment. Renaming a tag updates required, alternative and excluded tag rules.
* When a title has several copies, compare the location and version before opening one. If installation finds multiple likely setup programs or disc images, review the suggested file and its relative path. Cancel to stop before running it.

## Add a game that is already installed

Choose **Add Installed** in the library or in **Settings → Paths**. The number on the library button counts new candidate folders. VaultPlay checks the configured install locations in the background at startup, after a library scan and when the paths change. It looks for Windows executables in the folders under each location and skips known installs and common setup helpers. Use **Browse another folder** for games on other drives.

1. Select a folder. Choose a matching library game or name a new local PC entry.
2. Choose **Review & add**. Verify the executable, runner, shortcut, prefix and any selected dependencies. Change the suggested paths here if necessary.
3. Confirm to add the install. Cancel leaves the library unchanged. **Ignore folder** removes a suggestion from automatic counts. Open Add Installed again to reconsider ignored folders.

A matching shortcut can identify a prefix. VaultPlay also checks configured prefix folders, game locations and the default Steam compatibility data directory. Names with different spacing can match, and initials such as `poe` can suggest a prefix for Path of Exile. Ambiguous prefix names require a manual choice. VaultPlay builds a launch command from the confirmed executable and runner. Custom arguments from external shortcuts need to be entered in Launch Options.

## Review a Smart Collection

Choose **Smart Collection**, name it, then combine category, installation, playtime, completion and favorite filters. All selected conditions must match. The preview lists the matching games and platforms before you create anything. Newly matching games appear automatically. Hidden games stay out of the collection. Deleting the collection leaves the games in place.

## Controller and library views

Use **Settings → Controller → Fullscreen mode** or **F11**. The setting persists between launches. Controller support is a separate toggle. Gamepad focus uses the cover grid. In list view, double-click a row or press Enter to open it. Multi-platform titles let you choose a copy. The library count shows visible tiles, while sidebar counts include each platform copy.

## Save history and rollback

Enable save backups and link the PC game's main save folder. VaultPlay checks for an initial version before launch and snapshots changed saves after play. Open the game's **cogwheel → Save Files → Save history** to see local dates, times and sizes, save a version manually or restore one. Close the game everywhere before restoring.

VaultPlay keeps the ten most recent versions alongside the save in a hidden `.vaultplay-history` folder. Each version is a full copy. VaultPlay checks the contents before restoring and takes a safety copy of current progress first. Corrupt or symlinked contents stop the operation. Keep a separate backup on another drive to protect against loss of the disk.

For supported linked emulator folders, **Settings → Emulation → Save history** creates versions manually. Close the emulator first. Restoring a shared folder rolls back every game in that folder. Individual virtual disk images and the separate PC achievement and statistics directories are outside this history.

## Switch characters in a single-save game

Close the game. Check Steam Cloud and any other sync clients first. They can put the last cloud save back into a fresh profile or overwrite a different character. Keep a separate copy and pause cloud sync while using profiles.

1. Open an installed PC game and choose **Save profiles**. If asked, enable Save Backup and select the game's own save folder in its Wine prefix. Select only the folder that belongs to this game. Every file in that folder switches together.
2. Select **Original save → Name and notes**. For example, name it “Level 99 warrior” and add a note about the next quest.
3. Choose **Start fresh**, name the new character, and choose **Create and switch**. The game will see an empty folder. To start from existing progress instead, select any profile and choose **Duplicate**. The copy gets its own history.
4. After playing, close the game. Open **Profile** on the game page, select a character and choose **Switch profile**. VaultPlay snapshots changed progress before switching. The active name appears on the game page.
5. To roll back just one character, select it and choose **Save history**. Restoring an inactive character leaves the active one selected. Each profile has its own ten-version limit.

Until deleted, the original folder stays in `PC/Saves/<game>`. Additional folders, names and notes live in `PC/Saves/.vaultplay-profiles/<game>/` on the same backup drive. Copy the entire backup tree, including hidden folders, to preserve profiles and history. The active selection is local to this PC. Separate achievement and statistics files, settings outside the save folder, and online accounts stay shared.

If the game recreates its folder, **cogwheel → Save Files → Relink to Backup** can reconnect the named profile. VaultPlay keeps the unexpected local folder under `PC/_replaced/` for recovery and shows its path. For a new prefix, use **Restore from Backup** to locate the save folder in that prefix.

### Delete an inactive profile

Close the game and open **Save profiles**. Switch to a different character first. If **Always use** protects the profile, choose **Ask which profile to use** to release automatic protection. For a manual lock, select **Unprotect** and confirm. **Delete profile** is unavailable while either lock applies.

**Delete profile** shows the name and folder before permanently removing that profile’s saves, notes and dated backups. The default answer is **No**. The active, default and last remaining profiles cannot be deleted. With one profile left, Play skips the picker.

### Pick a profile when launching

With one playable profile and no other profiles, **Play** starts immediately. With multiple profiles, open **Save profiles → When I play this game** to choose how VaultPlay handles both Play and Launch with Debug Log.

* **Ask which profile to use** shows the names and notes before each launch. Cancel leaves the link unchanged. Ordinary switching backs up changed progress without locking the previous character. Check **Always use this profile for this game on this PC** in the picker to remember a choice.
* **Always use** switches to the selected character and automatically protects every other profile. Creating or duplicating a profile leaves the default active and the new profile protected. Select another default to move automatic protection to the previous character. Renaming a character preserves the selection.
* Returning to **Ask** releases the automatic locks. **Keep locked** adds a manual lock that persists across changes of default.

The default belongs to this game on this PC. If the default becomes protected or unavailable, VaultPlay asks for a playable alternative when multiple profiles exist. If none are playable, launch stops.

### Protect a completed character

Close the game, select the character and choose **Protect**. VaultPlay snapshots changed progress, clears a matching default and prevents launching that profile, replacing its save or rolling it back. Manual protection is stored in the profile index in the backup folder. You must choose **Unprotect** before playing a manually locked original. **Duplicate** creates an independent copy without the manual lock. Any automatic protection still applies.

Under **Save profiles**, enable **Launch the desktop shortcut through VaultPlay** for each game whose application menu entry should use the same profile picker, default and protection checks as Play. This setting belongs to the installation on this PC. VaultPlay keeps third-party shortcuts separate. If the option is unavailable, configure the launcher in **Manage Install** first.

Direct shortcuts, file managers and cloud sync can still change protected files. Turn off cloud sync for the game before using separate characters. VaultPlay shows a reminder on creation and leaves the sync setting to you.

## Troubleshoot a launch

**Manage Install → Dependencies → Detect missing dependencies** compares suggested components with the selected prefix's Winetricks record. A game may bundle its own DLLs. An absent record is a reason to investigate, not proof of a missing file. You choose which components to install. Background checks leave manual choices intact.

VaultPlay also recognizes missing-library messages in launch output. If it finds a problem, it writes a short diagnostic to `game_logs` in the VaultPlay configuration directory and offers to copy the summary and file path. No log is uploaded. Review paths before sharing a file. For other failures, use the full debug launch log.

The install dialog estimates space on each affected filesystem, including add-ons, extraction and an allowance of 1 GiB for a new prefix. The estimate assumes twice the source size for compressed games. An installer may need more.

## Reading ProtonDB results

The tier and overall report count describe the whole game. Recent runner counts reflect up to 40 reports. The recommendation uses recognizable runner families and excludes explicit failures and native runs. Individual reports can depend on GPU, driver, OS and game version. A community recommendation does not verify that a given setup will work locally.

In **Settings → Wine / Lutris → ProtonDB → Recheck older reports**, choose weekly, monthly, every three months or every six months. The default is **Never**. With a schedule enabled, VaultPlay checks for due reports once a day while running. You can limit this to installed games or exclude a game on its page. Changes to the tier or recommended runner appear on that page. Your installed runner stays selected until you change it.

### Compare similar hardware

The install dropdown marks the overall ProtonDB choice and preselects it when available locally. **Compatibility reports → Suggestions** shows the hardware match separately alongside that overall choice. Review a suggested runner to select it in the install dialog.

Open **Compatibility reports** on the PC game page or in the runner settings. If needed, set the Steam App ID in Edit Metadata first. The dialog reuses the normal ProtonDB lookup. It shows the last successful report check. Connected PCs reuse public samples for 24 hours. Use **Refresh ProtonDB** in a game’s report to explicitly request a fresh sample.

* Choose the GPU used to play. This changes the comparison group only. The comparison runs locally. VaultPlay does not send your hardware or test notes to ProtonDB.
* **Suggestions** starts with the same GPU model and CPU family. If fewer than two outcomes are available, it widens the comparison to the same GPU model, series, or vendor. A broad match can include quite different GPUs. **Community reports** shows the individual results, hardware, issues and recognized options. Repeated reports with the same contributor ID count once in this comparison.
* A suggestion needs at least two positive outcomes and more successes than explicit failures. Reports with issues count as successes if the game ran. A runner with at least two issue-free results and more of those than failures gets priority. Tied runners and unknown results cannot decide the recommendation. A frequently used option may be incidental. Try one change at a time.
* Select the installed runner or individual supported options, then choose **Review selected changes**. The launch editor previews the result. Save or install to apply it, or cancel to keep your current settings. VaultPlay accepts only recognized options from reports and never runs a contributor's command.
* After trying the game, open **My tests** and record the outcome and any notes. The entry includes the selected GPU, CPU, OS, kernel, saved runner and recognized settings. It uses saved settings, so apply changes before recording a test.
